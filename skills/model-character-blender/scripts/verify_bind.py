"""Reopen a fitted .blend and prove the bind in a clean Blender process.

    blender --background --factory-startup --disable-autoexec -t 2 --python-exit-code 17 \
        NEW.blend --python verify_bind.py -- --fit-report NEW.json --report VERIFY.json \
        [--angle 35] [--frames 1,24,48] [--max-drift 0.004]

Checks the opened file is the reported output and the source is unchanged,
the Armature modifier, unchanged topology and non-deform groups, normalized
and capped weights, then poses each weighted bone (and optional action frames)
and measures how far each garment vertex slides off its donor anchor triangle.
Never saves. Exit 0 = all checks pass, 4 = a check failed, 2 = bad usage.
"""
import argparse
import importlib.util
import json
import math
import os
import sys

import bpy
from mathutils import Quaternion, Vector


def load_helpers():
    """Reuse the hashing helpers from fit_weights.py without running its main()."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fit_weights.py")
    src = open(path, encoding="utf-8").read().rsplit("\nmain()", 1)[0]
    mod = type(sys)("fit_weights_helpers")
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod


H = load_helpers()


def evaluated(obj, arm):
    """World positions with only Armature modifiers active."""
    saved = [(m, m.show_viewport) for m in obj.modifiers]
    try:
        for m, _ in saved:
            m.show_viewport = m.type == "ARMATURE" and m.object == arm
        bpy.context.view_layer.update()
        dg = bpy.context.evaluated_depsgraph_get()
        ev = obj.evaluated_get(dg)
        me = ev.to_mesh()
        mw = ev.matrix_world.copy()
        co = [mw @ v.co for v in me.vertices]
        ev.to_mesh_clear()
    finally:
        for m, s in saved:
            m.show_viewport = s
    return co


def frame(p0, p1, p2):
    e1 = (p1 - p0).normalized()
    n = (p1 - p0).cross(p2 - p0).normalized()
    return e1, n.cross(e1), n


def offsets(anchors, dco, tco):
    out = []
    for vi, a, b, c, ba, bb, bc in anchors:
        anchor = dco[a] * ba + dco[b] * bb + dco[c] * bc
        o = tco[vi] - anchor
        e1, e2, n = frame(dco[a], dco[b], dco[c])
        out.append(Vector((o.dot(e1), o.dot(e2), o.dot(n))))
    return out


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser(prog="verify_bind.py")
    ap.add_argument("--fit-report", required=True)
    ap.add_argument("--report", required=True)
    ap.add_argument("--angle", type=float, default=35.0, help="test rotation per weighted bone, degrees")
    ap.add_argument("--frames", default="", help="also test these action frames, e.g. 1,24,48")
    ap.add_argument("--max-drift", type=float, default=0.004, help="world units")
    ap.add_argument("--min-gap", type=float, default=0.0005,
                    help="rest offsets along the anchor normal larger than this must keep their side")
    a = ap.parse_args(argv)
    if os.path.exists(a.report):
        print("verify_bind: --report must not exist", file=sys.stderr)
        sys.exit(2)
    fr = json.load(open(a.fit_report, encoding="utf-8"))
    checks = {}

    def check(name, ok, **info):
        checks[name] = dict(ok=bool(ok), **info)

    if fr.get("status") != "ok":
        check("fit_status", False, status=fr.get("status"))
    else:
        here = os.path.normcase(os.path.abspath(bpy.data.filepath))
        check("opened_output", here == os.path.normcase(fr["out"]), opened=bpy.data.filepath)
        check("output_sha", H.sha256_file(bpy.data.filepath) == fr["out_sha256"])
        src = fr["input"]["path"]
        check("input_unchanged", os.path.isfile(src) and H.sha256_file(src) == fr["input"]["sha256"])
        s = fr["settings"]
        donor, target = bpy.data.objects.get(s["donor"]), bpy.data.objects.get(fr["target"]["name"])
        arm = bpy.data.objects.get(fr["result"]["armature"])
        check("objects", all((donor, target, arm)))
        if all((donor, target, arm)):
            verify(fr, a, donor, target, arm, check)
    ok = all(c["ok"] for c in checks.values())
    rep = {"tool": "verify_bind.py", "blender": bpy.app.version_string, "fit_report": os.path.abspath(a.fit_report),
           "opened": bpy.data.filepath, "status": "pass" if ok else "fail", "checks": checks}
    with open(a.report, "x", encoding="utf-8") as fh:
        json.dump(rep, fh, indent=1)
    print("verify_bind: " + rep["status"] + "".join(f"\n  {k}: {'ok' if v['ok'] else 'FAIL'}" for k, v in checks.items()))
    sys.stdout.flush()
    sys.exit(0 if ok else 4)


def verify(fr, a, donor, target, arm, check):
    s = fr["settings"]
    deform = {b.name for b in arm.data.bones if b.use_deform}
    mods = H.armature_modifiers(target)
    check("armature_modifier", len(mods) == 1 and mods[0].object == arm and mods[0].use_vertex_groups
          and not mods[0].use_bone_envelopes, index=list(target.modifiers).index(mods[0]) if mods else None)
    check("topology_unchanged", H.topology_hash(target.data) == fr["input"]["target_topology"])
    table = H.group_table(target)
    nd = fr["input"]["target_nondeform_groups"]
    check("nondeform_groups_preserved", sorted(n for n in table if n not in deform) == nd
          and H.groups_hash(table, nd) == fr["input"]["target_nondeform_hash"])
    check("weights_match_report", H.weights_hash(target, deform) == fr["result"]["weights_hash"])
    names = {g.index: g.name for g in target.vertex_groups}
    bad_sum, too_many, unbound = 0, 0, 0
    for v in target.data.vertices:
        ws = [g.weight for g in v.groups if names.get(g.group) in deform and g.weight > 0]
        if not ws:
            unbound += 1
        elif abs(sum(ws) - 1.0) > 1e-3:
            bad_sum += 1
        if len(ws) > s["max_influences"]:
            too_many += 1
    check("weights_normalized_capped", bad_sum == too_many == unbound == 0,
          unbound=unbound, bad_sum=bad_sum, over_cap=too_many)

    anchors = fr["anchors"]
    saved_pose = arm.data.pose_position
    saved_frame = bpy.context.scene.frame_current
    pbs = {pb.name: (pb.rotation_mode, pb.rotation_quaternion.copy(), tuple(pb.rotation_euler),
                     pb.location.copy(), pb.scale.copy()) for pb in arm.pose.bones}
    action = arm.animation_data.action if arm.animation_data else None
    if action:
        arm.animation_data.action = None
    try:
        arm.data.pose_position = "POSE"
        for pb in arm.pose.bones:
            pb.rotation_mode = "QUATERNION"
            pb.rotation_quaternion = Quaternion()
            pb.location = (0, 0, 0)
            pb.scale = (1, 1, 1)
        rest_t = evaluated(target, arm)
        rest_off = offsets(anchors, evaluated(donor, arm), rest_t)
        poses = []
        for bone in fr["result"]["bones"]:
            poses.append((f"{bone} x{a.angle:g}", {bone: Quaternion((1, 0, 0), math.radians(a.angle))}))
            poses.append((f"{bone} z{-a.angle:g}", {bone: Quaternion((0, 0, 1), math.radians(-a.angle))}))
        results = []
        for label, rots in poses:
            for pb in arm.pose.bones:
                pb.rotation_quaternion = rots.get(pb.name, Quaternion())
            results.append(measure(label, anchors, donor, target, arm, rest_off, rest_t, a, fr))
        for pb in arm.pose.bones:
            pb.rotation_quaternion = Quaternion()
        if a.frames and action:
            for pb in arm.pose.bones:
                pb.rotation_mode = pbs[pb.name][0]
            arm.animation_data.action = action
            for f in [int(x) for x in a.frames.split(",") if x.strip()]:
                bpy.context.scene.frame_set(f)
                results.append(measure(f"frame {f}", anchors, donor, target, arm, rest_off, rest_t, a, fr))
        elif a.frames:
            check("action_frames", False, why="armature has no action")
    finally:
        if arm.animation_data:
            arm.animation_data.action = action
        for pb in arm.pose.bones:
            mode, q, e, loc, sc = pbs[pb.name]
            pb.rotation_mode = mode
            pb.rotation_quaternion, pb.rotation_euler, pb.location, pb.scale = q, e, loc, sc
        arm.data.pose_position = saved_pose
        bpy.context.scene.frame_set(saved_frame)
    worst = max((r["max_drift"] for r in results), default=0.0)
    check("movement", results and worst <= a.max_drift and all(r["moved"] for r in results if not r["pose"].startswith("frame"))
          and not any(r["side_flips"] for r in results),
          max_drift=round(worst, 6), limit=a.max_drift, poses=results)


def measure(label, anchors, donor, target, arm, rest_off, rest_t, a, fr):
    tco = evaluated(target, arm)
    off = offsets(anchors, evaluated(donor, arm), tco)
    drifts = sorted(((o - r).length, anchors[i][0]) for i, (o, r) in enumerate(zip(off, rest_off)))
    flips = [anchors[i][0] for i, (o, r) in enumerate(zip(off, rest_off))
             if abs(r.z) > a.min_gap and o.z * r.z < 0]
    move = max((p - q).length for p, q in zip(tco, rest_t))
    return {"pose": label, "max_drift": round(drifts[-1][0], 6), "worst_vertex": drifts[-1][1],
            "p95_drift": round(drifts[int(0.95 * (len(drifts) - 1))][0], 6),
            "max_motion": round(move, 6), "moved": move > 1e-5, "side_flips": flips[:20]}


main()
