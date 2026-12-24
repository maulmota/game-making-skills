"""Render named, posed geometry in a temporary CPU-only Blender 5.3 review studio."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import sys

import bpy
from mathutils import Matrix, Vector
import numpy as np


COMPASS = [("az%03d" % a, a, 0) for a in range(0, 360, 45)]
OBLIQUE = [("high", 33, 26), ("low", -57, -18), ("rear_high", 147, 21)]
HEIGHT = [("front_high", 0, 28), ("front", 0, 0), ("front_low", 0, -22),
          ("side_high", 90, 28), ("side", 90, 0), ("side_low", 90, -22)]
PRESETS = {"review": COMPASS[::2] + OBLIQUE, "compass": COMPASS, "height": HEIGHT}


def need(condition, detail):
    if not condition:
        raise ValueError(detail)


def sha(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def options():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--mode", choices=("clay", "textured"), default="clay")
    objects = p.add_mutually_exclusive_group(required=True)
    objects.add_argument("--objects", nargs="+", help="Exact mesh or hair object names")
    objects.add_argument("--objects-json", type=Path, help="JSON array of exact object names")
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--frame", type=int, help="Otherwise keep the pose as saved")
    p.add_argument("--size", type=int, nargs=2, default=[768, 1024], metavar=("WIDTH", "HEIGHT"))
    p.add_argument("--samples", type=int, default=12)
    p.add_argument("--margin", type=float, default=.065, help="Minimum border fraction per side")
    p.add_argument("--front-deg", type=float, default=0., help="0 = observer on +Y, 90 = +X")
    views = p.add_mutually_exclusive_group()
    views.add_argument("--preset", choices=PRESETS, default="review")
    views.add_argument("--view", nargs=3, action="append", metavar=("NAME", "AZIMUTH", "ELEVATION"))
    args = p.parse_args(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    if args.objects_json:
        args.objects = json.loads(args.objects_json.read_text(encoding="utf-8-sig"))
    names = args.objects
    need(isinstance(names, list) and names and all(isinstance(n, str) and n for n in names)
         and len(set(names)) == len(names), "Use a nonempty list of unique object names")
    need(min(args.size) >= 16 and args.samples > 0 and 0 <= args.margin < .45, "Invalid image settings")
    args.out = args.out.resolve()
    names_seen = set()
    args.views = []
    for label, yaw, angle in args.view or PRESETS[args.preset]:
        need(re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", label)
             and label.lower() not in names_seen, f"Invalid or duplicate label {label!r}")
        names_seen.add(label.lower())
        yaw, angle = float(yaw), float(angle)
        need(math.isfinite(yaw + args.front_deg) and -90 <= angle <= 90, f"Invalid angles for {label}")
        args.views.append((label, yaw, angle))
    for file in ["views.json"] + [v[0] + ".png" for v in args.views]:
        target = args.out / file
        need(not target.exists() and not target.is_symlink(), f"Output already exists: {file}")
    return args


def values(collection, field, columns=1, dtype=np.float32):
    data = np.empty((len(collection), columns), dtype=dtype)
    collection.foreach_get(field, data.ravel())
    return data if columns != 1 else data.ravel()


def connected_surface(mesh):
    # Several flat cards joined into one object still have three-dimensional bounds.
    edge = values(mesh.loops, "edge_index", dtype=np.int32)
    face = np.repeat(np.arange(len(mesh.polygons), dtype=np.int32),
                     values(mesh.polygons, "loop_total", dtype=np.int32))
    neighbor = np.empty(len(mesh.edges), dtype=np.int32)
    neighbor[edge] = face
    normals = values(mesh.polygons, "normal", 3)
    cosine = np.einsum("ij,ij->i", normals[face], normals[neighbor[edge]])
    return bool(np.any(np.abs(cosine) < 1. - 1.e-6))


def check_shaders(tree, seen):
    if not tree or tree in seen:
        return
    seen.add(tree)
    for node in tree.nodes:
        if node.type == "GROUP":
            check_shaders(node.node_tree, seen)
        if node.type in {"TEX_IMAGE", "TEX_ENVIRONMENT"}:
            im = node.image
            need(im and (im.source == "GENERATED" or
                        (im.packed_files and all(p.packed_file and p.packed_file.size for p in im.packed_files))),
                 f"{node.name}: expected an internal or packed texture")
        if node.type == "TEX_COORD":
            need(not any(s.is_linked for s in node.outputs if s.name in {"Window", "Camera"}),
                 f"{node.name}: camera or window coordinates in source material")


def render_members():
    """Collect objects on any render-enabled path, including multiply linked collections."""
    pending = [bpy.context.view_layer.layer_collection]
    members = set()
    while pending:
        layer = pending.pop()
        if layer.exclude or layer.collection.hide_render:
            continue
        members.update(layer.collection.objects)
        pending.extend(layer.children)
    return members


def snapshot(source, studio, args, report):
    """Freeze evaluated world-space pose, never link the source rig or its scene into the studio."""
    if args.frame is not None:
        source.frame_set(args.frame)
        need(source.frame_current == args.frame, "Invalid frame")
    report["frame"] = source.frame_current + source.frame_subframe
    graph = bpy.context.evaluated_depsgraph_get()
    renderable = render_members()
    clay = bpy.data.materials.new("QA diffuse")
    bsdf = next(node for node in clay.node_tree.nodes if node.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Base Color"].default_value = (.48, .44, .395, 1.)
    bsdf.inputs["Roughness"].default_value = .78
    seen, surfaces = set(), []
    clouds, padding = [], 0.
    for name in args.objects:
        src = source.objects.get(name)
        need(src and src.type in {"MESH", "CURVES"}, f"{name}: missing mesh or hair object")
        need(src in renderable and src.visible_get() and not src.hide_render,
             f"{name}: hidden in source view or render")
        need(src.instance_type == "NONE", f"{name}: realize instances first")
        ev = src.evaluated_get(graph)
        transform = np.array(ev.matrix_world, dtype=float)
        need(np.isfinite(transform).all() and np.linalg.matrix_rank(transform[:3, :3]) == 3,
             f"{name}: invalid world transform")
        radius = 0.
        if src.type == "MESH":
            data = bpy.data.meshes.new_from_object(ev, preserve_all_data_layers=True, depsgraph=graph)
            need(data and len(data.polygons), f"{name}: empty evaluated surface")
            used = np.zeros(len(data.vertices), dtype=bool)
            used[values(data.loops, "vertex_index", dtype=np.int32)] = True
            xyz = values(data.vertices, "co", 3)[used]
            counts = {"vertices": len(data.vertices), "faces": len(data.polygons)}
        else:
            data = ev.data.copy()
            data.surface = None
            need(len(data.points) and len(data.curves), f"{name}: empty hair")
            xyz = values(data.attributes["position"].data, "vector", 3)
            if "radius" in data.attributes:
                radius = float(values(data.attributes["radius"].data, "value").max()
                               * np.linalg.norm(transform[:3, :3], ord=2))
            counts = {"strands": len(data.curves), "points": len(data.points)}
        xyz = xyz @ transform[:3, :3].T + transform[:3, 3]
        need(len(xyz) and np.isfinite(xyz).all() and math.isfinite(radius), f"{name}: invalid points")
        if src.type == "MESH":
            centered = xyz - xyz.mean(0)
            variance = np.linalg.eigvalsh(centered.T @ centered)
            if variance[0] > variance[-1] * 1e-10 and connected_surface(data):
                surfaces.append(name)
        padding = max(radius, padding)
        clouds.append(xyz)
        if args.mode == "clay":
            data.materials.clear()
            data.materials.append(clay)
        else:
            need(not any(m.type == "UV_PROJECT" and m.show_viewport for m in src.modifiers),
                 f"{name}: disable UV projection for review")
            materials = [slot.material.original if slot.material else None for slot in ev.material_slots]
            need(materials and all(materials), f"{name}: missing source material")
            for idx, mat in enumerate(materials):
                check_shaders(mat.node_tree, seen)
                data.materials[idx] = mat
        obj = bpy.data.objects.new("QA " + name, data)
        studio.collection.objects.link(obj)
        obj.matrix_world = Matrix(transform.tolist())
        report["subjects"][name] = dict(type=src.type, **counts, object_world=transform.tolist(),
                                       min_bu=(xyz.min(0) - radius).tolist(),
                                       max_bu=(xyz.max(0) + radius).tolist(),
                                       materials=[m.name for m in data.materials])
    need(surfaces, "No connected mesh with three-dimensional depth. Exclude image cards.")
    points = np.concatenate(clouds)
    lo, hi = points.min(0) - padding, points.max(0) + padding
    center = (lo + hi) / 2.
    unit = source.unit_settings.scale_length
    report.update(metres_per_unit=unit, bounds_bu=dict(min=lo.tolist(), max=hi.tolist()),
                  span_m=((hi - lo) * unit).tolist(), center_bu=center.tolist(),
                  connected_surfaces=surfaces)
    return Vector(center), float(np.linalg.norm(hi - lo)), points - center, padding


def orientations(args, points, padding):
    """Use one orthographic width across all views, including high and low angles."""
    aspect = args.size[0] / args.size[1]
    projected = []
    width = 0.
    for label, azimuth, elevation in args.views:
        yaw, pitch = math.radians(azimuth + args.front_deg), math.radians(elevation)
        right = Vector((-math.cos(yaw), math.sin(yaw), 0.))
        out = Vector((math.sin(yaw)*math.cos(pitch), math.cos(yaw)*math.cos(pitch), math.sin(pitch)))
        up = out.cross(right)
        x = np.abs(points @ np.asarray(right)).max() + padding
        y = np.abs(points @ np.asarray(up)).max() + padding
        width = max(width, 2. * max(x, y * aspect))
        projected.append((label, azimuth, elevation, right, up, out))
    return projected, float(width / (1. - 2. * args.margin))


def make_studio(scene, args, diagonal, width):
    render = scene.render
    render.engine = "CYCLES"
    render.threads_mode, render.threads = "FIXED", 2
    render.resolution_x, render.resolution_y = args.size
    render.resolution_percentage = 100
    render.film_transparent = True
    render.image_settings.file_format = "PNG"
    render.image_settings.color_mode = "RGBA"
    render.image_settings.color_depth = "8"
    for prop in render.bl_rna.properties:
        if prop.identifier.startswith("use_stamp"):
            setattr(render, prop.identifier, False)
    cycles = scene.cycles
    cycles.device = "CPU"
    cycles.samples, cycles.seed = args.samples, 11
    cycles.use_adaptive_sampling = False
    cycles.use_denoising = args.samples >= 4
    cycles.denoising_use_gpu = False
    cycles.denoiser = "OPENIMAGEDENOISE"
    cycles.max_bounces, cycles.transparent_max_bounces = 5, 12
    scene.view_settings.view_transform = "AgX"
    scene.world = bpy.data.worlds.new("QA ambient")
    scene.world.color = (.1, .11, .13)

    def link(data):
        obj = bpy.data.objects.new(data.name, data)
        scene.collection.objects.link(obj)
        return obj

    cam = bpy.data.cameras.new("QA camera")
    cam.type, cam.sensor_fit, cam.ortho_scale = "ORTHO", "HORIZONTAL", width
    cam.clip_start, cam.clip_end = .05 * diagonal, 6. * diagonal
    scene.camera = link(cam)
    lights = []
    for title, power, size, offset in [
        ("Key", 58., 1.25, (-.9, .92, 1.15)),
        ("Fill", 12., 1.4, (1., .15, .78)),
        ("Rim", 80., .9, (.63, .97, -.93)),
    ]:
        data = bpy.data.lights.new("QA " + title, "AREA")
        data.shape, data.size, data.energy = "DISK", diagonal * size, diagonal**2 * power
        lights.append((title, link(data), Vector(offset) * diagonal))
    return lights


def matrix_rows(matrix):
    return [list(row) for row in matrix]


def check_png(path, size):
    """Read the output's alpha. Never retouch a render."""
    need(path.is_file() and path.stat().st_size, f"Missing render {path.name}")
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        need(list(image.size) == size and image.channels == 4, f"Unexpected size or channels: {path.name}")
        pixels = np.empty((size[1], size[0], 4), dtype=np.float32)
        image.pixels.foreach_get(pixels.ravel())
        y, x = np.nonzero(pixels[::-1, :, 3] > .02)
        need(len(x), f"Empty render: {path.name}")
        box = [int(x.min()), int(y.min()), int(x.max())+1, int(y.max())+1]
        need(box[0] > 0 and box[1] > 0 and box[2] < size[0] and box[3] < size[1],
             f"{path.name}: silhouette touches edge, increase margin")
        return box, len(x) / math.prod(size)
    finally:
        bpy.data.images.remove(image)


