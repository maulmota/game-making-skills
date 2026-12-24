"""Render proof views of a saved Blender model from existing and new perspective cameras.

Run inside stock Blender (tested with 5.3, background, CPU Cycles):

  blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 MODEL.blend \
      --python render_proofs.py -- --spec SPEC.json --out NEW_DIR
  blender ... MODEL.blend --python render_proofs.py -- --inventory      # list cameras and objects

Each view renders in the saved scene itself, through an existing camera or a temporary
camera built from the spec. "clay" replaces every material with one diffuse grey through the
view layer override, so only real geometry shows. "material" keeps the saved materials.
All changes are held in memory and undone afterwards. The file is never saved, and its
SHA-256 is checked before and after. Exit code 2 means the spec or scene was refused.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import struct
import sys

import bpy
from mathutils import Matrix, Vector
import numpy as np

SCHEMA = "render-proofs/1"
TOP_KEYS = {"schema", "scene", "view_layer", "frame", "forward", "up", "objects", "exclude",
            "modes", "lighting", "clay_hair", "clay_color", "size", "percent", "samples",
            "seed", "denoise", "allow_missing_images", "views"}
VIEW_KEYS = {"name", "camera", "orbit", "look_at", "size", "focal_mm", "withheld", "allow_empty"}
ORBIT_KEYS = {"azimuth_deg", "elevation_deg", "distance", "target", "margin"}
LOOK_KEYS = {"location", "target", "up"}
AXES = {s + a: Vector(v) * (1 if s == "+" else -1)
        for a, v in (("X", (1, 0, 0)), ("Y", (0, 1, 0)), ("Z", (0, 0, 1))) for s in "+-"}
GEOMETRY = {"MESH", "CURVES", "CURVE", "SURFACE", "META", "FONT", "POINTCLOUD", "VOLUME",
            "GREASEPENCIL"}
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}")
PREFIX = "render_proofs "


class Refusal(Exception):
    """The spec, the scene or the output folder does not allow an honest proof."""


def need(ok, detail):
    if not ok:
        raise Refusal(detail)


def sha256(path):
    with open(path, "rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def number(value, label, lo=-math.inf, hi=math.inf):
    need(type(value) in (int, float) and math.isfinite(value) and lo <= value <= hi,
         f"{label}: expected a number in [{lo}, {hi}], got {value!r}")
    return float(value)


def vec3(value, label):
    need(isinstance(value, list) and len(value) == 3, f"{label}: expected [x, y, z]")
    return Vector([number(v, label) for v in value])


def size2(value, label):
    need(isinstance(value, list) and len(value) == 2 and
         all(type(v) is int and 16 <= v <= 8192 for v in value), f"{label}: expected [width, height] in pixels")
    return list(value)


def names(value, label):
    need(isinstance(value, list) and value and all(isinstance(n, str) and n for n in value)
         and len(set(value)) == len(value), f"{label}: expected a list of unique object names")
    return value


def known(d, keys, label):
    need(isinstance(d, dict), f"{label}: expected an object")
    extra = sorted(set(d) - keys)
    need(not extra, f"{label}: unknown keys {extra}")


# ---------------------------------------------------------------- spec


def read_spec(spec):
    """Validate the whole spec before touching the scene. Returns a normalized dict."""
    known(spec, TOP_KEYS, "spec")
    need(spec.get("schema") == SCHEMA, f'spec: "schema" must be "{SCHEMA}"')
    s = dict(spec)
    need(not ("objects" in s and "exclude" in s), 'spec: give "objects" or "exclude", not both')
    for key in ("objects", "exclude"):
        if key in s:
            names(s[key], key)
    s["modes"] = s.get("modes", ["clay"])
    need(isinstance(s["modes"], list) and s["modes"] and set(s["modes"]) <= {"clay", "material"}
         and len(set(s["modes"])) == len(s["modes"]), 'modes: use ["clay"], ["material"] or both')
    light = s.get("lighting", "studio")
    light = {m: light for m in ("clay", "material")} if isinstance(light, str) else light
    known(light, {"clay", "material"}, "lighting")
    need(all(v in ("studio", "scene") for v in light.values()), 'lighting: "studio" or "scene"')
    s["lighting"] = {m: light.get(m, "studio") for m in ("clay", "material")}
    s["clay_hair"] = s.get("clay_hair", "hide")
    need(s["clay_hair"] in ("hide", "keep"), 'clay_hair: "hide" or "keep"')
    color = s.get("clay_color", [0.48, 0.44, 0.395])
    need(isinstance(color, list) and len(color) == 3, "clay_color: expected [r, g, b]")
    s["clay_color"] = [number(c, "clay_color", 0, 1) for c in color]
    s["size"] = size2(s.get("size", [192, 256]), "size")
    s["percent"] = int(number(s.get("percent", 100), "percent", 1, 100))
    s["samples"] = int(number(s.get("samples", 16), "samples", 1, 4096))
    s["seed"] = int(number(s.get("seed", 0), "seed", 0, 2**31 - 1))
    for flag in ("denoise", "allow_missing_images"):
        s[flag] = s.get(flag, False)
        need(type(s[flag]) is bool, f"{flag}: expected true or false")
    if "frame" in s:
        need(type(s["frame"]) is int, "frame: expected an integer")
    up = s.get("up", "+Z")
    need(up in AXES, f"up: one of {sorted(AXES)}")
    s["up"] = up
    views = s.get("views")
    need(isinstance(views, list) and views, "views: expected a nonempty list")
    seen, out = set(), []
    for i, v in enumerate(views):
        known(v, VIEW_KEYS, f"views[{i}]")
        name = v.get("name")
        need(isinstance(name, str) and NAME.fullmatch(name) and name.lower() not in seen,
             f"views[{i}]: name must be unique and match {NAME.pattern}")
        seen.add(name.lower())
        kinds = [k for k in ("camera", "orbit", "look_at") if k in v]
        need(len(kinds) == 1, f"{name}: give exactly one of camera, orbit, look_at")
        view = {"name": name, "kind": kinds[0], "withheld": v.get("withheld", False),
                "allow_empty": v.get("allow_empty", False)}
        need(type(view["withheld"]) is bool and type(view["allow_empty"]) is bool,
             f"{name}: withheld and allow_empty are true or false")
        if "size" in v:
            view["size"] = size2(v["size"], f"{name}.size")
        if view["kind"] == "camera":
            need(isinstance(v["camera"], str) and v["camera"], f"{name}: camera is an object name")
            need("focal_mm" not in v, f"{name}: an existing camera keeps its own lens")
            view["camera"] = v["camera"]
        else:
            view["focal_mm"] = number(v.get("focal_mm", 50), f"{name}.focal_mm", 1, 5000)
            if view["kind"] == "orbit":
                o = v["orbit"]
                known(o, ORBIT_KEYS, f"{name}.orbit")
                need("forward" in s, f'{name}: an orbit needs the top-level "forward" axis the model faces')
                view["azimuth_deg"] = number(o.get("azimuth_deg"), f"{name}.azimuth_deg", -360, 360)
                view["elevation_deg"] = number(o.get("elevation_deg"), f"{name}.elevation_deg", -90, 90)
                dist = o.get("distance", "fit")
                view["distance"] = dist if dist == "fit" else number(dist, f"{name}.distance", 1e-6)
                view["margin"] = number(o.get("margin", 0.1), f"{name}.margin", 0, 2)
                tgt = o.get("target", "bounds")
                view["target"] = tgt if tgt == "bounds" else vec3(tgt, f"{name}.target")
            else:
                la = v["look_at"]
                known(la, LOOK_KEYS, f"{name}.look_at")
                view["location"] = vec3(la.get("location"), f"{name}.location")
                tgt = la.get("target", "bounds")
                view["target"] = tgt if tgt == "bounds" else vec3(tgt, f"{name}.target")
                view["up_hint"] = la.get("up")
                if view["up_hint"] is not None:
                    need(view["up_hint"] in AXES, f"{name}.up: one of {sorted(AXES)}")
        out.append(view)
    s["views"] = out
    if "forward" in s:
        need(s["forward"] in AXES and abs(AXES[s["forward"]].dot(AXES[up])) < 0.5,
             "forward: an axis perpendicular to up, the direction the model faces")
    return s


# ---------------------------------------------------------------- scene state


class Changes:
    """Every in-memory edit goes through here, so it can be undone in reverse order."""

    def __init__(self):
        self.undo, self.created = [], []

    def set(self, owner, attr, value):
        old = getattr(owner, attr)
        if old != value:
            self.undo.append((owner, attr, old))
            setattr(owner, attr, value)

    def new(self, collection, *args):
        block = collection.new(PREFIX + args[0], *args[1:])
        self.created.append((collection, block))
        return block

    def revert(self):
        for owner, attr, old in reversed(self.undo):
            setattr(owner, attr, old)
        for collection, block in reversed(self.created):
            collection.remove(block)
        self.undo, self.created = [], []


def render_visible(view_layer):
    """Objects on a render-enabled collection path of this view layer, as saved."""
    pending, members = [view_layer.layer_collection], set()
    while pending:
        layer = pending.pop()
        if layer.exclude or layer.collection.hide_render:
            continue
        members.update(o for o in layer.collection.objects if not o.hide_render)
        pending.extend(layer.children)
    return members


def is_hair(obj):
    return obj.type == "CURVES"


def hair_modifiers(obj):
    return [m for m in obj.modifiers if m.type == "PARTICLE_SYSTEM"
            and m.particle_system.settings.type == "HAIR"]


def missing_images(objects):
    """Image nodes in these objects' materials that have neither packed bytes nor a file."""
    missing, seen = set(), set()

    def walk(tree):
        if not tree or tree in seen:
            return
        seen.add(tree)
        for node in tree.nodes:
            if node.type == "GROUP":
                walk(node.node_tree)
            image = getattr(node, "image", None)
            if image and image.source in {"FILE", "SEQUENCE", "TILED", "MOVIE"} and not image.packed_files:
                if not Path(bpy.path.abspath(image.filepath, library=image.library)).is_file():
                    missing.add(image.name)

    for obj in objects:
        for slot in obj.material_slots:
            if slot.material:
                walk(slot.material.node_tree)
    return sorted(missing)


