"""End-to-end test of arm_solve.py with the staged author_actions.py. Stock Python 3.9+.

python run_tests.py --blender BLENDER_EXE --author path/to/author_actions.py --work NEW_DIR

Every Blender launch is a fresh background process, one at a time:
  -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17
"""
import argparse
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOLVER = HERE.parent.parent / "scripts" / "arm_solve.py"
FLAGS = ["--background", "--factory-startup", "--disable-autoexec", "-t", "2", "--python-exit-code", "17"]
results, launches = [], []


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def load(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def save(p, obj):
    Path(p).write_text(json.dumps(obj, indent=1) + "\n", encoding="utf-8")


def record(name, ok, detail=""):
    results.append(dict(check=name, ok=bool(ok), detail=detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def run(args, name, blend, scripts, argv, env=None):
    """One fresh background Blender; returns (exit code, log text)."""
    cmd = [args.blender, *FLAGS] + ([str(blend)] if blend else [])
    for script in scripts:
        cmd += ["--python", str(script)]
    t0 = time.monotonic()
    p = subprocess.run(cmd + ["--", *map(str, argv)], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=dict(os.environ, **(env or {})))
    (args.work / "logs" / f"{len(launches):02d}_{name}.log").write_text(p.stdout + p.stderr, encoding="utf-8")
    launches.append(dict(name=name, exit=p.returncode, seconds=round(time.monotonic() - t0, 2)))
    return p.returncode, p.stdout + p.stderr


def qdeg(a, b):
    """Rotation angle between two unit quaternions, sign-agnostic, accurate near zero."""
    if sum(x * y for x, y in zip(a, b)) < 0:
        b = [-x for x in b]
    chord = math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))
    return math.degrees(4 * math.asin(min(1.0, chord / 2)))


def quat_channels(spec):
    out = {}
    for a in spec["actions"]:
        for s in a["slots"]:
            for c in s["channels"]:
                if c.get("format") == "quat_wxyz" and "keys" in c:
                    out[(a["name"], s["object"], c["bone"])] = {f: v for f, v in c["keys"]}
    return out


def check_bad_reports(args):
    """Reject stale and partial reports even when the contact poses themselves are unchanged."""
    w = args.work
    authored = w / "authored.blend"
    original = sha(authored)

    def refuse(label, spec, report, expected):
        damaged = w / f"neg/{label}.solve_report.json"
        result = w / f"neg/{label}.check.json"
        save(damaged, report)
        code, _ = run(args, label, authored, [SOLVER],
                      ["--check", "--solve", spec, "--author", args.author,
                       "--solve-report", damaged, "--report", result])
        data = load(result) if result.is_file() else {}
        err = data.get("error", "")
        record(f"refuse report: {label}", code == 17 and data.get("ok") is False and expected in err, err[:150])

    cases = [
        ("missing_chain", ("chains",), lambda v: v[:1], "chain count"),
        ("extra_chain", ("chains",), lambda v: v + [v[-1]], "chain count"),
        ("reversed_chains", ("chains",), lambda v: v[::-1], ".name mismatch"),
        ("wrong_end", ("chains", 0, "bones", 2), lambda _: "Foot.L", ".bones mismatch"),
        ("wrong_armature", ("armature",), lambda _: "RigScaled", "action or armature"),
        ("wrong_slot", ("action_spec", "slot"), lambda _: "Different", "action or armature"),
        ("wrong_marker", ("chains", 0, "marker"), lambda _: "Missing", ".marker mismatch"),
        ("wrong_prop", ("chains", 0, "prop", "step"), lambda x: x + 1, ".prop mismatch"),
        ("wrong_length", ("chains", 1, "lengths_m", 0), lambda x: x + 0.001, ".lengths_m mismatch"),
        ("wrong_hinge", ("chains", 1, "hinge_lower_local", 0), lambda x: -x, ".hinge_lower_local mismatch"),
        ("wrong_axis", ("chains", 0, "end_rest_axes", 0, 2), lambda x: x + 0.1, ".end_rest_axes mismatch"),
        ("wrong_marker_offset", ("chains", 0, "offset_matrix", 2, 3), lambda x: x + 0.01, ".offset_matrix mismatch"),
        ("wrong_default_axes", ("chains", 1, "offset_matrix", 0, 2), lambda _: 0.1, ".offset_matrix mismatch"),
        ("wrong_frame", ("chains", 0, "frames", 0, "frame"), lambda x: x + 1, "frame list mismatch"),
        ("wrong_limit", ("limits", "residual_m"), lambda x: x * 10, "limits mismatch"),
    ]
    for label, path, alter, reason in cases:
        report = load(w / "solve_a.json")
        item = report
        for key in path[:-1]:
            item = item[key]
        item[path[-1]] = alter(item[path[-1]])
        refuse(label, w / "arm_leg.solve.json", report, reason)

    spec, report = load(w / "scaled.solve.json"), load(w / "solve_b.json")
    spec["chains"][0]["grip"]["offset_location"][0] += 1  # cm
    updated = w / "neg/new_grip.solve.json"
    save(updated, spec)
    refuse("stale_request", updated, report, "does not match --solve bytes")
    report["solve_sha256"] = sha(updated)
    refuse("fresh_digest_old_offset", updated, report, ".offset_matrix mismatch")
    # Matching metadata cannot make the actual pose match a relocated grip (fixture has 1 m/BU).
    report["chains"][0]["offset_matrix"][0][3] += 0.01
    refuse("new_grip_old_motion", updated, report, "contact check failed")
    report = load(w / "solve_b.json")
    report["chains"][0]["offset_matrix"][1][1] += 0.1
    refuse("wrong_explicit_axes", w / "scaled.solve.json", report, ".offset_matrix mismatch")
    record("authored file unchanged by report refusals", sha(authored) == original)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--blender", required=True)
    ap.add_argument("--author", type=Path, required=True)
    ap.add_argument("--work", type=Path, required=True)
    args = ap.parse_args()
    args.author = args.author.resolve()
    if args.work.exists():
        raise SystemExit(f"--work {args.work} exists; give a new folder")
    w = args.work = args.work.resolve()
    (w / "logs").mkdir(parents=True)
    (w / "fixture").mkdir()
    (w / "neg").mkdir()
    author_sha, solver_sha = sha(args.author), sha(SOLVER)
    AU = args.author

    # ---------------------------------------------------------------- positive path
    code, out = run(args, "make_rig", None, [HERE / "make_rig.py"], [w / "fixture"])
    record("build fixture rig", code == 0 and (w / "fixture/rig.blend").is_file(), f"exit {code}")
    fixture_sha = sha(w / "fixture/rig.blend")
    shutil.copyfile(w / "fixture/rig.blend", w / "rig_copy.blend")
    copy_sha = sha(w / "rig_copy.blend")
    code, _ = run(args, "author_truth", w / "rig_copy.blend", [AU],
                  ["--spec", w / "fixture/truth_spec.json", "--out", w / "truth.blend", "--report", w / "truth_apply.json"])
    record("author ground-truth FK keys", code == 0, f"exit {code}")
    code, _ = run(args, "extract_targets", w / "truth.blend", [HERE / "extract_targets.py"], [w / "fixture/fixture.json", w])
    record("extract world targets from truth", code == 0, f"exit {code}")

    code, _ = run(args, "solve_arm_leg", w / "rig_copy.blend", [SOLVER],
                  ["--solve", w / "arm_leg.solve.json", "--author", AU, "--into", w / "fixture/base_spec.json",
                   "--out-spec", w / "solved_a.json", "--report", w / "solve_a.json"])
    ra = load(w / "solve_a.json")
    record("solve arm (calibrated off-axis grip, prop) + planted leg into base spec", code == 0 and ra["ok"],
           ra.get("parent_pose", ra.get("error", "")))
    code, _ = run(args, "solve_scaled_loop", w / "rig_copy.blend", [SOLVER],
                  ["--solve", w / "scaled.solve.json", "--author", AU, "--into", w / "solved_a.json",
                   "--out-spec", w / "solved_all.json", "--report", w / "solve_b.json"])
    rb = load(w / "solve_b.json")
    record("solve scaled rig loop (cm units, explicit grip) chained into the same spec", code == 0 and rb["ok"],
           rb.get("error", ""))
    for r in (ra, rb):
        for c in r.get("chains", []):
            br = c["blender_residual"]
            record(f"in-solver Blender residual {c['name']}", br["position_m"] < 1e-5 and br["angle_deg"] < 1e-3,
                   f"{br['position_m']:.2e} m, {br['angle_deg']:.2e} deg, elbow {br['elbow_m']:.2e} m; "
                   f"extension {c['extension_range'][0]:.3f}-{c['extension_range'][1]:.3f}, "
                   f"bend {c['bend_range_deg'][0]:.1f}-{c['bend_range_deg'][1]:.1f} deg, "
                   f"upper twist {c['upper_twist_range_deg'][0]:.1f}..{c['upper_twist_range_deg'][1]:.1f} deg")

    code, _ = run(args, "author_apply", w / "rig_copy.blend", [AU],
                  ["--spec", w / "solved_all.json", "--out", w / "authored.blend", "--report", w / "apply.json"])
    record("staged author applies solved spec", code == 0, f"exit {code}")
    code, _ = run(args, "author_verify", w / "authored.blend", [AU],
                  ["--verify", "--spec", w / "solved_all.json", "--source", w / "rig_copy.blend", "--report", w / "verify.json"])
    v = load(w / "verify.json")
    detail = "; ".join(f"{a['name']}: key err {a['max_key_error']:.1e}"
                       + (f", prop grip {a['grip_max_position_error_m'] * 1000:.3f} mm/{a['grip_max_angle_error_deg']:.3f} deg"
                          if a.get("grip_max_position_error_m") is not None else "")
                       + (f", seam {a['loop_seam_matrix_error']:.1e}" if a.get("loop_seam_matrix_error") is not None else "")
                       for a in v.get("actions", []))
    record("staged author verify (fresh process, source preserved)", code == 0 and v["ok"],
           detail + f"; preserved {sorted(v.get('preserved', {}))}")
    for tag, spec, rep in (("a", "arm_leg", "solve_a"), ("b", "scaled", "solve_b")):
        code, _ = run(args, f"check_{spec}", w / "authored.blend", [SOLVER],
                      ["--check", "--solve", w / f"{spec}.solve.json", "--author", AU,
                       "--solve-report", w / f"{rep}.json", "--report", w / f"check_{tag}.json"])
        ck = load(w / f"check_{tag}.json")
        for c in ck.get("chains", []):
            extra = ""
            if c.get("max_marker_m") is not None:
                extra += f", marker {c['max_marker_m']:.1e} m"
            if c.get("max_prop_m") is not None:
                extra += f", prop {c['max_prop_m']:.1e} m"
            bk = c["between_keys"]
            record(f"fresh-process contact check {c['name']}", c["ok"],
                   f"keys {c['max_position_m']:.1e} m/{c['max_angle_deg']:.1e} deg, pole plane "
                   f"{c['max_pole_plane_deg']:.1e} deg, stretch {c['max_stretch_m']:.1e} m{extra}; between keys "
                   f"{bk['max_lerp_deviation_m'] * 1000:.2f} mm/{bk['max_slerp_deviation_deg']:.2f} deg from linear")
        wanted = load(w / f"{spec}.solve.json")["chains"]
        if not (code == 0 and ck.get("ok") and len(ck.get("chains", [])) == len(wanted)):
            record(f"fresh-process contact check {spec}", False, ck.get("error", ""))

    truth, solved = quat_channels(load(w / "fixture/truth_spec.json")), quat_channels(load(w / "solved_all.json"))
    for key, tk in sorted(truth.items()):
        sk = solved.get(key)
        if key[2] in ("Root", "Spine") or sk is None:
            continue
        frames = [f for f in tk if f in sk]
        err = max(qdeg(tk[f], sk[f]) for f in frames)
        record(f"recovers ground-truth local rotation {key[0]}/{key[2]}", frames and err < 1e-3,
               f"{err:.2e} deg over {len(frames)} key(s)")

    # ---------------------------------------------------------------- refusals
    base_solve = load(w / "arm_leg.solve.json")
    leg = next(c for c in ra["chains"] if c["name"] == "leg_L")

    def at_distance(dist, frame_index=8):
        s = json.loads(json.dumps(base_solve))
        hip = leg["frames"][frame_index]["shoulder_world"]
        t = s["chains"][1]["targets"][frame_index]
        d = [x - y for x, y in zip(t["location"], hip)]
        n = math.sqrt(sum(x * x for x in d))
        t["location"] = [h + x / n * dist for h, x in zip(hip, d)]
        return s

    ab = sum(leg["lengths_m"])
    a_minus_b = abs(leg["lengths_m"][0] - leg["lengths_m"][1])

    def edit(fn):
        s = json.loads(json.dumps(base_solve))
        fn(s)
        return s

    def pole_on_axis(s):
        t = s["chains"][1]["targets"][4]
        hip = leg["frames"][4]["shoulder_world"]
        t["pole"] = [h + 0.5 * (x - h) for h, x in zip(hip, t["location"])]

    def nonunit(s):
        r = s["chains"][0]["targets"][0]["rotation"]
        r["value"] = [x * 1.01 for x in r["value"]]

    cases = [
        ("unreachable target", at_distance(ab * 1.05), None, "unreachable"),
        ("near-straight singularity", at_distance(ab * 0.9995), None, "near-straight singularity"),
        ("folded singularity", at_distance(a_minus_b + 0.002), None, "fold singularity"),
        ("pole on root-target axis", edit(pole_on_axis), None, "bend plane is undefined"),
        ("elbow limit", edit(lambda s: s["chains"][0].update(elbow_deg=[50, 90])), None, "outside elbow_deg"),
        ("non-unit target quaternion", edit(nonunit), None, "not a unit quaternion"),
        ("straight rest with hinge auto", edit(lambda s: s["chains"][1].update(hinge="auto")), None, "hinge is ambiguous"),
        ("hinge disagrees with rest bend", edit(lambda s: s["chains"][0].update(hinge="X")), None, "disagrees with the rest bend"),
        ("wrong hinge sign (twist limit)", edit(lambda s: s["chains"][1].update(hinge="-X")), None, "twists"),
        ("grip marker not bone-parented", edit(lambda s: s["chains"][0].update(grip={"from_object": "Tool"})), None,
         "must be bone-parented"),
        ("one-shot missing end target", edit(lambda s: s["chains"][0]["targets"].pop()), None, "needs a target at the action end"),
        ("unknown field (stretch)", edit(lambda s: s["chains"][0].update(stretch=True)), None, "unexpected fields"),
    ]
    base_spec = load(w / "fixture/base_spec.json")
    bad_base = json.loads(json.dumps(base_spec))
    bad_base["actions"][0]["slots"][0]["channels"].append(
        {"bone": "Forearm.L", "property": "rotation", "format": "quat_wxyz", "keys": [[1, [1, 0, 0, 0]], [33, [1, 0, 0, 0]]]})
    save(w / "neg/base_keys_chain.json", bad_base)
    cases.append(("base spec already keys a chain bone", base_solve, w / "neg/base_keys_chain.json", "may only be keyed by this solver"))
    mutations = [
        ("nonuniform_scale", "non-uniform world scale"),
        ("object_anim", "transform is animated"),
        ("parent_object_anim", "transform is animated"),
        ("ancestor_action", "ambiguous parent animation"),
        ("nla", "NLA tracks"),
        ("copy_rotation", "active constraint"),
        ("ik_chain", "inside the active IK chain"),
        ("parent_driver", "driven chain or parent bones"),
        ("chain_scale", "stretch and scale are unsupported"),
        ("ancestor_scale", "stretch and scale are unsupported"),
        ("euler_mode", "rotation_mode is XYZ"),
        ("no_inherit", "does not inherit rotation"),
        ("disconnected", "only connected chains"),
    ]
    jobs = [(f"refuse: {n}", s, base, None, msg) for n, s, base, msg in cases]
    jobs += [(f"refuse mutation: {m}", base_solve, None, m, msg) for m, msg in mutations]
    for i, (name, spec, base, mutation, msg) in enumerate(jobs):
        sp, out, rep = w / f"neg/{i:02d}.solve.json", w / f"neg/{i:02d}.out.json", w / f"neg/{i:02d}.report.json"
        save(sp, spec)
        argv = ["--solve", sp, "--author", AU, "--into", base or (w / "fixture/base_spec.json"), "--out-spec", out, "--report", rep]
        scripts = ([HERE / "mutate.py"] if mutation else []) + [SOLVER]
        code, log = run(args, f"neg{i:02d}", w / "rig_copy.blend", scripts, argv,
                        env={"ARM_SOLVE_MUTATION": mutation} if mutation else None)
        err = load(rep).get("error", "") if rep.is_file() else "(no report)"
        mutated = mutation is None or f"MUTATED {mutation}" in log
        record(name, code == 17 and msg in err and not out.exists() and mutated, err[:150])
    existing = w / "neg/existing.json"
    existing.write_text("{}\n", encoding="utf-8")
    code, _ = run(args, "neg_out_exists", w / "rig_copy.blend", [SOLVER],
                  ["--solve", w / "arm_leg.solve.json", "--author", AU, "--out-spec", existing, "--report", w / "neg/exists.report.json"])
    err = load(w / "neg/exists.report.json").get("error", "")
    record("refuse: --out-spec exists", code == 17 and "new .json" in err and existing.read_text() == "{}\n", err)

    check_bad_reports(args)

    # ---------------------------------------------------------------- preservation
    record("fixture rig.blend unchanged", sha(w / "fixture/rig.blend") == fixture_sha)
    record("solver source copy unchanged", sha(w / "rig_copy.blend") == copy_sha)
    record("staged author_actions.py unchanged", sha(args.author) == author_sha, author_sha[:16])
    record("no bytecode cache written beside the author", not (args.author.parent / "__pycache__").exists())
    record("arm_solve.py unchanged during run", sha(SOLVER) == solver_sha, solver_sha[:16])
    sizes = {p.name: p.stat().st_size for p in w.glob("*.blend")}
    passed = sum(r["ok"] for r in results)
    summary = dict(passed=passed, total=len(results), launches=len(launches),
                   blender_seconds=round(sum(l["seconds"] for l in launches), 1), blend_bytes=sizes,
                   author_sha256=author_sha, solver_sha256=solver_sha, results=results, launch_log=launches)
    save(w / "results.json", summary)
    print(f"\n{passed}/{len(results)} checks pass; {len(launches)} Blender launches, "
          f"{summary['blender_seconds']} s; blends {sizes}")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