def main():
    args = options()
    need(bpy.app.background and bpy.data.filepath, "Open a saved .blend in background first")
    src = Path(bpy.data.filepath)
    source = bpy.context.scene
    report = dict(blend=src.name, source_sha256=sha(src), blender=bpy.app.version_string,
                  source_scene=source.name, view_layer=bpy.context.view_layer.name, mode=args.mode,
                  front_deg=args.front_deg, size=args.size, margin=args.margin, samples=args.samples,
                  subjects={}, views=[])
    studio = bpy.data.scenes.new("QA studio")
    center, diagonal, points, pad = snapshot(source, studio, args, report)
    positions, width = orientations(args, points, pad)
    lights = make_studio(studio, args, diagonal, width)
    bpy.context.window.scene = studio
    studio.frame_set(source.frame_current, subframe=source.frame_subframe)
    cam = studio.camera
    report.update(renderer="CYCLES CPU", seed=studio.cycles.seed, denoise=studio.cycles.use_denoising,
                  camera="ORTHO HORIZONTAL", ortho_width_bu=cam.data.ortho_scale,
                  clip_bu=[cam.data.clip_start, cam.data.clip_end], ambient=list(studio.world.color),
                  color=[studio.view_settings.view_transform, studio.view_settings.look])
    args.out.mkdir(parents=True, exist_ok=True)
    for label, yaw, angle, right, up, out in positions:
        rotation = Matrix((right, up, out)).transposed()
        cam.matrix_world = Matrix.Translation(center + out * (2.5 * diagonal)) @ rotation.to_4x4()
        for _, light, offset in lights:
            delta = rotation @ offset
            facing = (-delta).to_track_quat("-Z", "Y").to_matrix().to_4x4()
            light.matrix_world = Matrix.Translation(center + delta) @ facing
        bpy.context.view_layer.update()
        path = args.out / (label + ".png")
        studio.render.filepath = str(path)
        result = bpy.ops.render.render(scene=studio.name, write_still=True)
        need("FINISHED" in result, f"{label}: render failed")
        bbox, coverage = check_png(path, args.size)
        report["views"].append(dict(file=path.name, sha256=sha(path), azimuth_deg=yaw,
                                    elevation_deg=angle, camera_world=matrix_rows(cam.matrix_world),
                                    bbox_px=bbox, coverage=coverage,
                                    lights={title: dict(world=matrix_rows(light.matrix_world),
                                                         watts=light.data.energy, size_bu=light.data.size)
                                            for title, light, _ in lights}))
        print("VIEW", label, bbox, f"{coverage:.1%} coverage", flush=True)
    need(sha(src) == report["source_sha256"], "Source file changed during review")
    (args.out / "views.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print("VIEW CHECK PASS", len(report["views"]), "views", len(args.objects), "objects")


if __name__ == "__main__":
    main()
