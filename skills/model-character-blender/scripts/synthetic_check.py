#!/usr/bin/env python3
"""Synthetic diagnostics for register_views.py. Stock Python + NumPy.

Builds a small head-like landmark set in a glTF-style frame (+Y up, faces +Z,
centimetres), renders 2D points through known cameras and checks that the
solver recovers them and that each planted defect raises its flag.

    python synthetic_check.py --out out/synthetic
Writes case_*.json, result_*.json and summary.json; exit code 1 on a failed check.
"""
import argparse
import json
import math
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import register_views as rv  # noqa: E402

# glTF frame: x = character's left, y = up, z = forward. Units cm.
LANDMARKS = {
    "crown": [0, 11.5, -1.0], "glabella": [0, 4.2, 9.4], "pronasale": [0, -1.5, 11.8],
    "subnasale": [0, -3.0, 9.9], "stomion": [0, -5.4, 9.6], "lower_lip": [0, -6.4, 9.2],
    "chin": [0, -9.6, 8.4], "occiput": [0, 3.0, -9.8],
}
for side, sx in (("left", 1.0), ("right", -1.0)):
    LANDMARKS.update({
        f"eye_{side}_pupil": [3.2 * sx, 2.0, 8.6], f"eye_{side}_medial": [1.6 * sx, 1.8, 8.3],
        f"eye_{side}_lateral": [4.6 * sx, 1.9, 7.2], f"brow_{side}_tail": [5.4 * sx, 3.6, 6.6],
        f"alar_{side}": [1.7 * sx, -2.4, 9.0], f"mouth_{side}_corner": [2.5 * sx, -5.3, 8.4],
        f"ear_{side}_top": [7.4 * sx, 2.6, -1.2], f"ear_{side}_lobe": [6.8 * sx, -3.6, -0.4],
        f"jaw_{side}_angle": [5.6 * sx, -7.0, 2.0], f"cheek_{side}": [5.2 * sx, -1.0, 6.0],
    })
# Only features that face a camera are visible: dot(normal, to_camera) > cos(limit).
NORMAL_HINT = {k: np.array(v) / np.linalg.norm(v) for k, v in LANDMARKS.items()}
SIZE = (900, 1200)
TRUE = {
    "front": dict(azimuth_deg=0.0, elevation_deg=2.0, roll_deg=1.0, distance=1.4, focal_mm=85.0,
                  target_x=0.004, target_y=-0.006, shift_x=0.01, shift_y=-0.015),
    "three_quarter_right": dict(azimuth_deg=38.0, elevation_deg=-3.0, roll_deg=-1.5, distance=1.35, focal_mm=85.0,
                                target_x=-0.01, target_y=0.0, shift_x=0.0, shift_y=0.01),
    "three_quarter_left": dict(azimuth_deg=-41.0, elevation_deg=4.0, roll_deg=0.5, distance=1.5, focal_mm=85.0,
                               target_x=0.006, target_y=0.004, shift_x=-0.01, shift_y=0.0),
    "profile_right": dict(azimuth_deg=86.0, elevation_deg=0.0, roll_deg=2.0, distance=1.45, focal_mm=85.0,
                          target_x=0.0, target_y=-0.004, shift_x=0.005, shift_y=0.0),
    "high_left": dict(azimuth_deg=-68.0, elevation_deg=28.0, roll_deg=0.0, distance=1.3, focal_mm=85.0,
                      target_x=0.0, target_y=0.0, shift_x=0.0, shift_y=0.0),
}
NOMINAL = {"front": 0, "three_quarter_right": 45, "three_quarter_left": -45, "profile_right": 90, "high_left": -60}
MODEL = {"units": "cm", "up": "+Y", "forward": "+Z", "left": "+X"}


