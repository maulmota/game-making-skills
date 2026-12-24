"""Bake registered camera images onto a mesh's existing UVs, inside Blender.

    blender --background --factory-startup --disable-autoexec -t 2 \
        --python-exit-code 17 SCENE.blend --python bake_projection.py -- \
        --object MESH --views VIEWS.json --out OUT_DIR [--resolution 512] \
        [--uv UVMAP] [--occluders auto|none|NAME ...] [--holdout VIEW ...]

Reads the evaluated (modifier and shape-key) mesh at the current frame in
world space, the named UV map (default: the active render map), images
through Blender's image loader (any format Blender opens) and cameras from
the views file or from camera objects in the scene. It never modifies or
saves the .blend and never writes next to the source images. All outputs
go to OUT_DIR. The camera projection is cross-checked against Blender's
own world_to_camera_view for every view.

No camera-projection shader is involved: the result is an ordinary image
for the existing UV layout, plus confidence maps and a JSON report.
"""
import argparse
import sys
from pathlib import Path

import bpy
import numpy as np
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Matrix, Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bake_io  # noqa: E402
import uvproject_core as core  # noqa: E402

GEOM_TYPES = {"MESH", "CURVE", "SURFACE", "META", "FONT"}
STRAND_TYPES = {"CURVES"}          # hair curves: thin, partly transparent occluders


def log(msg):
    print("[bake]", msg, flush=True)


def mesh_arrays(obj, uv_name=None, need_uv=True):
    dg = bpy.context.evaluated_depsgraph_get()
    ev = obj.evaluated_get(dg)
    me = ev.to_mesh()
    try:
        if me is None or len(me.polygons) == 0:
            raise core.BakeError(f"object {obj.name} has no faces")
        me.calc_loop_triangles()
        nv, nt, nl = len(me.vertices), len(me.loop_triangles), len(me.loops)
        co = np.empty(nv * 3, np.float64)
        me.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3)
        tv = np.empty(nt * 3, np.int64)
        me.loop_triangles.foreach_get("vertices", tv)
        tl = np.empty(nt * 3, np.int64)
        me.loop_triangles.foreach_get("loops", tl)
        M = np.array(ev.matrix_world, np.float64)
        world = co @ M[:3, :3].T + M[:3, 3]
        uvs = None
        uv_used = None
        if need_uv:
            if not me.uv_layers:
                raise core.BakeError(f"object {obj.name} has no UV map (unwrap it first)")
            if uv_name:
                if uv_name not in me.uv_layers:
                    raise core.BakeError(f"object {obj.name} has no UV map {uv_name!r}; "
                                         f"maps: {[u.name for u in me.uv_layers]}")
                layer = me.uv_layers[uv_name]
            else:
                layer = next((u for u in me.uv_layers if u.active_render), me.uv_layers.active)
            uv_used = layer.name
            uv = np.empty(nl * 2, np.float64)
            layer.uv.foreach_get("vector", uv)
            uvs = uv.reshape(-1, 2)[tl].reshape(nt, 3, 2)
        cn = None
        try:
            n = np.empty(nl * 3, np.float64)
            me.corner_normals.foreach_get("vector", n)
            N = np.linalg.inv(M[:3, :3]).T
            cn = (n.reshape(-1, 3) @ N.T)[tl].reshape(nt, 3, 3)
        except (AttributeError, RuntimeError):
            pass
        return world, tv.reshape(nt, 3), uvs, cn, uv_used
    finally:
        ev.to_mesh_clear()


def strand_arrays(obj, default_radius=None):
    """Evaluated hair curves as world-space segments (Strands)."""
    dg = bpy.context.evaluated_depsgraph_get()
    ev = obj.evaluated_get(dg)
    c = ev.data
    n = len(c.points)
    if n == 0:
        return None
    pos = np.empty(n * 3, np.float64)
    c.attributes["position"].data.foreach_get("vector", pos)
    off = np.empty(len(c.curves) + 1, np.int64)
    c.curve_offset_data.foreach_get("value", off)
    rad_attr = c.attributes.get("radius")
    if rad_attr is not None:
        rad = np.empty(n, np.float64)
        rad_attr.data.foreach_get("value", rad)
    elif default_radius is not None:
        rad = np.full(n, float(default_radius))
    else:
        raise core.BakeError(f"hair object {obj.name} has no radius attribute; pass --strand-radius")
    M = np.array(ev.matrix_world, np.float64)
    scale = float(np.cbrt(abs(np.linalg.det(M[:3, :3]))))
    world = pos.reshape(-1, 3) @ M[:3, :3].T + M[:3, 3]
    return core.Strands.from_polylines(world, off, rad * scale)


