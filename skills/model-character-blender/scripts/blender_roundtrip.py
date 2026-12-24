"""Numeric Blender camera round trip on a tiny synthetic scene. No rendering.

  blender -b -t 1 --factory-startup --disable-autoexec --python-exit-code 17 \
      --python blender_roundtrip.py -- --out out/roundtrip

1. Build a small irregular mesh with a non-identity object transform.
2. Make three ground-truth Blender cameras natively (landscape, portrait and
   square frames; different lenses, sensor widths, shifts, roll and elevation).
3. Project the evaluated world vertices with Blender's world_to_camera_view
   into pixels and write a registration case (one view uses integer pixel
   centres, the others continuous pixels).
4. Solve with register_views.py inside Blender's Python, create the fitted
   cameras with blender_cameras.py and compare them with the originals:
   pose, lens, shift, and pixel agreement for fitted and held-out vertices.
5. Save, reopen and verify the saved camera objects again.
Exit code 1 when a tolerance fails.
"""
import json
import math
import sys
from pathlib import Path
from types import SimpleNamespace

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Euler, Matrix, Vector

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import register_views as rv  # noqa: E402
import blender_cameras as bc  # noqa: E402


def argv():
    import argparse
    a = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(HERE / "out" / "roundtrip"))
    ap.add_argument("--noise-px", type=float, default=0.0)
    return ap.parse_args(a)


def clear():
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o, do_unlink=True)


def probe_mesh():
    # 18 vertices spread through a 0.6 x 0.5 x 0.9 m volume, not symmetric
    verts = [(-.25, -.2, 0), (.28, -.18, .05), (.3, .22, -.02), (-.22, .25, .08), (0, -.3, .45), (.05, .27, .5),
             (-.3, .02, .55), (.31, -.05, .4), (0, 0, .9), (-.12, -.2, .8), (.15, -.15, .75), (.1, .2, .82),
             (-.18, .12, .3), (.2, .05, .2), (-.05, -.28, .2), (.08, .3, .15), (.22, -.24, .62), (-.27, -.1, .7)]
    me = bpy.data.meshes.new("Probe")
    me.from_pydata(verts, [], [])
    obj = bpy.data.objects.new("Probe", me)
    bpy.context.scene.collection.objects.link(obj)
    obj.location = (0.4, -0.3, 0.2)
    obj.rotation_euler = Euler((math.radians(4), math.radians(-6), math.radians(25)), "XYZ")
    obj.scale = (1.1, 0.95, 1.05)
    bpy.context.view_layer.update()
    return obj


def truth_camera(name, loc, look, roll_deg, lens, sensor, shift):
    data = bpy.data.cameras.new(name)
    data.lens, data.sensor_width, data.sensor_fit = lens, sensor, "AUTO"
    data.shift_x, data.shift_y = shift
    obj = bpy.data.objects.new(name, data)
    bpy.context.scene.collection.objects.link(obj)
    d = Vector(look) - Vector(loc)
    q = d.to_track_quat("-Z", "Y")
    q = q @ Euler((0, 0, math.radians(roll_deg))).to_quaternion()
    obj.matrix_world = Matrix.Translation(loc) @ q.to_matrix().to_4x4()
    bpy.context.view_layer.update()
    return obj


