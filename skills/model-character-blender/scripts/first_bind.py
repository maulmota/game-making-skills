"""Create or verify a new rig from explicit first-bind/1 rest joints and per-vertex weights."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import struct
import sys

import bpy
from mathutils import Matrix, Vector
import numpy as np


def need(ok, why):
    if not ok:
        raise ValueError(why)


def unique(pairs):
    out = {}
    for k, v in pairs:
        need(k not in out, "Duplicate JSON field " + k)
        out[k] = v
    return out


def number(x):
    return type(x) in (float, int) and math.isfinite(x)


def label(x):
    return isinstance(x, str) and x.strip() and "\x00" not in x


def validate(spec):
    need(spec["format"] == "first-bind/1" and label(spec["rig"]), "Expected first-bind/1 and a rig name")
    cap, meshes = spec["max_influences"], spec["meshes"]
    need(type(cap) is int and cap > 0, "max_influences must be a positive integer")
    need(isinstance(meshes, dict) and meshes and all(map(label, meshes)), "Expected named meshes")
    need(isinstance(spec["bones"], list) and spec["bones"], "Expected bones")
    bones = {}
    for b in spec["bones"]:
        name = b["name"]
        need(label(name) and name not in bones, f"Missing or duplicate bone name {name}")
        need(b["parent"] is None or label(b["parent"]), "Invalid parent on " + name)
        need(number(b["roll"]) and type(b["deform"]) is bool and type(b["connected"]) is bool,
             "Expected finite roll and boolean deform and connected on " + name)
        for point in (b["head"], b["tail"]):
            need(isinstance(point, list) and len(point) == 3 and all(map(number, point)),
                 "Expected finite XYZ in metres on " + name)
        need(math.dist(b["head"], b["tail"]) > 0, "Zero length bone " + name)
        bones[name] = b
    for name, b in bones.items():
        parent, seen = b["parent"], {name}
        while parent is not None:
            need(parent in bones and parent not in seen, f"Unknown or cyclic parent {parent} on {name}")
            seen.add(parent)
            parent = bones[parent]["parent"]
        if b["connected"]:
            need(b["parent"] and math.dist(b["head"], bones[b["parent"]]["tail"]) <= 1e-7,
                 "Connected head must match parent tail on " + name)
    for name, rows in meshes.items():
        need(isinstance(rows, list) and rows, "Expected a row for every vertex of " + name)
        for i, row in enumerate(rows):
            where = f"{name} vertex {i}"
            need(isinstance(row, dict) and 0 < len(row) <= cap, where + " missing or exceeds influence limit")
            for k, w in row.items():
                need(k in bones and bones[k]["deform"], f"{where} unknown or non-deforming bone {k}")
                need(number(w) and 0 < w <= 1, f"{where} invalid weight on {k}")
            need(abs(math.fsum(row.values()) - 1) <= 1e-6, where + " weights must sum to one")
    return bones


def create(spec, bones, unit):
    data = bpy.data.armatures.new(spec["rig"])
    rig = bpy.data.objects.new(spec["rig"], data)
    bpy.context.scene.collection.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    rig.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    edits = {}
    for name, b in bones.items():
        e = edits[name] = data.edit_bones.new(name)
        need(e.name == name, "Bone name changed by Blender " + name)
        e.head, e.tail = Vector(b["head"]) / unit, Vector(b["tail"]) / unit
        e.roll, e.use_deform = b["roll"], b["deform"]
    for name, b in bones.items():
        if b["parent"]:
            edits[name].parent = edits[b["parent"]]
            edits[name].use_connect = b["connected"]
    bpy.ops.object.mode_set(mode="OBJECT")
    for p in rig.pose.bones:
        p.rotation_mode = "QUATERNION"
    for name, rows in spec["meshes"].items():
        obj = bpy.context.scene.objects[name]
        active = next((m for m in obj.modifiers if m.is_active), None)
        group = obj.vertex_groups.active
        groups = {k: obj.vertex_groups.new(name=k) for k in sorted({k for row in rows for k in row})}
        for i, row in enumerate(rows):
            for k, w in row.items():
                groups[k].add([i], w, "REPLACE")
        m = obj.modifiers.new("Armature", "ARMATURE")
        m.object, m.use_vertex_groups, m.use_bone_envelopes = rig, True, False
        obj.modifiers.move(len(obj.modifiers) - 1, 0)
        if active:
            active.is_active = True
        if group:
            obj.vertex_groups.active_index = group.index
    bpy.context.view_layer.update()


def check_rig(rig, bones, unit):
    need(not rig.parent and not rig.constraints and rig.matrix_world == Matrix.Identity(4),
         "Rig must be unparented at world identity")
    need(set(rig.data.bones.keys()) == set(bones), "Bone names differ")
    for name, b in bones.items():
        a, p = rig.data.bones[name], rig.pose.bones[name]
        need((a.parent.name if a.parent else None) == b["parent"], "Wrong parent on " + name)
        need(a.use_connect == b["connected"] and a.use_deform == b["deform"], "Wrong flags on " + name)
        need(math.dist(a.head_local * unit, b["head"]) <= 2e-6 and
             math.dist(a.tail_local * unit, b["tail"]) <= 2e-6, "Rest coordinates differ on " + name)
        expected = bpy.types.Bone.MatrixFromAxisRoll((a.tail_local - a.head_local).normalized(), b["roll"])
        need(np.allclose(a.matrix_local.to_3x3(), expected, atol=2e-5, rtol=0), "Wrong roll on " + name)
        need(p.rotation_mode == "QUATERNION" and p.matrix_basis == Matrix.Identity(4),
             "Expected neutral quaternion pose on " + name)


def check_skin(obj, rows, bones, rig):
    mods = [m for m in obj.modifiers if m.type == "ARMATURE"]
    existing = {g.index: g.name for g in obj.vertex_groups if g.name in bones}
    if not rig:
        need(not mods and not existing, "Existing armature or conflicting group on " + obj.name)
        return
    need(len(mods) == 1 and obj.modifiers[0] == mods[0], "Expected one Armature first on " + obj.name)
    m = mods[0]
    need(m.object == rig and m.use_vertex_groups and not m.use_bone_envelopes and not m.vertex_group
         and not m.use_deform_preserve_volume and m.show_render and m.show_viewport,
         "Wrong Armature settings on " + obj.name)
    need(set(existing.values()) == {k for row in rows for k in row}, "Bone groups differ on " + obj.name)
    for v, row in zip(obj.data.vertices, rows):
        actual = {existing[g.group]: g.weight for g in v.groups if g.group in existing}
        need(actual.keys() == row.keys() and all(actual[k] > 0 and abs(actual[k]-w) <= 1e-7 for k, w in row.items())
             and abs(math.fsum(actual.values())-1) <= 2e-6, f"Weight mismatch {obj.name} vertex {v.index}")


def geometry(items, prop="co", width=3, dtype="<f4"):
    data = np.empty(len(items)*width, dtype)
    items.foreach_get(prop, data)
    return hashlib.sha256(data.tobytes()).hexdigest()


def modifier(m):
    fields = {p.identifier: getattr(m, p.identifier) for p in m.bl_rna.properties
              if p.type in {"BOOLEAN", "INT", "FLOAT", "STRING", "ENUM"} and not p.is_readonly
              and p.identifier != "is_active" and not p.is_hidden and not getattr(p, "is_array", False)}
    return m.name, m.type, fields


def protected(o, bones):
    me, key = o.data, o.data.shape_keys
    other = {g.index: (g.name, g.lock_weight) for g in o.vertex_groups if g.name not in bones}
    weights = hashlib.sha256()
    for v in me.vertices:
        for i, w in sorted((g.group, g.weight) for g in v.groups if g.group in other):
            weights.update(struct.pack("<IIf", v.index, i, w))
    topology = [geometry(me.edges, "vertices", 2, "<i4"), geometry(me.loops, "vertex_index", 1, "<i4"),
                geometry(me.polygons, "loop_total", 1, "<i4")]
    keys = [(k.name, k.relative_key.name, k.slider_min, k.slider_max, k.vertex_group, k.mute,
             k.interpolation, k.frame, k.value, geometry(k.data)) for k in key.key_blocks] if key else []
    mods = [modifier(m) for m in o.modifiers if m.type != "ARMATURE"]
    return dict(vertices=len(me.vertices), topology=topology, points=geometry(me.vertices),
                keys=keys, relative=key.use_relative if key else None, groups=other, weights=weights.hexdigest(),
                modifiers=mods, parent=o.parent.name if o.parent else None,
                transform=[list(row) for row in o.matrix_world])


def inspect(spec, bones, bound):
    scene = bpy.context.scene
    unit = scene.unit_settings.scale_length
    need(unit > 0 and bpy.context.mode == "OBJECT", "Expected positive unit scale and Object Mode")
    rigs = [o for o in scene.objects if o.type == "ARMATURE"]
    rig = scene.objects.get(spec["rig"]) if bound else None
    if bound:
        need(rigs == [rig], "Expected the named armature alone in the scene")
        check_rig(rig, bones, unit)
    else:
        need(not rigs and spec["rig"] not in bpy.data.objects, "Existing rig or occupied rig object name")
    result = {}
    for name, rows in spec["meshes"].items():
        o = scene.objects.get(name)
        need(o and o.type == "MESH" and not o.library and not o.data.library, "Expected a local mesh " + name)
        need(sum(a.data == o.data for a in bpy.data.objects if a.type == "MESH") == 1,
             "Make mesh single-user before binding " + name)
        need(len(rows) == len(o.data.vertices), f"{name} needs {len(o.data.vertices)} rows, got {len(rows)}")
        need(o.matrix_world.to_3x3().determinant() != 0, "Singular mesh transform " + name)
        check_skin(o, rows, bones, rig)
        result[name] = protected(o, bones)
    return dict(scale_length=unit, system=scene.unit_settings.system, meshes=result)


def file_hash(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def execute(args, report):
    source = Path(bpy.data.filepath).resolve()
    need(source.is_file(), "Load a saved Blender file")
    raw = args.spec.read_bytes()
    spec = json.loads(raw, object_pairs_hook=unique)
    bones = validate(spec)
    report.update(spec_sha256=hashlib.sha256(raw).hexdigest(), rig=spec["rig"], bones=len(bones),
                  max_influences=spec["max_influences"])
    if args.verify:
        need(args.source.is_file() and not source.samefile(args.source), "Use a distinct unrigged source")
        after = inspect(spec, bones, True)
        report["output_sha256"] = file_hash(source)
        source = args.source.resolve()
        bpy.ops.wm.open_mainfile(filepath=str(source), load_ui=False, use_scripts=False)
        need(Path(bpy.data.filepath).samefile(source), "Failed to load the original source")
    before = inspect(spec, bones, False)
    report.update(source_sha256=file_hash(source), scale_length=before["scale_length"])
    if not args.verify:
        create(spec, bones, before["scale_length"])
        after = inspect(spec, bones, True)
    need(before["scale_length"] == after["scale_length"] and before["system"] == after["system"], "Units changed")
    meshes = report["meshes"] = {}
    for name, old in before["meshes"].items():
        changes = [k for k, v in old.items() if v != after["meshes"][name][k]]
        need(not changes, f"Changed {name} fields {changes}")
        meshes[name] = dict(vertices=old["vertices"], shape_keys=len(old["keys"]), groups_kept=len(old["groups"]),
                            modifiers_kept=len(old["modifiers"]), peak=max(map(len, spec["meshes"][name])))
    if not args.verify:
        need(not args.out.exists(), "Output already exists")
        bpy.ops.wm.save_as_mainfile(filepath=str(args.out.resolve()), copy=True, relative_remap=True)
        report["output_sha256"] = file_hash(args.out)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--spec", type=Path, required=True)
    p.add_argument("--report", type=Path, required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--out", type=Path)
    g.add_argument("--verify", action="store_true")
    p.add_argument("--source", type=Path)
    args = p.parse_args(sys.argv[sys.argv.index("--")+1:] if "--" in sys.argv else [])
    if args.verify != bool(args.source):
        p.error("--source is required only for --verify")
    if args.report.exists() or args.report.suffix.lower() != ".json":
        p.error("--report must be a new .json file")
    if args.out and (args.out.exists() or args.out.suffix.lower() != ".blend"):
        p.error("--out must be a new .blend file")
    report = dict(format="first-bind-report/1", mode="verify" if args.verify else "apply", status="fail")
    with args.report.open("x", encoding="utf8") as f:
        try:
            execute(args, report)
            report["status"] = "pass"
        except (ValueError, RuntimeError, OSError, KeyError, TypeError, OverflowError) as e:
            report["error"] = str(e)
        json.dump(report, f, indent=2, allow_nan=False)
    print("first_bind", report["status"], report.get("error", ""), flush=True)
    if report["status"] != "pass":
        raise SystemExit(4)


if __name__ == "__main__":
    main()
