"""统一策略晋级门禁（Promotion Gate）：把静态 AST 护栏与统计过拟合检验收口到一条流水线。

设计原则：
  - 零重复实现：Stage 0 静态检查直接复用 skills/strategy-guardrails/scripts/check_strategy.py；
    Stage 2 统计检验直接调用后端 research.validation（或本地 Research.validation）。
  - 并发只读：Stage 0 静态门禁无数据库依赖，支持多线程批量扫描全部策略文件。
"""

from __future__ import annotations

import ast
import http.client
import importlib.util
import json
import os
from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
import importlib
import pkgutil
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_GUARDRAIL_SCRIPT = _PROJECT_ROOT / "skills" / "strategy-guardrails" / "scripts" / "check_strategy.py"
GATES_PACKAGE = "plugins.gates"
_PHASE_RANK = {"pre": 0, "post": 1}


@dataclass
class GateContext:
    """Data passed to each pluggable gate module during a backtest pipeline."""

    strategy_id: str
    strategy_path: Path | None = None
    config_path: Path | None = None
    end_date: str | None = None
    holdout_start: str | None = None
    run_id: str | None = None
    validation_report: dict | None = None
    benchmark_comparison: dict | None = None


def resolve_strategy_path(strategy_id: str | None) -> Path | None:
    """Resolve a strategy module name (e.g. plugins.strategies.exp_qf_h8f1) to its .py path."""
    if not strategy_id:
        return None
    short = strategy_id.rsplit(".", 1)[-1]
    candidate = _PROJECT_ROOT / "src" / "plugins" / "strategies" / f"{short}.py"
    return candidate if candidate.is_file() else None


def discover_gates() -> list[dict]:
    """Auto-discover all non-private gate plugins under src/plugins/gates/."""
    package = importlib.import_module(GATES_PACKAGE)
    plugins = []
    for info in pkgutil.iter_modules(package.__path__):
        if info.ispkg or info.name.startswith("_"):
            continue
        mod = importlib.import_module(f"{GATES_PACKAGE}.{info.name}")
        run_fn = getattr(mod, "run", None)
        if not callable(run_fn):
            continue
        phase = getattr(mod, "PHASE", "post")
        plugins.append({
            "id": str(getattr(mod, "ID", info.name)),
            "name": str(getattr(mod, "NAME", info.name)),
            "phase": phase if phase in _PHASE_RANK else "post",
            "order": int(getattr(mod, "ORDER", 100)),
            "run": run_fn,
        })
    plugins.sort(key=lambda item: (_PHASE_RANK.get(item["phase"], 9), item["order"], item["id"]))
    return plugins


def initial_gate_steps() -> list[dict]:
    """Initial pending step list for a newly submitted backtest job."""
    return [
        {"id": p["id"], "name": p["name"], "phase": p["phase"],
         "status": "pending", "summary": "等待执行", "details": [], "duration_ms": None}
        for p in discover_gates()
    ]


