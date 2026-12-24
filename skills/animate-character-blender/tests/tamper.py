"""Negative control: damage one thing in an authored file so verify must fail.
blender -b ... authored.blend --python tamper.py -- OUT.blend MODE   (MODE: key | existing)"""
import sys
import bpy

out, mode = sys.argv[sys.argv.index("--") + 1:][:2]
name = {"key": "Body_Sway", "existing": "Existing"}[mode]
act = bpy.data.actions[name]
fc = next(fc for l in act.layers for s in l.strips for b in s.channelbags for fc in b.fcurves)
k = fc.keyframe_points[1]
k.co.y += 0.05
fc.update()
bpy.ops.wm.save_as_mainfile(filepath=out, copy=True, compress=False)
print("TAMPERED", name, fc.data_path, fc.array_index)
