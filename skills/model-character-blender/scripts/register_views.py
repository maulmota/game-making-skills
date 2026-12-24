#!/usr/bin/env python3
"""Register reference images to named 3D landmarks with bounded perspective cameras.

Stock Python 3.9+ and NumPy only. One camera per view, solved from named 3D
landmarks on the current model and the visible 2D pixels of the same features.

    python register_views.py CASE.json --out RESULT.json [--svg-dir DIR]

Conventions (see references/registration.md):
- 3D landmarks are in the model's own frame. The case declares units, the up
  axis, the direction the character faces and the axis of its anatomical left.
- 2D pixels: origin at the upper left of the original image, +x right, +y down.
  "pixel_convention": "index" (default) means integer = pixel centre.
- azimuth 0 is the front view; positive azimuth moves the camera toward the
  character's own right side, so a right profile is about +90.
  elevation is positive above; roll is about the view axis, positive turns the
  camera counter-clockwise as seen from behind it (the image content turns clockwise).
- The lens is a Blender camera: focal_mm with sensor_width_mm on sensor_fit
  AUTO (the sensor spans the larger image side), shift_x/shift_y in units of
  the larger image side. Exported poses are Blender matrix_world values in the
  model frame, converted to metres.
"""
from __future__ import annotations

import argparse
from html import escape
import json
import math
import re
import sys
from pathlib import Path

import numpy as np

SCHEMA = "multiview-registration/1"
PARAMS = ("azimuth_deg", "elevation_deg", "roll_deg", "distance", "focal_mm",
          "target_x", "target_y", "shift_x", "shift_y")
UNITS = {"m": 1.0, "cm": 0.01, "mm": 0.001, "in": 0.0254, "ft": 0.3048}
AXES = {"+X": (1, 0, 0), "-X": (-1, 0, 0), "+Y": (0, 1, 0), "-Y": (0, -1, 0),
        "+Z": (0, 0, 1), "-Z": (0, 0, -1)}
SIDE_TOKENS = (("left", "right"), ("l", "r"))


class CaseError(ValueError):
    pass


# ---------------------------------------------------------------- frames
def frame_matrix(model):
    """Rotation M with canonical = M @ model_vector (canonical: +Z up,
    character faces -Y, character's left is +X, metres after scaling)."""
    try:
        up = np.array(AXES[model.get("up", "+Z")], float)
        fwd = np.array(AXES[model["forward"]], float)
    except KeyError as e:
        raise CaseError(f"model.up / model.forward must be one of {list(AXES)}: {e}")
    if abs(up @ fwd) > 1e-9:
        raise CaseError("model.up and model.forward must be perpendicular")
    left = np.cross(up, fwd)
    if "left" in model:
        declared = np.array(AXES[model["left"]], float)
        if declared @ left < 0:
            raise CaseError(
                f"model.left {model['left']} contradicts up {model.get('up','+Z')} x forward "
                f"{model['forward']} = {_axis_name(left)}. The landmark frame is mirrored "
                "(left-handed) or one axis is wrong; fix the data rather than reflecting cameras.")
        if abs(declared @ left) < 0.5:
            raise CaseError("model.left must be perpendicular to up and forward")
    return np.array([left, -fwd, up])


def _axis_name(v):
    for k, a in AXES.items():
        if np.allclose(a, v):
            return k
    return str(v)


def side_of(name):
    toks = re.split(r"[_\-. ]+", name.lower())
    for left, right in SIDE_TOKENS:
        if left in toks:
            return "left"
        if right in toks:
            return "right"
    return None


def swap_side(name):
    out, changed = [], False
    for t in re.split(r"([_\-. ]+)", name):
        low = t.lower()
        for left, right in SIDE_TOKENS:
            if low == left:
                t, changed = _case_like(right, t), True
                break
            if low == right:
                t, changed = _case_like(left, t), True
                break
        out.append(t)
    return "".join(out) if changed else None


def _case_like(word, model):
    return word.upper() if model.isupper() else word


# ---------------------------------------------------------------- camera
def look_basis(az, el, roll):
    """Rows: camera x (image right), y (image down), z (view direction) in
    the canonical frame; and the unit vector from target to camera."""
    a, e, r = np.radians([az, el, roll])
    to_cam = np.array([-math.sin(a) * math.cos(e), -math.cos(a) * math.cos(e), math.sin(e)])
    z = -to_cam
    x = np.cross(z, [0.0, 0.0, 1.0])
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    c, s = math.cos(r), math.sin(r)
    x, y = c * x - s * y, s * x + c * y
    return np.array([x, y, z]), to_cam


class Camera:
    """Pinhole camera with square pixels, in canonical metres."""

    def __init__(self, p, size, sensor_mm, pivot):
        self.p = dict(p)
        self.size = (int(size[0]), int(size[1]))
        self.sensor_mm = float(sensor_mm)
        self.R, to_cam = look_basis(p["azimuth_deg"], p["elevation_deg"], p["roll_deg"])
        target = np.asarray(pivot, float) + p["target_x"] * self.R[0] + p["target_y"] * self.R[1]
        self.target = target
        self.C = target + p["distance"] * to_cam
        big = max(self.size)
        self.f_px = p["focal_mm"] / self.sensor_mm * big
        self.cx = self.size[0] / 2 - p["shift_x"] * big
        self.cy = self.size[1] / 2 + p["shift_y"] * big

    def depth(self, X):
        return (np.atleast_2d(X) - self.C) @ self.R[2]

    def project(self, X):
        Xc = (np.atleast_2d(X) - self.C) @ self.R.T
        z = np.where(np.abs(Xc[:, 2]) < 1e-12, 1e-12, Xc[:, 2])
        return np.column_stack([self.f_px * Xc[:, 0] / z + self.cx,
                                self.f_px * Xc[:, 1] / z + self.cy])

    def lens(self):
        W, H = self.size
        return {
            "focal_mm": self.p["focal_mm"], "sensor_width_mm": self.sensor_mm,
            "sensor_fit": "AUTO", "focal_px": self.f_px,
            "hfov_deg": math.degrees(2 * math.atan(W / 2 / self.f_px)),
            "vfov_deg": math.degrees(2 * math.atan(H / 2 / self.f_px)),
            "shift_x": self.p["shift_x"], "shift_y": self.p["shift_y"],
            "principal_point_px": [self.cx, self.cy],
            "equivalent_35mm_full_frame_mm": self.p["focal_mm"] * 36.0 / self.sensor_mm,
        }

    def blender(self, M, to_m):
        """Blender matrix_world (camera looks down local -Z, +Y up) in the
        model frame converted to metres."""
        rot_canon = np.column_stack([self.R[0], -self.R[1], -self.R[2]])
        rot = M.T @ rot_canon
        loc = M.T @ self.C
        mat = np.eye(4)
        mat[:3, :3] = rot
        mat[:3, 3] = loc
        return {
            "matrix_world": mat.tolist(), "location_m": loc.tolist(),
            "location_model_units": (loc / to_m).tolist(),
            "rotation_euler_xyz_deg": np.degrees(euler_xyz(rot)).tolist(),
            "lens": self.p["focal_mm"], "sensor_width": self.sensor_mm, "sensor_fit": "AUTO",
            "shift_x": self.p["shift_x"], "shift_y": self.p["shift_y"],
            "resolution": list(self.size),
            "clip_start": max(1e-4, 0.05 * self.p["distance"]),
            "clip_end": 20.0 * self.p["distance"] + 1.0,
        }


