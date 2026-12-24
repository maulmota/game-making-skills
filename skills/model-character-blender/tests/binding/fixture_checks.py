"""Fixture-only checks, run in Blender on a fitted fixture output.

    ... FIT.blend --python fixture_checks.py -- accuracy FIT_REPORT.json RESULT.json
    ... FIT.blend --python fixture_checks.py -- corrupt FIT_REPORT.json NEW.blend

accuracy compares fitted weights with the analytic weights at each vertex's
projection on the arm axis. corrupt rebinds every target vertex to hand.L and
saves a new file, to prove verify_bind.py rejects a bad bind.
"""
import json
import os
import sys

import bpy
from mathutils import Vector

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import make_fixture as F  # noqa: E402

mode, fit_report, out = sys.argv[sys.argv.index("--") + 1:][:3]
fr = json.load(open(fit_report, encoding="utf-8"))
target = bpy.data.objects[fr["target"]["name"]]
rig = bpy.data.objects[fr["result"]["armature"]]
deform = {b.name for b in rig.data.bones if b.use_deform}

if mode == "accuracy":
    mw = target.matrix_world
    names = {g.index: g.name for g in target.vertex_groups}
    top, d = Vector(F.TOP), Vector(F.DIR)
    worst, worst_v, spine_far = 0.0, None, 0
    for v in target.data.vertices:
        s = (mw @ v.co - top).dot(d)
        ref = F.analytic(s)
        got = {names[g.group]: g.weight for g in v.groups if names[g.group] in deform}
        err = max(abs(got.get(k, 0) - ref.get(k, 0)) for k in set(got) | set(ref))
        if err > worst:
            worst, worst_v = err, v.index
        if s > 0.08 and got.get("spine", 0) > 0:
            spine_far += 1
    res = {"max_abs_error": round(worst, 4), "worst_vertex": worst_v, "spine_beyond_shoulder": spine_far}
    with open(out, "x", encoding="utf-8") as fh:
        json.dump(res, fh)
    print("accuracy", res)
elif mode == "corrupt":
    for n in [g.name for g in target.vertex_groups if g.name in deform]:
        target.vertex_groups.remove(target.vertex_groups[n])
    g = target.vertex_groups.new(name="hand.L")
    g.add(list(range(len(target.data.vertices))), 1.0, "REPLACE")
    bpy.ops.wm.save_as_mainfile(filepath=out, copy=True)
else:
    sys.exit(2)
