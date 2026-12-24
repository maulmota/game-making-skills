"""Compare raw file numbers with independently bound, evaluated controls and known transfer functions."""
from pathlib import Path
import json
import sys
import bpy

args = sys.argv[sys.argv.index("--")+1:]
s = bpy.context.scene
key = s.objects["Prism"].data.shape_keys
band = s.objects["Band"].data.shape_keys
rig = s.objects["Pivot"]
results = {}


def assign(owner, name, slot):
    ad = owner.animation_data_create()
    ad.action = bpy.data.actions[name]
    ad.action_slot = next(x for x in ad.action.slots if x.identifier == slot)


for file in args[1:]:
    doc = json.loads(Path(file).read_text())
    assign(key, doc["name"], "KEDisplay")
    if doc["body"]:
        assign(rig, "Sway", "OBPivot")
    elif rig.animation_data:
        rig.animation_data.action = None
    worst = transfer = follow = pulse = 0.
    series = doc["dense"]["values"]
    scale = round(doc["dense"]["rate_hz"]/24)
    for i in reversed(range(6*scale+1)):
        frame = 7+i/scale
        s.frame_set(int(frame), subframe=frame%1)
        dg = bpy.context.evaluated_depsgraph_get()
        k = key.evaluated_get(dg).key_blocks
        b = band.evaluated_get(dg).key_blocks
        for n,v in series.items():
            worst = max(worst, abs(v[i]-k[n].value))
        assert doc["constants"] == {"Bias": .125}
        x = k["Pulse"].value
        low = min(x,k['Arc "upper"'].value)
        expected = low*1.52 if low <= .5 else .76 + (low-.5)*.48
        remap = .10 + .24*x if x <= .5 else .22 + 1.56*(x-.5)
        transfer = max(transfer, abs(series["Cap"][i]-expected), abs(series["Remap"][i]-remap))
        follow = max(follow, abs(b["Pulse"].value - x))
        pulse = max(pulse, abs(rig.pose.bones["Rivet"].location.x))
    assert worst <= 2e-8 and transfer <= 2e-6 and 1e-6 < follow < 1e-4
    if doc["body"]:
        assert abs(pulse-.25) < 1e-6
    assert doc["channels"]["Cap"]["driver_output_vs_plain_rule_max"] > .2
    assert doc["channels"]["Remap"]["driver_output_vs_plain_rule_max"] > .2
    results[Path(file).name] = dict(raw_error=worst, analytic_error=transfer, follow_error=follow)
with Path(args[0]).open("x") as out:
    json.dump(results, out, indent=1)