def euler_xyz(R):
    """Blender XYZ Euler (R = Rz @ Ry @ Rx)."""
    sy = -R[2, 0]
    if abs(sy) < 0.999999:
        y = math.asin(sy)
        x = math.atan2(R[2, 1], R[2, 2])
        z = math.atan2(R[1, 0], R[0, 0])
    else:
        y = math.copysign(math.pi / 2, sy)
        x = math.atan2(-R[1, 2], R[1, 1])
        z = 0.0
    return np.array([x, y, z])


# ---------------------------------------------------------------- priors
def _prior(spec, default):
    """Normalise a prior spec into {mean, sigma, min, max, fixed}."""
    out = dict(default)
    if spec is None:
        return out
    if isinstance(spec, (int, float)):
        return {"mean": float(spec), "sigma": None, "min": float(spec), "max": float(spec), "fixed": True}
    if isinstance(spec, (list, tuple)):
        keys = ("mean", "sigma", "min", "max")
        spec = {k: v for k, v in zip(keys, spec)}
    for k in ("mean", "sigma", "min", "max"):
        if k in spec:
            out[k] = None if spec[k] is None else float(spec[k])
    if spec.get("fixed") is not None and spec.get("fixed") is not False:
        val = float(out["mean"] if spec["fixed"] is True else spec["fixed"])
        out.update(mean=val, min=val, max=val, fixed=True)
    else:
        out["fixed"] = out["min"] is not None and out["max"] is not None and out["min"] == out["max"]
    return out


def view_priors(view, size_m):
    pri = view.get("prior", {})
    if "azimuth_deg" not in pri:
        raise CaseError(f"view {view['_name']}: prior.azimuth_deg is required (nominal angle)")
    spec = pri["azimuth_deg"]
    az = _prior(spec, {})
    said_sigma = (isinstance(spec, dict) and "sigma" in spec) or (isinstance(spec, (list, tuple)) and len(spec) > 1)
    if not said_sigma and not az.get("fixed"):
        az["sigma"] = 15.0  # an explicit "sigma": null keeps the bounds only
    if az.get("min") is None:
        az["min"] = az["mean"] - 45.0
    if az.get("max") is None:
        az["max"] = az["mean"] + 45.0
    big = 1.0
    defaults = {
        "azimuth_deg": az,
        "elevation_deg": {"mean": 0.0, "sigma": 10.0, "min": -60.0, "max": 60.0},
        "roll_deg": {"mean": 0.0, "sigma": 5.0, "min": -30.0, "max": 30.0},
        "distance": {"mean": None, "sigma": None, "min": 1.5 * size_m, "max": 400.0 * size_m},
        "focal_mm": {"mean": None, "sigma": None, "min": 10.0, "max": 1200.0},
        "target_x": {"mean": 0.0, "sigma": None, "min": -4 * size_m, "max": 4 * size_m},
        "target_y": {"mean": 0.0, "sigma": None, "min": -4 * size_m, "max": 4 * size_m},
        "shift_x": {"mean": 0.0, "sigma": 0.02 * big, "min": -0.25, "max": 0.25},
        "shift_y": {"mean": 0.0, "sigma": 0.02 * big, "min": -0.25, "max": 0.25},
    }
    out = {}
    for k in PARAMS:
        if k == "azimuth_deg":
            out[k] = az
            continue
        spec = pri.get(k)
        if k == "distance" and spec is not None:
            spec = _scale_spec(spec, view["_to_m"])
        if k in ("target_x", "target_y") and spec is not None:
            spec = _scale_spec(spec, view["_to_m"])
        out[k] = _prior(spec, defaults[k])
        if k == "focal_mm" and "fov_deg" in pri and spec is None:
            # convenience: a horizontal-FOV prior on the larger image side
            fov = _prior(pri["fov_deg"], {})
            mm = lambda deg: view["_sensor"] / 2 / math.tan(math.radians(deg) / 2)
            out[k] = {"mean": mm(fov["mean"]),
                      "sigma": None if fov.get("sigma") is None else
                      abs(mm(fov["mean"] - fov["sigma"]) - mm(fov["mean"] + fov["sigma"])) / 2,
                      "min": mm(fov["max"]) if fov.get("max") is not None else defaults[k]["min"],
                      "max": mm(fov["min"]) if fov.get("min") is not None else defaults[k]["max"],
                      "fixed": False}
        p = out[k]
        p.setdefault("fixed", False)
        if p["min"] is None or p["max"] is None:
            raise CaseError(f"view {view['_name']}: {k} needs bounds")
        if p["min"] > p["max"]:
            raise CaseError(f"view {view['_name']}: {k} min > max")
        if p["mean"] is not None and not (p["min"] <= p["mean"] <= p["max"]):
            raise CaseError(f"view {view['_name']}: {k} mean outside its bounds")
    return out


def _scale_spec(spec, to_m):
    if isinstance(spec, (int, float)):
        return spec * to_m
    if isinstance(spec, (list, tuple)):
        return [None if v is None else v * to_m for v in spec]
    return {k: (v * to_m if k in ("mean", "sigma", "min", "max") and v is not None else v)
            for k, v in spec.items()}


