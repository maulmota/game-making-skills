"""Exercise the binder on independent generated files in a new directory."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import bpy
from mathutils import Quaternion, Vector

sys.dont_write_bytecode = True
here = Path(__file__).resolve().parent
sys.path[:0] = [str(here), str(here.parent / "scripts"), str(here.parent / "examples")]
import first_bind as tool
import first_bind_example as example


def reopen(path):
    bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False, use_scripts=False)
    return bpy.context.scene.objects


def pose_test(path, spec):
    objects = reopen(path)
    rig = objects[spec["rig"]]
    for name in spec["meshes"]:
        for m in list(objects[name].modifiers)[1:]:
            m.show_viewport = False
    rig.pose.bones["Bridge"].rotation_quaternion = Quaternion((0, 0, 1), .45)
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    deform = {p.name: p.matrix @ p.bone.matrix_local.inverted() for p in rig.pose.bones}
    unit = bpy.context.scene.unit_settings.scale_length
    out = {}
    for name, rows in spec["meshes"].items():
        obj = objects[name]
        evaluated = obj.evaluated_get(dg)
        assert len(evaluated.data.vertices) == len(rows)
        maximum = error = 0
        for i, row in enumerate(rows):
            rest = obj.matrix_world @ obj.data.vertices[i].co
            want = sum(((deform[k] @ rest)*w for k, w in row.items()), Vector((0, 0, 0)))
            actual = evaluated.matrix_world @ evaluated.data.vertices[i].co
            maximum = max(maximum, (actual-rest).length * unit)
            error = max(error, (actual-want).length * unit)
        assert maximum > .08 and error <= 2e-6, (name, maximum, error)
        out[name] = dict(moved_m=maximum, max_error_m=error)
    return out


def main(folder):
    example.main(folder)
    plain, spec, bound = folder / "plain.blend", folder / "joints.json", folder / "rig.blend"
    source_hash = tool.file_hash(plain)
    data = json.loads(spec.read_bytes())
    args = SimpleNamespace(spec=spec, verify=False, source=None, out=bound)
    verify = SimpleNamespace(spec=spec, verify=True, source=plain, out=None)
    results = {}
    reopen(plain)
    tool.execute(args, results.setdefault("apply", {}))
    reopen(bound)
    tool.execute(verify, results.setdefault("verify", {}))
    assert results["apply"] == results["verify"]
    results["pose"] = pose_test(bound, data)

    def reject(name, text, action):
        try:
            action()
        except ValueError as exc:
            assert text in str(exc), str(exc)
            results[name] = str(exc)
            print("REJECT", name, exc, flush=True)
            return
        raise AssertionError("Missed " + name)

    reject("existing", "Existing rig", lambda: tool.execute(args, {}))
    for case, message in [
        ("coverage", "needs 96 rows"), ("negative", "invalid weight"), ("normalized", "sum to one"),
        ("influences", "influence limit"), ("unknown", "non-deforming"), ("cyclic", "cyclic parent"),
        ("joint", "match parent tail"), ("missing", "local mesh"),
    ]:
        bad = deepcopy(data)
        rows = bad["meshes"]["Tube"]
        if case == "coverage":
            rows.pop()
        elif case == "negative":
            rows[0] = {"Base": -.5}
        elif case == "normalized":
            rows[0] = {"Base": .8}
        elif case == "influences":
            bad["max_influences"] = 1
        elif case == "unknown":
            rows[0] = {"Other": 1.}
        elif case == "cyclic":
            bad["bones"][0]["parent"] = "End"
        elif case == "joint":
            bad["bones"][1]["head"][2] += .02
        else:
            bad["meshes"]["Absent"] = rows
        reopen(plain)
        reject(case, message, lambda: tool.inspect(bad, tool.validate(bad), False))

    objects = reopen(plain)
    objects["Tube"].vertex_groups.new(name="Base")
    reject("conflict", "conflicting group", lambda: tool.execute(args, {}))
    for case, message in [
        ("parent", "Wrong parent"), ("roll", "Wrong roll"), ("weight", "Weight mismatch"),
        ("key", "keys"), ("mask", "weights"), ("modifier", "modifiers"), ("order", "Armature first")
    ]:
        objects = reopen(bound)
        tube = objects["Tube"]
        if case in ("parent", "roll"):
            rig = objects["Pivot"]
            bpy.context.view_layer.objects.active = rig
            bpy.ops.object.mode_set(mode="EDIT")
            end = rig.data.edit_bones["End"]
            if case == "parent":
                end.use_connect = False
                end.parent = rig.data.edit_bones["Base"]
            else:
                end.roll += .2
            bpy.ops.object.mode_set(mode="OBJECT")
        elif case == "weight":
            tube.vertex_groups["Base"].add([0], .97, "REPLACE")
        elif case == "key":
            tube.data.shape_keys.key_blocks["Flare"].data[93].co.z += .2
        elif case == "mask":
            tube.vertex_groups["Rim"].add([88], .1, "REPLACE")
        elif case == "modifier":
            objects["Sleeve"].modifiers["Thickness"].thickness = .6
        else:
            tube.modifiers.move(0, 1)
        reject(case, message, lambda: tool.execute(verify, {}))
    assert source_hash == tool.file_hash(plain)
    (folder / "results.json").write_text(json.dumps(results, indent=2), encoding="utf8")
    print("PASS", len(results), results["pose"], flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[sys.argv.index("--")+1]).resolve())
