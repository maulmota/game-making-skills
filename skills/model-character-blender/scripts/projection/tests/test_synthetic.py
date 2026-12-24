#!/usr/bin/env python3
"""Synthetic checks for the projection baker (NumPy only, no Blender).

    python test_synthetic.py [--out DIR] [-k SUBSTRING]

Exit 1 when any check fails. Writes example inputs and outputs to DIR.
"""
import argparse
import json
import subprocess
import sys
import time
import traceback
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "scripts"))
import bake_io  # noqa: E402
import fixtures as fx  # noqa: E402
import uvproject_core as core  # noqa: E402

RES = 192
TESTS = []
OUT = None


def test(fn):
    TESTS.append(fn)
    return fn


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def scene(cams=None, occluders=None, **opt):
    mesh = fx.box_mesh()
    tex = fx.box_texture()
    views = fx.ring_views(tex, mesh, cams or fx.default_cams(), occluders)
    return mesh, tex, views, core.Options(resolution=RES, **opt)


def errors(out, tex, region=None):
    gt = fx.gt_at_texels(tex, RES)
    m = out["projected"] if region is None else (out["projected"] & region)
    return np.abs(out["color"] - gt).max(2)[m]


def island_masks(res=RES, inset_texels=0):
    jj, ii = np.mgrid[0:res, 0:res]
    u = (ii + 0.5) / res
    v = 1 - (jj + 0.5) / res
    masks = {}
    for f in fx.ORDER:
        u0, v0, du, dv = fx.island_rect(f)
        e = inset_texels / res
        masks[f] = (u >= u0 + e) & (u <= u0 + du - e) & (v >= v0 + e) & (v <= v0 + dv - e)
    return masks


def lm_texel(name, res=RES):
    u, v = fx.landmark_uv(name)
    return int(u * res), int((1 - v) * res)


# ---------------------------------------------------------------- checks
@test
def clean_recovery():
    mesh, tex, views, o = scene()
    out, rep = core.bake(mesh, views, o)
    e = errors(out, tex)
    frac = rep["texels"]["projected_fraction_of_uv"]
    check(frac > 0.97, f"coverage {frac:.3f}")
    check(np.median(e) < 0.02 and np.percentile(e, 95) < 0.12, f"median {np.median(e):.3f} p95 {np.percentile(e, 95):.3f}")
    check(rep["evidence"]["inferred"] and not rep["evidence"]["measured_albedo"], "label")
    bake_io.write_outputs(out, rep, OUT / "clean", views)
    return f"coverage {frac:.3f}, median err {np.median(e):.4f}, p95 {np.percentile(e, 95):.3f}, " \
           f"mean conf {rep['confidence']['mean_projected']:.2f}"


@test
def asymmetric_landmarks():
    mesh, tex, views, o = scene()
    out, _ = core.bake(mesh, views, o)
    lum = out["color"].mean(2)
    for name in fx.LANDMARKS:
        x, y = lm_texel(name)
        check(out["projected"][y, x] and lum[y, x] < 0.15, f"{name} not dark at its texel ({lum[y, x]:.2f})")
    # the mirrored positions on the opposite faces / mirrored within the face stay light
    for name, (f, s, t) in fx.LANDMARKS.items():
        u0, v0, du, dv = fx.island_rect(f)
        for ms, mt in ((1 - s, t), (s, 1 - t)):
            x, y = int((u0 + ms * du) * RES), int((1 - (v0 + mt * dv)) * RES)
            check(lum[y, x] > 0.3, f"{name}: mirrored position is dark (left/right or up/down flip)")
    opp = {"px": "nx", "ny": "py", "pz": "nz"}
    for name, (f, s, t) in fx.LANDMARKS.items():
        u0, v0, du, dv = fx.island_rect(opp[f])
        x, y = int((u0 + s * du) * RES), int((1 - (v0 + t * dv)) * RES)
        check(lum[y, x] > 0.3, f"{name} leaked to the opposite face")
    return "landmarks on correct face and side; mirror and opposite positions clean"


@test
def back_faces_and_missing_views():
    # Without the back-facing cameras, the +Y face must stay unprojected; it must not take front colours.
    cams = {k: v for k, v in fx.default_cams().items() if k in ("front", "right", "left")}
    mesh, tex, views, o = scene(cams)
    out, rep = core.bake(mesh, views, o)
    isl = island_masks()
    check(out["projected"][isl["py"]].sum() == 0, "back face received colour from front cameras")
    check(out["projected"][isl["ny"]].mean() > 0.95, "front face not covered")
    e = errors(out, tex)
    check(np.percentile(e, 95) < 0.15, f"p95 {np.percentile(e, 95):.3f}")
    return f"back island unprojected; coverage {rep['texels']['projected_fraction_of_uv']:.2f}"