# ---------------------------------------------------------------- case
def load_case(case, base=Path(".")):
    if case.get("schema") not in (None, SCHEMA):
        raise CaseError(f"unknown schema {case.get('schema')}")
    model = case["model"]
    units = model.get("units", "m")
    if units not in UNITS:
        raise CaseError(f"model.units must be one of {list(UNITS)}")
    to_m = UNITS[units]
    M = frame_matrix(model)
    names = list(model["landmarks"])
    P = np.array([model["landmarks"][n] for n in names], float)
    if P.ndim != 2 or P.shape[1] != 3:
        raise CaseError("model.landmarks must map names to [x, y, z]")
    canon = (P * to_m) @ M.T
    lm = dict(zip(names, canon))
    warnings = []
    for n, p in lm.items():
        s = side_of(n)
        if s and abs(p[0]) > 1e-9 and (p[0] > 0) != (s == "left"):
            warnings.append(f"landmark {n} is named {s} but lies on the character's "
                            f"{'left' if p[0] > 0 else 'right'} (check model.left / names)")
    pivot = canon.mean(0)
    size_m = float(np.sqrt(((canon - pivot) ** 2).sum(1).mean())) or 1.0
    views = []
    for vname, v in case["views"].items():
        v = dict(v)
        v["_name"], v["_to_m"] = vname, to_m
        v["_sensor"] = float(v.get("sensor_width_mm", case.get("sensor_width_mm", 36.0)))
        if "size" not in v:
            raise CaseError(f"view {vname}: size [width, height] in pixels is required")
        W, H = v["size"]
        offset = 0.5 if v.get("pixel_convention", case.get("pixel_convention", "index")) == "index" else 0.0
        model_sigma = float(v.get("model_sigma_px", case.get("model_sigma_px", 0.0)))
        pts = []
        for pname, spec in v["points"].items():
            if isinstance(spec, (list, tuple)):
                spec = {"xy": spec}
            use = spec.get("use", "fit")
            if use == "ignore":
                continue
            if pname not in lm:
                raise CaseError(f"view {vname}: point {pname} has no 3D landmark")
            if use not in ("fit", "holdout"):
                raise CaseError(f"view {vname}: point {pname} use must be fit, holdout or ignore")
            x, y = float(spec["xy"][0]), float(spec["xy"][1])
            if not (0 <= x <= W and 0 <= y <= H):
                warnings.append(f"view {vname}: {pname} at {x},{y} is outside the {W}x{H} image")
            sig = float(spec.get("sigma_px", v.get("sigma_px", case.get("sigma_px", 3.0))))
            pts.append({"name": pname, "xy": [x + offset, y + offset], "xy_input": [x, y],
                        "sigma_px": math.hypot(sig, model_sigma), "use": use,
                        "conf": spec.get("conf"), "group": spec.get("group") or _group(pname)})
        v["_points"] = pts
        v["_priors"] = view_priors(v, size_m)
        nfit = sum(p["use"] == "fit" for p in pts)
        if nfit < 4:
            raise CaseError(f"view {vname}: needs at least 4 fit points, has {nfit}")
        views.append(v)
    shared = case.get("shared", {})
    for k, groups in shared.items():
        if k not in PARAMS:
            raise CaseError(f"shared.{k}: unknown parameter")
        for g in groups:
            for n in g:
                if n not in case["views"]:
                    raise CaseError(f"shared.{k}: unknown view {n}")
    return {"M": M, "to_m": to_m, "lm": lm, "pivot": pivot, "size_m": size_m, "views": views,
            "shared": shared, "warnings": warnings, "units": units, "model": model}


def _group(name):
    toks = [t for t in re.split(r"[_\-. ]+", name.lower()) if t]
    toks = [t for t in toks if t not in ("left", "right", "l", "r")]
    return toks[0] if toks else name


# ---------------------------------------------------------------- solver
def _sig(q):
    return 0.5 * (1.0 + np.tanh(0.5 * q))


def _logit(t):
    t = min(max(t, 1e-6), 1 - 1e-6)
    return math.log(t / (1 - t))


