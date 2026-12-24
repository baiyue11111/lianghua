"""Unit tests for the Feishu ChatOps & Antigravity remote bridge (offline, zero network)."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

import feishu_bridge as fb
from core.credentials import save_key


class FeishuBridgeTests(unittest.TestCase):
    def test_card_json_2_builders_and_form_structure(self):
        snap = {
            "modules": [
                {"key": "collection", "label": "行情采集", "level": "error", "summary": "1 项异常",
                 "facts": [{"label": "异常原因", "value": "FRED 403"}]},
                {"key": "data", "label": "数据质量", "level": "ok", "summary": "正常", "facts": []},
            ]
        }
        card = fb.build_status_card(snap)
        self.assertEqual(card["schema"], "2.0")
        self.assertEqual(card["header"]["template"], "red")
        elems = card["body"]["elements"]
        forms = [e for e in elems if e.get("tag") == "form"]
        self.assertEqual(len(forms), 1)
        self.assertEqual(forms[0]["elements"][0]["name"], "instruction")

        trade_card = fb.build_trade_card(
            "2026-12-17",
            [{"side": "buy", "symbol": "sh.600984", "shares": 1000, "price": 2.84, "gross_amount": 2840.0}],
            994057.16, 373544.16, "alpha158_dynamic_ridge",
        )
        self.assertEqual(trade_card["schema"], "2.0")
        self.assertIn("600984", json.dumps(trade_card, ensure_ascii=False))

    def test_alert_debouncer_suppresses_repeat_within_cooldown(self):
        deb = fb.AlertDebouncer(cooldown_sec=1800.0)
        self.assertTrue(deb.should_notify("collection:FRED403", now=100.0))
        self.assertFalse(deb.should_notify("collection:FRED403", now=500.0))
        self.assertTrue(deb.should_notify("collection:FRED403", now=2000.0))

    def test_allowlist_fail_closed_and_permits_owner(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        bridge = fb.FeishuBridge(root=root)
        # Empty allowlist must reject by default (fail-closed)
        self.assertFalse(bridge.is_allowed("ou_attacker"))
        save_key("feishu_allowed_open_id", "ou_owner1, ou_owner2", root=root)
        self.assertTrue(bridge.is_allowed("ou_owner1"))
        self.assertTrue(bridge.is_allowed("ou_owner2"))
        self.assertFalse(bridge.is_allowed("ou_attacker"))

    def test_dispatch_to_antigravity_uses_conversation_service(self):
        calls = []

        def fake_ls(method, payload, *, address, csrf_token, timeout=20.0):
            calls.append((method, payload, address, csrf_token))
            if method == "CreateConversation":
                return {"conversation": {"id": "conv-12345678"}}
            return {"conversation": {"id": "conv-12345678", "state": {"runState": "RUN_STATE_IDLE", "summary": "已修复并验证通过"}}}

        env = {
            "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:54321",
            "ANTIGRAVITY_CSRF_TOKEN": "csrf-tok",
            "ANTIGRAVITY_PROJECT_ID": "proj-1",
        }
        with mock.patch.dict("os.environ", env, clear=False), \
             mock.patch.object(fb, "_call_antigravity_ls", side_effect=fake_ls), \
             mock.patch.object(fb.time, "sleep", return_value=None):
            res = fb.dispatch_to_ai("修复采集超时", context="collection error", engine="antigravity")

        self.assertTrue(res["ok"])
        self.assertEqual(res["engine"], "antigravity")
        self.assertEqual(res["conversation_id"], "conv-12345678")
        self.assertEqual(calls[0][0], "CreateConversation")
        self.assertEqual(calls[0][1]["projectId"], "proj-1")
        self.assertIn("已修复并验证通过", res["output"])

    def test_card_action_enforces_allowlist_and_returns_fast(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        bridge = fb.FeishuBridge(root=root)
        fake_event = SimpleNamespace(
            event=SimpleNamespace(
                operator=SimpleNamespace(open_id="ou_stranger"),
                action=SimpleNamespace(value={"cmd": "status"}, form_value={}),
                context=SimpleNamespace(open_message_id="om_1"),
            )
        )
        denied = bridge.handle_card_action(fake_event)
        self.assertEqual(denied["toast"]["type"], "warning")

        save_key("feishu_allowed_open_id", "ou_owner", root=root)
        fake_event.event.operator.open_id = "ou_owner"
        with mock.patch.object(bridge.backend, "console_snapshot", return_value={"modules": []}):
            ok_resp = bridge.handle_card_action(fake_event)
        self.assertEqual(ok_resp["card"]["type"], "raw")
        self.assertEqual(ok_resp["card"]["data"]["schema"], "2.0")

    def test_extract_im_text_handles_plain_and_post(self):
        self.assertEqual(fb.FeishuBridge._extract_im_text('{"text":"/id"}'), "/id")
        post = json.dumps({"title": "", "content": [[{"tag": "text", "text": "/status"}]]})
        self.assertEqual(fb.FeishuBridge._extract_im_text(post), "/status")

    def test_plan_card_renders_buys_sells_and_holds(self):
        report = {
            "strategy": "plugins.strategies.alpha158_dynamic_ridge",
            "plan": {
                "as_of": "2026-12-18",
                "next_session": "2026-12-21",
                "created_at": "2026-12-18T16:30:09",
                "orders": [
                    {"symbol": "sh.600106", "side": "buy", "shares": 11800, "reason": "alpha158_ridge"},
                    {"symbol": "sh.600984", "side": "sell", "shares": 15700, "reason": "target_exit"},
                ],
                "decisions": [
                    {"symbol": "sh.600650", "target_shares": 4800, "status": "unchanged"},
                ],
                "target": {"weights": {"sh.600106": 0.045, "sh.600650": 0.045}},
            },
        }
        syms = {
            "sh.600106": {"code": "600106", "name": "重庆路桥", "price": 5.5},
            "sh.600984": {"code": "600984", "name": "建设机械", "price": 3.8},
            "sh.600650": {"code": "600650", "name": "锦江在线", "price": 12.0},
        }
        card = fb.build_plan_card(report, symbols=syms)
        self.assertEqual(card["schema"], "2.0")
        raw = json.dumps(card, ensure_ascii=False)
        self.assertIn("2026-12-21", raw)
        self.assertIn("重庆路桥", raw)
        self.assertIn("600106", raw)
        self.assertIn("建设机械", raw)
        self.assertIn("600984", raw)
        self.assertIn("锦江在线", raw)

    def test_arena_digest_and_promotion_approval_card_and_callback(self):
        from core.credentials import save_key

        report = {
            "mode": "live", "strategy": None, "status": "standby",
            "initial_cash": 1_000_000.0, "nav": 1.0, "paper_start": "2026-12-18",
            "today": {"at": "2026-12-18", "equity": 1_000_000.0, "cash": 1_000_000.0, "positions": {}},
            "workspace": {
                "live": {"strategy": None, "today": {"equity": 1_000_000.0}},
                "arenas": [{
                    "arena_id": "multi_factor_dedup12_ml",
                    "label": "multi_factor (dedup_12_ml)",
                    "today": {"at": "2026-12-18", "positions": {"sz.000001": 4200}, "trades": []},
                    "graduation": {
                        "stage": "incubating", "frequency_label": "周频",
                        "days": 12, "min_days": 63, "rebalances": 3, "min_rebalances": 12,
                        "total_return": 0.042, "max_drawdown": -0.015, "avg_drift_bps": 9.4,
                    },
                    "plan": {
                        "next_session": "2026-12-21",
                        "orders": [
                            {"symbol": "sz.000001", "side": "buy", "shares": 4200},
                            {"symbol": "sh.600031", "side": "sell", "shares": 2800},
                        ],
                    },
                }],
            },
        }
        syms = {
            "sz.000001": {"code": "000001", "name": "平安银行", "price": 11.77},
            "sh.600031": {"code": "600031", "name": "三一重工", "price": 17.64},
        }
        digest = fb.build_arena_digest_card(report, symbols=syms)
        self.assertEqual(digest["schema"], "2.0")
        raw_digest = json.dumps(digest, ensure_ascii=False)
        self.assertIn("12/63日", raw_digest)
        self.assertIn("多因子精简版", raw_digest)
        self.assertIn("平安银行", raw_digest)
        self.assertIn("000001", raw_digest)

        promo_card = fb.build_promotion_approval_card({
            "arena_id": "multi_factor_dedup12_ml",
            "label": "multi_factor (dedup_12_ml)",
            "strategy": "plugins.strategies.multi_factor",
            "reason": "全部门禁达标",
            "graduation": {"frequency_label": "周频", "days": 63, "min_days": 63, "rebalances": 12, "min_rebalances": 12, "total_return": 0.14, "max_drawdown": -0.04, "sharpe": 1.65, "avg_drift_bps": 11.2},
        })
        self.assertEqual(promo_card["header"]["template"], "green")
        self.assertIn("confirm_promote", json.dumps(promo_card))

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_key("feishu_allowed_open_id", "ou_owner", root=root)
            bridge = fb.FeishuBridge(root=root)
            ev = SimpleNamespace(event=SimpleNamespace(
                operator=SimpleNamespace(open_id="ou_owner"),
                action=SimpleNamespace(value={"cmd": "confirm_promote", "arena_id": "multi_factor_dedup12_ml"}, form_value={}),
                context=SimpleNamespace(open_message_id="om_1"),
            ))
            with mock.patch.object(bridge.backend, "paper_select", return_value={"live": {}}) as m_sel:
                resp = bridge.handle_card_action(ev)
            m_sel.assert_called_once_with({"action": "promote_confirm", "arena_id": "multi_factor_dedup12_ml", "reason": "feishu_approved"})
            self.assertEqual(resp["toast"]["type"], "success")

    def test_console_monitor_silences_catalog_noise_and_is_edge_triggered(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bridge = fb.FeishuBridge(root=root)
            noise_snap = {"modules": [{
                "key": "collection", "label": "行情采集", "level": "error", "summary": "部分完成",
                "facts": [{"label": "异常原因", "value": "300114: security is not in the registered catalogue"}],
            }]}
            research_err = {"modules": [{
                "key": "research", "label": "策略研究 · 回测", "level": "error", "summary": "17 个策略 · 最近回测失败",
                "facts": [{"label": "运行 ID", "value": "exp-001"}],
            }]}
            real_err = {"modules": [{
                "key": "collection", "label": "行情采集", "level": "error", "summary": "采集停止",
                "facts": [{"label": "异常原因", "value": "调度器已停止"}],
            }]}
            ok_snap = {"modules": [{"key": "collection", "label": "行情采集", "level": "ok", "summary": "正常", "facts": []}]}

            with mock.patch.object(bridge, "send_card") as m_send:
                with mock.patch.object(bridge.backend, "console_snapshot", return_value=noise_snap):
                    bridge.check_console_once()
                    self.assertEqual(m_send.call_count, 0)  # Catalog noise must NOT spam Feishu

                with mock.patch.object(bridge.backend, "console_snapshot", return_value=research_err):
                    bridge.check_console_once()
                    self.assertEqual(m_send.call_count, 0)  # Interactive research backtest errors must NOT page Feishu

                with mock.patch.object(bridge.backend, "console_snapshot", return_value=real_err):
                    bridge.check_console_once()
                    bridge.check_console_once()  # Persistent same error must NOT re-send!
                    self.assertEqual(m_send.call_count, 1)

                with mock.patch.object(bridge.backend, "console_snapshot", return_value=ok_snap):
                    bridge.check_console_once()  # Clears active alert

                with mock.patch.object(bridge.backend, "console_snapshot", return_value=real_err):
                    bridge.check_console_once()  # New outage after recovery triggers once again
                    self.assertEqual(m_send.call_count, 2)

                # Dead-Man's-Switch: 3 consecutive backend unreachable polls trigger ONE outage alert + recovery card
                with mock.patch.object(bridge.backend, "console_snapshot", side_effect=ConnectionRefusedError("down")):
                    bridge.check_console_once()
                    bridge.check_console_once()
                    self.assertEqual(m_send.call_count, 2)
                    bridge.check_console_once()  # 3rd failure trips Dead-Man's-Switch!
                    bridge.check_console_once()  # Does not spam on 4th failure
                    self.assertEqual(m_send.call_count, 3)

                with mock.patch.object(bridge.backend, "console_snapshot", return_value=ok_snap):
                    bridge.check_console_once()  # Recovery card fires once
                    self.assertEqual(m_send.call_count, 4)

                # Heartbeat file written cleanly for Control Room Watch-the-Watcher probe
                bridge._ws_connected = True
                bridge._write_heartbeat("ok")
                from core.paper import read_feishu_heartbeat
                hb = read_feishu_heartbeat(root)
                self.assertIsNotNone(hb)
                self.assertTrue(hb["ws_connected"])

    def test_preopen_reminder_fires_once_at_0915_only_when_orders_exist(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        zone = ZoneInfo("Asia/Shanghai")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bridge = fb.FeishuBridge(root=root)
            report_with_orders = {
                "mode": "live", "strategy": None, "status": "standby",
                "symbols": {"sz.000001": {"code": "000001", "name": "平安银行", "price": 11.77}},
                "workspace": {
                    "live": {"strategy": None},
                    "arenas": [{
                        "arena_id": "mf", "label": "multi_factor", "arena_status": "active",
                        "plan": {"next_session": "2026-12-22", "orders": [{"symbol": "sz.000001", "side": "buy", "shares": 4200}]},
                    }],
                },
            }
            report_hold_only = {
                "mode": "live", "strategy": None, "status": "standby",
                "workspace": {
                    "live": {"strategy": None},
                    "arenas": [{
                        "arena_id": "mf", "label": "multi_factor", "arena_status": "active",
                        "plan": {"next_session": "2026-12-23", "orders": []},
                    }],
                },
            }
            with mock.patch.object(bridge, "send_card") as m_send:
                # Outside 09:15-09:24 -> does nothing
                with mock.patch.object(bridge.backend, "paper_report", return_value=report_with_orders):
                    self.assertFalse(bridge.check_preopen_once(now=datetime(2026, 12, 22, 8, 50, tzinfo=zone)))
                    self.assertEqual(m_send.call_count, 0)

                    # At 09:16 -> sends ONCE with official Card 2.0 width_mode + lock-screen summary
                    self.assertTrue(bridge.check_preopen_once(now=datetime(2026, 12, 22, 9, 16, tzinfo=zone)))
                    self.assertEqual(m_send.call_count, 1)
                    card = m_send.call_args[0][0]
                    self.assertEqual(card["config"]["width_mode"], "fill")
                    self.assertIn("开盘前", card["config"]["summary"]["content"])
                    self.assertIn("开盘前", card["header"]["title"]["content"])
                    self.assertIn("平安银行", json.dumps(card, ensure_ascii=False))

                    # Second poll at 09:17 same day -> does NOT double-send
                    self.assertFalse(bridge.check_preopen_once(now=datetime(2026, 12, 22, 9, 17, tzinfo=zone)))
                    self.assertEqual(m_send.call_count, 1)

                # Next day 09:16 with 0 orders -> stays completely silent
                with mock.patch.object(bridge.backend, "paper_report", return_value=report_hold_only):
                    self.assertFalse(bridge.check_preopen_once(now=datetime(2026, 12, 23, 9, 16, tzinfo=zone)))
                    self.assertEqual(m_send.call_count, 1)


if __name__ == "__main__":
    unittest.main()