@test
def foreground_occluder():
    # red plane between the front camera and the left half of the front face
    occ = fx.plane((-0.3, -1.2, 0.0), (0, -1, 0), (0, 0, 1), 0.6, 1.6)
    cams = {"front": fx.orbit_camera(0, 0), "front_right": fx.orbit_camera(40, 0)}
    mesh, tex, views, o = scene(cams, occ)
    out_no, _ = core.bake(mesh, views, o)                 # occluder not supplied: red leaks
    out, rep = core.bake(mesh, views, o, occluder_tris=occ)

    def red(c):
        return (c[..., 0] > 0.8) & (c[..., 1] < 0.2) & (c[..., 2] < 0.2)
    leaked = int((red(out_no["color"]) & out_no["projected"]).sum())
    bad = int((red(out["color"]) & out["projected"]).sum())
    check(leaked > 50, f"control: expected leak without occluder ({leaked})")
    check(bad == 0, f"{bad} red texels with occluder supplied")
    e = errors(out, tex, island_masks(inset_texels=2)["ny"])
    check(np.percentile(e, 95) < 0.1, f"front face p95 {np.percentile(e, 95):.3f}")
    check(rep["views"]["front"]["rejected"]["occluded"] > 100, "front view occlusion not counted")
    return f"control leak {leaked} texels, with occluder 0; occluded {rep['views']['front']['rejected']['occluded']}"


@test
def self_occlusion_concave():
    # a block standing in front of the main box: the front camera from the side must not paint the
    # block's colour onto the main face behind it
    main = fx.box_mesh()
    block = fx.box_mesh(size=(0.3, 0.6, 0.6), center=(0.0, -0.8, 0.0), n=3,
                        uv_island=lambda f: (0.0, 0.0, 0.0, 0.0))   # block has degenerate UVs
    mesh = core.Mesh(np.concatenate([main.verts, block.verts]),
                     np.concatenate([main.tris, block.tris + len(main.verts)]),
                     np.concatenate([main.uvs, block.uvs]))
    tex = fx.box_texture()
    tex2 = tex.copy()
    tex2[-4:, :4] = (1.0, 0.0, 1.0)                    # block samples UV (0,0): magenta
    cams = {"obl": fx.orbit_camera(35, 5), "obl2": fx.orbit_camera(-35, 5), "front": fx.orbit_camera(0, 0)}
    views = [core.View(n, c, core.render_reference(mesh, tex2, c)) for n, c in cams.items()]
    o = core.Options(resolution=RES)
    out, rep = core.bake(mesh, views, o)
    c = out["color"]
    mag = (c[..., 0] > 0.8) & (c[..., 1] < 0.25) & (c[..., 2] > 0.8) & out["projected"]
    isl = island_masks()["ny"]
    check(mag[isl].sum() == 0, f"{mag[isl].sum()} block-coloured texels on the face behind it")
    e = errors(out, tex, island_masks(inset_texels=2)["ny"])
    check(np.percentile(e, 95) < 0.12, f"p95 {np.percentile(e, 95):.3f}")
    return f"no block colour on hidden face; occluded {[rep['views'][k]['rejected']['occluded'] for k in cams]}"


@test
def background_wall_behind():
    wall = fx.plane((0, 2.0, 0), (0, -1, 0), (0, 0, 1), 6, 6)
    mesh, tex, views, o = scene({"front": fx.orbit_camera(0, 10), "fr": fx.orbit_camera(45, 20)}, wall)
    out_a, _ = core.bake(mesh, views, o, occluder_tris=wall)
    mesh, tex, views2, o = scene({"front": fx.orbit_camera(0, 10), "fr": fx.orbit_camera(45, 20)})
    out_b, _ = core.bake(mesh, views2, o)
    d = np.abs(out_a["color"] - out_b["color"]).max(2)[out_a["projected"] & out_b["projected"]]
    check(d.max() < 0.02, f"rear wall changed the bake by {d.max():.3f}")
    check(abs(int(out_a["projected"].sum()) - int(out_b["projected"].sum())) < 0.01 * out_a["projected"].sum(),
          "rear wall changed coverage")
    return f"max change {d.max():.4f}"