class Problem:
    """A set of views with free parameters, some shared between views."""

    def __init__(self, ctx, views, robust="cauchy", robust_scale=2.0, fixed=None, drop=None):
        self.ctx, self.views = ctx, views
        self.robust, self.k = robust, robust_scale
        self.fixed = fixed or {}  # (view, param) -> value forced
        self.drop = drop or set()  # (view, point name) excluded from fit
        self.slots = {}  # (view, param) -> index in q
        self.info = []  # per slot: (prior, list of views)
        for v in views:
            for k in PARAMS:
                key = (v["_name"], k)
                pr = v["_priors"][k]
                if pr["fixed"] or key in self.fixed:
                    continue
                share = self._shared_with(v["_name"], k)
                if share and share in self.slots:
                    self.slots[key] = self.slots[share]
                    self.info[self.slots[key]][1].append(v["_name"])
                    continue
                self.slots[key] = len(self.info)
                self.info.append((pr, [v["_name"]], k))

    def _shared_with(self, vname, k):
        for g in self.ctx["shared"].get(k, []):
            if vname in g:
                for other in g:
                    if (other, k) in self.slots:
                        return (other, k)
        return None

    def params(self, q, v):
        out = {}
        for k in PARAMS:
            key = (v["_name"], k)
            pr = v["_priors"][k]
            if key in self.fixed:
                out[k] = self.fixed[key]
            elif pr["fixed"]:
                out[k] = pr["mean"]
            else:
                i = self.slots[key]
                out[k] = pr["min"] + (pr["max"] - pr["min"]) * _sig(q[i])
        return out

    def q_from(self, values):
        q = np.zeros(len(self.info))
        for (vn, k), i in self.slots.items():
            pr = self.info[i][0]
            span = pr["max"] - pr["min"]
            q[i] = _logit((values[vn][k] - pr["min"]) / span)
        return q

    def camera(self, q, v):
        return Camera(self.params(q, v), v["size"], v["_sensor"], self.ctx["pivot"])

    def _arrays(self):
        if getattr(self, "_cache", None) is None:
            self._cache = []
            for v in self.views:
                pts = [p for p in v["_points"] if p["use"] == "fit" and (v["_name"], p["name"]) not in self.drop]
                X = np.array([self.ctx["lm"][p["name"]] for p in pts])
                obs = np.array([p["xy"] for p in pts])
                sig = np.array([p["sigma_px"] for p in pts])
                self._cache.append((v, X, obs, sig))
            self._prior_idx = [i for i, (pr, _, _) in enumerate(self.info) if pr.get("sigma")]
        return self._cache

    def residuals(self, q):
        """Normalised landmark residuals (unweighted) and prior residuals."""
        rows = []
        for v, X, obs, sig in self._arrays():
            cam = self.camera(q, v)
            Xc = (X - cam.C) @ cam.R.T
            z = np.maximum(Xc[:, 2], 1e-9)
            pred = np.column_stack([cam.f_px * Xc[:, 0] / z + cam.cx, cam.f_px * Xc[:, 1] / z + cam.cy])
            d = (pred - obs) / sig[:, None]
            d[Xc[:, 2] <= 1e-6] = 1e3
            rows.append(d.ravel())
        prior = [((self.info[i][0]["min"] + (self.info[i][0]["max"] - self.info[i][0]["min"]) * _sig(q[i]))
                  - self.info[i][0]["mean"]) / self.info[i][0]["sigma"] for i in self._prior_idx]
        return np.concatenate(rows), np.array(prior, float)

    def raw(self, q, weights=None):
        return self.residuals(q)

    def weights(self, r):
        a = np.abs(r) / self.k
        if self.robust == "cauchy":
            return 1.0 / np.sqrt(1.0 + a * a)
        if self.robust == "huber":
            return np.where(a <= 1, 1.0, 1.0 / np.sqrt(np.maximum(a, 1e-12)))
        return np.ones_like(r)

    def _stack(self, q, w):
        r, pri = self.residuals(q)
        return np.concatenate([w * r, pri])

    def cost(self, q, w):
        r = self._stack(q, w)
        return float(r @ r)

    def jac(self, q, w, eps=1e-6):
        r0 = self._stack(q, w)
        J = np.empty((len(r0), len(q)))
        for i in range(len(q)):
            dq = q.copy()
            dq[i] += eps
            J[:, i] = (self._stack(dq, w) - r0) / eps
        return r0, J

    def solve(self, q, iters=100, irls=5, tol=1e-9):
        """Levenberg-Marquardt on the logit-bounded parameters with
        iteratively reweighted robust weights."""
        q = np.array(q, float)
        n = len(self.residuals(q)[0])
        w = np.ones(n)
        for outer in range(irls):
            lam = 1e-3
            c = self.cost(q, w)
            for it in range(iters):
                r, J = self.jac(q, w)
                A = J.T @ J
                g = J.T @ r
                D = np.diag(np.diag(A)) + 1e-9 * np.eye(len(q))
                rel = 0.0
                improved = False
                for _ in range(10):
                    step = np.linalg.solve(A + lam * D, -g)
                    qn = np.clip(q + step, -14, 14)
                    cn = self.cost(qn, w)
                    if cn < c:
                        improved, rel = True, (c - cn) / max(c, 1e-12)
                        q, c, lam = qn, cn, max(lam / 3, 1e-9)
                        break
                    lam *= 4
                if not improved or rel < tol:
                    break
            if self.robust == "none":
                break
            nw = self.weights(self.residuals(q)[0])
            done = np.max(np.abs(nw - w)) < 1e-3
            w = nw
            if done:
                break
        self.w = w
        return q, self.cost(q, w)


def initial_values(ctx, v, focal=None):
    pri = v["_priors"]
    val = {k: (pri[k]["mean"] if pri[k]["mean"] is not None else 0.5 * (pri[k]["min"] + pri[k]["max"]))
           for k in PARAMS}
    if focal is not None:
        val["focal_mm"] = focal
    if pri["focal_mm"]["mean"] is None and focal is None:
        val["focal_mm"] = math.sqrt(pri["focal_mm"]["min"] * pri["focal_mm"]["max"])
    pts = [p for p in v["_points"] if p["use"] == "fit"]
    X = np.array([ctx["lm"][p["name"]] for p in pts])
    obs = np.array([p["xy"] for p in pts])
    R, _ = look_basis(val["azimuth_deg"], val["elevation_deg"], val["roll_deg"])
    Xc = (X - X.mean(0)) @ R.T
    s3 = np.sqrt((Xc[:, :2] ** 2).sum(1).mean())
    s2 = np.sqrt(((obs - obs.mean(0)) ** 2).sum(1).mean())
    f_px = val["focal_mm"] / v["_sensor"] * max(v["size"])
    if pri["distance"]["mean"] is None or pri["distance"]["sigma"] is None:
        val["distance"] = f_px * s3 / max(s2, 1e-6)
    lo, hi = pri["distance"]["min"], pri["distance"]["max"]
    val["distance"] = min(max(val["distance"], lo + 1e-3 * (hi - lo)), hi - 1e-3 * (hi - lo))
    cam = Camera(val, v["size"], v["_sensor"], ctx["pivot"])
    off = (obs.mean(0) - cam.project(X).mean(0)) * cam.depth(X).mean() / f_px
    for k, o in (("target_x", -off[0]), ("target_y", -off[1])):
        lo, hi = pri[k]["min"], pri[k]["max"]
        val[k] = min(max(val[k] + o, lo + 1e-3 * (hi - lo)), hi - 1e-3 * (hi - lo))
    for k in PARAMS:
        lo, hi = pri[k]["min"], pri[k]["max"]
        if hi > lo:
            val[k] = min(max(val[k], lo + 1e-4 * (hi - lo)), hi - 1e-4 * (hi - lo))
    return val


def fit_single(ctx, v, robust, k, fixed=None, drop=None, starts=None):
    prob = Problem(ctx, [v], robust, k, fixed=fixed, drop=drop)
    best = None
    pri = v["_priors"]
    az = pri["azimuth_deg"]
    seeds = starts or []
    if not seeds:
        az_list = [az["mean"]] if az["fixed"] else sorted({
            az["mean"], min(az["max"], az["mean"] + 0.4 * (az["max"] - az["mean"])),
            max(az["min"], az["mean"] - 0.4 * (az["mean"] - az["min"]))})
        fpr = pri["focal_mm"]
        if fpr["fixed"]:
            f_list = [fpr["mean"]]
        elif fpr["mean"] is not None and fpr["sigma"]:
            f_list = [fpr["mean"]]
        else:
            f_list = list(np.geomspace(max(fpr["min"], 18.0), min(fpr["max"], 400.0), 4))
        for a in az_list:
            for f in f_list:
                val = initial_values(ctx, dict(v, _priors=dict(pri, azimuth_deg=dict(az, mean=a))), f)
                val["azimuth_deg"] = a
                seeds.append(val)
    screened = []
    for val in seeds:
        val = {kk: val[kk] for kk in PARAMS}
        for (vn, kk), fv in (fixed or {}).items():
            val[kk] = fv
        q0 = prob.q_from({v["_name"]: val})
        if len(seeds) > 1:  # cheap screening pass, then refine the best two starts
            q0, c0 = prob.solve(q0, iters=30, irls=2, tol=1e-6)
            screened.append((c0, q0))
        else:
            screened.append((0.0, q0))
    screened.sort(key=lambda t: t[0])
    for _, q0 in screened[:2]:
        q, c = prob.solve(q0)
        if best is None or c < best[1]:
            best = (q, c, prob.w.copy())
    prob.w = best[2]
    return prob, best[0], best[1]


