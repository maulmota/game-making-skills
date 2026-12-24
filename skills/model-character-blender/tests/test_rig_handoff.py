"""Blender-only exercise using generated geometry in a NEW temporary directory."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import bpy

sys.dont_write_bytecode = True
folder = Path(__file__).resolve().parent
sys.path[:0] = [str(folder), str(folder.parent / "scripts")]
import rig_handoff as tool


def obj(name, data):
    ob = bpy.data.objects.new(name, data)
    bpy.context.scene.collection.objects.link(ob)
    return ob


def mesh(name, rig=None):
    data = bpy.data.meshes.new(name)
    data.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)], [],
                     [(0, 2, 1), (0, 1, 3), (1, 2, 3), (0, 3, 2)])
    ob = obj(name, data)
    if rig:
        ob.parent = rig
        ob.modifiers.new("Bend", "ARMATURE").object = rig
        for label, weight in (("Hinge", .25), ("Tip", .75)):
            ob.vertex_groups.new(name=label).add([0, 1, 2, 3], weight, "REPLACE")
    return ob


def shape(ob, label='Arc "A"'):
    ob.shape_key_add(name="Original")
    b = ob.shape_key_add(name=label)
    b.data[3].co.z += .4
    b.slider_min = -.25
    b.value = 0.
    return b


def generate(folder):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    sc.unit_settings.system = 'METRIC'
    sc.unit_settings.scale_length = .01
    rig = obj("Pivot", bpy.data.armatures.new("Skeleton"))
    rig.location = (.25, 0, 0)
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode='EDIT')
    first = rig.data.edit_bones.new("Hinge")
    first.tail = (0, 0, 1)
    last = rig.data.edit_bones.new("Tip")
    last.head, last.tail = first.tail, (0, .3, 2)
    last.roll = .2
    last.parent, last.use_connect = first, True
    bpy.ops.object.mode_set(mode='OBJECT')
    body = mesh("Panel", rig)
    cloth = mesh("Cloth", rig)
    offset = obj("Cuff placement", None)
    offset.location.y = .25
    cloth.parent = offset
    main = shape(body)
    follow = mesh("Trim")
    follow.parent, follow.parent_type, follow.parent_bone = rig, 'BONE', "Tip"
    driven = shape(follow)
    drv = driven.driver_add('value').driver
    drv.type = 'SUM'
    var = drv.variables.new()
    var.type = 'SINGLE_PROP'
    target = var.targets[0]
    target.id_type, target.id = 'KEY', body.data.shape_keys
    target.data_path = main.path_from_id('value')
    shape(mesh("Named only"))
    obj("Shared", body.data)
    bpy.ops.wm.save_as_mainfile(filepath=str(folder / 'neutral.blend'), compress=True)
    tip = rig.pose.bones["Tip"]
    tip.rotation_mode = 'XYZ'
    for f, val in ((1, 0.), (17, .65)):
        main.value = val
        main.keyframe_insert("value", frame=f)
        tip.rotation_euler.y = val
        tip.keyframe_insert("rotation_euler", frame=f)
    mesh("Accessory", rig)
    shape(cloth, "Extra fold")
    sc.frame_set(17)
    bpy.ops.wm.save_as_mainfile(filepath=str(folder / 'moving.blend'), compress=True)


def reopen(file):
    bpy.ops.wm.open_mainfile(filepath=str(file), load_ui=False, use_scripts=False)
    return bpy.context.scene.objects


def alter(obs, trial):
    rig, face, trim = obs["Pivot"], obs["Panel"], obs["Trim"]
    anchor = obs["Cuff placement"]
    if trial == "empty_shift":
        anchor.location.y += .005
    if trial == "empty_action":
        anchor.keyframe_insert("location", frame=17)
    if trial == "empty_constraint":
        anchor.constraints.new("COPY_LOCATION").target = rig
    if trial == "empty_singular":
        anchor.scale.x = 0
    if trial == "empty_chain":
        anchor.parent = obj("Outer", None)
    if trial == "empty_on_rig":
        rig.parent = obj("Outer", None)
    if trial == "bone":
        bpy.context.view_layer.objects.active = rig
        bpy.ops.object.mode_set(mode='EDIT')
        rig.data.edit_bones["Tip"].roll += .02
        bpy.ops.object.mode_set(mode='OBJECT')
    if trial == "connected":
        bpy.context.view_layer.objects.active = rig
        bpy.ops.object.mode_set(mode='EDIT')
        rig.data.edit_bones["Tip"].use_connect = False
        bpy.ops.object.mode_set(mode='OBJECT')
    if trial == "units":
        bpy.context.scene.unit_settings.scale_length = 1
    if trial == "mesh":
        mesh_data = obs['Cloth'].data
        mesh_data.vertices[1].co.x += .001
        mesh_data.shape_keys.reference_key.data[1].co.x += .001
    if trial == "topology":
        obs["Cloth"].data.flip_normals()
    if trial == "shape":
        face.data.shape_keys.key_blocks[1].data[2].co.y += .01
    if trial == "range":
        face.data.shape_keys.key_blocks[1].slider_max = 1.6
    if trial == "weight":
        face.vertex_groups['Hinge'].add([3], .3, "REPLACE")
        face.vertex_groups['Tip'].add([3], .7, "REPLACE")
    if trial == "bind":
        trim.matrix_parent_inverse.translation.x += .1
    if trial == "follower":
        trim.data.shape_keys.key_blocks[1].data[1].co.x += .02
    if trial == "driver":
        trim.data.shape_keys.key_blocks[1].driver_remove("value")
    if trial == "named":
        obs["Named only"].name = "Different"
    if trial == "shared":
        obs["Shared"].data = obs["Shared"].data.copy()
    bpy.context.view_layer.update()


def main(folder):
    folder.mkdir(parents=True, exist_ok=False)
    generate(folder)
    reopen(folder / "neutral.blend")
    base = tool.run(SimpleNamespace(capture="Pivot", primary="Panel", check=None, require_neutral=True, rebuild=False))
    assert base['status'] == 'pass', base.get('error')
    path = folder / 'capture.json'
    path.write_text(json.dumps(base, indent=1))
    opts = SimpleNamespace(capture=None, primary=None, check=path, require_neutral=False, rebuild=True)
    assert tool.run(opts)['status'] == 'pass'
    opts.rebuild = False
    outcomes = {}
    for name in ('positive', 'bone', 'connected', 'units', 'mesh', 'topology', 'shape',
                 'range', 'weight', 'bind', 'follower', 'driver', 'named', 'shared',
                 'empty_shift', 'empty_action', 'empty_constraint', 'empty_singular',
                 'empty_chain', 'empty_on_rig'):
        obs = reopen(folder / 'moving.blend')
        if name != 'positive':
            alter(obs, name)
            # Save only our generated fixtures, then inspect the reopened file.
            file = folder / (name + '.blend')
            bpy.ops.wm.save_as_mainfile(filepath=str(file), compress=True)
            reopen(file)
        result = tool.run(opts)
        outcomes[name] = [result['status'], result.get('error', result.get('differences'))]
        print('CASE', name, outcomes[name], flush=True)
        if name == 'positive':
            opts.require_neutral = True
            assert 'Non-neutral' in tool.run(opts)['error']
            opts.require_neutral = False
            meshes = result['static']['meshes']
            assert result['current']['controls']['Tip']['rotation_mode'] == 'XYZ'
            assert result['current']['controls']['Tip']['joint_gap_m'] < 1.e-6
            assert result['current']['controls']['Tip']['constraints'] == []
            assert meshes["Cloth"]["bind"]["empty_basis"][7] == .25
            assert meshes['Trim']['morph']['kind'] == 'driven'
            assert meshes['Shared']['morph']['kind'] == 'shared_data'
            assert meshes['Named only']['morph']['kind'] == 'named_only'
            assert result['current']['nonidentity_channels'] > 0 and result['current']['active_keys']
            assert result['outside']['additional_skinned'] == ['Accessory']
            assert result['outside']['auxiliary_keys']['Cloth'] == ['Original', 'Extra fold']
            assert result['static_sha256'] == base['static_sha256']
        assert result['status'] == ('pass' if name == 'positive' else 'fail'), name
    (folder / 'results.json').write_text(json.dumps(outcomes, indent=1))
    print("ALL CASES PASS", len(outcomes), flush=True)


if __name__ == '__main__':
    main(Path(sys.argv[sys.argv.index('--')+1]).resolve())
