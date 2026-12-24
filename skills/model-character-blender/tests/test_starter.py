"""Reopen a saved starter in a fresh Blender process. Leave the file untouched.

blender -b --factory-startup --disable-autoexec --python-exit-code 17 study/actor.blend -P tests/test_starter.py
"""
import hashlib
import json
from pathlib import Path

import bpy
import numpy as np

scene = bpy.context.scene
source = Path(bpy.data.filepath)
before = hashlib.sha256(source.read_bytes()).digest()
recipe = json.loads(scene['recipe'])
rig = scene.objects['Actor']
face = scene.objects['Face']
keys = face.data.shape_keys.key_blocks
brows = scene.objects['Brows'].data.shape_keys.key_blocks


def pose(obj):
    bpy.context.view_layer.update()
    ev = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    xyz = np.empty(len(ev.data.vertices)*3, dtype=np.float32)
    ev.data.vertices.foreach_get('co', xyz)
    assert np.isfinite(xyz).all()
    return xyz.reshape(-1, 3)


assert len(rig.pose.bones) == 55 and len(keys) == 20
assert scene.unit_settings.scale_length == 1 and not bpy.data.actions
assert all(np.allclose(b.matrix_basis, np.eye(4), atol=1e-6) for b in rig.pose.bones)
if recipe.get('rig_origin') == 'wrists':
    hands = [rig.data.bones['hand_'+s].head_local for s in ('l', 'r')]
    assert (hands[0]+hands[1]).length < 1e-6 and rig.location.z > .5
else:
    assert rig.location.length < 1e-6
assert ('Crown' in scene.objects) == (recipe['hair'] != 'bald')
for view, side in [('Quarter',-1), ('Profile',-1), ('QuarterLeft',1), ('ProfileLeft',1)]:
    cam = scene.objects[view]
    assert side*cam.location.x > 0 and side*cam.data['azimuth_deg'] < 0
for obj in scene.objects:
    if obj.type != 'MESH':
        continue
    assert obj.modifiers[0].object == rig and obj.data.materials
    assert all(abs(sum(g.weight for g in v.groups)-1.) < 2e-6 for v in obj.data.vertices)
    assert all(obj.vertex_groups[g.group].name in rig.data.bones for v in obj.data.vertices for g in v.groups)
    if obj.name in ('Face', 'Workwear'):
        assert len(obj.data.uv_layers['Surface'].data) == len(obj.data.loops)
    if obj.data.shape_keys:
        assert all(k.value == 0 for k in obj.data.shape_keys.key_blocks[1:])
    for m in obj.modifiers:
        if m.type != 'ARMATURE':
            m.show_viewport = False

rest = pose(face)
eye = scene.objects['Eye.l']
eye_rest = pose(eye)
assert abs(max(rest[:, 2])-recipe['height_m']) < .002
for key in keys[1:]:
    key.value = 1
    moved = pose(face)
    assert np.max(abs(moved-rest)) > 1e-5, key.name
    assert abs(brows[key.name].value-1) < 1e-6, key.name
    key.value = 0
assert np.allclose(pose(face), rest, atol=1e-6)
for name, obj in [('head',face), ('eye_l',eye), ('lowerarm_r',scene.objects['Workwear']),
                  ('thigh_l',scene.objects['Workwear']), ('index_01_l',face)]:
    pb = rig.pose.bones[name]
    v = pose(obj)
    pb.rotation_quaternion = (.992, .126, 0, 0)
    assert np.max(abs(pose(obj)-v)) > .0001, name
    pb.rotation_quaternion = (1, 0, 0, 0)
    assert np.allclose(pose(obj), v, atol=1e-6), name
assert before == hashlib.sha256(source.read_bytes()).digest()
print('PASS neutral, skin weights, 19 controls and followers, limb, eye, head and finger articulation')