# ---------------------------------------------------------------- report
def covariance(prob, q):
    """Parameter covariance in natural units (Gauss-Newton at the robust
    weights) and, per parameter, the variance it would have without its own
    prior while every other prior stays in place."""
    w = prob.w
    n = len(q)
    names = [None] * n
    for (vn, k), i in prob.slots.items():
        names[i] = (vn, k)
    if n == 0:
        return np.zeros((0, 0)), names, np.zeros(0)
    info = [prob.info[i][0] for i in range(n)]
    vals = np.array([pr["min"] + (pr["max"] - pr["min"]) * _sig(q[i]) for i, pr in enumerate(info)])

    def resid(vv):
        qq = np.array([_logit((vv[i] - info[i]["min"]) / (info[i]["max"] - info[i]["min"])) for i in range(n)])
        r, pri = prob.residuals(qq)
        return np.concatenate([w * r, pri])

    J = []
    for i in range(n):
        h = max(abs(vals[i]) * 1e-6, 1e-7)
        vp, vm = vals.copy(), vals.copy()
        vp[i] += h
        vm[i] -= h
        J.append((resid(vp) - resid(vm)) / (2 * h))
    J = np.array(J).T
    A = J.T @ J
    # A tiny ridge keeps unobserved directions at a huge variance (pinv would report zero).
    ridge = np.eye(n) * (1e-12 * max(np.max(np.diag(A)), 1e-30))

    def inv(M):
        try:
            return np.linalg.inv(M + ridge)
        except np.linalg.LinAlgError:
            return np.full((n, n), np.inf)

    cov = inv(A)
    own = np.diag(cov).copy()
    for i, pr in enumerate(info):
        if pr.get("sigma"):
            Ai = A.copy()
            Ai[i, i] -= 1.0 / pr["sigma"] ** 2
            own[i] = inv(Ai)[i, i]
    return cov, names, own


def view_report(ctx, prob, q, v, loo, opts):
    cam = prob.camera(q, v)
    pts = v["_points"]
    X = np.array([ctx["lm"][p["name"]] for p in pts])
    pred = cam.project(X)
    depth = cam.depth(X)
    fit_names = [p["name"] for p in pts if p["use"] == "fit"]
    wmap = dict(zip(fit_names, prob.w.reshape(-1, 2)[:len(fit_names)].min(1))) if len(prob.views) == 1 else {}
    if len(prob.views) > 1:
        off = 0
        for vv in prob.views:
            names = [p["name"] for p in vv["_points"] if p["use"] == "fit"]
            if vv is v:
                wmap = dict(zip(names, prob.w[off:off + 2 * len(names)].reshape(-1, 2).min(1)))
            off += 2 * len(names)
    rows = []
    for p, pr, z in zip(pts, pred, depth):
        d = pr - np.array(p["xy"])
        row = {"name": p["name"], "use": p["use"], "group": p["group"], "conf": p["conf"],
               "observed_px": p["xy_input"], "predicted_px": (pr - (np.array(p["xy"]) - np.array(p["xy_input"]))).tolist(),
               "residual_px": d.tolist(), "error_px": float(np.hypot(*d)),
               "sigma_px": p["sigma_px"], "error_sigma": float(np.hypot(*d) / p["sigma_px"]),
               "depth_m": float(z)}
        if p["name"] in wmap:
            row["robust_weight"] = float(wmap[p["name"]])
        if p["name"] in loo:
            row["loo_residual_px"] = loo[p["name"]].tolist()
            row["loo_error_px"] = float(np.hypot(*loo[p["name"]]))
        rows.append(row)
    fit = [r for r in rows if r["use"] == "fit"]
    hold = [r for r in rows if r["use"] == "holdout"]
    med = lambda xs: float(np.median(xs)) if len(xs) else None
    summary = {
        "n_fit": len(fit), "n_holdout": len(hold),
        "median_fit_px": med([r["error_px"] for r in fit]),
        "rms_fit_px": float(np.sqrt(np.mean([r["error_px"] ** 2 for r in fit]))),
        "max_fit_px": float(max(r["error_px"] for r in fit)),
        "median_loo_px": med([r["loo_error_px"] for r in fit if "loo_error_px" in r]),
        "median_holdout_px": med([r["error_px"] for r in hold]),
        "max_holdout_px": float(max(r["error_px"] for r in hold)) if hold else None,
    }
    return cam, rows, summary


