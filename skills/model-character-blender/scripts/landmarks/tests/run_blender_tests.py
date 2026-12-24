#!/usr/bin/env python3
"""Run the Blender known-answer cases and the reopen checks, one cautious
Blender process at a time (memory-gated by run_blender.py).

    python tests/run_blender_tests.py --out DIR [--blender PATH]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import run_blender  # noqa: E402

CASES = [("identity", "shape_key"), ("skewed", "shape_key"), ("skewed", "copy"),
         ("mirrored", "shape_key"), ("mirrored", "copy"), ("zero", "shape_key")]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--blender")
    ap.add_argument("--wait", default="0", help="seconds each start may wait for memory")
    a = ap.parse_args()
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        ap.error("choose a new or empty output directory")
    common = (["--blender", a.blender] if a.blender else []) + ["--threads", "1", "--wait", a.wait]
    summary = []
    for case, mode in CASES:
        rc = run_blender.main(common + [str(HERE / "blender_synthetic.py"), "--",
                                        "--out", str(out), "--case", case, "--mode", mode])
        row = {"case": case, "mode": mode, "fit_exit": rc}
        d = out / f"{case}-{mode}"
        if (d / "check.json").exists():
            row["checks"] = json.loads((d / "check.json").read_text(encoding="utf-8"))
        blend = d / f"{case}-{mode}.blend"
        row["blend"] = blend.is_file()
        if rc == 0 and row["blend"]:
            rv = run_blender.main(common + ["--blend", str(blend), str(HERE.parent / "blender_landmark_fit.py"),
                                            "--", "--verify", str(d / "report.json")])
            row["reopen_exit"] = rv
            if (d / "reopen.json").exists():
                row["reopen"] = json.loads((d / "reopen.json").read_text(encoding="utf-8"))
        summary.append(row)
        if rc == 3 or row.get("reopen_exit") == 3:
            print("stopping: memory gate refused a Blender start")
            break
    (out / "blender_summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    bad = [r for r in summary if r["fit_exit"] != 0 or not r.get("checks")
           or not all(c["ok"] for c in r["checks"])
           or (r["case"] == "zero" and r["blend"])
           or (r["case"] != "zero" and (not r["blend"] or r.get("reopen_exit") != 0
               or r.get("reopen", {}).get("ok") is not True))]
    for r in summary:
        n = len(r.get("checks", []))
        ok = sum(c["ok"] for c in r.get("checks", []))
        print(f"{r['case']:9s} {r['mode']:9s} fit_exit {r['fit_exit']} checks {ok}/{n} "
              f"reopen {r.get('reopen', {}).get('ok', 'n/a')}")
    return 1 if bad or len(summary) < len(CASES) else 0


if __name__ == "__main__":
    sys.exit(main())
