"""Blender-side checks for bake_projection.py (run in background Blender).

    blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 \
        --python blender_selftest.py -- --out DIR

1. Builds the synthetic UV box, a foreground occluder plane and a
   render-disabled decoy in a new scene.
2. Renders three input views with Cycles on the CPU (small, 16 samples,
   emission-only material of the ground-truth texture, transparent film):
   an image source that is independent of the baker's own projection code.
3. Bakes them through bake_projection.py using scene camera objects (one
   with lens shift and VERTICAL sensor fit) and a views-file camera, and
   compares with the ground truth.
4. Checks that the NumPy core gives the same draft from Blender's arrays.
5. Renders hair curves with Cycles in front of the box and checks that the
   automatic strand occluders keep their colour off the surface.
6. Checks error exits (no UV map, orthographic camera, missing image,
   unknown object).
Exit 1 when a check fails.
"""
import json
import sys
import time
import traceback
from pathlib import Path

import bpy
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "scripts"))
import bake_io  # noqa: E402
import bake_projection as bp  # noqa: E402
import fixtures as fx  # noqa: E402
import uvproject_core as core  # noqa: E402

RES = 192
results = {}


def check(name, cond, detail):
    results[name] = {"ok": bool(cond), "detail": detail}
    print(("PASS " if cond else "FAIL ") + name + ": " + detail, flush=True)


def make_mesh_object(name, mesh, with_uv=True):
    me = bpy.data.meshes.new(name)
    me.from_pydata(mesh.verts.tolist(), [], mesh.tris.tolist())
    if with_uv:
        uv = me.uv_layers.new(name="UVMap")
        uv.uv.foreach_set("vector", mesh.uvs.reshape(-1).astype(np.float32))
    me.update()
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    return ob


def emission_material(name, image=None, color=None):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    for n in list(nt.nodes):
        nt.nodes.remove(n)
    outn = nt.nodes.new("ShaderNodeOutputMaterial")
    em = nt.nodes.new("ShaderNodeEmission")
    nt.links.new(em.outputs[0], outn.inputs["Surface"])
    if image is not None:
        tx = nt.nodes.new("ShaderNodeTexImage")
        tx.image = image
        tx.interpolation = "Closest"
        uvn = nt.nodes.new("ShaderNodeUVMap")
        uvn.uv_map = "UVMap"
        nt.links.new(uvn.outputs[0], tx.inputs[0])
        nt.links.new(tx.outputs[0], em.inputs["Color"])
    else:
        em.inputs["Color"].default_value = color
    return mat


def add_camera(name, cam):
    data = bpy.data.cameras.new(name)
    data.lens, data.sensor_width, data.sensor_height = cam.lens_mm, cam.sensor_width_mm, cam.sensor_height_mm
    data.sensor_fit, data.shift_x, data.shift_y = cam.sensor_fit, cam.shift_x, cam.shift_y
    data.clip_start, data.clip_end = 0.01, 100
    ob = bpy.data.objects.new(name, data)
    bpy.context.scene.collection.objects.link(ob)
    from mathutils import Matrix
    ob.matrix_world = Matrix(cam.matrix_world.tolist())
    ob["registration_resolution"] = [cam.width, cam.height]
    return ob


def render(cam_obj, cam, path):
    sc = bpy.context.scene
    sc.camera = cam_obj
    sc.render.resolution_x, sc.render.resolution_y = cam.width, cam.height
    sc.render.resolution_percentage = 100
    sc.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)