def diagnose(ctx, prob, q, v, cam, rows, summary, opts, cov, cov_data, names):
    flags = []
    warn_px = opts.warn_px
    fit = [r for r in rows if r["use"] == "fit"]
    if summary["median_fit_px"] > warn_px:
        flags.append(("poor-fit", f"median fit error {summary['median_fit_px']:.1f}px exceeds {warn_px}px"))
    if summary["median_loo_px"] is not None and summary["median_loo_px"] > max(
            opts.loo_ratio * summary["median_fit_px"], summary["median_fit_px"] + 2.0):
        flags.append(("unstable", f"leave-one-out median {summary['median_loo_px']:.1f}px vs fit "
                      f"{summary['median_fit_px']:.1f}px: too few or poorly spread points for this camera"))
    if summary["median_holdout_px"] is not None and summary["median_holdout_px"] > max(
            2.0 * summary["median_fit_px"], summary["median_fit_px"] + 3.0, warn_px):
        flags.append(("holdout", f"held-out median {summary['median_holdout_px']:.1f}px vs fit "
                      f"{summary['median_fit_px']:.1f}px"))
    if len(fit) < 6:
        flags.append(("few-points", f"only {len(fit)} fit points for up to 9 camera parameters; priors decide the rest"))
    for r in fit:
        if r["error_sigma"] > opts.outlier_sigma and r["error_px"] > warn_px:
            flags.append(("outlier", f"{r['name']} misses by {r['error_px']:.1f}px "
                          f"({r['error_sigma']:.1f} sigma, weight {r.get('robust_weight', 1):.2f})"))
    for r in rows:
        if r["depth_m"] <= 0:
            flags.append(("behind-camera", f"{r['name']} is behind the camera"))
    # systematic drift
    res = np.array([r["residual_px"] for r in fit])
    mean = res.mean(0)
    if np.hypot(*mean) > max(1.0, 0.5 * summary["median_fit_px"]):
        flags.append(("drift", f"mean residual ({mean[0]:+.1f},{mean[1]:+.1f})px: a bound or tight prior "
                      "holds the camera; check translation, shift and azimuth priors"))
    obs = np.array([r["observed_px"] for r in fit])
    rad = obs - obs.mean(0)
    radial = float((res * rad).sum() / max((rad * rad).sum(), 1e-9))
    if abs(radial) > 0.02 and abs(radial) * np.sqrt((rad ** 2).sum(1).mean()) > max(1.0, 0.5 * summary["median_fit_px"]):
        flags.append(("scale", f"radial residual trend {radial:+.3f}: projected landmarks are "
                      f"{'larger' if radial > 0 else 'smaller'} than the image spread; scale prior or bound binding"))
    # clustered errors
    groups = {}
    for r in fit + [r for r in rows if r["use"] == "holdout"]:
        groups.setdefault(r["group"], []).append(r)
    gsum = {}
    base = summary["median_fit_px"]
    for g, rs in groups.items():
        gm = np.mean([r["residual_px"] for r in rs], 0)
        ge = float(np.median([r["error_px"] for r in rs]))
        gsum[g] = {"n": len(rs), "mean_residual_px": gm.tolist(), "median_error_px": ge}
        if len(rs) >= 2 and ge > max(2.0 * base, base + 3.0) and np.hypot(*gm) > 0.6 * ge:
            flags.append(("cluster", f"group '{g}' (n={len(rs)}) shares a {np.hypot(*gm):.1f}px offset "
                          f"({gm[0]:+.1f},{gm[1]:+.1f}): local shape or landmark-definition mismatch, not the camera"))
    # spatial clusters: neighbouring landmarks (in 3D) that miss in the same direction
    # held-out points join here: they cannot have bent the camera
    big = [r for r in rows if r["error_px"] > max(2.0 * base, base + 3.0)]
    if len(big) >= 2:
        P = np.array([ctx["lm"][r["name"]] for r in big])
        D = np.array([r["residual_px"] for r in big])
        U = D / np.linalg.norm(D, axis=1)[:, None]
        near = (np.linalg.norm(P[:, None] - P[None], axis=2) < opts.cluster_radius * ctx["size_m"]) & (U @ U.T > 0.8)
        seen = set()
        for i in range(len(big)):
            if i in seen:
                continue
            comp, stack = set(), [i]
            while stack:
                j = stack.pop()
                if j in comp:
                    continue
                comp.add(j)
                stack.extend(np.nonzero(near[j])[0].tolist())
            seen |= comp
            if len(comp) >= 2:
                idx = sorted(comp)
                gm = D[idx].mean(0)
                flags.append(("region", "neighbouring landmarks " + ", ".join(big[j]["name"] for j in idx)
                              + f" all miss by about ({gm[0]:+.1f},{gm[1]:+.1f})px: a local sculpt or landmark "
                              "definition differs here; the camera cannot absorb it"))
    # bounds and prior domination
    pvals = prob.params(q, v)
    std = {}
    for i, key in enumerate(names):
        if key[0] != v["_name"] and v["_name"] not in prob.info[i][1]:
            continue
        k = key[1]
        pr = prob.info[i][0]
        s = float(np.sqrt(max(cov[i, i], 0)))
        sd = float(np.sqrt(max(cov_data[i], 0))) if np.isfinite(cov_data[i]) else float("inf")
        std[k] = {"posterior": s, "without_own_prior": sd}
        span = pr["max"] - pr["min"]
        val = pvals[k]
        if min(val - pr["min"], pr["max"] - val) < 0.01 * span:
            flags.append(("at-bound", f"{k}={val:.4g} sits on its bound [{pr['min']:.4g}, {pr['max']:.4g}]"))
        if k in ("azimuth_deg", "elevation_deg", "distance", "focal_mm") and pr.get("sigma") and sd > 0.7 * pr["sigma"]:
            flags.append(("prior-dominated", f"{k}: the landmarks alone give +/-{sd:.3g}; result follows the prior "
                          f"({pr['mean']:.4g} +/- {pr['sigma']:.3g})"))
    idx = {key[1]: i for i, key in enumerate(names) if key[0] == v["_name"] or v["_name"] in prob.info[i][1]}
    corr = {}
    for a, b in (("focal_mm", "distance"), ("target_x", "shift_x"), ("target_y", "shift_y"),
                 ("azimuth_deg", "target_x")):
        if a in idx and b in idx:
            i, j = idx[a], idx[b]
            den = math.sqrt(max(cov[i, i] * cov[j, j], 1e-300))
            c = float(cov[i, j] / den)
            corr[f"{a}~{b}"] = c
            if a == "focal_mm" and abs(c) > 0.98:
                rel = std.get("focal_mm", {}).get("posterior", 0) / max(pvals["focal_mm"], 1e-9)
                n_share = len(prob.info[i][1])
                if rel > opts.lens_rel:
                    advice = (f"already shared by {n_share} views; add a lens prior or wider-angle evidence"
                              if n_share > 1 else "give a lens prior or share the lens across views")
                    flags.append(("lens-undetermined", f"focal and distance trade off (r={c:+.3f}); focal "
                                  f"{pvals['focal_mm']:.0f}mm +/-{100 * rel:.0f}%: perspective is weakly observed, "
                                  + advice))
    return [{"code": c, "message": m} for c, m in flags], gsum, std, corr


