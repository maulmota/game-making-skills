"""Run the tube-and-sleeve bridge from first bind to a playable scene.

  python run_bridge.py --blender PATH/blender NEW_WORK_DIR [--model-skill DIR] [--animate-skill DIR]

Standard library only. Each step is a separate background Blender process with
-t 1, --factory-startup, --disable-autoexec and --python-exit-code 17. Before each
launch the runner checks available physical memory. Below the limit it stops at
once and prints the remaining commands. NEW_WORK_DIR must not exist yet.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
MIN_FREE_MIB = 2000


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("work", type=Path)
    p.add_argument("--blender", default=os.environ.get("BLENDER"))
    # Default layout: animate-character-blender/examples/bridge next to model-character-blender.
    p.add_argument("--animate-skill", type=Path)
    p.add_argument("--model-skill", type=Path)
    p.add_argument("--min-free-mib", type=int, default=MIN_FREE_MIB)
    a = p.parse_args()
    up = list(HERE.parents)
    a.animate_skill = a.animate_skill or (up[1] if len(up) > 1 else HERE)
    a.model_skill = a.model_skill or (up[2] / "model-character-blender" if len(up) > 2 else HERE)
    if not a.blender or not Path(a.blender).is_file():
        raise SystemExit("Give --blender or set BLENDER to the Blender 5.3 executable")
    model, anim = a.model_skill.resolve(), a.animate_skill.resolve()
    for need in (model / "examples/first_bind_example.py", model / "scripts/first_bind.py",
                 model / "scripts/rig_handoff.py", anim / "scripts/author_actions.py",
                 anim / "scripts/check_clips.py", anim / "scripts/character_qa.py", anim / "tests/ramgate.py"):
        if not need.is_file():
            raise SystemExit(f"Missing skill file: {need}")
    sys.path.insert(0, str(anim / "tests"))
    from ramgate import available_bytes

    w = a.work.resolve()
    if w.exists():
        raise SystemExit(f"{w} exists. Give a new work folder.")
    w.mkdir(parents=True)
    fx = HERE / "fixtures"
    s = w / "sample"  # the model example creates this folder itself
    base = [a.blender, "-b", "-t", "1", "--factory-startup", "--disable-autoexec", "--python-exit-code", "17"]

    def blend(label, scene, script, *args):
        cmd = base + ([str(scene)] if scene else []) + ["--python", str(script), "--", *map(str, args)]
        return dict(label=label, cmd=cmd)

    steps = [
        blend("1 model example", None, model / "examples/first_bind_example.py", s),
        blend("2 neutral bind", s / "plain.blend", model / "scripts/first_bind.py",
              "--spec", s / "joints.json", "--out", s / "rig.blend", "--report", w / "bind_apply.json"),
        blend("3 bind verify", s / "rig.blend", model / "scripts/first_bind.py", "--spec", s / "joints.json",
              "--verify", "--report", w / "bind_check.json", "--source", s / "plain.blend"),
        blend("4 handoff capture", s / "rig.blend", model / "scripts/rig_handoff.py",
              "--capture", "Pivot", "--primary", "Tube", "--report", w / "model-rig.json"),
        dict(label="5 copy neutral", copy=(s / "rig.blend", w / "scene_copy.blend")),
        blend("6 author swing", w / "scene_copy.blend", anim / "scripts/author_actions.py",
              "--spec", fx / "swing_actions.json", "--out", w / "authored.blend", "--report", w / "author_apply.json"),
        blend("7 author verify", w / "authored.blend", anim / "scripts/author_actions.py", "--verify",
              "--spec", fx / "swing_actions.json", "--source", w / "scene_copy.blend",
              "--report", w / "author_verify.json"),
        blend("8 handoff check authored", w / "authored.blend", model / "scripts/rig_handoff.py",
              "--check", w / "model-rig.json", "--report", w / "authored-rig.json"),
        blend("9 slot inventory", w / "authored.blend", anim / "scripts/check_clips.py",
              "--inventory", "--report", w / "slots.json"),
        blend("10 library check", w / "authored.blend", anim / "scripts/check_clips.py",
              "--spec", fx / "library.json", "--report", w / "library.json"),
        blend("11 save playable", w / "authored.blend", HERE / "make_playable.py",
              "--action", "Preview_Swing", "--rig", "Pivot", "--rig-slot", "OBPivot", "--keys", "Tube",
              "--keys-slot", "KETubeKeys", "--range", 1, 24, "--out", w / "playable.blend"),
        blend("12 active check", w / "playable.blend", anim / "scripts/character_qa.py",
              "--mode", "animation", "--spec", fx / "active.json", "--report", w / "active.json"),
        blend("13 library in playable", w / "playable.blend", anim / "scripts/check_clips.py",
              "--spec", fx / "library.json", "--report", w / "library-playable.json"),
        blend("14 handoff check playable", w / "playable.blend", model / "scripts/rig_handoff.py",
              "--check", w / "model-rig.json", "--report", w / "playable-rig.json"),
    ]
    results, hashes = [], {}
    for i, step in enumerate(steps):
        if "copy" in step:
            shutil.copyfile(*step["copy"])
            results.append(dict(step=step["label"], ok=True))
            continue
        free = available_bytes() // 2**20
        if free < a.min_free_mib:
            print(f"STOP before {step['label']}: {free} MiB free, need {a.min_free_mib} MiB. Remaining commands:")
            for rest in steps[i:]:
                print("  " + ("copy " + " ".join(map(str, rest["copy"])) if "copy" in rest
                              else " ".join(shlex.quote(c) for c in rest["cmd"])))
            results.append(dict(step=step["label"], ok=False, error="low memory", free_mib=free))
            break
        proc = subprocess.run(step["cmd"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        log = w / f"step{i + 1:02d}.log"
        log.write_text(proc.stdout + proc.stderr, encoding="utf-8")
        ok = proc.returncode == 0
        row = dict(step=step["label"], ok=ok, exit=proc.returncode, free_mib=free, log=log.name)
        results.append(row)
        label = "PASS" if ok else "FAIL"
        print(f"{label} {step['label']} (exit {proc.returncode}, {free} MiB free)")
        if step["label"] == "3 bind verify" and ok:
            hashes = {n: sha(s / n) for n in ("plain.blend", "rig.blend")}
        if not ok:
            tail = [line for line in (proc.stdout + proc.stderr).splitlines() if line.strip()][-6:]
            print("    " + "\n    ".join(tail))
            break
    if hashes and len(results) == len(steps) and all(r["ok"] for r in results):
        same = {n: sha(s / n) == h for n, h in hashes.items()}
        same["scene_copy.blend equals rig.blend"] = sha(w / "scene_copy.blend") == hashes["rig.blend"]
        results.append(dict(step="15 neutral files unchanged", ok=all(same.values()), detail=same))
        print(f"{'PASS' if all(same.values()) else 'FAIL'} 15 neutral files unchanged")
    passed, total = sum(r["ok"] for r in results), len(steps) + 1
    status = "fail" if passed < total else "pass"
    (w / "summary.json").write_text(json.dumps(dict(status=status, passed=passed, total=total,
                                                    results=results), indent=1) + "\n")
    print(f"{passed}/{total} steps ok. Status: {status}")
    sys.exit(0 if status == "pass" else 1)


if __name__ == "__main__":
    main()