def inventory(scene, view_layer):
    """What a spec author needs to choose views and subjects, without absolute paths."""
    visible = render_visible(view_layer)
    cams = []
    for obj in sorted((o for o in scene.objects if o.type == "CAMERA"), key=lambda o: o.name):
        cams.append({"name": obj.name, "type": obj.data.type, **registration(obj)})
    geometry = sorted(o.name for o in scene.objects if o.type in GEOMETRY)
    return {
        "scene": scene.name, "view_layer": view_layer.name,
        "scenes": sorted(s.name for s in bpy.data.scenes),
        "view_layers": sorted(v.name for v in scene.view_layers),
        "cameras": cams, "scene_camera": scene.camera.name if scene.camera else None,
        "render_geometry": sorted(o.name for o in visible if o.type in GEOMETRY),
        "not_rendered_geometry": sorted(set(geometry) - {o.name for o in visible}),
        "hair": sorted(o.name for o in visible if is_hair(o) or hair_modifiers(o)),
        "instancers": sorted(o.name for o in visible if o.instance_type != "NONE"),
        "lights": sorted(o.name for o in visible if o.type == "LIGHT"),
        "material_override": view_layer.material_override.name if view_layer.material_override else None,
        "unlinked_objects": sorted(o.name for o in bpy.data.objects if o.name not in scene.objects),
        "camera_markers": sorted(f"{m.name}@{m.frame}->{m.camera.name}"
                                 for m in scene.timeline_markers if m.camera),
        "layer_flags": sorted(f"{lc.name}:{f}" for lc in walk_layers(view_layer.layer_collection)
                              for f in ("holdout", "indirect_only") if getattr(lc, f)),
        "autoexec_blocked": bool(bpy.app.autoexec_fail),
    }