def side_swap_test(ctx, v, opts, base_median):
    pts = v["_points"]
    swapped, n = [], 0
    for p in pts:
        other = swap_side(p["name"])
        if other and other in ctx["lm"]:
            swapped.append(dict(p, name=other))
            n += 1
        else:
            swapped.append(p)
    if n < 3 or sum(p["use"] == "fit" for p in pts) < 7:
        return {"skipped": f"needs 3 or more swappable and 7 or more fit points (has {n})"}
    vv = dict(v, _points=swapped)
    try:
        prob, q, c = fit_single(ctx, vv, opts.robust, opts.robust_scale)
    except Exception:
        return None
    cam = prob.camera(q, vv)
    fit = [p for p in swapped if p["use"] == "fit"]
    err = np.hypot(*(cam.project(np.array([ctx["lm"][p["name"]] for p in fit])) - np.array([p["xy"] for p in fit])).T)
    med = float(np.median(err))
    return {"swapped_points": n, "median_fit_px_if_swapped": med,
            "suspect": bool(med < 0.6 * base_median and base_median - med > 2.0)}


def leave_one_out(ctx, prob_single_factory, v, q_vals, opts, fixed):
    out = {}
    fit = [p for p in v["_points"] if p["use"] == "fit"]
    if len(fit) <= 4:
        return out
    for p in fit:
        prob, q, c = fit_single(ctx, v, opts.robust, opts.robust_scale, fixed=fixed,
                                drop={(v["_name"], p["name"])}, starts=[dict(q_vals)])
        cam = prob.camera(q, v)
        out[p["name"]] = cam.project(ctx["lm"][p["name"]])[0] - np.array(p["xy"])
    return out


def register(case, opts, base=Path(".")):
    ctx = load_case(case, base)
    results = {}
    # 1. independent per-view fits
    single = {}
    for v in ctx["views"]:
        single[v["_name"]] = fit_single(ctx, v, opts.robust, opts.robust_scale)
    # 2. joint refinement for shared parameters
    joint = None
    if any(ctx["shared"].values()):
        prob = Problem(ctx, ctx["views"], opts.robust, opts.robust_scale)
        start = {v["_name"]: single[v["_name"]][0].params(single[v["_name"]][1], v) for v in ctx["views"]}
        # A long-lens profile may be nearly orthographic. Moving its focal
        # length to a common value without updating the distance can put
        # the entire face outside the solver's convergence region.
        by_name = {v["_name"]: v for v in ctx["views"]}
        together = {n for g in ctx["shared"].get("distance", []) for n in g}
        for k, groups in ctx["shared"].items():
            for g in groups:
                med = float(np.median([start[n][k] for n in g]))
                for n in g:
                    if k == "focal_mm" and n not in together:
                        v = by_name[n]
                        pri = v["_priors"]["distance"]
                        if not pri["fixed"]:
                            val = start[n]
                            camera = Camera(val, v["size"], v["_sensor"], ctx["pivot"])
                            X = [ctx["lm"][p["name"]] for p in v["_points"] if p["use"] == "fit"]
                            depth = float(camera.depth(X).mean())
                            d = val["distance"] + (med / val[k] - 1.) * depth
                            pad = (pri["max"] - pri["min"]) * 1.e-5
                            val["distance"] = min(pri["max"] - pad, max(pri["min"] + pad, d))
                    start[n][k] = med
        q, c = prob.solve(prob.q_from(start))
        joint = (prob, q)
    for v in ctx["views"]:
        vn = v["_name"]
        if joint:
            prob, q = joint
            vals = prob.params(q, v)
            fixed = {(vn, k): vals[k] for g_k, groups in ctx["shared"].items()
                     for g in groups if vn in g for k in [g_k]}
        else:
            prob, q, _ = single[vn]
            vals = prob.params(q, v)
            fixed = {}
        loo = leave_one_out(ctx, None, v, vals, opts, fixed) if opts.loo else {}
        cam, rows, summary = view_report(ctx, prob, q, v, loo, opts)
        cov, names, cov_d = covariance(prob, q)
        flags, groups, std, corr = diagnose(ctx, prob, q, v, cam, rows, summary, opts, cov, cov_d, names)
        swap = side_swap_test(ctx, v, opts, summary["median_fit_px"]) if opts.side_test else None
        if swap and swap.get("suspect"):
            flags.append({"code": "side-swap", "message":
                          f"swapping left/right labels fits better ({swap['median_fit_px_if_swapped']:.1f}px vs "
                          f"{summary['median_fit_px']:.1f}px): check physical side, image mirroring and model.left"})
        indep = single[vn][0].params(single[vn][1], v)
        results[vn] = {
            "image": v.get("image"), "size": v["size"], "role": v.get("role", "fit"),
            "pixel_convention": v.get("pixel_convention", case.get("pixel_convention", "index")),
            "pose": {k: vals[k] for k in ("azimuth_deg", "elevation_deg", "roll_deg")},
            "distance_m": vals["distance"], "distance_model_units": vals["distance"] / ctx["to_m"],
            "target_offset_m": [vals["target_x"], vals["target_y"]],
            "lens": cam.lens(), "blender": cam.blender(ctx["M"], ctx["to_m"]),
            "summary": summary, "flags": flags, "groups": groups,
            "std": std, "correlation": corr, "side_swap_test": swap,
            "independent_fit": {"params": indep} if joint else None,
            "points": rows,
            "priors": {k: v["_priors"][k] for k in PARAMS},
        }
    lm_model = {n: ((ctx["M"].T @ p)).tolist() for n, p in ctx["lm"].items()}
    out = {
        "schema": SCHEMA + "-result",
        "model": {"units": ctx["units"], "up": ctx["model"].get("up", "+Z"), "forward": ctx["model"]["forward"],
                  "left": _axis_name(ctx["M"].T @ [1, 0, 0]),
                  "landmarks_m": lm_model, "pivot_m": (ctx["M"].T @ ctx["pivot"]).tolist(),
                  "rms_radius_m": ctx["size_m"]},
        "conventions": {
            "pixels": "original image pixels, origin upper left, +x right, +y down; reported in the case's "
                      "pixel convention",
            "azimuth": "0 = front, + toward the character's right side; elevation + above",
            "blender": "matrix_world in the model frame in metres; sensor_fit AUTO; shift in units of the larger side",
        },
        "options": {"robust": opts.robust, "robust_scale_sigma": opts.robust_scale, "shared": ctx["shared"],
                    "warn_px": opts.warn_px},
        "warnings": ctx["warnings"],
        "views": results,
        "overall": overall(results),
    }
    return out