def make_case(rng, noise=0.7, edits=None):
    edits = edits or {}
    lm = {k: list(map(float, v)) for k, v in LANDMARKS.items()}
    base = {"schema": rv.SCHEMA, "model": dict(MODEL, landmarks=lm), "views": {}, "sigma_px": 1.5}
    ctx = rv.load_case({"model": base["model"], "views": {}})
    truth_lm = dict(ctx["lm"])
    for k, delta in edits.get("model_error_cm", {}).items():  # geometry differs from the "photo"
        truth_lm[k] = truth_lm[k] + np.array(delta) * 0.01 @ ctx["M"].T
    for vn, p in TRUE.items():
        cam = rv.Camera(p, SIZE, 36.0, ctx["pivot"])
        pts = {}
        for name, X in truth_lm.items():
            n = ctx["M"] @ NORMAL_HINT[name]
            if n @ (cam.C - X) / np.linalg.norm(cam.C - X) < 0.12:
                continue  # facing away: omit, never reflect
            xy = cam.project(X)[0] + rng.normal(0, noise, 2) - 0.5  # to integer-centre convention
            pts[name] = {"xy": [round(float(xy[0]), 2), round(float(xy[1]), 2)], "sigma_px": 1.5}
        base["views"][vn] = {"size": list(SIZE), "points": pts,
                             "prior": {"azimuth_deg": [NOMINAL[vn], 20, NOMINAL[vn] - 40, NOMINAL[vn] + 40],
                                       "elevation_deg": [0, 15, -50, 50],
                                       "focal_mm": {"min": 20, "max": 400}}}
    return base, ctx


def opts(**kw):
    d = dict(robust="cauchy", robust_scale=2.0, warn_px=6.0, outlier_sigma=3.0, loo_ratio=2.0,
             loo=True, side_test=True, cluster_radius=0.45, lens_rel=0.15)
    d.update(kw)
    return SimpleNamespace(**d)


def codes(res, vn):
    return {f["code"] for f in res["views"][vn]["flags"]}