def registration(obj):
    """Custom properties left by a camera registration tool, as plain JSON."""
    props = {k: obj[k] for k in obj.keys() if k.startswith("registration_")}
    return {"registration": json.loads(json.dumps(props, default=list))} if props else {}


def walk_layers(layer):
    yield layer
    for child in layer.children:
        yield from walk_layers(child)


# ---------------------------------------------------------------- cameras


def bounds(objects, graph):
    corners = []
    for obj in objects:
        ev = obj.evaluated_get(graph) if obj.name in graph.objects else obj  # viewport-hidden objects
        corners += [ev.matrix_world @ Vector(c) for c in ev.bound_box]
    need(corners, "No rendered geometry")
    lo = Vector([min(c[i] for c in corners) for i in range(3)])
    hi = Vector([max(c[i] for c in corners) for i in range(3)])
    return lo, hi, corners


def look_rotation(direction, up, fallback):
    """Camera rotation looking along direction, with +Y toward up (or fallback near the pole)."""
    d = direction.normalized()
    right = d.cross(up)
    if right.length < 1e-6:
        need(fallback is not None, "The view looks straight along up. Give look_at.up")
        right = d.cross(fallback)
    right.normalize()
    return Matrix((right, right.cross(d), -d)).transposed()


def place(spec, view, corners, center, size):
    """Location, rotation and clip range of a new perspective camera, in scene units."""
    up = AXES[spec["up"]]
    target = center if view["target"] == "bounds" else view["target"]
    reach = max((c - target).length for c in corners)
    if view["kind"] == "orbit":
        fwd = AXES[spec["forward"]]
        right = -up.cross(fwd)  # the model's own right; left = up x forward
        az, el = math.radians(view["azimuth_deg"]), math.radians(view["elevation_deg"])
        level = fwd * math.cos(az) + right * math.sin(az)
        offset = level * math.cos(el) + up * math.sin(el)
        fallback = -level if el > 0 else level  # keep the image top continuous at the poles
        rotation = look_rotation(-offset, up, fallback)
        dist = view["distance"]
        if dist == "fit":
            # Nearest distance at which every bounds corner lies inside the frame less the margin.
            # The sensor's 36 mm spans the longer image side.
            tan_long = 18.0 / view["focal_mm"] / (1 + view["margin"])
            tan_x, tan_y = (tan_long, tan_long * size[1] / size[0]) if size[0] >= size[1] else \
                (tan_long * size[0] / size[1], tan_long)
            cx, cy = rotation.col[0], rotation.col[1]
            dist = max((c - target).dot(offset) + max(abs((c - target).dot(cx)) / tan_x,
                                                        abs((c - target).dot(cy)) / tan_y)
                       for c in corners)
            dist = max(dist, max((c - target).dot(offset) for c in corners) + reach * 1e-3)
        location = target + offset * dist
    else:
        location = view["location"]
        dist = (target - location).length
        need(dist > 1e-6, f"{view['name']}: location and target coincide")
        fallback = AXES[view["up_hint"]] if view["up_hint"] else None
        hint = AXES[view["up_hint"]] if view["up_hint"] else up
        rotation = look_rotation(target - location, hint, fallback)
    near = max(dist - reach, dist * 1e-3)
    clip = (max(near * 0.5, 1e-4), (dist + reach) * 4)
    return location, rotation, clip, {"distance_resolved": dist, "target_resolved": list(target)}


