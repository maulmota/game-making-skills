"""An original articulated prism and a small follower. No external files."""
from pathlib import Path
import sys
import bpy

out = Path(sys.argv[sys.argv.index("--")+1]).resolve()
out.mkdir(parents=True, exist_ok=True)
bpy.ops.wm.read_factory_settings(use_empty=True)
s = bpy.context.scene
s.render.fps, s.unit_settings.scale_length = 24, .1
bpy.ops.object.armature_add()
rig = bpy.context.object
rig.name = "Pivot"
rig.data.bones[0].name = "Rivet"


def prism(name, names):
    m = bpy.data.meshes.new(name)
    m.from_pydata([(0,0,0), (1,0,0), (0,1,0), (0,0,1)], [], [(0,2,1), (0,1,3), (0,3,2), (1,2,3)])
    o = bpy.data.objects.new(name,m)
    s.collection.objects.link(o)
    o.parent, o.parent_type, o.parent_bone = rig, "BONE", "Rivet"
    o.shape_key_add(name="Rest", from_mix=False)
    for i,n in enumerate(names):
        b = o.shape_key_add(name=n, from_mix=False)
        b.value = .125 if n == "Bias" else 0
        b.data[i%4].co[i%3] += .12
    return m.shape_keys


arc = 'Arc "upper"'
key = prism("Prism", ["Pulse",arc,"Cap","Remap","Bias"])
part = prism("Band", ["Pulse","Cap","Remap"])
bpy.data.objects["Band"].location.x = 1.2
bpy.data.objects["Prism"].modifiers.new("Smooth","SUBSURF").levels = 1


def drive(dest, name, method, inputs, mapping):
    fc = dest.key_blocks[name].driver_add("value")
    for mod in list(fc.modifiers):
        fc.modifiers.remove(mod)
    fc.driver.type = method
    for i,source in enumerate(inputs):
        v = fc.driver.variables.new()
        v.name, v.type = "v"+str(i), "SINGLE_PROP"
        t = v.targets[0]
        t.id_type, t.id = "KEY", key
        t.data_path = key.key_blocks[source].path_from_id("value")
    for x,y in mapping:
        fc.keyframe_points.insert(x,y).interpolation = "LINEAR"
    fc.update()
    return fc


# Deliberately nonlinear responses. Substituting the plain input or plain minimum is wrong.
cap = drive(key,"Cap","MIN",["Pulse",arc],[(0,0),(.5,.76),(1,1)])
drive(key,"Remap","SUM",["Pulse"],[(0,.10),(.5,.22),(1,1)])
parts = [drive(part,n,"SUM",[n],[(0,0),(.5,.50004),(1,1)]) for n in ("Pulse","Cap","Remap")]


def action(name, kind, slot, data):
    a = bpy.data.actions.new(name)
    a.use_fake_user = True
    slot = a.slots.new(id_type=kind,name=slot)
    bag = a.layers.new("Take").strips.new(type="KEYFRAME").channelbags.new(slot)
    for path,index,keys in data:
        fc = bag.fcurves.new(path,index=index)
        for f,v in keys:
            fc.keyframe_points.insert(f,v).interpolation = "LINEAR"
        fc.update()
    return a


for name,last in (("Greeting",.375), ("Pulse loop",.125)):
    a = action(name,"KEY","Display",[
        (key.key_blocks["Pulse"].path_from_id("value"),0,[(7,.125),(8.25,.875),(10,.25),(11.5,.75),(13,last)]),
        (key.key_blocks[arc].path_from_id("value"),0,[(7,.5),(10,.75),(13,.5)])])
    a.use_frame_range = True
    a.frame_start, a.frame_end = 7, 13
action("Sway","OBJECT","Pivot",[('pose.bones["Rivet"].location',0,[(7,0),(10,.25),(13,0)])])
action("Stray","KEY","Display",[('key_blocks["not a control"].value',0,[(7,0),(13,1)])])
empty = bpy.data.actions.new("Empty")
empty.use_fake_user = True
empty.slots.new(id_type="KEY",name="Display")
empty.layers.new("Take").strips.new(type="KEYFRAME")
s.frame_set(7)


def save(label):
    dest = out/(label+".blend")
    assert not dest.exists()
    bpy.ops.wm.save_as_mainfile(filepath=str(dest), check_existing=False, compress=True, copy=True)


save("clean")
cap.driver.type = "SCRIPTED"
cap.driver.expression = "min(v0,v1)"
save("scripted")
cap.driver.type = "MIN"
target = parts[0].driver.variables[0].targets[0]
target.data_path = key.key_blocks[arc].path_from_id("value")
save("crossed")
target.data_path = 'key_blocks["missing"].value'
save("broken")
part.animation_data_clear()
save("detached")