@test
def strand_occluders():
    # 150 vertical strands (radius 3 mm) just in front of the left half of the front face
    rng = np.random.default_rng(3)
    xs = rng.uniform(-0.42, -0.08, 150)
    ys = -0.5 - rng.uniform(0.01, 0.04, 150)
    r = 0.003
    p0 = np.stack([xs, ys, np.full(150, -0.3)], 1)
    p1 = np.stack([xs, ys, np.full(150, 0.3)], 1)
    ribbons = np.concatenate([fx.plane((p0[i] + p1[i]) / 2, (0, -1, 0), (0, 0, 1), 2 * r, 0.6) for i in range(150)])
    cams = {"front": fx.orbit_camera(0, 8), "fr": fx.orbit_camera(35, 8), "fl": fx.orbit_camera(-35, 8)}
    mesh = fx.box_mesh()
    tex = fx.box_texture()
    views = [core.View(n, c, core.render_reference(mesh, tex, c, ribbons, occluder_color=(0, 0, 0)))
             for n, c in cams.items()]
    o = core.Options(resolution=RES)
    st = core.Strands.from_polylines(np.concatenate([np.stack([p0[i], (p0[i] + p1[i]) / 2, p1[i]]) for i in range(150)]),
                                     np.arange(0, 451, 3), r)
    check(len(st.p0) == 300, f"polyline segments {len(st.p0)}")
    patch = np.zeros((RES, RES), bool)
    u0, v0, du, dv = fx.island_rect("ny")
    jj, ii = np.mgrid[0:RES, 0:RES]
    u, v = (ii + 0.5) / RES, 1 - (jj + 0.5) / RES
    s_, t_ = (u - u0) / du, (v - v0) / dv
    patch = (s_ > 0.1) & (s_ < 0.4) & (t_ > 0.25) & (t_ < 0.75)
    gt = fx.gt_at_texels(tex, RES)
    plain, _ = core.bake(mesh, views, o)
    withs, rep = core.bake(mesh, views, o, strands=st)
    def dark_err(out):
        m = patch & out["projected"]
        return float(np.clip(gt - out["color"], 0, 1).max(2)[m].mean()) if m.any() else 0.0, int(m.sum())
    e0, n0 = dark_err(plain)
    e1, n1 = dark_err(withs)
    check(e1 < 0.4 * e0, f"strand darkening {e0:.3f} -> {e1:.3f}")
    check(rep["views"]["front"]["rejected"]["strands"] > 0, "no strand rejections counted")
    # strands span s 0.04..0.46, t 0.2..0.8 and stand up to 4 cm proud: oblique views see them shifted
    outside = ((s_ > 0.6) | (t_ < 0.1) | (t_ > 0.9)) & island_masks(inset_texels=2)["ny"]
    kept = withs["projected"][outside].mean()
    check(kept > 0.97, f"strands removed coverage away from the patch ({kept:.3f})")
    return f"darkening in patch {e0:.3f} -> {e1:.3f}; patch texels kept {n1}/{n0}; " \
           f"front rejections {rep['views']['front']['rejected']['strands']}"


