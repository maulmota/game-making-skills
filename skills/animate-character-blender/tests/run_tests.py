"""End-to-end test of author_actions.py on the synthetic fixture.

  BLENDER=/path/to/blender  [CHECK_CLIPS=/path/to/check_clips.py]  python tests/run_tests.py WORKDIR

WORKDIR must not exist. Every Blender launch is RAM-gated (tests/blender.py).
"""
import sys
sys.dont_write_bytecode = True
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import time

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from blender import EXIT_CODE, run  # noqa: E402

TOOL = ROOT / "scripts" / "author_actions.py"
FIX = ROOT / "fixtures"
results = []


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def tree_hash(folder):
    h = hashlib.sha256()
    for p in sorted(Path(folder).rglob("*")):
        h.update(str(p.relative_to(folder)).encode())
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()


def launch(label, blend, script, args, expect_code=0, expect_text=None):
    t = time.perf_counter()
    code, out, free = run(blend, script, args, log=W / (label.replace(":", "_") + ".log"))
    dt = time.perf_counter() - t
    ok = code == expect_code and (expect_text is None or expect_text in out)
    results.append(dict(test=label, ok=ok, exit=code, seconds=round(dt, 2), free_gib=round(free / 1024**3, 2)))
    print(f"{'PASS' if ok else 'FAIL'} {label}: exit {code} in {dt:.1f}s")
    if not ok:
        tail = [l for l in out.splitlines() if "FAIL" in l or "Error" in l][-3:]
        print("   ", *tail, sep="\n    ")
    return ok, out


def apply_args(spec, out, report):
    return ["--spec", spec, "--out", out, "--report", report]


W = Path(sys.argv[1]).resolve()
if W.exists():
    raise SystemExit(f"{W} exists; give a new work folder")
W.mkdir(parents=True)
check_clips = os.environ.get("CHECK_CLIPS")
watched = Path(check_clips).resolve().parent.parent if check_clips else None
watched_before = tree_hash(watched) if watched else None

fixture, copy = W / "fixture.blend", W / "scene_copy.blend"
launch("fixture", None, FIX / "make_fixture.py", [fixture])
shutil.copyfile(fixture, copy)
copy_hash = sha(copy)

authored = W / "authored.blend"
launch("apply", copy, TOOL, apply_args(FIX / "actions.json", authored, W / "apply.json"))
launch("verify", authored, TOOL, ["--verify", "--spec", FIX / "actions.json", "--source", copy,
                                   "--report", W / "verify.json"])
results.append(dict(test="source copy unchanged", ok=sha(copy) == copy_hash))

# Overwrite protection and the deliberate replace path.
launch("rerun_refused", authored, TOOL, apply_args(FIX / "actions.json", W / "rerun.blend", W / "rerun.json"),
       EXIT_CODE, "already exists; refusing to overwrite")
results.append(dict(test="rerun wrote nothing", ok=not (W / "rerun.blend").exists()))
launch("out_exists_refused", copy, TOOL, apply_args(FIX / "actions.json", authored, W / "exists.json"),
       EXIT_CODE, "already exists; refusing to overwrite")
replaced = W / "replaced.blend"
launch("replace_own", authored, TOOL, apply_args(FIX / "replace_body.json", replaced, W / "replace.json"))
launch("verify_replaced", replaced, TOOL, ["--verify", "--spec", FIX / "replace_body.json", "--source", authored,
                                           "--report", W / "verify_replaced.json"])

# Negative controls: verify must notice a changed key and a changed pre-existing action.
for mode, text in (("key", "stored as"), ("existing", "Pre-existing action 'Existing' differs")):
    bad = W / f"tampered_{mode}.blend"
    launch(f"tamper_{mode}", authored, HERE / "tamper.py", [bad, mode])
    launch(f"verify_catches_{mode}", bad, TOOL, ["--verify", "--spec", FIX / "actions.json", "--source", copy,
                                                 "--report", W / f"verify_tampered_{mode}.json"], EXIT_CODE, text)

# Representative input errors: each must fail before writing anything.
expected = json.loads((FIX / "errors" / "expected.json").read_text())
for name, text in expected.items():
    out = W / f"err_{name}.blend"
    launch(f"error:{name}", copy, TOOL, apply_args(FIX / "errors" / f"{name}.json", out, W / f"err_{name}.json"),
           EXIT_CODE, text)
    results.append(dict(test=f"error:{name} wrote nothing", ok=not out.exists()))

# Interoperability with an independent clip checker, if provided.
if check_clips:
    launch("check_clips:inventory", authored, check_clips, ["--inventory", "--report", W / "inventory.json"])
    launch("check_clips:library", authored, check_clips, ["--spec", FIX / "clips.json", "--report", W / "clips.json"],
           0, "CLIP QA PASS")
    launch("check_clips:negative", authored, check_clips,
           ["--spec", FIX / "clips_negative.json", "--report", W / "clips_negative.json"], EXIT_CODE, "no independent motion")
    results.append(dict(test="checker folder unchanged", ok=tree_hash(watched) == watched_before))

summary = dict(passed=sum(r["ok"] for r in results), total=len(results), results=results)
(W / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
print(f"{summary['passed']}/{summary['total']} passed")
sys.exit(0 if summary["passed"] == summary["total"] else 1)
