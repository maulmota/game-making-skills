"""Make an original unrigged articulated tube, its sleeve and an explicit first-bind/1 file."""
import json
import math
from pathlib import Path
import sys

import bpy


# Ring heights in centimetres, then the exact weights of every vertex on that ring.
RINGS = [
    (0,  {"Base": 1.0}),
    (20, {"Base": 1.0}),
    (26, {"Base": .85, "Bridge": .15}),
    (30, {"Base": .50, "Bridge": .50}),
    (34, {"Base": .15, "Bridge": .85}),
    (42, {"Bridge": 1.0}),
    (48, {"Bridge": 1.0}),
    (56, {"Bridge": .85, "End": .15}),
    (60, {"Bridge": .50, "End": .50}),
    (64, {"Bridge": .15, "End": .85}),
    (70, {"End": 1.0}),
    (90, {"End": 1.0}),
]


def cylinder(name, rings, radius, parent=None):
    vertices, faces, rows = [], [], []
    for layer, (z, weights) in enumerate(rings):
        x = 4 * min(1, max(0, (z-30)/30)) - 3 * max(0, (z-60)/30)
        for i in range(8):
            angle = i * math.tau / 8
            vertices.append((x + radius*math.cos(angle), radius*math.sin(angle), z))
            rows.append(weights)
            if layer:
                a, b = (layer-1)*8+i, (layer-1)*8+(i+1)%8
                faces.append((a, b, b+8, a+8))
    if parent is None:
        faces += [tuple(reversed(range(8))), tuple(range(len(vertices)-8, len(vertices)))]
    data = bpy.data.meshes.new(name)
    data.from_pydata(vertices, [], faces)
    obj = bpy.data.objects.new(name, data)
    bpy.context.scene.collection.objects.link(obj)
    if parent:
        obj.parent = parent
    else:
        obj.location.x = 4
    return obj, rows


def main(folder):
    if bpy.data.filepath:
        raise ValueError("Start with factory settings and no file")
    folder.mkdir(parents=True, exist_ok=False)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system, scene.unit_settings.scale_length = "METRIC", .01
    anchor = bpy.data.objects.new("Offset", None)
    scene.collection.objects.link(anchor)
    anchor.location.x = 4
    tube, core_weights = cylinder("Tube", RINGS, 5)
    sleeve, cuff_weights = cylinder("Sleeve", RINGS[1:-1], 6, anchor)
    tube.shape_key_add(name="Basis")
    key = tube.shape_key_add(name="Flare")
    key.value = 0
    for p in key.data[-8:]:
        p.co.x = 1 + (p.co.x-1)*1.2
        p.co.y *= 1.2
    tube.vertex_groups.new(name="Rim").add(list(range(88, 96)), .8, "REPLACE")
    key.vertex_group = "Rim"
    tube.modifiers.new("Smooth tube", "SUBSURF").levels = 1
    sleeve.modifiers.new("Thickness", "SOLIDIFY").thickness = .25
    sleeve.modifiers.new("Smooth sleeve", "SUBSURF").levels = 1
    joints = [
        ("Base", None, [.04, 0, 0], [.04, 0, .30], .12),
        ("Bridge", "Base", [.04, 0, .30], [.08, 0, .60], -.21),
        ("End", "Bridge", [.08, 0, .60], [.05, 0, .90], .06),
    ]
    spec = dict(format="first-bind/1", rig="Pivot", max_influences=2,
                bones=[dict(name=n, parent=p, head=h, tail=t, roll=r, deform=True, connected=p is not None)
                       for n, p, h, t, r in joints],
                meshes={"Tube": core_weights, "Sleeve": cuff_weights})
    (folder / "joints.json").write_text(json.dumps(spec, indent=2), encoding="utf8")
    bpy.ops.wm.save_as_mainfile(filepath=str(folder / "plain.blend"), compress=True)


if __name__ == "__main__":
    main(Path(sys.argv[sys.argv.index("--")+1]).resolve())
