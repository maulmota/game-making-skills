#!/usr/bin/env python3
"""Synthetic known-answer checks for landmark_fit.py (NumPy only).

    python tests/test_core.py [--out DIR]     exit 1 on any failed check
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import landmark_fit as lf  # noqa: E402
import synth  # noqa: E402

RESULTS = []
LIMITS = {"max_shift": 0.006, "radius": 0.03}


def check(name, cond, detail=""):
    RESULTS.append({"check": name, "ok": bool(cond), "detail": detail})
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


def setup(views=synth.FIVE, shifts=None, noise=0.3, seed=1):
    V, faces = synth.ellipsoid()
    av = synth.anchor_vertices(V)
    anchors = {k: {"index": [i]} for k, i in av.items()}
    normals = {k: V[i] / np.linalg.norm(V[i]) for k, i in av.items()}
    cams = {k: lf.Camera.from_blender(k, synth.camera(az)) for k, az in views.items()}
    rng = np.random.default_rng(seed)
    if shifts is None:
        shifts = {k: rng.normal(0, 0.0018, 3) for k in av if not k.startswith("eye")}
    X0 = {k: V[i].copy() for k, i in av.items()}
    Xt = {k: X0[k] + shifts.get(k, np.zeros(3)) for k in av}
    obs = synth.observe(cams, Xt, list(av), noise, seed, normals=normals)
    return V, faces, av, anchors, cams, obs, X0, Xt, shifts


def err3(rep, Xt, names):
    b = [np.linalg.norm(np.asarray(rep["anchors"][k]["before_xyz"]) - Xt[k]) for k in names]
    a = [np.linalg.norm(np.asarray(rep["anchors"][k]["after_xyz"]) - Xt[k]) for k in names]
    return float(np.median(b)), float(np.median(a))


def t_clean():
    V, faces, av, anchors, cams, obs, X0, Xt, sh = setup()
    d, rep = lf.plan_fit(V, faces, anchors, cams, obs, limits=LIMITS)
    moved = [k for k in sh]
    b, a = err3(rep, Xt, moved)
    check("clean: 3D anchor error falls", a < 0.25 * b and a < 0.0006, f"median {b*1e3:.2f} -> {a*1e3:.2f} mm")
    s = rep["summary"]
    check("clean: leave-one-view-out pixels improve", s["loo_view_px_median"][1] < 0.5 * s["loo_view_px_median"][0],
          f"{s['loo_view_px_median']}")
    far = np.linalg.norm(V - V[av["nose_tip"]], axis=1) > 0.15
    check("clean: far vertices untouched", np.abs(d[far]).max() == 0.0)
    check("clean: no folds", rep["face_flips"] == 0 and rep["gain"] == 1.0)
    return rep


def t_holdout_invariance():
    V, faces, av, anchors, cams, obs, X0, Xt, sh = setup()
    d0, r0 = lf.plan_fit(V, faces, anchors, cams, obs, limits=LIMITS)
    obs2 = copy.deepcopy(obs)
    obs2["front"]["nose_tip"]["use"] = "holdout"
    d1, r1 = lf.plan_fit(V, faces, anchors, cams, obs2, limits=LIMITS)
    obs3 = copy.deepcopy(obs2)
    obs3["front"]["nose_tip"]["xy"] = [5.0, 5.0]          # garbage in a holdout
    obs3["tq_left"]["chin"] = {"xy": [1.0, 2.0], "use": "ignore"}
    obs3["tq_right"]["brow_mid"] = {"xy": [900.0, 50.0], "use": "occluded"}
    obs3["front"]["cheek_left"] = {"xy": [3.0, 3.0], "conf": "occluded-estimate"}
    obs3["tq_left"]["cheek_left"] = {"xy": None}
    obs3["prof_left"]["jaw_left"] = {"xy": [float("nan"), 3.0]}
    obs4 = copy.deepcopy(obs2)
    for vn, k in (("tq_left", "chin"), ("tq_right", "brow_mid"), ("front", "cheek_left"),
                  ("tq_left", "cheek_left"), ("prof_left", "jaw_left")):
        obs4[vn].pop(k, None)
    d3, r3 = lf.plan_fit(V, faces, anchors, cams, obs3, limits=LIMITS)
    d4, r4 = lf.plan_fit(V, faces, anchors, cams, obs4, limits=LIMITS)
    check("holdout/ignore/occluded/missing never optimised", np.array_equal(d3, d4),
          f"max diff {np.abs(d3 - d4).max():.3g}")
    ho = r1["anchors"]["nose_tip"]["holdout_px"]
    check("holdout evaluated and improved", len(ho) == 1 and ho[0]["after"] < 0.5 * ho[0]["before"],
          f"{ho}")


def t_bad_correspondence():
    V, faces, av, anchors, cams, obs, X0, Xt, sh = setup()
    bad = copy.deepcopy(obs)
    bad["tq_right"]["chin"] = copy.deepcopy(obs["tq_right"]["cheek_right"])   # wrong feature
    d, rep = lf.plan_fit(V, faces, anchors, cams, bad, limits=LIMITS)
    e = rep["anchors"]["chin"]
    dropped = [x["view"] for x in e["dropped_obs"]]
    err = np.linalg.norm(np.asarray(e["after_xyz"]) - Xt["chin"])
    check("bad correspondence (>=3 views) dropped", "tq_right" in dropped and err < 0.0008,
          f"dropped {dropped}, status {e['status']}, err {err*1e3:.2f} mm")
    two = {k: synth.FIVE[k] for k in ("front", "tq_right")}
    V, faces, av, anchors, cams, obs, X0, Xt, sh = setup(views=two)
    bad = copy.deepcopy(obs)
    bad["tq_right"]["chin"] = copy.deepcopy(obs["tq_right"]["cheek_right"])
    d, rep = lf.plan_fit(V, faces, anchors, cams, bad, limits=LIMITS)
    e = rep["anchors"]["chin"]
    check("bad correspondence (2 views) rejected, not applied",
          e["status"] == "inconsistent" and e["applied_shift"] < 1e-4,
          f"status {e['status']}, applied {e['applied_shift']*1e3:.3f} mm")
    # left/right swap between views
    V, faces, av, anchors, cams, obs, X0, Xt, sh = setup()
    sw = copy.deepcopy(obs)
    sw["front"]["cheek_left"], sw["front"]["cheek_right"] = obs["front"]["cheek_right"], obs["front"]["cheek_left"]
    d, rep = lf.plan_fit(V, faces, anchors, cams, sw, limits=LIMITS)
    st = [rep["anchors"][k]["status"] for k in ("cheek_left", "cheek_right")]
    dr = [len(rep["anchors"][k]["dropped_obs"]) for k in ("cheek_left", "cheek_right")]
    ok = all(s == "inconsistent" or n == 1 for s, n in zip(st, dr))
    check("left/right swapped observation caught", ok, f"status {st}, dropped {dr}")


def t_depth_ambiguity():
    V, faces, av, anchors, cams, obs, X0, Xt, sh = setup(views={"front": 0})
    d, rep = lf.plan_fit(V, faces, anchors, cams, obs, limits=LIMITS)
    e = rep["anchors"]["nose_tip"]
    applied = np.asarray(e["after_xyz"]) - np.asarray(e["before_xyz"])
    true = sh["nose_tip"]
    check("single view: status partial, depth left alone",
          e["status"] == "partial" and abs(applied[1]) < 0.15 * abs(true[1]) + 2e-5,
          f"status {e['status']}, depth applied {applied[1]*1e3:.3f} vs true {true[1]*1e3:.3f} mm")
    lat_err = np.linalg.norm((applied - true)[[0, 2]])
    check("single view: lateral components recovered", lat_err < 0.0004, f"{lat_err*1e3:.3f} mm")
    check("single view: reported as unrecoverable", any(u["anchor"] == "nose_tip" for u in rep["unrecoverable"]))
    # two nearly parallel views
    V, faces, av, anchors, cams, obs, X0, Xt, sh = setup(views={"a": 0, "b": 2})
    d, rep = lf.plan_fit(V, faces, anchors, cams, obs, limits=LIMITS)
    e = rep["anchors"]["nose_tip"]
    applied = np.asarray(e["after_xyz"]) - np.asarray(e["before_xyz"])
    check("narrow baseline (2 deg): depth not trusted",
          e["status"] == "partial" and abs(applied[1]) < 0.3 * abs(sh["nose_tip"][1]) + 5e-5,
          f"status {e['status']}, angle {e['ray_angle_deg']:.2f}, depth {applied[1]*1e3:.3f} mm")


def t_pinning():
    V, faces, av, anchors, cams, obs, X0, Xt, sh = setup()
    eye_c = V[av["eye_left"]]
    pin = (np.linalg.norm(V - eye_c, axis=1) < 0.012).astype(float)
    shifts = dict(sh)
    d, rep = lf.plan_fit(V, faces, anchors, cams, obs, limits=LIMITS, pin_weight=pin,
                         pinned_anchors=["nose_tip"])
    check("pinned region does not move", np.abs(d[pin > 0]).max() == 0.0)
    nt = rep["anchors"]["nose_tip"]
    check("pinned anchor stays and is reported", nt["status"] == "pinned" and nt["applied_shift"] == 0.0
          and any(u["anchor"] == "nose_tip" for u in rep["unrecoverable"]), nt["notes"][0] if nt["notes"] else "")
    # big eye shift requested next to the pin: clamped by strain
    V, faces, av, anchors, cams, obs, X0, Xt, sh = setup(shifts={"brow_mid": np.array([0, 0, 0.005])})
    db = np.linalg.norm(V - V[av["brow_mid"]], axis=1)
    near = (db > 0) & (db < 0.013)          # a pinned ring right around the anchor
    d, rep = lf.plan_fit(V, faces, anchors, cams, obs, limits=dict(LIMITS, max_strain=0.3),
                         pin_weight=near.astype(float))
    e = rep["anchors"]["brow_mid"]
    check("anchor next to a pin is limited, pin intact",
          e.get("clamped") and e["applied_shift"] < 0.005 and np.abs(d[near]).max() == 0.0,
          f"applied {e['applied_shift']*1e3:.2f} mm; {e['notes']}")
    # region mask
    reg = (V[:, 0] > 0).astype(float)
    d, rep = lf.plan_fit(V, faces, anchors, cams, obs, limits=LIMITS, region_weight=reg)
    check("region mask confines the field", np.abs(d[V[:, 0] <= 0]).max() == 0.0)


def t_limits():
    big = {"chin": np.array([0.0, -0.02, 0.0]), "nose_tip": np.array([0.001, -0.001, 0.0])}
    V, faces, av, anchors, cams, obs, X0, Xt, sh = setup(shifts=big)
    d, rep = lf.plan_fit(V, faces, anchors, cams, obs, limits=LIMITS)
    e = rep["anchors"]["chin"]
    check("overlarge shift rejected", e["status"] == "rejected-too-large" and e["applied_shift"] < 1e-4,
          e["notes"][-1] if e["notes"] else "")
    nt = rep["anchors"]["nose_tip"]
    check("other anchors still fit", np.linalg.norm(np.asarray(nt["after_xyz"]) - Xt["nose_tip"]) < 0.0005)
    d, rep = lf.plan_fit(V, faces, anchors, cams, obs, limits=dict(LIMITS, max_shift_policy="clamp"))
    e = rep["anchors"]["chin"]
    check("clamp policy limits to max_shift", e.get("clamped") and e["applied_shift"] <= 0.006 + 1e-9,
          f"{e['applied_shift']*1e3:.2f} mm")
    check("no vertex exceeds max_shift", rep["max_vertex_shift"] <= 0.006 + 1e-12)
    # conflicting neighbours: cheek_left up, jaw_left down, strongly
    V0, *_ = synth.ellipsoid()
    av0 = synth.anchor_vertices(V0)
    dist = np.linalg.norm(V0[av0["cheek_left"]] - V0[av0["jaw_left"]])
    conf = {"cheek_left": np.array([0, 0, 0.005]), "jaw_left": np.array([0, 0, -0.005])}
    V, faces, av, anchors, cams, obs, X0, Xt, sh = setup(shifts=conf)
    d, rep = lf.plan_fit(V, faces, anchors, cams, obs, limits=dict(LIMITS, max_strain=0.15))
    st = sorted(rep["anchors"][k]["status"] for k in conf)
    check("conflicting nearby shifts: one rejected", "rejected-conflict" in st,
          f"distance {dist*1e3:.1f} mm, statuses {st}")


def t_targets3d():
    V, faces = synth.ellipsoid()
    av = synth.anchor_vertices(V)
    anchors = {k: {"index": [i]} for k, i in av.items()}
    t = {"chin": {"xyz": (V[av["chin"]] + [0.001, -0.002, 0.001]).tolist(), "sigma": 0.0003},
         "nose_tip": {"xyz": (V[av["nose_tip"]] + [0.001, -0.002, 0.001]).tolist(), "sigma": [0.0003, 0.05, 0.0003]}}
    d, rep = lf.plan_fit(V, faces, anchors, {}, {}, targets3d=t, limits=LIMITS)
    c = rep["anchors"]["chin"]["target3d_err"]
    check("3D target reached", c["after"] < 0.1 * c["before"], f"{c}")
    nt = rep["anchors"]["nose_tip"]
    ap = np.asarray(nt["after_xyz"]) - np.asarray(nt["before_xyz"])
    check("3D target: uncertain axis not moved", nt["status"] == "partial" and abs(ap[1]) < 1e-5,
          f"status {nt['status']}, y {ap[1]*1e3:.3f} mm")


def t_folds():
    # a lateral shift larger than the vertex spacing on a radius smaller than it
    shifts = {"nose_tip": np.array([0.016, 0.0, 0.0])}
    V, faces, av, anchors, cams, obs, X0, Xt, sh = setup(shifts=shifts, noise=0.0)
    lim = dict(LIMITS, radius=0.004, max_strain=100, max_shift=0.02)
    d, rep = lf.plan_fit(V, faces, anchors, cams, obs, limits=lim)
    folded = lf.face_normals(V + d, faces)
    n0 = lf.face_normals(V, faces)
    real = int(np.sum(np.einsum("ij,ij->i", n0, folded) <= 0))
    check("folding shift backed off, result has no folds", rep["gain"] < 1.0 and rep["face_flips"] == 0 and real == 0,
          f"gain {rep['gain']}, warnings {rep['warnings']}")


def t_camera_conventions():
    # vertical sensor fit and shift, round trip through project/jacobian
    c = lf.Camera.from_blender("v", synth.camera(10, 5, sensor_fit="VERTICAL", shift=(0.05, -0.03), res=(1200, 800)))
    X = np.array([0.01, -0.09, 0.02])
    J = c.jacobian(X)
    eps = 1e-7
    Jn = np.column_stack([(c.project(X + eps * e)[0] - c.project(X - eps * e)[0]) / (2 * eps) for e in np.eye(3)])
    check("jacobian matches finite differences", np.abs(J - Jn).max() < 1e-3 * np.abs(J).max())
    try:
        bad = synth.camera(0)
        bad["matrix_world"] = (np.diag([1, 1, 0, 1]) @ np.asarray(bad["matrix_world"])).tolist()
        lf.Camera.from_blender("z", bad)
        check("degenerate camera matrix refused", False)
    except lf.FitError:
        check("degenerate camera matrix refused", True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    a = ap.parse_args()
    rep = t_clean()
    t_holdout_invariance()
    t_bad_correspondence()
    t_depth_ambiguity()
    t_pinning()
    t_limits()
    t_targets3d()
    t_folds()
    t_camera_conventions()
    n_fail = sum(not r["ok"] for r in RESULTS)
    print(f"{len(RESULTS) - n_fail}/{len(RESULTS)} checks passed")
    if a.out:
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "core_checks.json").write_text(json.dumps(RESULTS, indent=1), encoding="utf-8")
        (out / "clean_report.json").write_text(lf.to_json(rep), encoding="utf-8")
        V, faces, av, anchors, cams, obs, *_ = setup()
        d, rep = lf.plan_fit(V, faces, anchors, cams, obs, limits=LIMITS)
        lf.write_svg(out / "clean_front.svg", cams["front"], V, d, rep, obs)
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
