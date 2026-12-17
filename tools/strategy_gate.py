#!/usr/bin/env python3
"""Unified Strategy CI Gate CLI.

Usage:
    .venv/bin/python tools/strategy_gate.py src/plugins/strategies/exp_qf_h8f1.py --config exp_qf_h8f1.json --run-id <id>
    .venv/bin/python tools/strategy_gate.py src/plugins/strategies/ --workers 8
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from core.gate import evaluate_strategy, static_gate_batch  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("targets", nargs="+", help="strategy .py file(s) or directory")
    ap.add_argument("--config", default=None, help="optional config JSON (single strategy mode)")
    ap.add_argument("--run-id", default=None, help="archived run_id for Stage 2 statistical gate")
    ap.add_argument("--endpoint", default="http://127.0.0.1:8000/api/protocol")
    ap.add_argument("--min-dsr", type=float, default=0.95)
    ap.add_argument("--max-pbo", type=float, default=0.30)
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--json", action="store_true", dest="as_json")
    args = ap.parse_args()

    files: list[Path] = []
    for raw in args.targets:
        p = Path(raw)
        if p.is_dir():
            files.extend(sorted(p.glob("*.py")))
        elif p.exists():
            files.append(p)
        else:
            print(f"[MISSING] {p}", file=sys.stderr)
            return 2

    if len(files) == 1 and (args.config or args.run_id):
        report = evaluate_strategy(
            files[0], config=args.config, run_id=args.run_id, strict=args.strict,
            endpoint=args.endpoint, min_dsr=args.min_dsr, max_pbo=args.max_pbo,
        )
        if args.as_json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            for stage in report["stages"]:
                tag = "PASS" if stage["passed"] else "FAIL"
                if stage["stage"] == "static":
                    print(f"[{tag}] Stage 0 (Static/AST): {stage['high']} high, {stage['medium']} medium — {stage['path']}")
                    for f in stage["findings"]:
                        if f["severity"] != "info":
                            print(f"       [{f['severity'].upper()}] {f['rule']} L{f['line']}: {f['message']}")
                else:
                    dsr = "N/A" if stage["dsr_global"] is None else f"{stage['dsr_global']:.2%}"
                    pbo = "N/A" if stage["pbo"] is None else f"{stage['pbo']:.2%}"
                    print(f"[{tag}] Stage 2 (Stats): verdict={stage['verdict']} DSR={dsr} PBO={pbo} trials={stage['trials']}")
                    for r in stage["reasons"]:
                        print(f"       BLOCK: {r}")
        return 0 if report["passed"] else 1

    batch = static_gate_batch(files, strict=args.strict, workers=args.workers)
    if args.as_json:
        print(json.dumps(batch, ensure_ascii=False, indent=2))
    else:
        print(f"Static CI Gate: {batch['passed_count']}/{batch['total']} passed "
              f"({batch['failed_count']} blocked, workers={batch['workers']})")
        for item in batch["results"]:
            if not item["passed"]:
                print(f"  [FAIL] {item['path']} ({item['high']} high, {item['medium']} medium)")
    return 0 if batch["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