def measured_angles(spec, location, center):
    """Azimuth and elevation of a camera seen from the bounds centre, in the orbit convention.
    A registered front camera that measures near 180 means "forward" is reversed."""
    if "forward" not in spec:
        return {}
    up, fwd = AXES[spec["up"]], AXES[spec["forward"]]
    p = location - center
    if p.length < 1e-9:
        return {}
    el = math.degrees(math.asin(max(-1.0, min(1.0, p.dot(up) / p.length))))
    az = math.degrees(math.atan2(p.dot(-up.cross(fwd)), p.dot(fwd)))
    return {"measured_azimuth_deg": round(az, 3), "measured_elevation_deg": round(el, 3)}


def camera_record(obj):
    cam = obj.data
    rec = {"object": obj.name, "type": cam.type, "lens_mm": cam.lens, "lens_unit": cam.lens_unit,
           "sensor_width_mm": cam.sensor_width, "sensor_height_mm": cam.sensor_height,
           "sensor_fit": cam.sensor_fit, "shift": [cam.shift_x, cam.shift_y],
           "clip": [cam.clip_start, cam.clip_end], "depth_of_field": cam.dof.use_dof,
           "matrix_world": [list(r) for r in obj.matrix_world]}
    if cam.type == "ORTHO":
        rec["ortho_scale"] = cam.ortho_scale
    rec.update(registration(obj))
    if cam.type == "PANO":
        rec["panorama"] = getattr(cam, "panorama_type", "?")
    return rec