@test
def alpha_and_mask_rejection():
    mesh, tex, views, o = scene({"front": fx.orbit_camera(0, 10), "front_right": fx.orbit_camera(50, 15)})
    v = views[0]
    img = v.image.copy()
    H, W = img.shape[:2]
    img[:, : W // 2, :3] = (1.0, 0.0, 1.0)
    img[:, : W // 2, 3] = 0.0                         # garbage behind zero alpha
    views[0] = core.View("front", v.camera, img)
    out, rep = core.bake(mesh, views, o)
    c = out["color"]
    mag = (c[..., 0] > 0.7) & (c[..., 1] < 0.3) & (c[..., 2] > 0.7) & out["projected"]
    check(mag.sum() == 0, f"{mag.sum()} magenta texels passed the alpha test")
    # same with a separate exclude mask and opaque garbage
    img2 = v.image.copy()
    img2[:, W // 2:, :3] = (0.0, 1.0, 0.0)
    mask = np.zeros((H, W), np.float32)
    mask[:, W // 2:] = 1.0
    excl = bake_io.mask_from_image(mask, "exclude")
    views[0] = core.View("front", v.camera, img2, excl)
    out2, _ = core.bake(mesh, views, o)
    c = out2["color"]
    grn = (c[..., 1] > 0.8) & (c[..., 0] < 0.3) & (c[..., 2] < 0.3) & out2["projected"]
    check(grn.sum() == 0, f"{grn.sum()} green texels passed the exclude mask")
    # control: without the mask the green appears
    views[0] = core.View("front", v.camera, img2)
    out3, _ = core.bake(mesh, views, o)
    c = out3["color"]
    grn3 = ((c[..., 1] > 0.8) & (c[..., 0] < 0.3) & (c[..., 2] < 0.3) & out3["projected"]).sum()
    check(grn3 > 50, "control without mask shows no garbage")
    return f"alpha and exclude mask reject garbage (control {grn3} texels)"


@test
def backdrop_key_on_oversized_mesh():
    # photos on an opaque grey backdrop; the mesh is 6 % larger than the photographed object,
    # so its silhouette texels see backdrop. A grey patch inside the object must survive the key.
    bg = (0.85, 0.85, 0.85)
    tex = fx.box_texture()
    u0, v0, du, dv = fx.island_rect("ny")
    T = tex.shape[0]
    tex[int((1 - (v0 + 0.6 * dv)) * T):int((1 - (v0 + 0.4 * dv)) * T), int((u0 + 0.4 * du) * T):int((u0 + 0.6 * du) * T)] = bg
    shot = fx.box_mesh()
    big = core.Mesh(shot.verts * 1.06, shot.tris, shot.uvs)
    cams = {"front": fx.orbit_camera(0, 10), "fr": fx.orbit_camera(40, 15), "fl": fx.orbit_camera(-40, 15)}
    imgs = {n: core.render_reference(shot, tex, c, background=bg + (1.0,)) for n, c in cams.items()}
    o = core.Options(resolution=RES)
    plain, _ = core.bake(big, [core.View(n, cams[n], imgs[n]) for n in cams], o)
    keyed = [bake_io.build_view({"name": n, "camera": cams[n]}, imgs[n], background_key="auto") for n in cams]
    out, rep = core.bake(big, keyed, o)

    def greyish(c, m):
        return int(((np.abs(c - 0.85).max(2) < 0.04) & m).sum())
    inner = island_masks(inset_texels=6)["ny"]
    centre = np.zeros((RES, RES), bool)
    jj, ii = np.mgrid[0:RES, 0:RES]
    uu, vv = (ii + 0.5) / RES, 1 - (jj + 0.5) / RES
    centre = (uu > u0 + 0.42 * du) & (uu < u0 + 0.58 * du) & (vv > v0 + 0.42 * dv) & (vv < v0 + 0.58 * dv)
    edge = out["uv_covered"] & ~centre
    g0, g1 = greyish(plain["color"], plain["projected"] & edge), greyish(out["color"], out["projected"] & edge)
    check(g0 > 100 and g1 < 0.1 * g0, f"backdrop texels {g0} -> {g1}")
    check(out["projected"][centre].mean() > 0.95 and greyish(out["color"], centre & out["projected"]) > 0.9 * centre.sum(),
          "interior grey patch was keyed out")
    frac = rep["views"]["front"]["background_rejected_fraction"]
    return f"backdrop-coloured texels {g0} -> {g1}; interior grey patch kept; front backdrop {frac:.2f} of frame"


@test
def uv_island_boundaries():
    mesh, tex, views, o = scene()
    out, _ = core.bake(mesh, views, o)
    full = island_masks()
    inner = island_masks(inset_texels=2)
    ring = np.zeros((RES, RES), bool)
    for f in fx.ORDER:
        ring |= full[f] & ~inner[f]
    e = errors(out, tex, ring)
    check(np.median(e) < 0.03 and np.percentile(e, 95) < 0.15, f"ring median {np.median(e):.3f} p95 "
                                                               f"{np.percentile(e, 95):.3f}")
    # gutter texels take their own island's colour, never a neighbour's base colour
    g = out["gutter"]
    check(g.sum() > 0, "no gutter")
    near = island_masks(inset_texels=-o.padding)
    for f in fx.ORDER:
        m = g & near[f] & ~full[f]
        for f2 in fx.ORDER:
            if f2 != f:
                m &= ~near[f2]
        if m.any():
            col = out["color"][m].mean(0)
            ref = out["color"][inner[f] & out["projected"]].mean(0)
            check(np.abs(col - ref).max() < 0.15, f"gutter of {f} differs from island ({col} vs {ref})")
    # 3D seam continuity: front (ny) right edge meets px left edge
    ux = fx.island_rect("ny")
    up = fx.island_rect("px")
    vs = np.linspace(0.15, 0.85, 12)
    a = [out["color"][int((1 - (ux[1] + t * ux[3])) * RES), int((ux[0] + ux[2]) * RES) - 1] for t in vs]
    b = [out["color"][int((1 - (up[1] + t * up[3])) * RES), int(up[0] * RES) + 1] for t in vs]
    ga = [fx.gt_at_texels(tex, RES)[int((1 - (ux[1] + t * ux[3])) * RES), int((ux[0] + ux[2]) * RES) - 1] for t in vs]
    gb = [fx.gt_at_texels(tex, RES)[int((1 - (up[1] + t * up[3])) * RES), int(up[0] * RES) + 1] for t in vs]
    d = np.abs(np.array(a) - np.array(ga)).max() + np.abs(np.array(b) - np.array(gb)).max()
    check(d < 0.12, f"seam texels off by {d:.3f}")
    return f"ring median {np.median(e):.4f}, gutter {int(g.sum())} texels, seam err {d:.3f}"


@test
def off_screen_rejection():
    # zoomed camera that sees only part of the front face
    cam = fx.orbit_camera(0, 0, dist=2.2, lens=60)
    mesh, tex, views, o = scene({"zoom": cam})
    out, rep = core.bake(mesh, views, o)
    check(rep["views"]["zoom"]["rejected"]["off_screen"] > 0, "nothing off screen")
    geo = core.texel_geometry(mesh, RES)
    xy, z = cam.project(geo["P"])
    inside = (xy[:, 0] > 3) & (xy[:, 0] < cam.width - 3) & (xy[:, 1] > 3) & (xy[:, 1] < cam.height - 3)
    w = out["per_view_weight"]["zoom"][geo["covered"]]
    check(np.all(w[~inside] == 0), "weight outside the frame")
    e = errors(out, tex)
    check(np.percentile(e, 95) < 0.12, f"p95 {np.percentile(e, 95):.3f}")
    return f"off-screen texels {rep['views']['zoom']['rejected']['off_screen']}"


@test
def grazing_rejection_and_falloff():
    cam = fx.orbit_camera(0, 0)                         # edge-on to px and nx faces
    mesh, tex, views, o = scene({"front": cam})
    out, rep = core.bake(mesh, views, o)
    isl = island_masks()
    check(out["projected"][isl["px"]].sum() == 0 and out["projected"][isl["nx"]].sum() == 0,
          "edge-on faces projected")
    # confidence must fall with obliquity
    a = core.bake(mesh, fx.ring_views(tex, mesh, {"v": fx.orbit_camera(0, 0)}), o)[0]["confidence"][isl["ny"]]
    b = core.bake(mesh, fx.ring_views(tex, mesh, {"v": fx.orbit_camera(60, 0)}), o)[0]["confidence"][isl["ny"]]
    check(np.median(b) < 0.6 * np.median(a), f"oblique confidence {np.median(b):.2f} vs frontal {np.median(a):.2f}")
    return f"frontal conf {np.median(a):.2f}, 60 deg {np.median(b):.2f}"


@test
def holdout_reprojection():
    mesh, tex, views, o = scene()
    hold = [v for v in views if v.name == "front_right"]
    rest = [v for v in views if v.name != "front_right"]
    out, rep = core.bake(mesh, rest, o)
    h = bake_io.holdout_check(mesh, hold[0], out, o)
    check(h["pixels_compared"] > 1000 and h["median_abs"] < 0.03, f"holdout {h}")
    # a misregistered holdout (camera rotated 2 deg) must be visibly worse
    M = hold[0].camera.matrix_world.copy()
    a = np.radians(2)
    Rz = np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]])
    M[:3, :3] = Rz @ M[:3, :3]
    M[:3, 3] = Rz @ M[:3, 3]
    c = hold[0].camera
    bad = core.View("bad", core.Camera(M, c.lens_mm, width=c.width, height=c.height), hold[0].image)
    hb = bake_io.holdout_check(mesh, bad, out, o)
    check(hb["mean_abs"] > 1.5 * h["mean_abs"], f"misregistration not detected {hb} vs {h}")
    return f"holdout mean {h['mean_abs']:.4f}; 2-deg misregistered {hb['mean_abs']:.4f}"


@test
def exposure_matching():
    mesh, tex, views, o = scene()
    dark = [core.View(v.name, v.camera, np.concatenate([v.image[..., :3] * (0.6 if v.name in ("front_right", "left") else 1.0),
                                                         v.image[..., 3:]], 2)) for v in views]
    plain, rp = core.bake(mesh, dark, o)
    o2 = core.Options(resolution=RES, match_exposure=True, exposure_reference="front")
    fixed, rf = core.bake(mesh, dark, o2)
    ep, ef = np.mean(errors(plain, tex)), np.mean(errors(fixed, tex))
    check(ef < 0.7 * ep, f"exposure match {ef:.3f} vs {ep:.3f}")
    check(rp["confidence"]["mean_projected"] < rf["confidence"]["mean_projected"], "agreement did not rise")
    return f"mean err {ep:.4f} -> {ef:.4f}; gains {[round(g[0], 2) for g in (rf['views'][k]['exposure_gain'] for k in ('front_right', 'front'))]}"


@test
def registration_error_lowers_agreement():
    mesh, tex, views, o = scene()
    good, rg = core.bake(mesh, views, o)
    v = views[0]
    M = v.camera.matrix_world.copy()
    M[:3, 3] += np.array([0.03, 0.0, 0.02])
    c = v.camera
    views2 = [core.View(v.name, core.Camera(M, c.lens_mm, width=c.width, height=c.height), v.image)] + views[1:]
    bad, rb = core.bake(mesh, views2, o)
    near = np.zeros((RES, RES), bool)
    for name in ("ny_dot", "ny_bar"):
        x, y = lm_texel(name)
        near[max(0, y - 8):y + 9, max(0, x - 8):x + 9] = True
    m = near & good["projected"] & bad["projected"]
    cg, cb = good["confidence"][m].mean(), bad["confidence"][m].mean()
    sg, sb = good["std_linear"][m].mean(), bad["std_linear"][m].mean()
    check(sb > 2 * sg and cb < 0.9 * cg, f"near landmarks: conf {cg:.3f} -> {cb:.3f}, std {sg:.4f} -> {sb:.4f}")
    return f"near landmarks: conf {cg:.3f} -> {cb:.3f}, view std {sg:.4f} -> {sb:.4f}"


@test
def sensor_fit_and_shift():
    # rendered with one convention, baked with identical camera: shift and vertical fit must be honoured
    cams = {"a": fx.orbit_camera(20, 10, lens=40, size=(200, 300), shift_x=0.08, shift_y=-0.05),
            "b": fx.orbit_camera(-60, 20, lens=35, size=(300, 200), sensor_fit="VERTICAL", shift_y=0.1),
            "c": fx.orbit_camera(150, -10, size=(240, 240), sensor_fit="HORIZONTAL", shift_x=-0.1)}
    mesh, tex, views, o = scene(cams)
    out, _ = core.bake(mesh, views, o)
    e = errors(out, tex)
    check(np.percentile(e, 95) < 0.12, f"p95 {np.percentile(e, 95):.3f}")
    # resized image (half size) with the original camera
    v = views[0]
    small = core.box_downsample(v.image, 2)
    out2, _ = core.bake(mesh, [core.View("a", v.camera, small)], o)
    e2 = errors(out2, tex)
    check(np.median(e2) < 0.03, f"resized median {np.median(e2):.3f}")
    return f"p95 {np.percentile(e, 95):.3f}; half-size image median {np.median(e2):.4f}"


@test
def determinism_and_stability():
    mesh, tex, views, o = scene()
    a, _ = core.bake(mesh, views, o)
    b, _ = core.bake(mesh, views, o)
    check(np.array_equal(a["color"], b["color"]) and np.array_equal(a["confidence"], b["confidence"]),
          "not deterministic")
    # sub-pixel camera perturbation changes little
    pv = []
    for v in views:
        M = v.camera.matrix_world.copy()
        M[:3, 3] += 0.002
        c = v.camera
        pv.append(core.View(v.name, core.Camera(M, c.lens_mm, width=c.width, height=c.height), v.image))
    p, _ = core.bake(mesh, pv, o)
    m = a["projected"] & p["projected"]
    d = np.abs(a["color"] - p["color"]).max(2)[m]
    check(np.median(d) < 0.01, f"median change {np.median(d):.4f}")
    return f"bitwise repeatable; 2 mm shift median change {np.median(d):.4f}, p99 {np.percentile(d, 99):.3f}"


@test
def overlap_and_range_warnings():
    mesh = fx.box_mesh()
    uvs = mesh.uvs.copy()
    n = len(uvs) // 6
    uvs[n:2 * n] = uvs[:n]                              # px island stacked on ny island
    uvs[-n:] += 0.9                                     # nz island pushed outside [0,1]
    m2 = core.Mesh(mesh.verts, mesh.tris, uvs)
    tex = fx.box_texture()
    views = fx.ring_views(tex, mesh, {"front": fx.orbit_camera(0, 10)})
    out, rep = core.bake(m2, views, core.Options(resolution=64))
    w = " ".join(rep["warnings"])
    check(rep["texels"]["overlapping_uv_texels"] > 0 and "overlapping" in w, "overlap not reported")
    check(rep["uv_out_of_unit_square"] and "outside [0, 1]" in w, "UV range not reported")
    return rep["warnings"][0][:60] + "..."


@test
def error_cases():
    mesh = fx.box_mesh()
    tex = fx.box_texture(64)
    cam = fx.orbit_camera(0, 10)
    img = core.render_reference(mesh, tex, cam)
    cases = {
        "no views": lambda: core.bake(mesh, [], core.Options()),
        "duplicate names": lambda: core.bake(mesh, [core.View("a", cam, img), core.View("a", cam, img)]),
        "aspect mismatch": lambda: core.bake(mesh, [core.View("a", cam, img[:, :200])], core.Options(resolution=32)),
        "mask size": lambda: core.bake(mesh, [core.View("a", cam, img, np.ones((10, 10)))], core.Options(resolution=32)),
        "degenerate UVs": lambda: core.bake(core.Mesh(mesh.verts, mesh.tris, np.zeros_like(mesh.uvs)),
                                            [core.View("a", cam, img)], core.Options(resolution=32)),
        "mirrored camera": lambda: core.Camera(np.diag([-1.0, 1, 1, 1]), 50),
        "sheared camera": lambda: core.Camera(np.array([[1, 0.5, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1.0]]), 50),
        "bad lens": lambda: core.Camera(np.eye(4), 0),
        "bad sensor fit": lambda: core.Camera(np.eye(4), 50, sensor_fit="DIAGONAL"),
        "no triangles": lambda: core.Mesh(np.zeros((3, 3)), np.zeros((0, 3)), np.zeros((0, 3, 2))),
        "bad index": lambda: core.Mesh(np.zeros((3, 3)), np.array([[0, 1, 5]]), np.zeros((1, 3, 2))),
        "nan vertex": lambda: core.Mesh(np.full((3, 3), np.nan), np.array([[0, 1, 2]]), np.zeros((1, 3, 2))),
        "bad image shape": lambda: core.bake(mesh, [core.View("a", cam, img[..., 0])], core.Options(resolution=32)),
        "resolution": lambda: core.bake(mesh, [core.View("a", cam, img)], core.Options(resolution=4)),
        "bad mask mode": lambda: bake_io.mask_from_image(np.ones((4, 4)), "invert"),
    }
    failed = []
    for name, fn in cases.items():
        try:
            fn()
            failed.append(name)
        except core.BakeError:
            pass
    check(not failed, f"accepted: {failed}")
    # a camera looking away contributes nothing and is reported, not fatal
    away = core.Camera(core.look_at((0, -4, 0), (0, -8, 0)), 50, width=320, height=240)
    out, rep = core.bake(mesh, [core.View("away", away, img), core.View("front", cam, img)], core.Options(resolution=32))
    check(any("away contributed no texels" in w for w in rep["warnings"]), "silent useless view")
    out, rep = core.bake(mesh, [core.View("away", away, img)], core.Options(resolution=32))
    check(rep["texels"]["projected"] == 0 and any("no texel" in w for w in rep["warnings"]), "empty bake not reported")
    return f"{len(cases)} invalid inputs rejected; useless and empty views reported"


@test
def png_roundtrip_stdlib():
    rng = np.random.default_rng(1)
    d = OUT / "png"
    d.mkdir(parents=True, exist_ok=True)
    for C in (1, 3, 4):
        for bits in (8, 16):
            a = rng.random((17, 23, C)).astype(np.float32)
            p = d / f"t{C}_{bits}.png"
            bake_io.write_png(p, a, bits, {"Description": "x"})
            import importlib
            pil = sys.modules.get("PIL")
            sys.modules["PIL"] = None                     # force the stdlib reader
            try:
                b = bake_io.read_png(p)
            finally:
                if pil is None:
                    del sys.modules["PIL"]
                else:
                    sys.modules["PIL"] = pil
            tol = 0.5 / (2 ** bits - 1) + 1e-6
            check(b.shape == a.shape and np.abs(a - b).max() <= tol, f"C{C} {bits}-bit roundtrip")
    try:
        from PIL import Image
        a = (rng.random((31, 29, 4)) * 255).astype(np.uint8)
        p = d / "pil_filters.png"
        Image.fromarray(a, "RGBA").save(p, optimize=True)  # Pillow chooses adaptive filters
        pil_mod = sys.modules["PIL"]
        sys.modules["PIL"] = None
        try:
            b = bake_io.read_png(p)
        finally:
            sys.modules["PIL"] = pil_mod
        check(np.array_equal(np.round(b * 255).astype(np.uint8), a), "stdlib reader vs Pillow-written filters")
        extra = "; stdlib reader decodes Pillow adaptive filters"
    except ImportError:
        extra = "; Pillow absent, filter cross-check skipped"
    return "8/16-bit grey/RGB/RGBA roundtrip" + extra


@test
def cli_end_to_end():
    d = OUT / "cli"
    inp = d / "inputs"
    inp.mkdir(parents=True, exist_ok=True)
    mesh = fx.box_mesh()
    tex = fx.box_texture()
    fx.write_obj(inp / "box.obj", mesh)
    occ = fx.plane((0.25, -1.2, 0.0), (0, -1, 0), (0, 0, 1), 0.4, 1.4)
    occ_mesh = core.Mesh(occ.reshape(-1, 3), np.arange(6).reshape(2, 3), np.zeros((2, 3, 2)))
    fx.write_obj(inp / "occluder.obj", occ_mesh)
    views = {}
    for name, cam in fx.default_cams().items():
        img = core.render_reference(mesh, tex, cam, occ)
        bake_io.write_png(inp / f"{name}.png", img, 8)
        views[name] = {"image": f"{name}.png", "camera": fx.camera_dict(cam), "kind": "render"}
    H, W = 240, 320
    mask = np.ones((H, W), np.float32)
    mask[:40] = 0
    bake_io.write_png(inp / "front_mask.png", mask, 8)
    views["front"]["mask"] = "front_mask.png"
    (inp / "views.json").write_text(json.dumps({"schema": core.SCHEMA, "views": views}, indent=1))
    res_dir = d / "result"
    if res_dir.exists():
        import shutil
        shutil.rmtree(res_dir)
    cmd = [sys.executable, str(HERE.parent / "scripts" / "projection_cli.py"), "--mesh", str(inp / "box.obj"),
           "--occluder", str(inp / "occluder.obj"), "--views", str(inp / "views.json"), "--out", str(res_dir),
           "--resolution", str(RES), "--holdout", "front_right", "--npz"]
    t = time.time()
    r = subprocess.run(cmd, capture_output=True, text=True)
    check(r.returncode == 0, f"cli failed: {r.stderr[-800:]}")
    rep = json.loads((res_dir / "report.json").read_text())
    check(rep["holdout"][0]["median_abs"] < 0.03, f"holdout {rep['holdout']}")
    png = (res_dir / "basecolor_inferred.png").read_bytes()
    check(b"not a measured albedo" in png, "label missing from PNG text")
    col = bake_io.read_png(res_dir / "basecolor_inferred.png")
    red = (col[..., 0] > 0.8) & (col[..., 1] < 0.2) & (col[..., 2] < 0.2) & (col[..., 3] > 0)
    check(red.sum() == 0, f"{red.sum()} occluder texels via CLI")
    # error exits: non-empty output folder, unknown holdout, OBJ without UVs
    r2 = subprocess.run(cmd, capture_output=True, text=True)
    check(r2.returncode == 2 and "not empty" in r2.stderr, "non-empty folder accepted")
    (inp / "nouv.obj").write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
    r3 = subprocess.run(cmd[:2] + ["--mesh", str(inp / "nouv.obj"), "--views", str(inp / "views.json"),
                                   "--out", str(d / "nouv")], capture_output=True, text=True)
    check(r3.returncode == 2 and "texture coordinates" in r3.stderr, "OBJ without UVs accepted")
    bad = dict(json.loads((inp / "views.json").read_text()))
    bad["schema"] = "something/1"
    (inp / "bad.json").write_text(json.dumps(bad))
    r4 = subprocess.run(cmd[:2] + ["--mesh", str(inp / "box.obj"), "--views", str(inp / "bad.json"),
                                   "--out", str(d / "bad")], capture_output=True, text=True)
    check(r4.returncode == 2 and "schema" in r4.stderr, "bad schema accepted")
    return f"{time.time() - t:.1f} s; holdout median {rep['holdout'][0]['median_abs']:.4f}; label in PNG"


@test
def registration_result_input():
    """A multiview-registration result (camera matrix in metres) drives the bake; scene units in cm."""
    d = OUT / "regresult"
    d.mkdir(parents=True, exist_ok=True)
    mesh_m = fx.box_mesh()
    tex = fx.box_texture()
    cam = fx.orbit_camera(20, 10)
    img = core.render_reference(mesh_m, tex, cam)
    bake_io.write_png(d / "front.png", img, 8)
    mw = cam.matrix_world.tolist()
    result = {"schema": "multiview-registration/1-result", "model": {"units": "cm"},
              "views": {"front": {"image": "front.png", "size": [320, 240],
                                  "summary": {"median_fit_px": 2.5}, "flags": [{"code": "poor-fit"}],
                                  "blender": {"matrix_world": mw, "lens": 50.0, "sensor_width": 36.0,
                                              "sensor_fit": "AUTO", "shift_x": 0.0, "shift_y": 0.0,
                                              "resolution": [320, 240]}}}}
    (d / "result.json").write_text(json.dumps(result))
    specs, _ = bake_io.parse_views(d / "result.json")
    s = specs[0]
    check(np.allclose(s["camera"].center, np.array(mw)[:3, 3] * 100), "metres not converted to cm")
    check(s["registration_px"] == 2.5 and s["meta"]["registration_flags"] == ["poor-fit"], "metadata lost")
    mesh_cm = core.Mesh(mesh_m.verts * 100, mesh_m.tris, mesh_m.uvs)
    v = bake_io.build_view(s, bake_io.read_png(s["image"]))
    out, rep = core.bake(mesh_cm, [v], core.Options(resolution=RES))
    ref, _ = core.bake(mesh_m, [core.View("front", cam, v.image, registration_px=2.5)], core.Options(resolution=RES))
    check(np.abs(out["color"] - ref["color"]).max() < 1e-3, "unit scaling changed the bake")
    check(rep["views"]["front"]["feather_px_full_res"] == 5.0, "feather not widened from registration error")
    return "cm scene from metre result matches; feather 2 x registration median"


def main():
    global OUT
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(HERE.parent / "out" / "synthetic"))
    ap.add_argument("-k", default="")
    a = ap.parse_args()
    OUT = Path(a.out)
    OUT.mkdir(parents=True, exist_ok=True)
    results, fails = {}, 0
    for fn in TESTS:
        if a.k not in fn.__name__:
            continue
        t = time.time()
        try:
            msg = fn()
            results[fn.__name__] = {"ok": True, "detail": msg, "s": round(time.time() - t, 2)}
            print(f"PASS {fn.__name__} ({time.time() - t:.1f}s): {msg}", flush=True)
        except Exception as e:
            fails += 1
            results[fn.__name__] = {"ok": False, "detail": f"{type(e).__name__}: {e}"}
            print(f"FAIL {fn.__name__}: {type(e).__name__}: {e}", flush=True)
            traceback.print_exc()
    (OUT / "results.json").write_text(json.dumps(results, indent=1))
    print(f"{len(results) - fails}/{len(results)} passed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