def run_bake(args):
    try:
        bp.main(args)
        return 0
    except SystemExit as e:
        return e.code


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    out = Path(argv[argv.index("--out") + 1]) if "--out" in argv else HERE.parent / "out" / "blender"
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    sc.cycles.device = "CPU"
    sc.cycles.samples = 16
    sc.cycles.use_denoising = False
    sc.cycles.use_adaptive_sampling = False
    sc.cycles.filter_width = 0.5
    sc.render.film_transparent = True
    sc.render.threads_mode = "FIXED"
    sc.render.threads = 2
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGBA"
    sc.render.image_settings.color_depth = "8"
    sc.view_settings.view_transform = "Standard"
    sc.view_settings.look = "None"
    sc.view_settings.exposure = 0
    sc.view_settings.gamma = 1

    mesh = fx.box_mesh()
    tex = fx.box_texture(512)
    tex_path = out / "ground_truth_texture.png"
    bake_io.write_png(tex_path, tex, 8)
    img = bpy.data.images.load(str(tex_path))
    box = make_mesh_object("Box", mesh)
    box.data.materials.append(emission_material("BoxMat", image=img))
    occ_tris = fx.plane((-0.3, -1.2, 0.0), (0, -1, 0), (0, 0, 1), 0.5, 1.4)
    occ_mesh = core.Mesh(occ_tris.reshape(-1, 3), np.arange(6).reshape(2, 3), np.zeros((2, 3, 2)))
    occ = make_mesh_object("Occluder", occ_mesh, with_uv=False)
    occ.data.materials.append(emission_material("Red", color=(1, 0, 0, 1)))
    decoy_tris = fx.plane((0.0, -1.5, 0.0), (0, -1, 0), (0, 0, 1), 3, 3)
    decoy = make_mesh_object("RenderHiddenDecoy",
                             core.Mesh(decoy_tris.reshape(-1, 3), np.arange(6).reshape(2, 3), np.zeros((2, 3, 2))),
                             with_uv=False)
    decoy.hide_render = True                 # must not count as an occluder with --occluders auto

    cams = {"front": fx.orbit_camera(0, 12),
            "right_shift": fx.orbit_camera(70, 15, size=(240, 320), lens=45, shift_x=0.05, shift_y=-0.04),
            "left_vertical": fx.orbit_camera(-70, 20, size=(320, 240), lens=40, sensor_fit="VERTICAL",
                                             shift_y=0.06),
            "top": fx.orbit_camera(20, 65)}
    objs = {k: add_camera("Cam_" + k, c) for k, c in cams.items()}
    t_r = time.time()
    for k, c in cams.items():
        render(objs[k], c, out / f"render_{k}.png")
    t_render = time.time() - t_r

    # 1. Cycles vs the core reference renderer: same pixels where both see the box
    agree = {}
    for k, c in cams.items():
        cy = bake_io.read_png(out / f"render_{k}.png")
        ref = core.render_reference(mesh, tex, c, occ_tris, occluder_color=(1, 0, 0))
        both = (cy[..., 3] > 0.99) & (ref[..., 3] > 0.99)
        d = np.abs(cy[..., :3] - ref[..., :3]).max(2)[both]
        agree[k] = float((d < 0.06).mean())
    check("cycles_matches_core_projection", min(agree.values()) > 0.9,
          f"fraction of pixels within 0.06: {json.dumps({k: round(v, 3) for k, v in agree.items()})}")

    # 2. bake through the Blender front end from Cycles renders
    views = {k: {"image": f"render_{k}.png", "camera_object": "Cam_" + k, "kind": "render"} for k in cams}
    views["front"] = {"image": "render_front.png", "camera": fx.camera_dict(cams["front"]), "kind": "render"}
    (out / "views.json").write_text(json.dumps({"schema": core.SCHEMA, "views": views}, indent=1))
    res_dir = out / "bake"
    if res_dir.exists():
        import shutil
        shutil.rmtree(res_dir)
    code = run_bake(["--object", "Box", "--views", str(out / "views.json"), "--out", str(res_dir),
                     "--resolution", str(RES), "--npz"])
    rep = json.loads((res_dir / "report.json").read_text()) if code == 0 else {}
    check("bake_exit", code == 0, f"exit {code}")
    if code == 0:
        check("occluders_auto", rep["inputs"]["occluders"] == ["Occluder"], f"{rep['inputs']['occluders']}")
        cc = {k: v["blender_projection_check_max_px"] for k, v in rep["views"].items()}
        check("camera_conversion", max(cc.values()) < 1e-3, f"max px vs world_to_camera_view {max(cc.values()):.2e}")
        arr = np.load(res_dir / "maps.npz")
        col = bake_io.read_png(res_dir / "basecolor_inferred.png")[..., :3]
        gt = fx.gt_at_texels(tex, RES)
        pj = arr["projected"]
        e = np.abs(col - gt).max(2)[pj]
        red = ((col[..., 0] > 0.8) & (col[..., 1] < 0.2) & (col[..., 2] < 0.2) & pj).sum()
        check("bake_vs_ground_truth", np.median(e) < 0.02 and np.percentile(e, 95) < 0.12 and red == 0,
              f"median {np.median(e):.4f}, p95 {np.percentile(e, 95):.3f}, red texels {red}, "
              f"coverage {rep['texels']['projected_fraction_of_uv']:.3f}")
        # 3. parity with the core on Blender's arrays and on the fixture arrays
        w, t, uvs, cn, _ = bp.mesh_arrays(box)
        m2 = core.Mesh(w, t, uvs, cn)
        vs = []
        for k, c in cams.items():
            im, enc, _ = bp.load_image(out / f"render_{k}.png")
            vs.append(core.View(k, c, im, kind="render"))
        o = core.Options(resolution=RES)
        direct, _ = core.bake(m2, vs, o, occ_tris)
        d = np.abs(direct["color"] - col).max()
        check("blender_matches_core", d <= 1.0 / 255 + 1e-6, f"max diff {d:.5f}")
        # 8-bit PNG pixels from Blender are the stored sRGB values
        bpng = bake_io.read_png(out / "render_front.png")
        bim, _, _ = bp.load_image(out / "render_front.png")
        check("image_loader_encoding", np.abs(bpng - bim).max() < 1e-6, f"max diff {np.abs(bpng - bim).max():.2e}")

    # 4. hair curves rendered by Cycles, removed by automatic strand occluders
    rng = np.random.default_rng(3)
    N = 150
    xs, ys = rng.uniform(-0.42, -0.08, N), -0.5 - rng.uniform(0.01, 0.04, N)
    pts = np.stack([np.repeat(xs, 3), np.repeat(ys, 3), np.tile([-0.3, 0.0, 0.3], N)], 1)
    hc = bpy.data.hair_curves.new("Hair")
    hc.add_curves([3] * N)
    hc.position_data.foreach_set("vector", pts.reshape(-1).astype(np.float32))
    rad = hc.attributes.get("radius") or hc.attributes.new("radius", "FLOAT", "POINT")
    rad.data.foreach_set("value", np.full(3 * N, 0.003, np.float32))
    hair = bpy.data.objects.new("Hair", hc)
    sc.collection.objects.link(hair)
    hc.materials.append(emission_material("Black", color=(0, 0, 0, 1)))
    st = bp.strand_arrays(hair)
    check("hair_strand_arrays", st is not None and len(st.p0) == 2 * N and np.allclose(st.radius, 0.003),
          f"{0 if st is None else len(st.p0)} segments")
    hcams = {"hf": fx.orbit_camera(0, 8), "hr": fx.orbit_camera(35, 8), "hl": fx.orbit_camera(-35, 8)}
    hviews = {}
    for k, c in hcams.items():
        ob = add_camera("Cam_" + k, c)
        render(ob, c, out / f"render_{k}.png")
        hviews[k] = {"image": f"render_{k}.png", "camera_object": "Cam_" + k, "kind": "render"}
    (out / "views_hair.json").write_text(json.dumps({"schema": core.SCHEMA, "views": hviews}, indent=1))
    gt = fx.gt_at_texels(tex, RES)
    u0, v0, du, dv = fx.island_rect("ny")
    jj, ii = np.mgrid[0:RES, 0:RES]
    s_, t_ = ((ii + 0.5) / RES - u0) / du, (1 - (jj + 0.5) / RES - v0) / dv
    patch = (s_ > 0.1) & (s_ < 0.4) & (t_ > 0.25) & (t_ < 0.75)
    dark = {}
    for tag, occ_args in (("no_hair", ["--occluders", "Occluder"]), ("auto", [])):
        d = out / f"bake_hair_{tag}"
        if d.exists():
            import shutil
            shutil.rmtree(d)
        code = run_bake(["--object", "Box", "--views", str(out / "views_hair.json"), "--out", str(d),
                         "--resolution", str(RES)] + occ_args)
        c = bake_io.read_png(d / "basecolor_inferred.png")
        r = json.loads((d / "report.json").read_text())
        m = patch & (c[..., 3] > 0)
        dark[tag] = (code, float(np.clip(gt - c[..., :3], 0, 1).max(2)[m].mean()) if m.any() else 0.0,
                     r["inputs"]["strand_occluders"])
    check("hair_occluders_auto", dark["auto"][2] == ["Hair"] and dark["no_hair"][0] == 0 and dark["auto"][0] == 0
          and dark["auto"][1] < 0.4 * dark["no_hair"][1],
          f"patch darkening without hair occluders {dark['no_hair'][1]:.3f}, with {dark['auto'][1]:.3f}")
    bpy.data.objects.remove(hair)

    # 5. error exits
    errs = {}
    nouv = make_mesh_object("NoUV", fx.box_mesh(n=1), with_uv=False)
    errs["no_uv"] = run_bake(["--object", "NoUV", "--views", str(out / "views.json"), "--out", str(out / "e1")])
    errs["unknown_object"] = run_bake(["--object", "Nope", "--views", str(out / "views.json"), "--out", str(out / "e2")])
    objs["front"].data.type = "ORTHO"
    v2 = {"schema": core.SCHEMA, "views": {"o": {"image": "render_front.png", "camera_object": "Cam_front"}}}
    (out / "views_ortho.json").write_text(json.dumps(v2))
    errs["ortho_camera"] = run_bake(["--object", "Box", "--views", str(out / "views_ortho.json"), "--out", str(out / "e3")])
    objs["front"].data.type = "PERSP"
    v3 = {"schema": core.SCHEMA, "views": {"m": {"image": "missing.png", "camera_object": "Cam_front"}}}
    (out / "views_missing.json").write_text(json.dumps(v3))
    errs["missing_image"] = run_bake(["--object", "Box", "--views", str(out / "views_missing.json"), "--out", str(out / "e4")])
    errs["bad_uv_name"] = run_bake(["--object", "Box", "--uv", "Other", "--views", str(out / "views.json"), "--out", str(out / "e5")])
    check("error_exits", all(c == 2 for c in errs.values()), json.dumps(errs))
    bpy.data.objects.remove(nouv)

    summary = {"results": results, "render_seconds": round(t_render, 1), "total_seconds": round(time.time() - t0, 1),
               "blender": bpy.app.version_string}
    (out / "selftest.json").write_text(json.dumps(summary, indent=1))
    fails = [k for k, v in results.items() if not v["ok"]]
    print(f"{len(results) - len(fails)}/{len(results)} passed; render {t_render:.1f}s, total {time.time() - t0:.1f}s")
    return 1 if fails else 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception:
        traceback.print_exc()
        code = 1
    sys.exit(code)