def load_image(path, encoding=None):
    p = Path(path).resolve()
    if not p.is_file():
        raise core.BakeError(f"image {p} not found")
    try:
        img = bpy.data.images.load(str(p), check_existing=False)
    except RuntimeError as e:
        raise core.BakeError(f"Blender cannot read {p}: {e}")
    W, H = img.size
    if W == 0 or H == 0:
        raise core.BakeError(f"Blender read an empty image from {p}")
    px = np.empty(W * H * 4, np.float32)
    img.pixels.foreach_get(px)
    a = px.reshape(H, W, 4)[::-1].copy()          # Blender rows run bottom-up
    is_float = img.is_float
    space = img.colorspace_settings.name
    bpy.data.images.remove(img)
    enc = encoding or ("linear" if is_float else "srgb")
    return a, enc, {"blender_float": is_float, "colorspace": space}


def camera_from_object(name):
    obj = bpy.data.objects.get(name)
    if obj is None or obj.type != "CAMERA":
        raise core.BakeError(f"camera object {name!r} not found")
    c = obj.data
    if c.type != "PERSP":
        raise core.BakeError(f"camera {name} is {c.type}; only perspective cameras are supported")
    sc = bpy.context.scene
    # a stored per-camera resolution wins over the scene's (Blender keeps one per scene)
    W, H = (int(x) for x in obj.get("registration_resolution", [
        sc.render.resolution_x * sc.render.resolution_percentage / 100,
        sc.render.resolution_y * sc.render.resolution_percentage / 100]))
    if abs(sc.render.pixel_aspect_x - sc.render.pixel_aspect_y) > 1e-6:
        raise core.BakeError("non-square scene pixel aspect is not supported")
    return core.Camera(np.array(obj.matrix_world), c.lens, c.sensor_width, c.sensor_height, c.sensor_fit,
                       c.shift_x, c.shift_y, W, H, c.clip_start)


def check_camera(cam, pts):
    """Max pixel difference between core projection and Blender's own."""
    data = bpy.data.cameras.new("_bake_check")
    obj = bpy.data.objects.new("_bake_check", data)
    sc = bpy.context.scene
    sc.collection.objects.link(obj)
    keep = (sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage,
            sc.render.pixel_aspect_x, sc.render.pixel_aspect_y)
    try:
        data.type = "PERSP"
        data.lens, data.sensor_width, data.sensor_height = cam.lens_mm, cam.sensor_width_mm, cam.sensor_height_mm
        data.sensor_fit, data.shift_x, data.shift_y = cam.sensor_fit, cam.shift_x, cam.shift_y
        data.clip_start = cam.clip_start
        obj.matrix_world = Matrix(cam.matrix_world.tolist())
        sc.render.resolution_x, sc.render.resolution_y = cam.width, cam.height
        sc.render.resolution_percentage = 100
        sc.render.pixel_aspect_x = sc.render.pixel_aspect_y = 1.0
        bpy.context.view_layer.update()
        xy, z = cam.project(pts)
        worst = 0.0
        for p, q, d in zip(pts, xy, z):
            if d <= cam.clip_start:
                continue
            ndc = world_to_camera_view(sc, obj, Vector(p))
            bx, by = ndc.x * cam.width, (1 - ndc.y) * cam.height
            worst = max(worst, abs(bx - q[0]), abs(by - q[1]))
        return worst
    finally:
        (sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage,
         sc.render.pixel_aspect_x, sc.render.pixel_aspect_y) = keep
        bpy.data.objects.remove(obj)
        bpy.data.cameras.remove(data)


def to_encoding(img, enc, want_srgb):
    rgb = img[..., :3]
    if enc == "linear" and want_srgb:
        rgb = core.linear_to_srgb(rgb)
    elif enc == "srgb" and not want_srgb:
        rgb = core.srgb_to_linear(rgb)
    elif enc not in ("linear", "srgb"):
        raise core.BakeError(f"image encoding must be srgb or linear, not {enc}")
    return np.concatenate([np.clip(rgb, 0, 1), img[..., 3:]], 2)


