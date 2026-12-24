#!/usr/bin/env python3
"""Run the NumPy suite, then the Blender self-test through the memory gate.

    python run_tests.py [--blender PATH] [--out DIR] [--skip-blender]

Exit 1 if either fails; 75 if the memory gate refused to start Blender.
"""
import argparse
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--blender")
    ap.add_argument("--out", default=str(HERE.parent / "out"))
    ap.add_argument("--skip-blender", action="store_true")
    ap.add_argument("--min-free-gib", default="6.5")
    a = ap.parse_args()
    out = Path(a.out).resolve()
    r = subprocess.run([sys.executable, str(HERE / "test_synthetic.py"), "--out", str(out / "synthetic")])
    if r.returncode:
        return 1
    if a.skip_blender:
        return 0
    cmd = [sys.executable, str(HERE.parent / "scripts" / "run_blender.py"), "--min-free-gib", a.min_free_gib]
    if a.blender:
        cmd += ["--blender", a.blender]
    cmd += ["--", "--python", str(HERE / "blender_selftest.py"), "--", "--out", str(out / "blender")]
    r = subprocess.run(cmd)
    return r.returncode if r.returncode == 75 else (1 if r.returncode else 0)


if __name__ == "__main__":
    sys.exit(main())