def overall(results):
    allfit = [r["error_px"] for v in results.values() for r in v["points"] if r["use"] == "fit"]
    allloo = [r["loo_error_px"] for v in results.values() for r in v["points"] if "loo_error_px" in r]
    allhold = [r["error_px"] for v in results.values() for r in v["points"] if r["use"] == "holdout"]
    med = lambda xs: float(np.median(xs)) if xs else None
    return {"median_fit_px": med(allfit), "median_loo_px": med(allloo), "median_holdout_px": med(allhold),
            "views_flagged": {k: [f["code"] for f in v["flags"]] for k, v in results.items() if v["flags"]}}


# ---------------------------------------------------------------- output
def text_report(res):
    lines = []
    for w in res["warnings"]:
        lines.append(f"WARNING {w}")
    for vn, v in res["views"].items():
        s, l, p = v["summary"], v["lens"], v["pose"]
        loo = "-" if s["median_loo_px"] is None else f"{s['median_loo_px']:.1f}"
        hold = "-" if s["median_holdout_px"] is None else f"{s['median_holdout_px']:.1f}"
        lines.append(f"{vn}: az {p['azimuth_deg']:+.1f} el {p['elevation_deg']:+.1f} roll {p['roll_deg']:+.1f} "
                     f"dist {v['distance_m']:.3f}m  lens {l['focal_mm']:.1f}mm/{l['sensor_width_mm']:g} "
                     f"(hfov {l['hfov_deg']:.1f}) shift {l['shift_x']:+.4f},{l['shift_y']:+.4f}")
        lines.append(f"    px median fit {s['median_fit_px']:.1f} (n={s['n_fit']}) loo {loo} "
                     f"holdout {hold} (n={s['n_holdout']}) max fit {s['max_fit_px']:.1f}")
        for f in v["flags"]:
            lines.append(f"    ! {f['code']}: {f['message']}")
    o = res["overall"]
    lines.append("overall median fit {} loo {} holdout {}".format(
        *[("-" if o[k] is None else f"{o[k]:.1f}px") for k in ("median_fit_px", "median_loo_px", "median_holdout_px")]))
    return "\n".join(lines)


def write_svg(res, vn, path, image_href=None, gain=1.0):
    v = res["views"][vn]
    W, H = v["size"]
    s = max(W, H) / 900.0
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
           f'viewBox="0 0 {W} {H}" width="{W / s:.0f}" height="{H / s:.0f}">']
    if image_href:
        out.append(f'<image href="{image_href}" xlink:href="{image_href}" x="0" y="0" width="{W}" height="{H}" opacity="0.75"/>')
    else:
        out.append(f'<rect width="{W}" height="{H}" fill="#222"/>')
    sm = v["summary"]
    out.append(f'<text x="{8 * s}" y="{22 * s}" font-size="{16 * s}" fill="#fff" stroke="#000" stroke-width="{0.3 * s}">'
               f'{escape(vn)}: median fit {sm["median_fit_px"]:.1f}px, loo {sm["median_loo_px"] or 0:.1f}px; '
               f'arrows x{gain:g} observed to predicted</text>')
    for r in v["points"]:
        ox, oy = r["observed_px"]
        px, py = r["predicted_px"]
        col = "#3f3" if r["use"] == "fit" else "#3cf"
        out.append(f'<circle cx="{ox}" cy="{oy}" r="{4 * s}" fill="none" stroke="{col}" stroke-width="{1.5 * s}"/>')
        ex, ey = ox + gain * (px - ox), oy + gain * (py - oy)
        out.append(f'<line x1="{ox}" y1="{oy}" x2="{ex}" y2="{ey}" stroke="#f33" stroke-width="{1.5 * s}"/>')
        out.append(f'<path d="M{px - 3 * s},{py} h{6 * s} M{px},{py - 3 * s} v{6 * s}" stroke="#ff3" stroke-width="{s}"/>')
        out.append(f'<text x="{ox + 5 * s}" y="{oy - 5 * s}" font-size="{10 * s}" fill="{col}">{escape(r["name"])} {r["error_px"]:.1f}</text>')
    out.append("</svg>")
    Path(path).write_text("\n".join(out), "utf8")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("case")
    ap.add_argument("--out", required=True)
    ap.add_argument("--svg-dir", help="write one residual overlay SVG per view")
    ap.add_argument("--svg-gain", type=float, default=3.0, help="arrow magnification in overlays")
    ap.add_argument("--robust", choices=("cauchy", "huber", "none"), default="cauchy")
    ap.add_argument("--robust-scale", type=float, default=2.0, help="robust loss scale in sigma units")
    ap.add_argument("--warn-px", type=float, default=6.0, help="median error that counts as a poor fit")
    ap.add_argument("--outlier-sigma", type=float, default=3.0)
    ap.add_argument("--loo-ratio", type=float, default=2.0)
    ap.add_argument("--cluster-radius", type=float, default=0.45,
                    help="3D neighbourhood for region flags, as a fraction of the landmark RMS radius")
    ap.add_argument("--lens-rel", type=float, default=0.15,
                    help="flag the lens when its relative standard deviation exceeds this")
    ap.add_argument("--no-loo", dest="loo", action="store_false")
    ap.add_argument("--no-side-test", dest="side_test", action="store_false")
    ap.add_argument("--quiet", action="store_true")
    opts = ap.parse_args(argv)
    if Path(opts.case).resolve() == Path(opts.out).resolve():
        ap.error("Choose a separate result path. Never overwrite the input case.")
    case_path = Path(opts.case)
    case = json.loads(case_path.read_text("utf8"))
    try:
        res = register(case, opts, case_path.parent)
    except CaseError as e:
        print(f"case error: {e}", file=sys.stderr)
        return 2
    res["case"] = str(case_path.resolve())
    Path(opts.out).parent.mkdir(parents=True, exist_ok=True)
    Path(opts.out).write_text(json.dumps(res, indent=1), "utf8")
    if opts.svg_dir:
        d = Path(opts.svg_dir)
        d.mkdir(parents=True, exist_ok=True)
        for index, (vn, v) in enumerate(res["views"].items(), 1):
            slug = re.sub(r"[^0-9A-Za-z_-]+", "-", vn).strip("-")[:64] or "view"
            slug = f"{index:03}-{slug}"
            href = None
            if v.get("image"):
                ip = Path(v["image"])
                if not ip.is_absolute():
                    ip = (case_path.parent / ip).resolve()
                href = ip.as_uri() if ip.exists() else None
            write_svg(res, vn, d / f"{slug}.svg", href, opts.svg_gain)
    if not opts.quiet:
        print(text_report(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