def main(argv):
    ap = argparse.ArgumentParser(prog="bake_projection.py", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--object", help="target mesh object (default: the only mesh with a UV map)")
    ap.add_argument("--uv", help="UV map name (default: active render UV map)")
    ap.add_argument("--occluders", nargs="*", default=["auto"],
                    help="auto (render-visible geometry in the view layer), none, or object names")
    ap.add_argument("--strand-radius", type=float,
                    help="radius in scene units for hair curves without a radius attribute")
    ap.add_argument("--mesh-unit-m", type=float,
                    help="metres per scene unit for registration results (default: the result's units)")
    bake_io.add_bake_arguments(ap)
    a = ap.parse_args(argv)
    try:
        outdir = bake_io.prepare_outdir(a.out, a.allow_existing)
        if a.object:
            obj = bpy.data.objects.get(a.object)
            if obj is None:
                raise core.BakeError(f"object {a.object!r} not found")
            if obj.type != "MESH":
                raise core.BakeError(f"object {a.object!r} is {obj.type}, not MESH")
        else:
            cands = [o for o in bpy.data.objects if o.type == "MESH" and o.data.uv_layers]
            if len(cands) != 1:
                raise core.BakeError(f"give --object; meshes with UVs: {[o.name for o in cands]}")
            obj = cands[0]
        world, tris, uvs, cn, uv_used = mesh_arrays(obj, a.uv)
        mesh = core.Mesh(world, tris, uvs, cn)
        log(f"target {obj.name}: {len(world)} vertices, {len(tris)} triangles, UV map {uv_used}; "
            f"peak memory so far {bake_io.peak_memory_mib()} MiB")

        occ_names = []
        if a.occluders == ["auto"]:
            vl = bpy.context.view_layer
            occ_names = [o.name for o in vl.objects if o.type in GEOM_TYPES | STRAND_TYPES
                         and o != obj and not o.hide_render]
        elif a.occluders and a.occluders != ["none"]:
            occ_names = a.occluders
        occ, strands, strand_names = [], [], []
        for n in occ_names:
            o = bpy.data.objects.get(n)
            if o is None or o.type not in GEOM_TYPES | STRAND_TYPES:
                raise core.BakeError(f"occluder {n!r} not found or not geometry")
            if o.type in STRAND_TYPES:
                strands.append(strand_arrays(o, a.strand_radius))
                strand_names.append(n)
                continue
            w, t, _, _, _ = mesh_arrays(o, need_uv=False)
            if len(t):
                occ.append(w[t])
        occ_tris = np.concatenate(occ) if occ else None
        strands = core.Strands.concat(strands)
        log(f"occluders: {[n for n in occ_names if n not in strand_names] or 'none'}; "
            f"strands: {strand_names or 'none'} ({0 if strands is None else len(strands.p0)} segments); "
            f"{0 if occ_tris is None else len(occ_tris)} occluder triangles; "
            f"peak memory so far {bake_io.peak_memory_mib()} MiB")

        specs, info = bake_io.parse_views(a.views, a.image_root, a.mesh_unit_m)
        specs = bake_io.select_views(specs, a.only, a.exclude)
        opts = bake_io.options_from_args(a)
        rng = np.random.default_rng(0)
        sample = world[rng.choice(len(world), min(64, len(world)), replace=False)]
        views, holdouts, checks = [], [], {}
        for s in specs:
            if s.get("camera") is None:
                s["camera"] = camera_from_object(s["camera_object"])
            img, enc, imeta = load_image(s["image"], s.get("encoding"))
            img = to_encoding(img, enc, opts.srgb)
            mask = None
            if s.get("mask"):
                mask, _, _ = load_image(s["mask"], "linear")
            v = bake_io.build_view(s, img, mask, bake_io.parse_key(a.background_key), a.key_tolerance)
            v.meta.update(image=str(s["image"]), image_encoding=enc, **imeta)
            checks[s["name"]] = check_camera(s["camera"], sample)
            v.meta["blender_projection_check_max_px"] = checks[s["name"]]
            (holdouts if s["name"] in a.holdout else views).append(v)
            log(f"view {s['name']}: {img.shape[1]}x{img.shape[0]} {enc}, camera check "
                f"{checks[s['name']]:.2e} px")
        missing = set(a.holdout) - {v.name for v in holdouts}
        if missing:
            raise core.BakeError(f"unknown holdout views {sorted(missing)}")
        log(f"images loaded; peak memory so far {bake_io.peak_memory_mib()} MiB")
        worst = max(checks.values()) if checks else 0
        if worst > 0.05:
            raise core.BakeError(f"camera conversion disagrees with Blender by {worst:.3f} px")
        bake_io.run(mesh, views, holdouts, opts, outdir, occ_tris, a.npz, strands=strands, extra_report={
            "inputs": {"blend": bpy.data.filepath or None, "object": obj.name, "uv_map": uv_used,
                       "occluders": [n for n in occ_names if n not in strand_names],
                       "strand_occluders": strand_names, "views": str(a.views), **info,
                       "frontend": "bake_projection.py (Blender)", "blender": bpy.app.version_string}},
            log=log)
    except core.BakeError as e:
        print(f"error: {e}", file=sys.stderr, flush=True)
        sys.exit(2)


if __name__ == "__main__":
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    main(argv)