def run(out):
    out.mkdir(parents=True, exist_ok=True)
    checks, summary = [], {}

    def check(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})
        print(("PASS " if ok else "FAIL ") + name + ": " + detail)

    def solve(tag, case, **kw):
        (out / f"case_{tag}.json").write_text(json.dumps(case, indent=1), "utf8")
        res = rv.register(case, opts(**kw))
        (out / f"result_{tag}.json").write_text(json.dumps(res, indent=1), "utf8")
        summary[tag] = {vn: {"median_fit_px": v["summary"]["median_fit_px"],
                             "median_loo_px": v["summary"]["median_loo_px"],
                             "median_holdout_px": v["summary"]["median_holdout_px"],
                             "flags": sorted(codes(res, vn))} for vn, v in res["views"].items()}
        return res

    # 1. clean recovery, with shared lens and two holdout points per view
    case, ctx = make_case(np.random.default_rng(1))
    for v in case["views"].values():
        for n in list(v["points"])[:2]:
            v["points"][n]["use"] = "holdout"
    case["shared"] = {"focal_mm": [list(TRUE)]}
    res = solve("clean", case)
    worst = 0.0
    for vn, t in TRUE.items():
        p = res["views"][vn]
        da = abs(p["pose"]["azimuth_deg"] - t["azimuth_deg"])
        de = abs(p["pose"]["elevation_deg"] - t["elevation_deg"])
        dr = abs(p["pose"]["roll_deg"] - t["roll_deg"])
        worst = max(worst, da, de, dr)
        cam_true = rv.Camera(t, SIZE, 36.0, ctx["pivot"])
        dc = np.linalg.norm(np.array(p["blender"]["location_m"]) - ctx["M"].T @ cam_true.C)
        check(f"clean/{vn}", da < 1.5 and de < 1.5 and dr < 1.5 and p["summary"]["median_fit_px"] < 1.5
              and dc < 0.1 * t["distance"],
              f"angle errors {da:.2f},{de:.2f},{dr:.2f} deg, centre {1000 * dc:.0f}mm, "
              f"median fit {p['summary']['median_fit_px']:.2f}px loo {p['summary']['median_loo_px']:.2f}px "
              f"holdout {p['summary']['median_holdout_px']:.2f}px, flags {sorted(codes(res, vn))}")
    f = res["views"]["front"]["lens"]["focal_mm"]
    check("clean/shared-lens", abs(f - 85.0) / 85.0 < 0.08, f"shared focal {f:.1f}mm (true 85)")
    check("clean/no-false-alarms", not any(c in codes(res, vn) for vn in TRUE
                                           for c in ("poor-fit", "outlier", "side-swap", "cluster", "region", "drift",
                                                     "lens-undetermined", "unstable")),
          str(res["overall"]["views_flagged"]))

    # 2. one gross outlier
    case, _ = make_case(np.random.default_rng(2))
    v = case["views"]["front"]["points"]
    v["pronasale"]["xy"][0] += 45
    res = solve("outlier", case)
    msgs = [f["message"] for f in res["views"]["front"]["flags"] if f["code"] == "outlier"]
    check("outlier/flagged", any("pronasale" in m for m in msgs), "; ".join(msgs) or "none")
    check("outlier/robust-camera", abs(res["views"]["front"]["pose"]["azimuth_deg"]) < 2.0
          and res["views"]["front"]["summary"]["median_fit_px"] < 2.0,
          f"az {res['views']['front']['pose']['azimuth_deg']:+.2f}, median {res['views']['front']['summary']['median_fit_px']:.2f}px")

    # 3. left/right labels swapped in one view (a mirrored or mislabelled image)
    case, _ = make_case(np.random.default_rng(3))
    pts = case["views"]["three_quarter_left"]["points"]
    case["views"]["three_quarter_left"]["points"] = {(rv.swap_side(k) or k): v for k, v in pts.items()
                                                     if (rv.swap_side(k) or k) in LANDMARKS}
    res = solve("side_swap", case)
    check("side-swap/flagged", "side-swap" in codes(res, "three_quarter_left") or "poor-fit" in codes(res, "three_quarter_left"),
          str(sorted(codes(res, "three_quarter_left"))) + f" {res['views']['three_quarter_left']['side_swap_test']}")

    # 4. local model error: the mouth sits 0.8 cm too low on the mesh
    case, _ = make_case(np.random.default_rng(4), edits={"model_error_cm": {
        "stomion": [0, 0.8, 0], "lower_lip": [0, 0.8, 0], "mouth_left_corner": [0, 0.8, 0],
        "mouth_right_corner": [0, 0.8, 0], "chin": [0, 0.8, 0]}})
    res = solve("cluster", case)
    msgs = [f["message"] for f in res["views"]["front"]["flags"] if f["code"] == "region"]
    check("cluster/flagged", any("stomion" in m and "chin" in m for m in msgs),
          "; ".join(msgs) or str(res["views"]["front"]["groups"]))

    # 5. a confident but wrong azimuth prior
    case, _ = make_case(np.random.default_rng(5))
    case["views"]["three_quarter_right"]["prior"]["azimuth_deg"] = {"mean": 20, "sigma": 0.5, "min": 10, "max": 30}
    res = solve("tight_prior", case)
    c = codes(res, "three_quarter_right")
    check("tight-prior/flagged", c & {"poor-fit", "drift", "at-bound", "scale", "outlier"},
          f"{sorted(c)} median {res['views']['three_quarter_right']['summary']['median_fit_px']:.1f}px")

    # 6. long lens far away with no lens prior: perspective is weak
    case, _ = make_case(np.random.default_rng(6), noise=1.0)
    keep = {"front": case["views"]["front"]}
    case["views"] = keep
    TRUE_FRONT = TRUE["front"]
    TRUE["front"] = dict(TRUE_FRONT, distance=6.0, focal_mm=360.0)
    case2, _ = make_case(np.random.default_rng(6), noise=1.0)
    TRUE["front"] = TRUE_FRONT
    case2["views"] = {"front": case2["views"]["front"]}
    case2["views"]["front"]["prior"]["focal_mm"] = {"min": 20, "max": 1000}
    res = solve("weak_lens", case2)
    c = codes(res, "front")
    check("weak-lens/flagged", c & {"lens-undetermined", "at-bound"},
          f"{sorted(c)} focal {res['views']['front']['lens']['focal_mm']:.0f}mm "
          f"corr {res['views']['front']['correlation'].get('focal_mm~distance', 0):+.3f}")

    # 7. too few points
    case, _ = make_case(np.random.default_rng(7))
    pts = case["views"]["profile_right"]["points"]
    case["views"]["profile_right"]["points"] = dict(list(pts.items())[:5])
    res = solve("few_points", case)
    c = codes(res, "profile_right")
    check("few-points/flagged", "few-points" in c, f"{sorted(c)} loo {res['views']['profile_right']['summary']['median_loo_px']}")

    ok = all(c["ok"] for c in checks)
    (out / "summary.json").write_text(json.dumps({"ok": ok, "checks": checks, "views": summary}, indent=1), "utf8")
    print("ALL PASS" if ok else "SOME CHECKS FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent / "out" / "synthetic"))
    sys.exit(run(Path(ap.parse_args().out)))