# ---------------------------------------------------------------- render


def configure(scene, spec, ch):
    r, c = scene.render, scene.cycles
    ch.set(r, "engine", "CYCLES")
    for attr, value in (("device", "CPU"), ("samples", spec["samples"]), ("seed", spec["seed"]),
                        ("use_animated_seed", False), ("use_adaptive_sampling", False),
                        ("use_denoising", spec["denoise"]), ("denoising_use_gpu", False)):
        ch.set(c, attr, value)
    for attr, value in (("threads_mode", "FIXED"), ("threads", 2), ("resolution_percentage", spec["percent"]),
                        ("pixel_aspect_x", 1.0), ("pixel_aspect_y", 1.0), ("use_border", False),
                        ("film_transparent", True), ("use_motion_blur", False), ("use_compositing", False),
                        ("use_sequencer", False), ("use_single_layer", True), ("use_persistent_data", False),
                        ("use_file_extension", False)):
        ch.set(r, attr, value)
    for prop in r.bl_rna.properties:
        if prop.identifier.startswith("use_stamp"):
            ch.set(r, prop.identifier, False)
    im = r.image_settings
    for attr, value in (("file_format", "PNG"), ("color_mode", "RGBA"), ("color_depth", "8"),
                        ("compression", 15)):
        ch.set(im, attr, value)


def drop_timings(temp, path):
    """Copy a PNG without the text chunks that carry render times, so repeat runs match."""
    data, i, kept, dropped = temp.read_bytes(), 8, [], []
    need(data[:8] == b"\x89PNG\r\n\x1a\n", f"{temp.name}: not a PNG")
    while i < len(data):
        n, kind = struct.unpack(">I4s", data[i:i + 8])
        chunk = data[i:i + 12 + n]
        key = data[i + 8:i + 8 + n].split(b"\0", 1)[0].decode("latin-1")
        if kind in (b"tEXt", b"zTXt", b"iTXt") and key.endswith("time"):
            dropped.append(key)
        else:
            kept.append(chunk)
        i += 12 + n
    with open(path, "xb") as dst:
        dst.write(data[:8] + b"".join(kept))
    temp.unlink()
    return dropped


def alpha_box(path, size):
    """Bounding box of visible alpha in image pixels (origin upper left), coverage, edge contact."""
    image = bpy.data.images.load(str(path), check_existing=False)
    try:
        need(list(image.size) == size, f"{path.name}: unexpected size {list(image.size)}")
        px = np.empty(size[0] * size[1] * 4, dtype=np.float32)
        image.pixels.foreach_get(px)
    finally:
        bpy.data.images.remove(image)
    w, h = size
    ys, xs = np.nonzero(px.reshape(h, w, 4)[::-1, :, 3] > 0.02)
    if not len(xs):
        return None, 0.0, False
    box = [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1]
    edge = box[0] == 0 or box[1] == 0 or box[2] == w or box[3] == h
    return box, len(xs) / (w * h), edge