def main():
    a = argv()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    clear()
    scene = bpy.context.scene
    probe = probe_mesh()
    world = [probe.matrix_world @ v.co for v in probe.data.vertices]
    names = [f"p{i:02d}" for i in range(len(world))]
    centre = sum(world, Vector()) / len(world)
    specs = {
        "landscape": dict(loc=centre + Vector((0.6, -2.6, 0.5)), roll=3.0, lens=35.0, sensor=36.0,
                          shift=(0.06, -0.03), size=(640, 480), conv="continuous"),
        "portrait": dict(loc=centre + Vector((-2.2, -1.2, -0.3)), roll=-6.0, lens=50.0, sensor=23.5,
                         shift=(-0.025, 0.045), size=(480, 640), conv="index"),
        "square_high": dict(loc=centre + Vector((1.9, 1.4, 2.0)), roll=0.0, lens=28.0, sensor=36.0,
                            shift=(0.0, 0.02), size=(512, 512), conv="continuous"),
    }
    import random
    rnd = random.Random(7)
    case = {"schema": rv.SCHEMA, "model": {"units": "m", "up": "+Z", "forward": "-Y", "left": "+X",
                                           "landmarks": {n: list(p) for n, p in zip(names, world)}},
            "views": {}}
    truth = {}
    for vn, s in specs.items():
        cam = truth_camera("Truth_" + vn, s["loc"], centre + Vector((0.03, -0.02, 0.05)), s["roll"], s["lens"],
                           s["sensor"], s["shift"])
        W, H = s["size"]
        bc.set_resolution(scene, s["size"])
        off = 0.5 if s["conv"] == "index" else 0.0
        pts = {}
        for i, (n, co) in enumerate(zip(names, world)):
            u, v, z = world_to_camera_view(scene, cam, co)
            xy = [u * W - off + rnd.gauss(0, a.noise_px), (1 - v) * H - off + rnd.gauss(0, a.noise_px)]
            pts[n] = {"xy": xy, "sigma_px": 0.5, "use": "holdout" if i % 6 == 5 else "fit"}
        rel = s["loc"] - centre
        az = math.degrees(math.atan2(-rel.x, -rel.y))  # 0 = front (-Y), + toward the subject's right (-X)
        el = math.degrees(math.atan2(rel.z, math.hypot(rel.x, rel.y)))
        case["views"][vn] = {"size": [W, H], "pixel_convention": s["conv"], "sensor_width_mm": s["sensor"],
                             "points": pts,
                             "prior": {  # bounds only: no Gaussian pull, so exact data must give the exact camera
                                 "azimuth_deg": {"mean": round(az + 7.0), "sigma": None, "min": round(az) - 40,
                                                 "max": round(az) + 40},
                                 "elevation_deg": {"mean": 0, "sigma": None, "min": -70, "max": 70},
                                 "roll_deg": {"mean": 0, "sigma": None, "min": -30, "max": 30},
                                 "focal_mm": {"min": 15, "max": 200},
                                 "shift_x": {"mean": 0, "sigma": None, "min": -0.3, "max": 0.3},
                                 "shift_y": {"mean": 0, "sigma": None, "min": -0.3, "max": 0.3}}}
        truth[vn] = cam
    case_path = out / "case_roundtrip.json"
    case_path.write_text(json.dumps(case, indent=1), "utf8")
    opts = SimpleNamespace(robust="none", robust_scale=2.0, warn_px=1.0, outlier_sigma=3.0, loo_ratio=2.0,
                           loo=True, side_test=False, cluster_radius=0.45, lens_rel=0.15)
    res = rv.register(case, opts)
    res["case"] = str(case_path)
    res_path = out / "result_roundtrip.json"
    res_path.write_text(json.dumps(res, indent=1), "utf8")
    print(rv.text_report(res))

    tol = {"px": 0.01 + 4 * a.noise_px, "deg": 0.05 + 0.5 * a.noise_px, "lens_rel": 0.002 + 0.03 * a.noise_px,
           "shift": 0.001 + 0.01 * a.noise_px, "loc_rel": 0.002 + 0.03 * a.noise_px}
    report, ok = {"blender": bpy.app.version_string, "noise_px": a.noise_px, "tolerances": tol, "views": {}}, True
    for vn, s in specs.items():
        view = res["views"][vn]
        fitted = bc.make_camera(scene, "Reg_" + vn, view["blender"], view)
        t = truth[vn]
        off = 0.5 if s["conv"] == "index" else 0.0
        px_fit, _ = bc.blender_pixels(scene, fitted, world, s["size"], off)
        obs = [case["views"][vn]["points"][n]["xy"] for n in names]
        err = [math.hypot(p[0] - o[0], p[1] - o[1]) for p, o in zip(px_fit, obs)]
        hold = [e for e, n in zip(err, names) if case["views"][vn]["points"][n]["use"] == "holdout"]
        Rt, Rf = t.matrix_world.to_3x3().normalized(), fitted.matrix_world.to_3x3().normalized()
        # angle from the chord between rotation matrices (stable near zero)
        chord = math.sqrt(sum((Rt[i][j] - Rf[i][j]) ** 2 for i in range(3) for j in range(3)))
        dR = 2 * math.asin(min(1.0, chord / (2 * math.sqrt(2))))
        d = {
            "lens_truth": t.data.lens, "lens_fit": fitted.data.lens,
            "shift_truth": [t.data.shift_x, t.data.shift_y], "shift_fit": [fitted.data.shift_x, fitted.data.shift_y],
            "location_error_m": (t.matrix_world.translation - fitted.matrix_world.translation).length,
            "rotation_error_deg": math.degrees(dR),
            "max_px_fit_points": max(e for e, n in zip(err, names)
                                     if case["views"][vn]["points"][n]["use"] == "fit"),
            "max_px_holdout_points": max(hold),
            "solver_median_fit_px": view["summary"]["median_fit_px"],
            "solver_median_loo_px": view["summary"]["median_loo_px"],
            "flags": [f["code"] for f in view["flags"]],
        }
        dist = (t.matrix_world.translation - centre).length
        if a.noise_px == 0:
            checks = {
                "pixels": d["max_px_fit_points"] < tol["px"] and d["max_px_holdout_points"] < tol["px"],
                "rotation": d["rotation_error_deg"] < tol["deg"],
                "lens": abs(d["lens_fit"] / d["lens_truth"] - 1) < tol["lens_rel"],
                "shift": max(abs(x - y) for x, y in zip(d["shift_truth"], d["shift_fit"])) < tol["shift"],
                "location": d["location_error_m"] < tol["loc_rel"] * dist,
            }
        else:
            # With noise, shift trades against rotation and focal against distance.
            # Judge the pose against the solver's own uncertainty, the pixels absolutely.
            sd = {k: v["posterior"] for k, v in view["std"].items()}
            rot_sd = math.sqrt(sum(sd.get(k, 0) ** 2 for k in ("azimuth_deg", "elevation_deg", "roll_deg")))
            d["reported_std"] = sd
            checks = {
                "pixels": d["max_px_fit_points"] < tol["px"] and d["max_px_holdout_points"] < tol["px"],
                "rotation_within_4sd": d["rotation_error_deg"] < 4 * rot_sd + 0.05,
                "lens_within_4sd": abs(d["lens_fit"] - d["lens_truth"]) < 4 * sd.get("focal_mm", 0) + 0.01,
                "distance_within_4sd": d["location_error_m"] < 4 * math.sqrt(
                    sd.get("distance", 0) ** 2 + sd.get("target_x", 0) ** 2 + sd.get("target_y", 0) ** 2) + 1e-3,
            }
        d["checks"] = checks
        ok &= all(checks.values())
        report["views"][vn] = d
        print(f"{vn}: lens {d['lens_fit']:.4f}/{d['lens_truth']:.1f} shift {d['shift_fit'][0]:+.5f},{d['shift_fit'][1]:+.5f}"
              f" rot err {d['rotation_error_deg']:.2e} deg loc err {1000 * d['location_error_m']:.3f}mm"
              f" max px fit {d['max_px_fit_points']:.2e} holdout {d['max_px_holdout_points']:.2e} {checks}")
    vr, worst = bc.verify(scene, res, list(specs), "Reg_", lambda vn: 0.5 if specs[vn]["conv"] == "index" else 0.0)
    report["export_vs_solver_max_px"] = worst
    blend = out / "roundtrip.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(blend), check_existing=False)
    bpy.ops.wm.open_mainfile(filepath=str(blend), load_ui=False)
    vr2, worst2 = bc.verify(bpy.context.scene, res, list(specs), "Reg_",
                            lambda vn: 0.5 if specs[vn]["conv"] == "index" else 0.0)
    report["reopened_export_vs_solver_max_px"] = worst2
    ok &= worst < 1e-3 and worst2 < 1e-3
    report["ok"] = bool(ok)
    (out / "roundtrip_report.json").write_text(json.dumps(report, indent=1), "utf8")
    print(f"export vs solver {worst:.2e}px, after reopen {worst2:.2e}px")
    print("ROUND TRIP OK" if ok else "ROUND TRIP FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