def run_gate_phase(phase: str, ctx: GateContext, steps: list[dict], *,
                   on_update=None) -> list[dict]:
    """Execute all gate plugins in `phase`, updating `steps` in place (non-blocking on fail)."""
    by_id = {step["id"]: step for step in steps}
    for plugin in discover_gates():
        if plugin["phase"] != phase:
            continue
        step = by_id.get(plugin["id"])
        if step is None:
            step = {"id": plugin["id"], "name": plugin["name"], "phase": plugin["phase"],
                    "status": "pending", "summary": "", "details": [], "duration_ms": None}
            steps.append(step)
            by_id[plugin["id"]] = step
        step["status"] = "running"
        step["summary"] = "检测中…"
        if on_update:
            on_update(steps)
        t0 = time.perf_counter()
        try:
            outcome = plugin["run"](ctx) or {}
            status = outcome.get("status")
            step["status"] = status if status in ("pass", "warn", "fail") else "warn"
            step["summary"] = str(outcome.get("summary") or "")
            step["details"] = [str(x) for x in (outcome.get("details") or [])]
        except Exception as exc:
            step["status"] = "fail"
            step["summary"] = f"门禁执行异常：{exc}"
            step["details"] = [f"{type(exc).__name__}: {exc}"]
        step["duration_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        if on_update:
            on_update(steps)
    return steps


@lru_cache(maxsize=1)
def _guardrail_module():
    spec = importlib.util.spec_from_file_location("_lianghua_check_strategy", _GUARDRAIL_SCRIPT)
    if spec is None or spec.loader is None:
        raise FileNotFoundError(f"guardrail script not found: {_GUARDRAIL_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _contract_findings(path: Path) -> list[tuple[str, str, int, str, str]]:
    """Verify non-private strategy modules expose a Strategy class with generate()."""
    if path.suffix != ".py" or path.name.startswith("_"):
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, UnicodeDecodeError, SyntaxError) as exc:
        return [("high", "SYNTAX-ERROR", getattr(exc, "lineno", 0) or 0, "", str(exc))]
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "Strategy":
            return []
    return [("medium", "CONTRACT-NO-STRATEGY", 0, path.name,
             "strategy module does not define top-level class Strategy")]


def static_gate(path: Path | str, *, config: Path | str | None = None,
                strict: bool = False) -> dict:
    """Stage 0: regex + AST taint (G1/G2) + strategy contract check."""
    guard = _guardrail_module()
    target = Path(path)
    raw: list[tuple[str, str, int, str, str]] = []
    if target.suffix == ".py":
        raw.extend(guard.check_source_regex(target))
        raw.extend(guard.ast_findings(target))
        raw.extend(guard.check_params(target))
        raw.extend(_contract_findings(target))
    elif target.suffix == ".json":
        raw.extend(guard.check_config(target))
    if config is not None:
        raw.extend(guard.check_config(Path(config)))

    seen: set[tuple[str, int]] = set()
    findings = []
    for severity, rid, line_no, snippet, message in raw:
        key = (rid, line_no)
        if key in seen:
            continue
        seen.add(key)
        findings.append({
            "severity": severity, "rule": rid, "line": line_no,
            "snippet": snippet, "message": message,
        })
    high = sum(1 for f in findings if f["severity"] == "high")
    medium = sum(1 for f in findings if f["severity"] == "medium")
    passed = (high == 0) and (not strict or medium == 0)
    return {
        "stage": "static", "path": str(target), "config": str(config) if config else None,
        "passed": passed, "high": high, "medium": medium, "findings": findings,
    }


def static_gate_batch(paths: list[Path | str], *, strict: bool = False,
                      workers: int | None = None) -> dict:
    """Run Stage 0 static gate across many strategy files concurrently."""
    targets = [Path(p) for p in paths]
    pool_size = workers if workers is not None else min(32, max(1, (os.cpu_count() or 4) * 2))
    if pool_size <= 1 or len(targets) <= 1:
        results = [static_gate(p, strict=strict) for p in targets]
    else:
        with ThreadPoolExecutor(max_workers=pool_size) as pool:
            results = list(pool.map(lambda p: static_gate(p, strict=strict), targets))
    passed = sum(1 for r in results if r["passed"])
    return {
        "stage": "static_batch",
        "total": len(results),
        "passed_count": passed,
        "failed_count": len(results) - passed,
        "passed": passed == len(results),
        "workers": pool_size,
        "results": results,
    }


def statistical_gate(run_id: str, *, endpoint: str = "http://127.0.0.1:8000/api/protocol",
                     min_dsr: float = 0.95, max_pbo: float = 0.30,
                     timeout: float = 30.0) -> dict:
    """Stage 2: query backend research.validation and apply quantitative promotion thresholds."""
    body = json.dumps({
        "request_id": f"gate-{run_id}",
        "operation": "research.validation",
        "schema": "urn:lianghua:ui:input:research.validation:v1",
        "data": {"id": run_id},
    }).encode("utf-8")
    parts = urlsplit(endpoint)
    conn_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    conn = conn_cls(parts.hostname, parts.port, timeout=timeout)
    try:
        conn.request("POST", path, body=body, headers={
            "Content-Type": "application/json", "Content-Length": str(len(body)),
        })
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        if resp.status >= 400:
            raise RuntimeError(f"research.validation HTTP {resp.status}: {raw[:200]}")
        messages = json.loads(raw)
    finally:
        conn.close()
    if not messages or messages[0].get("kind") == "problem":
        raise RuntimeError(f"research.validation failed: {messages}")
    data = messages[0]["data"]
    dsr = (data.get("dsr_global") or {}).get("dsr")
    pbo_val = (data.get("pbo") or {}).get("pbo")
    reasons = []
    if dsr is None or dsr < min_dsr:
        reasons.append(f"DSR(global)={dsr if dsr is None else f'{dsr:.2%}'} < {min_dsr:.0%}")
    if pbo_val is not None and pbo_val > max_pbo:
        reasons.append(f"PBO={pbo_val:.2%} > {max_pbo:.0%}")
    return {
        "stage": "statistical", "run_id": run_id, "passed": not reasons,
        "reasons": reasons, "verdict": data.get("verdict"),
        "dsr_global": dsr, "pbo": pbo_val, "trials": (data.get("ledger") or {}).get("trials"),
        "holdout": data.get("holdout"), "raw": data,
    }


def evaluate_strategy(path: Path | str, *, config: Path | str | None = None,
                      run_id: str | None = None, strict: bool = False,
                      endpoint: str = "http://127.0.0.1:8000/api/protocol",
                      min_dsr: float = 0.95, max_pbo: float = 0.30) -> dict:
    """Run all applicable promotion gates (Stage 0 static + optional Stage 2 statistical)."""
    stages = [static_gate(path, config=config, strict=strict)]
    if run_id:
        stages.append(statistical_gate(run_id, endpoint=endpoint, min_dsr=min_dsr, max_pbo=max_pbo))
    return {"passed": all(s["passed"] for s in stages), "stages": stages}