def run(spec_in, out_dir):
    """Render every view in every mode. Returns the evidence dict, also written as proofs.json."""
    need(bpy.app.background, "Run Blender in the background (-b)")
    need(bpy.data.filepath and not bpy.data.is_dirty, "Open a saved .blend without unsaved edits")
    source = Path(bpy.data.filepath)
    digest = sha256(source)
    spec = read_spec(spec_in)
    scene = bpy.data.scenes.get(spec.get("scene", bpy.context.scene.name))
    need(scene, f"No scene {spec.get('scene')!r}")
    view_layer = scene.view_layers.get(spec.get("view_layer", bpy.context.view_layer.name
                                                 if bpy.context.scene == scene else scene.view_layers[0].name))
    need(view_layer, f"No view layer {spec.get('view_layer')!r}")
    found = inventory(scene, view_layer)
    visible = render_visible(view_layer)
    geometry = {o for o in visible if o.type in GEOMETRY or o.instance_type != "NONE"}
    by_name = {o.name: o for o in scene.objects}
    for key in ("objects", "exclude"):
        for n in spec.get(key, []):
            need(n in by_name, f"{key}: {n!r} is not in scene {scene.name!r} (unlinked objects never render)")
            need(by_name[n] in geometry, f"{key}: {n!r} is not rendered in the saved view layer. "
                 "This tool never unhides; enable it in the file first")
    if "objects" in spec:
        subjects = {by_name[n] for n in spec["objects"]}
    else:
        subjects = geometry - {by_name[n] for n in spec.get("exclude", [])}
    need(subjects, "Nothing left to render")
    hidden = sorted(o.name for o in geometry - subjects)
    for v in spec["views"]:
        if v["kind"] == "camera":
            obj = by_name.get(v["camera"])
            need(obj and obj.type == "CAMERA", f"{v['name']}: no camera object {v['camera']!r} in the scene")
            if "size" not in v:
                reg = obj.get("registration_resolution")
                need(reg is not None, f"{v['name']}: give size, the camera has no registration_resolution")
                v["size"] = size2([int(x) for x in reg], f"{v['name']}.registration_resolution")
                v["size_from"] = "registration_resolution"
    if "material" in spec["modes"]:
        gaps = missing_images(subjects)
        need(not gaps or spec["allow_missing_images"],
             f"material mode: missing images {gaps}. Pack or relink them, or set allow_missing_images")
    else:
        gaps = []
    out = Path(out_dir).resolve()
    need(not out.exists() or (out.is_dir() and not any(out.iterdir())),
         f"Output folder must be new or empty: {out.name}")
    out.mkdir(parents=True, exist_ok=True)

    ch = Changes()
    window = bpy.context.window
    evidence = {
        "schema": "render-proofs-evidence/1", "source": source.name, "source_sha256": digest,
        "source_bytes": source.stat().st_size, "blender": bpy.app.version_string,
        "build_hash": bpy.app.build_hash.decode() if isinstance(bpy.app.build_hash, bytes) else bpy.app.build_hash,
        "spec": spec_in, "scene": scene.name, "view_layer": view_layer.name,
        "subjects": sorted(o.name for o in subjects), "hidden_for_proof": hidden,
        "missing_images_allowed": gaps, "saved_state": found, "renders": [], "notes": [],
    }
    saved_frame = (scene.frame_current, scene.frame_subframe)
    try:
        if window:
            ch.set(window, "scene", scene)
            ch.set(window, "view_layer", view_layer)
        if "frame" in spec:
            scene.frame_set(spec["frame"])  # the saved frame is set again in the finally block
        evidence["frame"] = scene.frame_current + scene.frame_subframe
        for m in scene.timeline_markers:  # a marker bound to a camera would switch cameras at render
            if m.camera:
                ch.set(m, "camera", None)
        for obj in geometry - subjects:
            ch.set(obj, "hide_render", True)
        configure(scene, spec, ch)
        view_layer.update()
        graph = view_layer.depsgraph
        lo, hi, corners = bounds(subjects, graph)
        center = (lo + hi) / 2
        evidence["bounds"] = {"min": list(lo), "max": list(hi),
                              "metres_per_unit": scene.unit_settings.scale_length}
        evidence["render"] = {"engine": "CYCLES", "device": "CPU", "threads": 2, "samples": spec["samples"],
                              "seed": spec["seed"], "denoise": spec["denoise"], "percent": spec["percent"],
                              "film_transparent": True, "compositing": False, "motion_blur": False,
                              "simplify": scene.render.use_simplify,
                              "color": [scene.view_settings.view_transform, scene.view_settings.look,
                                        scene.view_settings.exposure, scene.view_settings.gamma]}
        if scene.render.use_simplify:
            evidence["notes"].append("The saved scene simplifies subdivision or child hair at render")
        if any(by_name[v["camera"]].data.dof.use_dof for v in spec["views"] if v["kind"] == "camera"):
            evidence["notes"].append("An existing camera uses depth of field; it is kept")
        if view_layer.material_override:
            evidence["notes"].append(f"The saved layer overrides materials with {view_layer.material_override.name!r}; "
                                     "material mode removes that override")
        ch.set(view_layer, "samples", 0)  # a per-layer sample count would replace the spec's samples
        if found["autoexec_blocked"]:
            evidence["notes"].append("Python drivers or scripts were blocked; posed shape may differ")
        clay = ch.new(bpy.data.materials, "clay")
        clay.use_nodes = True
        bsdf = next(n for n in clay.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        bsdf.inputs["Base Color"].default_value = (*spec["clay_color"], 1)
        bsdf.inputs["Roughness"].default_value = 0.8
        world = ch.new(bpy.data.worlds, "ambient")
        world.color = (0.32, 0.33, 0.35)
        sun_data = ch.new(bpy.data.lights, "key", "SUN")
        sun_data.energy, sun_data.angle = 3.0, math.radians(12)
        sun = ch.new(bpy.data.objects, "key", sun_data)
        cam_data = ch.new(bpy.data.cameras, "view")
        cam_data.sensor_width, cam_data.sensor_fit = 36.0, "AUTO"
        new_cam = ch.new(bpy.data.objects, "view", cam_data)
        scene.collection.objects.link(sun)
        scene.collection.objects.link(new_cam)
        scene_lights = [o for o in visible if o.type == "LIGHT"]
        hair = [o for o in subjects if is_hair(o)]
        hair_mods = [m for o in subjects for m in hair_modifiers(o)]
        for v in spec["views"]:
            size = v.get("size", spec["size"])
            if v["kind"] == "camera":
                cam = by_name[v["camera"]]
            else:
                loc, rot, clip, resolved = place(spec, v, corners, center, size)
                cam = new_cam
                cam_data.lens = v["focal_mm"]
                cam_data.clip_start, cam_data.clip_end = clip
                cam.matrix_world = Matrix.Translation(loc) @ rot.to_4x4()
            ch.set(scene, "camera", cam)
            ch.set(scene.render, "resolution_x", size[0])
            ch.set(scene.render, "resolution_y", size[1])
            view_layer.update()
            record = camera_record(cam)
            record.update(measured_angles(spec, cam.matrix_world.translation, center))
            if v["kind"] != "camera":
                record["spec"] = {**{k: v[k] for k in v if k in ORBIT_KEYS | {"location", "focal_mm"}}, **resolved}
            for mode in spec["modes"]:
                inner = Changes()
                try:
                    studio = spec["lighting"][mode] == "studio"
                    inner.set(sun, "hide_render", not studio)
                    if studio:
                        inner.set(scene, "world", world)
                        for o in scene_lights:
                            inner.set(o, "hide_render", True)
                        sun.matrix_world = Matrix.Translation(cam.matrix_world.translation) @ (
                            cam.matrix_world.to_quaternion().to_matrix() @ Matrix.Rotation(math.radians(-30), 3, "X")
                            @ Matrix.Rotation(math.radians(-35), 3, "Y")).to_4x4()
                    inner.set(view_layer, "material_override", clay if mode == "clay" else None)
                    if mode == "clay" and spec["clay_hair"] == "hide":
                        for o in hair:
                            inner.set(o, "hide_render", True)
                        for m in hair_mods:
                            inner.set(m, "show_render", False)
                    path = out / f"{v['name']}.{mode}.png"
                    need(not path.exists(), f"Refusing to overwrite {path.name}")
                    temp = out / f".{path.name}.part"
                    need(not temp.exists(), f"Refusing to overwrite {temp.name}")
                    ch.set(scene.render, "filepath", str(temp))
                    result = bpy.ops.render.render(write_still=True, scene=scene.name, layer=view_layer.name)
                    need("FINISHED" in result and temp.is_file(), f"{path.name}: render failed")
                    dropped = drop_timings(temp, path)
                finally:
                    inner.revert()
                final = [int(scene.render.resolution_x * spec["percent"] / 100),
                         int(scene.render.resolution_y * spec["percent"] / 100)]
                box, coverage, edge = alpha_box(path, final)
                need(coverage > 0 or v["allow_empty"], f"{path.name}: empty render. Check the camera")
                evidence["renders"].append({
                    "file": path.name, "sha256": sha256(path), "view": v["name"], "kind": v["kind"],
                    "mode": mode, "withheld": v["withheld"], "lighting": spec["lighting"][mode],
                    "hair": ("hidden" if mode == "clay" and spec["clay_hair"] == "hide" else "as saved")
                    if hair or hair_mods else "none", "size_px": final,
                    "size_from": v.get("size_from", "view" if "size" in v else "spec"),
                    "camera": {**record, "temporary": v["kind"] != "camera"},
                    "bbox_px": box, "coverage": round(coverage, 6), "touches_edge": edge,
                    "png_text_removed": dropped})
                print("PROOF", path.name, box, f"{coverage:.1%}", flush=True)
    finally:
        ch.revert()
        if "frame" in spec:
            scene.frame_set(saved_frame[0], subframe=saved_frame[1])
    if not any(v["withheld"] for v in spec["views"]):
        evidence["notes"].append("No view is marked withheld, so none is independent of fitting")
    need(sha256(source) == digest, "The source file changed during the run")
    text = json.dumps(evidence, indent=1, allow_nan=False, default=list) + "\n"
    (out / "proofs.json").write_text(text, encoding="utf-8")
    print("PROOFS PASS", len(evidence["renders"]), "renders", flush=True)
    return evidence


def main(argv):
    p = argparse.ArgumentParser(prog="render_proofs.py", description=__doc__.split("\n")[0])
    p.add_argument("--spec", type=Path, help="render-proofs/1 JSON")
    p.add_argument("--out", type=Path, help="New or empty output folder")
    p.add_argument("--inventory", action="store_true", help="Print scene cameras and objects as JSON")
    a = p.parse_args(argv)
    try:
        if a.inventory:
            need(bpy.data.filepath, "Open a saved .blend")
            print(json.dumps(inventory(bpy.context.scene, bpy.context.view_layer), indent=1, default=list))
            return 0
        need(a.spec and a.out, "Give --spec and --out, or --inventory")
        spec = json.loads(a.spec.read_text(encoding="utf-8-sig"))
        run(spec, a.out)
        return 0
    except Refusal as e:
        print("PROOFS REFUSED:", e, file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    code = main(sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    if code:
        sys.exit(code)
