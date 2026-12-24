"""Known-answer Blender check. Run inside background Blender (factory startup).

    blender -b --factory-startup --disable-autoexec -t 1 --python-exit-code 17 \
        --python tests/blender_synthetic.py -- --out DIR --case CASE [--mode shape_key|copy]

Cases: identity, skewed (rotation, non-uniform scale, translation, parent),
mirrored (negative scale), zero (zero scale: must be refused).
Observations come from Blender's own world_to_camera_view, not from the
script's camera model. Writes DIR/CASE-MODE/check.json and a saved .blend.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import bpy
import numpy as np
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Matrix, Vector

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import blender_landmark_fit as blf  # noqa: E402
import landmark_fit as lf  # noqa: E402
import synth  # noqa: E402


def build(case):
    V, faces = synth.ellipsoid()
    me = bpy.data.meshes.new("TestHead")
    me.from_pydata(V.tolist(), [], faces)
    me.update()
    uv = me.uv_layers.new(name="UVMap")
    rng = np.random.default_rng(3)
    uv.data.foreach_set("uv", rng.random(len(me.loops) * 2).astype(np.float32))
    me.uv_layers.new(name="Second")
    obj = bpy.data.objects.new("TestHead", me)
    bpy.context.scene.collection.objects.link(obj)
    av = synth.anchor_vertices(V)
    # vertex groups
    def group(name, mask, w=1.0):
        g = obj.vertex_groups.new(name=name)
        g.add([int(i) for i in np.nonzero(mask)[0]], w, "REPLACE")
    group("pin_eye_left", np.linalg.norm(V - V[av["eye_left"]], axis=1) < 0.012)
    group("pin_eye_right", np.linalg.norm(V - V[av["eye_right"]], axis=1) < 0.012)
    mouth_c = V[av["nose_tip"]] + np.array([0, 0.004, -0.035])
    group("pin_mouth", np.linalg.norm(V - mouth_c, axis=1) < 0.01)
    group("face", V[:, 1] < 0.02)
    group("unrelated", V[:, 2] > 0.05, 0.37)
    # existing shape keys, one relative to another
    obj.shape_key_add(name="Basis", from_mix=False)
    smile = obj.shape_key_add(name="Smile", from_mix=False)
    co = blf.key_coords(smile, len(V)).astype(float)
    co[V[:, 2] < -0.02] += [0.0, -0.004, 0.002]
    smile.data.foreach_set("co", co.astype(np.float32).ravel())
    blink = obj.shape_key_add(name="Blink", from_mix=False)
    blink.relative_key = smile
    co2 = co.copy()
    co2[V[:, 2] > 0.02] += [0.0, 0.0, -0.003]
    blink.data.foreach_set("co", co2.astype(np.float32).ravel())
    smile.value = 0.0
    if case == "skewed":
        parent = bpy.data.objects.new("Rig", None)
        bpy.context.scene.collection.objects.link(parent)
        parent.matrix_world = Matrix.Translation((0.3, -0.2, 1.4)) @ Matrix.Rotation(0.4, 4, "Z")
        obj.parent = parent
        obj.matrix_parent_inverse = Matrix.Identity(4)
        obj.location = (0.05, 0.0, 0.1)
        obj.rotation_euler = (0.2, -0.15, 0.6)
        obj.scale = (1.3, 0.8, 1.1)
    elif case == "mirrored":
        obj.location = (0.0, 0.0, 1.6)
        obj.scale = (-1.0, 1.0, 1.0)
        obj.rotation_euler = (0.0, 0.0, 0.25)
    elif case == "zero":
        obj.scale = (1.0, 0.0, 1.0)
    bpy.context.view_layer.update()
    return obj, V, av


def cameras(obj, scene):
    scene.render.resolution_x, scene.render.resolution_y = 1000, 1200
    scene.render.resolution_percentage = 100
    M = np.array(obj.matrix_world)
    centre = (M @ np.array([0, 0, 0, 1.0]))[:3]
    # the character faces -Y in its local frame; place cameras in that frame
    names = []
    for k, az in synth.FIVE.items():
        spec = synth.camera(az, 4.0 if k == "front" else -3.0, 1.0, 85.0)
        Ml = np.array(spec["matrix_world"])
        Mw_rot = M[:3, :3] / np.linalg.norm(M[:3, :3], axis=0)
        if np.linalg.det(Mw_rot) < 0:      # keep a proper camera rotation for a mirrored object
            Mw_rot = Mw_rot @ np.diag([-1, 1, 1])
        R = Mw_rot @ Ml[:3, :3]
        if np.linalg.det(R) < 0:
            R[:, 0] *= -1
        loc = centre + Mw_rot @ Ml[:3, 3]
        cam = bpy.data.cameras.new(k)
        cam.lens = 85.0
        if k == "tq_left":
            cam.sensor_fit = "VERTICAL"
            cam.sensor_height = 30.0
            cam.shift_x, cam.shift_y = 0.03, -0.02
        o = bpy.data.objects.new(k, cam)
        scene.collection.objects.link(o)
        mw = Matrix.Identity(4)
        for i in range(3):
            for j in range(3):
                mw[i][j] = R[i, j]
            mw[i][3] = loc[i]
        o.matrix_world = mw
        names.append(k)
    bpy.context.view_layer.update()
    return names


def observe(scene, cam_names, Xw, normals_w, noise, seed=5):
    rng = np.random.default_rng(seed)
    W, H = scene.render.resolution_x, scene.render.resolution_y
    obs = {}
    for k in cam_names:
        co = bpy.data.objects[k]
        C = np.array(co.matrix_world.translation)
        pts = {}
        for a, X in Xw.items():
            to_cam = (C - X) / np.linalg.norm(C - X)
            if normals_w[a] @ to_cam < 0.15:
                continue
            p = world_to_camera_view(scene, co, Vector(X))
            xy = np.array([p.x * W, (1 - p.y) * H]) - 0.5 + rng.normal(0, noise, 2)
            pts[a] = {"xy": xy.tolist(), "sigma_px": max(noise, 0.5)}
        obs[k] = pts
    return obs


def main():
    argv = sys.argv[sys.argv.index("--") + 1:]
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--case", default="identity")
    ap.add_argument("--mode", default="shape_key")
    ap.add_argument("--noise", type=float, default=0.3)
    a = ap.parse_args(argv)
    out = Path(a.out) / f"{a.case}-{a.mode}"
    out.mkdir(parents=True, exist_ok=True)
    scene = bpy.context.scene
    obj, V, av = build(a.case)
    M = np.array(obj.matrix_world)
    A = M[:3, :3]
    checks = []

    def check(name, cond, detail=""):
        checks.append({"check": name, "ok": bool(cond), "detail": detail})
        print(("PASS " if cond else "FAIL ") + name + (f" [{detail}]" if detail else ""))

    spec = {"schema": lf.SCHEMA, "object": obj.name,
            "anchors": {k: {"vertex": i} for k, i in av.items()},
            "pins": {"groups": ["pin_eye_left", "pin_eye_right", "pin_mouth"]},
            "region": {"groups": ["face"]},
            "limits": {"max_shift": 0.006, "radius": 0.03},
            "output": {"mode": a.mode, "name": "LandmarkFit", "value": 1.0}}
    if a.case == "zero":
        cam_names = []
        spec["observations"] = {}
        try:
            blf.run_fit(spec, out, out, None, False)
            check("zero scale refused", False)
        except lf.FitError as e:
            check("zero scale refused", "zero or degenerate scale" in str(e), str(e))
        (out / "check.json").write_text(json.dumps(checks, indent=1), encoding="utf-8")
        sys.exit(0 if all(c["ok"] for c in checks) else 1)

    cam_names = cameras(obj, scene)
    spec["scene_cameras"] = cam_names
    rng = np.random.default_rng(11)
    Vw = V @ A.T + M[:3, 3]
    # true world-space shifts (no shift on the pinned eyes)
    shifts = {k: rng.normal(0, 0.0018, 3) for k in av if not k.startswith("eye")}
    Xw0 = {k: Vw[i] for k, i in av.items()}
    Xt = {k: Xw0[k] + shifts.get(k, np.zeros(3)) for k in av}
    Ninv = np.linalg.inv(A).T
    normals_w = {}
    for k, i in av.items():
        nn = Ninv @ (V[i] / np.linalg.norm(V[i]))
        normals_w[k] = nn / np.linalg.norm(nn) * (1 if np.linalg.det(A) > 0 else 1)
    spec["observations"] = observe(scene, cam_names, Xt, normals_w, a.noise)
    spec["observations"]["front"]["chin"]["use"] = "holdout"
    # a held-out observation of the chin is kept from the fit
    smile_before = blf.key_coords(obj.data.shape_keys.key_blocks["Smile"], len(V)).copy()
    (out / "spec.json").write_text(json.dumps(spec, indent=1), encoding="utf-8")
    blend = out / f"{a.case}-{a.mode}.blend"
    if blend.exists():
        blend.unlink()
    rep = blf.run_fit(spec, out, out, str(blend), False)

    check("no preservation problems", not rep["output"]["preservation_problems"],
          str(rep["output"]["preservation_problems"]))
    target = bpy.data.objects[rep["output"]["object"]]
    me = target.data
    n = len(me.vertices)
    if a.mode == "shape_key":
        new = blf.key_coords(me.shape_keys.key_blocks["LandmarkFit"], n).astype(float)
        Lafter = new
        base = blf.basis_coords(me)
        check("source basis untouched", np.allclose(base, V, atol=1e-6))
        check("existing keys untouched",
              np.array_equal(blf.key_coords(me.shape_keys.key_blocks["Smile"], n), smile_before))
    else:
        Lafter = blf.basis_coords(me)
        check("source object untouched", np.allclose(blf.basis_coords(obj.data), V, atol=1e-6))
        sm = blf.key_coords(me.shape_keys.key_blocks["Smile"], n) - blf.basis_coords(me)
        check("copy keeps key offsets", np.abs(sm - (smile_before - V)).max() < 1e-6,
              f"{np.abs(sm - (smile_before - V)).max():.2e}")
        check("copy keeps vertex order and count", n == len(V))
    Wafter = Lafter @ A.T + M[:3, 3]
    moved = list(shifts)
    eb = np.median([np.linalg.norm(Xw0[k] - Xt[k]) for k in moved])
    ea = np.median([np.linalg.norm(Wafter[av[k]] - Xt[k]) for k in moved])
    st = {k: rep["anchors"][k]["status"] for k in av}
    check("world-space anchor error falls", ea < 0.35 * eb, f"median {eb*1e3:.2f} -> {ea*1e3:.2f} mm; {st}")
    pinned = np.zeros(n, bool)
    for g in ("pin_eye_left", "pin_eye_right", "pin_mouth"):
        pinned |= blf.group_weights(obj, g, n) > 0
    check("pinned eyes and mouth do not move", np.abs(Lafter[pinned] - V[pinned]).max() < 1e-7)
    outside = blf.group_weights(obj, "face", n) == 0
    check("outside the region nothing moves", np.abs(Lafter[outside] - V[outside]).max() < 1e-7)
    ho = rep["anchors"]["chin"]["holdout_px"]
    check("holdout reported, not fitted", len(ho) == 1 and "front" not in rep["anchors"]["chin"]["views"], str(ho))
    if a.case == "mirrored":
        check("mirror warning given", any("mirrored" in w for w in rep["warnings"]))
    if a.case == "skewed":
        check("non-uniform scale warning given", any("non-uniform" in w for w in rep["warnings"]))
    # Blender's projection versus the script's camera model
    worst = 0.0
    W, H = scene.render.resolution_x, scene.render.resolution_y
    for k in cam_names:
        co = bpy.data.objects[k]
        cam = lf.Camera.from_blender(k, blf.camera_spec(co, scene))
        for X in list(Xw0.values()):
            p = world_to_camera_view(scene, co, Vector(X))
            uv = cam.project(X)[0]
            worst = max(worst, float(np.abs(uv - [p.x * W, (1 - p.y) * H]).max()))
    check("camera model matches Blender within 1e-3 px", worst < 1e-3, f"{worst:.2e} px")
    check("saved", blend.exists())
    (out / "check.json").write_text(json.dumps(checks, indent=1), encoding="utf-8")
    sys.exit(0 if all(c["ok"] for c in checks) else 1)


if __name__ == "__main__":
    main()
