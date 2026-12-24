"""Synthetic checks for render_proofs.py. Runs inside one background Blender process.

  blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 \
      --python tests/selftest_blender.py -- --work NEW_DIR

The scene has a subject with a front feature, a guide marker, a prop with a missing texture,
a hair curves object, an excluded layer, an unlinked object, a registered camera and a decoy
camera bound to a timeline marker. Exit code 1 on a failed check.
"""
import hashlib
import json
import math
from pathlib import Path
import sys

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import render_proofs as rp  # noqa: E402

FAILS = []


def check(ok, label):
    print(("PASS " if ok else "FAIL ") + label, flush=True)
    if not ok:
        FAILS.append(label)


def material(name, color, image=None, missing=None):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes["Principled BSDF"]
    bsdf.inputs["Base Color"].default_value = (*color, 1)
    if image or missing:
        tex = mat.node_tree.nodes.new("ShaderNodeTexImage")
        if missing:
            tex.image = bpy.data.images.new("missing", 4, 4)
            tex.image.source, tex.image.filepath = "FILE", missing
        else:
            tex.image = image
        mat.node_tree.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    return mat


def build(path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.name = "Proof test"
    col = scene.collection
    checker = bpy.data.images.new("checker", 32, 32, alpha=False)
    checker.generated_type = "COLOR_GRID"
    checker.pack()

    def mesh(name, op, loc, scale=(1, 1, 1), mat=None, target=col, **kw):
        op(location=loc, **kw)
        obj = bpy.context.active_object
        obj.name, obj.scale = name, scale
        if mat:
            obj.data.materials.append(mat)
        if target is not col:
            for c in obj.users_collection:
                c.objects.unlink(obj)
            target.objects.link(obj)
        return obj

    skin = material("Skin", (0.8, 0.5, 0.4), image=checker)
    mesh("Body", bpy.ops.mesh.primitive_uv_sphere_add, (0, 0, 1.0), (0.3, 0.22, 0.55), skin, segments=24, ring_count=12)
    mesh("Nose", bpy.ops.mesh.primitive_cube_add, (0, -0.25, 1.25), (0.05, 0.08, 0.05), skin)  # faces -Y
    mesh("Guide_marker", bpy.ops.mesh.primitive_ico_sphere_add, (0.42, 0, 1.0), (0.06,) * 3, subdivisions=1)
    mesh("Prop", bpy.ops.mesh.primitive_cube_add, (-0.45, 0, 0.6), (0.08,) * 3,
         material("Ghost", (0.2, 0.2, 0.2), missing="//not_there.png"))
    hidden = bpy.data.collections.new("Hidden layer")
    col.children.link(hidden)
    mesh("Hidden_obj", bpy.ops.mesh.primitive_cube_add, (0, 0, 2.5), (0.5,) * 3, target=hidden)
    bpy.context.view_layer.layer_collection.children["Hidden layer"].exclude = True
    orphan = bpy.data.objects.new("Orphan", bpy.data.meshes.new("Orphan"))
    orphan.use_fake_user = True

    hair = bpy.data.hair_curves.new("Groom")
    n = 40
    hair.add_curves([3] * n)
    pos, rad = [], []
    for i in range(n):
        a, r = 2 * math.pi * i / n, 0.08 + 0.04 * (i % 3)
        base = Vector((r * math.cos(a), r * math.sin(a), 1.5))
        pos += [base, base + Vector((0, 0, 0.12)), base + Vector((0, 0, 0.25))]
    hair.position_data.foreach_set("vector", [c for p in pos for c in p])
    radius = hair.attributes.new("radius", "FLOAT", "POINT")
    radius.data.foreach_set("value", [0.02] * len(pos))
    col.objects.link(bpy.data.objects.new("Groom", hair))

    def camera(name, loc, look, lens=50):
        cam = bpy.data.objects.new(name, bpy.data.cameras.new(name))
        cam.data.lens = lens
        cam.location = loc
        cam.rotation_euler = (Vector(look) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
        col.objects.link(cam)
        return cam

    reg = camera("Reg_front", (0, -6, 1.1), (0, 0, 1.05))
    reg["registration_resolution"] = [60, 80]
    reg["registration_median_fit_px"] = 0.5
    decoy = camera("Decoy", (0, 0, 20), (0, 0, 40))  # looks at empty sky
    scene.camera = decoy
    marker = scene.timeline_markers.new("cut", frame=1)
    marker.camera = decoy
    light = bpy.data.objects.new("Lamp", bpy.data.lights.new("Lamp", "POINT"))
    light.location = (2, -3, 3)
    col.objects.link(light)
    scene.world = bpy.data.worlds.new("World")
    layer = bpy.context.view_layer
    layer.material_override = material("Saved override", (0, 1, 0))  # pure green; material mode removes it
    layer.samples = 1  # would replace the spec's samples
    scene.frame_set(1)
    bpy.ops.wm.save_as_mainfile(filepath=str(path), check_existing=False)


def spec(**over):
    s = {"schema": rp.SCHEMA, "forward": "-Y", "up": "+Z", "exclude": ["Guide_marker", "Prop"],
         "modes": ["clay", "material"], "size": [48, 64], "samples": 4, "seed": 3,
         "views": [{"name": "reg_front", "camera": "Reg_front"},
                   {"name": "back", "orbit": {"azimuth_deg": 180, "elevation_deg": 0}, "withheld": True},
                   {"name": "overhead", "orbit": {"azimuth_deg": 0, "elevation_deg": 90}, "withheld": True},
                   {"name": "rear_left_high", "orbit": {"azimuth_deg": -135, "elevation_deg": 30},
                    "focal_mm": 85, "withheld": True},
                   {"name": "low_right", "look_at": {"location": [-3, -3, 0.2], "target": [0, 0, 1]}}]}
    s.update(over)
    return s


def state(scene):
    vl = scene.view_layers[0]
    return (scene.camera.name, scene.timeline_markers["cut"].camera.name, vl.material_override,
            bpy.data.objects["Guide_marker"].hide_render, bpy.data.objects["Groom"].hide_render,
            scene.render.engine, scene.render.resolution_x, scene.render.film_transparent,
            scene.world.name, len(bpy.data.objects), len(bpy.data.materials), scene.frame_current,
            scene.render.filepath, scene.render.use_file_extension, len(bpy.data.cameras), len(bpy.data.lights),
            vl.samples)


def reopen(path):
    bpy.ops.wm.open_mainfile(filepath=str(path), load_ui=False)
    return bpy.context.scene


def refuse(path, work, label, s, out_name="refused", before_output=True):
    """A refusal before output leaves no folder; a late one leaves no proofs.json."""
    reopen(path)
    out = work / out_name
    existed = out.exists()
    try:
        rp.run(s, out)
        check(False, f"refuse {label}")
    except rp.Refusal as e:
        clean = out.exists() == existed if before_output else not (out / "proofs.json").exists()
        check(clean, f"refuse {label}: {e}")


def main():
    argv = sys.argv[sys.argv.index("--") + 1:]
    work = Path(argv[argv.index("--work") + 1]).resolve()
    if work.exists():
        raise SystemExit("--work must be a new folder")
    work.mkdir(parents=True)
    blend = work / "synthetic.blend"
    build(blend)
    digest = hashlib.sha256(blend.read_bytes()).hexdigest()

    scene = reopen(blend)
    before = state(scene)
    a = rp.run(spec(), work / "a")
    check(state(scene) == before, "scene state restored after run")
    renders = {(r["view"], r["mode"]): r for r in a["renders"]}
    check(len(renders) == 10 and all(r["coverage"] > 0 for r in renders.values()), "10 nonempty renders")
    reg = renders["reg_front", "clay"]
    check(reg["camera"]["object"] == "Reg_front" and reg["size_px"] == [60, 80]
          and reg["size_from"] == "registration_resolution", "registered camera and resolution used, marker ignored")
    check(renders["back", "clay"]["camera"]["matrix_world"][1][3] > 0, "back orbit sits on +Y behind a -Y facing model")
    check(renders["overhead", "clay"]["camera"]["matrix_world"][2][3] > 2, "overhead camera above the model")
    angles = {k: (renders[k, "clay"]["camera"]["measured_azimuth_deg"], renders[k, "clay"]["camera"]["measured_elevation_deg"])
              for k in ("reg_front", "back", "rear_left_high")}
    check(abs(angles["reg_front"][0]) < 3 and abs(abs(angles["back"][0]) - 180) < 1e-3
          and abs(angles["rear_left_high"][0] + 135) < 1e-3 and abs(angles["rear_left_high"][1] - 30) < 1e-3,
          f"measured camera angles match the orbit convention {angles}")
    framed = [r["coverage"] for (v, m), r in renders.items() if m == "clay" and r["kind"] == "orbit"]
    check(all(not r["touches_edge"] for r in renders.values() if r["kind"] == "orbit") and min(framed) > 0.08,
          f"fitted orbits frame the subject inside the edges, coverage {[round(c, 3) for c in framed]}")
    clay_top, mat_top = renders["reg_front", "clay"]["bbox_px"][1], renders["reg_front", "material"]["bbox_px"][1]
    check(clay_top > mat_top and renders["reg_front", "clay"]["hair"] == "hidden", "clay hides groom curves")
    check(a["hidden_for_proof"] == ["Guide_marker", "Prop"] and "Hidden_obj" in a["saved_state"]["not_rendered_geometry"]
          and "Orphan" in a["saved_state"]["unlinked_objects"], "hidden, excluded and unlinked objects reported")
    check(a["saved_state"]["camera_markers"] == ["cut@1->Decoy"], "camera marker reported")
    check(any("Saved override" in n for n in a["notes"]), "saved material override reported")
    im = bpy.data.images.load(str(work / "a" / "reg_front.material.png"))
    px = [im.pixels[i:i + 4] for i in range(0, len(im.pixels), 4)]
    bpy.data.images.remove(im)
    seen = [p for p in px if p[3] > 0.9]
    green = sum(p[1] for p in seen) / max(1e-9, sum(p[0] + p[1] + p[2] for p in seen))
    check(green < 0.5, f"material mode shows saved materials, not the layer override (green share {green:.2f})")
    check(sorted(p.name for p in (work / "a").iterdir()) ==
          sorted([f"{v}.{m}.png" for v, m in renders] + ["proofs.json"]), "only the declared files written")

    reopen(blend)
    b = rp.run(spec(), work / "b")
    check((work / "a" / "proofs.json").read_bytes() == (work / "b" / "proofs.json").read_bytes(),
          "repeat run gives identical evidence and image hashes")

    scene = reopen(blend)
    rp.run(spec(exclude=["Prop"], modes=["clay"], views=[{"name": "reg_front", "camera": "Reg_front"}]), work / "c")
    cam, marker = bpy.data.objects["Reg_front"], bpy.data.objects["Guide_marker"]
    scene.render.resolution_x, scene.render.resolution_y = 60, 80
    u, v, _ = world_to_camera_view(scene, cam, marker.matrix_world.translation)
    x, y = int(u * 60), int(v * 80)  # y from the bottom, as Blender stores pixels

    def alpha(file):
        im = bpy.data.images.load(str(file))
        value = im.pixels[(y * 60 + x) * 4 + 3]
        bpy.data.images.remove(im)
        return value
    check(alpha(work / "c" / "reg_front.clay.png") > 0.5 > alpha(work / "a" / "reg_front.clay.png"),
          "excluded marker absent, present in the control")

    occupied = work / "occupied"
    occupied.mkdir()
    (occupied / "keep.txt").write_text("user file")
    refuse(blend, work, "nonempty output folder", spec(), "occupied")
    check((occupied / "keep.txt").read_text() == "user file", "existing file untouched")
    refuse(blend, work, "missing texture in material mode", spec(exclude=["Guide_marker"]))
    only = lambda name: {k: v for k, v in spec(objects=[name]).items() if k != "exclude"}  # noqa: E731
    refuse(blend, work, "object in excluded layer", only("Hidden_obj"))
    refuse(blend, work, "unlinked object", only("Orphan"))
    refuse(blend, work, "objects and exclude together", spec(objects=["Body"]))
    refuse(blend, work, "unknown key", spec(sample=3))
    refuse(blend, work, "wrong schema", spec(schema="render-proofs/0"))
    refuse(blend, work, "missing camera", spec(views=[{"name": "x", "camera": "Nope"}]))
    refuse(blend, work, "camera without resolution", spec(views=[{"name": "x", "camera": "Decoy"}]))
    refuse(blend, work, "duplicate view names", spec(views=[{"name": "x", "camera": "Reg_front"}] * 2))
    refuse(blend, work, "elevation past the pole", spec(views=[{"name": "x", "orbit": {"azimuth_deg": 0, "elevation_deg": 95}}]))
    refuse(blend, work, "orbit without forward", {k: v for k, v in spec().items() if k != "forward"})
    refuse(blend, work, "empty render", spec(views=[{"name": "sky", "camera": "Decoy", "size": [32, 32]}]), "sky", False)
    check(hashlib.sha256(blend.read_bytes()).hexdigest() == digest, "source .blend unchanged")
    (work / "summary.json").write_text(json.dumps({"failed": FAILS}, indent=1))
    print("SELFTEST", "FAIL" if FAILS else "PASS", len(FAILS), "failures", flush=True)
    sys.exit(1 if FAILS else 0)


main()
