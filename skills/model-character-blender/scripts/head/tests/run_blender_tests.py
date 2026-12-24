"""Blender known-answer test on the synthetic fixture: build, clean reopen, refusals.

    python -B tests/run_blender_tests.py --blender PATH --out NEW_DIR [--min-free-gib 5.5] [--timeout S]

Runs Blender processes one after another, never in parallel.
"""
import argparse
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import run_blender  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--blender", required=True)
ap.add_argument("--out", required=True)
ap.add_argument("--min-free-gib", default="5.5")
ap.add_argument("--timeout")
a = ap.parse_args()
root = Path(a.out).resolve()
if root.exists():
    sys.exit(f"refusing to overwrite {root}")
root.mkdir(parents=True)
spec = HERE.parent / "sample_spec.json"
fails = []


def blender(*args, blend=None):
    pre = ["--blender", a.blender, "--min-free-gib", a.min_free_gib]
    pre += ["--blend", str(blend)] if blend else []
    pre += ["--timeout", a.timeout] if a.timeout else []
    return run_blender.main(pre + ["--"] + [str(x) for x in args])


def ok(cond, what):
    print(("PASS " if cond else "FAIL ") + what, flush=True)
    if not cond:
        fails.append(what)


out = root / "head"
ok(blender("build", spec, "--out", out) == 0, "build exits 0")
if not fails:
    ok(blender("verify", out, blend=out / "head.blend") == 0, "clean reopen verifies")
if fails:
    sys.exit("FAILED: stopping before the dependent checks")
rep = json.loads((out / "reopen.json").read_text(encoding="utf8"))
ok(rep["ok"] and rep["vertices"] == 80 and rep["faces"] == 64 and rep["max_coordinate_difference_m"] == 0.0,
   f"reopen report {rep['vertices']} v, {rep['faces']} f, diff {rep['max_coordinate_difference_m']}")
qa = json.loads((out / "qa.json").read_text(encoding="utf8"))
ok(qa["object"]["shape_keys"] == ["Basis"] and qa["object"]["uv_layers"] == ["UVMap"]
   and qa["object"]["matrix_world_identity"], "Basis only, UVMap, identity transform")
lj = json.loads((out / "landmarks.json").read_text(encoding="utf8"))
ok(lj["landmark_fit_anchors"]["tip"] == {"vertex": 16} and len(lj["register_views_model"]["landmarks"]) == 5,
   "consumer blocks for landmark-fit and register_views")
before = sorted(p.name for p in out.iterdir())
ok(blender("build", spec, "--out", out) == 1 and sorted(p.name for p in out.iterdir()) == before,
   "second build into the same folder is refused and changes nothing")
bad = root / "tampered"
shutil.copytree(out, bad)
(bad / "reopen.json").unlink(missing_ok=True)
m = json.loads((bad / "mapping.json").read_text(encoding="utf8"))
m["vertices"][5][4] += 0.001
(bad / "mapping.json").write_text(json.dumps(m), encoding="utf8")
ok(blender("verify", bad, blend=bad / "head.blend") == 1, "verify fails on a tampered mapping")
(bad / "reopen.json").unlink(missing_ok=True)
(bad / "landmarks.json").write_text("{not json", encoding="utf8")
ok(blender("verify", bad, blend=bad / "head.blend") == 1, "verify refuses malformed landmarks.json")
print("FAILED" if fails else "ALL PASS", len(fails))
sys.exit(1 if fails else 0)
