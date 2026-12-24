#!/usr/bin/env python3
"""Cautious landmark fit for an editable mesh: core maths, NumPy only.

Moves named anchor points on a mesh toward targets measured in registered 2D
views (triangulated in 3D) or supplied directly in 3D, then spreads the
accepted anchor displacements over a limited region with a smooth compactly
supported field. It never invents a direction the evidence does not fix:
displacement components the views cannot determine (depth along nearly
parallel rays, a single view) are removed, and every refusal is reported.

All positions here are world-space (the frame of the registered cameras).
The Blender side (``blender_landmark_fit.py``) converts to and from the
object's local coordinates.

Conventions
- Cameras follow Blender: ``matrix_world`` (looks down local -Z, +Y up),
  ``lens_mm``, ``sensor_width_mm``/``sensor_height_mm``, ``sensor_fit``
  AUTO/HORIZONTAL/VERTICAL, ``shift_x``/``shift_y`` in units of the
  sensor-fit image side, square pixels, no distortion.
- Pixels: origin upper left, +x right, +y down. ``pixel_convention`` "index"
  (default) means an integer is a pixel centre; "continuous" puts pixel
  edges on integers.
- Observation ``use``: "fit" (default) is the only value that is optimised.
  "holdout" is evaluated only. "ignore", "occluded" and "missing" are never
  used. Points without finite ``xy`` count as missing.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

import numpy as np

SCHEMA = "landmark-fit/1"
USABLE = ("fit",)
EVALUATE = ("holdout",)
NEVER = ("ignore", "occluded", "missing")


class FitError(ValueError):
    pass


# ------------------------------------------------------------------ cameras
@dataclass
class Camera:
    name: str
    R: np.ndarray        # 3x3, columns are the camera axes in world space
    C: np.ndarray        # camera centre, world
    f_px: float
    cx: float            # principal point, continuous pixels
    cy: float
    size: tuple
    offset: float = 0.5  # added to input pixels to make them continuous
    sigma_px: float = 0.0  # extra per-view uncertainty (camera error)
    flags: list = field(default_factory=list)

    @classmethod
    def from_blender(cls, name, spec):
        M = np.asarray(spec["matrix_world"], float)
        if M.shape != (4, 4):
            raise FitError(f"camera {name}: matrix_world must be 4x4")
        A = M[:3, :3]
        scale = np.linalg.norm(A, axis=0)
        if np.any(scale < 1e-12):
            raise FitError(f"camera {name}: zero scale in matrix_world")
        R = A / scale
        if abs(np.linalg.det(R) - 1.0) > 1e-3 or np.abs(R.T @ R - np.eye(3)).max() > 1e-3:
            raise FitError(f"camera {name}: matrix_world rotation is skewed or mirrored")
        W, H = (int(v) for v in spec["resolution"])
        fit = str(spec.get("sensor_fit", "AUTO")).upper()
        sw = float(spec.get("sensor_width_mm", spec.get("sensor_width", 36.0)))
        sh = float(spec.get("sensor_height_mm", spec.get("sensor_height", 24.0)))
        lens = float(spec.get("lens_mm", spec.get("lens")))
        if fit == "AUTO":
            D, S = max(W, H), sw
        elif fit == "HORIZONTAL":
            D, S = W, sw
        elif fit == "VERTICAL":
            D, S = H, sh
        else:
            raise FitError(f"camera {name}: unknown sensor_fit {fit}")
        if float(spec.get("pixel_aspect", 1.0)) != 1.0:
            raise FitError(f"camera {name}: only square pixels are supported")
        f_px = lens / S * D
        cx = W / 2 - float(spec.get("shift_x", 0.0)) * D
        cy = H / 2 + float(spec.get("shift_y", 0.0)) * D
        conv = spec.get("pixel_convention", "index")
        return cls(name, R, M[:3, 3].copy(), f_px, cx, cy, (W, H),
                   0.5 if conv == "index" else 0.0, float(spec.get("sigma_px", 0.0)))

    def cam(self, X):
        return (np.atleast_2d(X) - self.C) @ self.R    # camera-local coords

    def depth(self, X):
        return -self.cam(X)[:, 2]

    def project(self, X):
        """Continuous pixel coordinates; NaN behind the camera."""
        Xc = self.cam(X)
        z = -Xc[:, 2]
        bad = z <= 1e-9
        z = np.where(bad, np.nan, z)
        u = self.f_px * Xc[:, 0] / z + self.cx
        v = -self.f_px * Xc[:, 1] / z + self.cy
        return np.column_stack([u, v])

    def jacobian(self, X):
        """d(u,v)/dX for one world point, 2x3."""
        Xc = self.cam(X)[0]
        z = -Xc[2]
        J_c = np.array([[self.f_px / z, 0.0, self.f_px * Xc[0] / z ** 2],
                        [0.0, -self.f_px / z, -self.f_px * Xc[1] / z ** 2]])
        return J_c @ self.R.T

    def ray(self, X):
        d = np.asarray(X, float) - self.C
        return d / np.linalg.norm(d)

    def to_input_px(self, uv):
        return np.asarray(uv) - self.offset


def cameras_from_registration(result, to_world=None, camera_sigma="loo"):
    """Cameras and observations from a ``multiview-registration`` result.

    ``camera_sigma``: "loo" inflates each view's pixel sigma by that view's
    median leave-one-out error (a measure of how well the camera itself is
    known), a number adds that many pixels, None adds nothing.
    """
    T = np.eye(4) if to_world is None else np.asarray(to_world, float)
    cams, obs = {}, {}
    for vname, v in result["views"].items():
        b = v["blender"]
        spec = {"matrix_world": (T @ np.asarray(b["matrix_world"], float)).tolist(),
                "lens_mm": b["lens"], "sensor_width_mm": b["sensor_width"],
                "sensor_fit": b.get("sensor_fit", "AUTO"),
                "shift_x": b.get("shift_x", 0.0), "shift_y": b.get("shift_y", 0.0),
                "resolution": b["resolution"],
                "pixel_convention": v.get("pixel_convention", "index")}
        if camera_sigma == "loo":
            spec["sigma_px"] = float(v.get("summary", {}).get("median_loo_px") or 0.0)
        elif camera_sigma:
            spec["sigma_px"] = float(camera_sigma)
        cam = Camera.from_blender(vname, spec)
        cam.flags = [f.get("code") for f in v.get("flags", [])]
        cams[vname] = cam
        pts = {}
        for p in v.get("points", []):
            pts[p["name"]] = {"xy": p.get("observed_px"), "use": p.get("use", "fit"),
                              "sigma_px": p.get("sigma_px", 3.0), "conf": p.get("conf")}
        obs[vname] = pts
    return cams, obs


def load_cameras(spec):
    cams = {}
    for name, c in spec.items():
        cams[name] = Camera.from_blender(name, c)
    return cams


# ------------------------------------------------------------------ options
DEFAULTS = {
    "min_views": 2,               # usable views needed for a triangulated target
    "min_ray_angle_deg": 5.0,     # widest pair of rays below this: depth unknown
    "max_target_std": None,       # world units; default max_shift / 3
    "prior_sigma": None,          # world units; default 5 * max_shift
    "outlier_sigma": 4.0,         # drop one observation above this (>= 3 views)
    "max_residual_sigma": 3.0,    # reject a target whose remaining residual exceeds this
    "noise_gate": 1.0,            # zero a displacement component below k * its std
    "max_worsening_sigma": 1.0,   # no used view may get worse than this
    "max_shift": None,            # world units; default 0.05 * mesh rms radius
    "max_shift_policy": "reject",  # or "clamp"
    "max_strain": 0.5,            # |d_a - d_b| / |a - b| allowed between anchors
    "pin_policy": "clamp",        # an anchor too close to a pin: clamp or reject
    "radius": None,               # support radius; default 0.25 * mesh rms radius
    "max_pin_centers": 256,
    "pin_boundary": False,        # pin open-boundary vertices (seams to other parts)
    "exclude_conf": ["occluded-estimate", "occluded", "guess"],
    "exclude_flags": [],          # views whose registration flags include these are skipped
    "max_flip_backtracks": 4,
    "occlusion": "exclude",       # model-based occlusion: exclude | warn | off
    "occlusion_tolerance": None,  # world units; default 0.03 * mesh rms radius
}


def resolve_options(opts, rms_radius):
    unknown = set(opts or {}) - set(DEFAULTS)
    if unknown:
        raise FitError(f"unknown limit options: {sorted(unknown)}")
    o = dict(DEFAULTS)
    o.update({k: v for k, v in (opts or {}).items() if v is not None})
    if o["max_shift"] is None:
        o["max_shift"] = 0.05 * rms_radius
    if o["radius"] is None:
        o["radius"] = 0.25 * rms_radius
    if o["max_target_std"] is None:
        o["max_target_std"] = o["max_shift"] / 3.0
    if o["occlusion_tolerance"] is None:
        o["occlusion_tolerance"] = 0.03 * rms_radius
    if o["prior_sigma"] is None:
        o["prior_sigma"] = 5.0 * o["max_shift"]
    for k in ("max_shift", "radius", "max_target_std", "prior_sigma"):
        if not (o[k] > 0):
            raise FitError(f"{k} must be positive")
    if o["max_shift_policy"] not in ("reject", "clamp") or o["pin_policy"] not in ("reject", "clamp"):
        raise FitError("max_shift_policy / pin_policy must be reject or clamp")
    return o


# ------------------------------------------------------------------ targets
def _usable(o, cam, opts):
    if not isinstance(o, dict):
        o = {"xy": o}
    use = o.get("use", "fit")
    xy = o.get("xy")
    if use in NEVER:
        return None, use
    if xy is None or len(xy) != 2 or not np.all(np.isfinite(np.asarray(xy, float))):
        return None, "missing"
    if o.get("conf") in opts["exclude_conf"]:
        return None, f"conf:{o.get('conf')}"
    if any(f in opts["exclude_flags"] for f in cam.flags):
        return None, "view-flagged"
    if use not in USABLE + EVALUATE:
        raise FitError(f"observation use must be fit, holdout, ignore, occluded or missing, not {use}")
    return {"xy": np.asarray(xy, float) + cam.offset,
            "sigma": math.hypot(float(o.get("sigma_px", 3.0)), cam.sigma_px),
            "sigma_obs": float(o.get("sigma_px", 3.0)), "use": use}, use


def gather(anchor, cams, observations, opts, visibility=None):
    """Split one anchor's observations into fit / holdout / excluded."""
    fit, hold, excluded = [], [], []
    for vname, pts in observations.items():
        if anchor not in pts or vname not in cams:
            continue
        cam = cams[vname]
        o, why = _usable(pts[anchor], cam, opts)
        if o is None:
            excluded.append({"view": vname, "why": why})
            continue
        o["view"] = vname
        if visibility is not None and visibility.get(vname, {}).get(anchor) is False:
            if opts["occlusion"] == "exclude":
                excluded.append({"view": vname, "why": "occluded-by-model"})
                continue
            o["warn"] = "occluded-by-model"
        (fit if o["use"] == "fit" else hold).append(o)
    return fit, hold, excluded


def _solve_map(X0, obs, cams, prior_sigma, target3d=None, iters=30):
    """MAP point: reprojection + optional 3D target + isotropic prior at X0."""
    X = np.array(X0, float)
    for _ in range(iters):
        rows, res = [], []
        for o in obs:
            cam = cams[o["view"]]
            if cam.depth(X)[0] <= 0:
                return X, None, "behind-camera"
            rows.append(cam.jacobian(X) / o["sigma"])
            res.append((cam.project(X)[0] - o["xy"]) / o["sigma"])
        if target3d is not None:
            L = target3d["sqrt_info"]
            rows.append(L)
            res.append(L @ (X - target3d["xyz"]))
        rows.append(np.eye(3) / prior_sigma)
        res.append((X - X0) / prior_sigma)
        J = np.vstack(rows)
        r = np.concatenate(res)
        dx = np.linalg.lstsq(J, -r, rcond=None)[0]
        X = X + dx
        if np.linalg.norm(dx) < 1e-12 * (1 + np.linalg.norm(X)):
            break
    info = np.zeros((3, 3))
    for o in obs:
        Jv = cams[o["view"]].jacobian(X) / o["sigma"]
        info += Jv.T @ Jv
    if target3d is not None:
        info += target3d["sqrt_info"].T @ target3d["sqrt_info"]
    return X, info, None


def _residual_sigma(X, obs, cams, key="sigma"):
    return np.array([np.linalg.norm(cams[o["view"]].project(X)[0] - o["xy"]) / o[key]
                     for o in obs])


def _ray_angle(X, obs, cams):
    best = 0.0
    rays = [cams[o["view"]].ray(X) for o in obs]
    for i in range(len(rays)):
        for j in range(i + 1, len(rays)):
            best = max(best, math.degrees(math.acos(np.clip(rays[i] @ rays[j], -1, 1))))
    return best


def _target3d(spec):
    if spec is None:
        return None
    xyz = np.asarray(spec["xyz"], float)
    s = spec.get("sigma", None)
    if s is None:
        raise FitError("a 3D target needs sigma (scalar, per-axis or 3x3 covariance)")
    s = np.asarray(s, float)
    cov = np.diag(np.broadcast_to(s, 3) ** 2) if s.ndim <= 1 else s
    if cov.shape != (3, 3) or np.any(np.linalg.eigvalsh(cov) <= 0):
        raise FitError("3D target sigma must be positive")
    L = np.linalg.cholesky(np.linalg.inv(cov)).T
    return {"xyz": xyz, "sqrt_info": L, "cov": cov}


def estimate_target(name, X0, fit, cams, opts, target3d=None):
    """Robust MAP estimate with observability analysis. Returns a dict."""
    out = {"anchor": name, "n_fit_obs": len(fit), "views": [o["view"] for o in fit],
           "dropped_obs": [], "status": "ok", "notes": []}
    t3 = _target3d(target3d)
    if len(fit) == 0 and t3 is None:
        out.update(status="no-evidence", displacement=[0.0, 0.0, 0.0])
        return out
    if t3 is None and len(fit) < opts["min_views"]:
        out["notes"].append(f"only {len(fit)} usable view(s); depth cannot be measured")
    obs = list(fit)
    X, info, err = _solve_map(X0, obs, cams, opts["prior_sigma"], t3)
    if err:
        out.update(status=err, displacement=[0.0, 0.0, 0.0])
        return out
    # one robust drop: leave-one-out prediction of each observation
    if len(obs) >= 3:
        worst, worst_k = 0.0, None
        for k in range(len(obs)):
            rest = obs[:k] + obs[k + 1:]
            Xk, _, e = _solve_map(X0, rest, cams, opts["prior_sigma"], t3)
            if e:
                continue
            rk = _residual_sigma(Xk, [obs[k]], cams)[0]
            if rk > worst and _residual_sigma(Xk, rest, cams).max() <= opts["max_residual_sigma"]:
                worst, worst_k = rk, k
        if worst_k is not None and worst > opts["outlier_sigma"]:
            out["dropped_obs"].append({"view": obs[worst_k]["view"], "loo_sigma": float(worst)})
            obs = obs[:worst_k] + obs[worst_k + 1:]
            X, info, err = _solve_map(X0, obs, cams, opts["prior_sigma"], t3)
    rs = _residual_sigma(X, obs, cams) if obs else np.zeros(0)
    out["residual_sigma"] = rs.tolist()
    out["ray_angle_deg"] = _ray_angle(X, obs, cams) if len(obs) >= 2 else 0.0
    if rs.size and rs.max() > opts["max_residual_sigma"]:
        out.update(status="inconsistent", displacement=[0.0, 0.0, 0.0], estimate=X.tolist())
        out["notes"].append(
            f"observations disagree by {rs.max():.1f} sigma after the fit: likely a wrong "
            "correspondence, a mislabelled side, or a camera error")
        return out
    # observability: eigen-directions of the information matrix
    evals, evecs = np.linalg.eigh(info)
    std_data = np.where(evals > 1e-30, 1.0 / np.sqrt(np.maximum(evals, 1e-300)), np.inf)
    recovered = std_data <= opts["max_target_std"]
    if t3 is None and len(obs) >= 2 and out["ray_angle_deg"] < opts["min_ray_angle_deg"]:
        # the widest pair of rays is too narrow: trust no component along the mean ray
        mean_ray = sum(cams[o["view"]].ray(X) for o in obs)
        mean_ray /= np.linalg.norm(mean_ray)
        for k in range(3):
            if abs(evecs[:, k] @ mean_ray) > 0.5:
                recovered[k] = False
        out["notes"].append(f"rays meet at only {out['ray_angle_deg']:.1f} deg: depth not trusted")
    d_full = X - X0
    comp = evecs.T @ d_full
    keep = recovered.copy()
    gated = recovered & (np.abs(comp) < opts["noise_gate"] * std_data)
    keep &= ~gated
    d = evecs @ np.where(keep, comp, 0.0)
    # do no harm: a (partial) update may not worsen any used view by more than k sigma
    # (measured against each point's own sigma: camera error is shared by the view)
    if obs and np.any(d):
        e0 = _residual_sigma(X0, obs, cams, "sigma_obs")
        scale = 1.0
        for _ in range(5):
            worse = _residual_sigma(X0 + scale * d, obs, cams, "sigma_obs") - e0
            if worse.max() <= opts["max_worsening_sigma"]:
                break
            scale *= 0.5
        else:
            scale = 0.0
        if scale < 1.0:
            v = obs[int(np.argmax(_residual_sigma(X0 + d, obs, cams, "sigma_obs") - e0))]["view"]
            out["notes"].append(f"full update would worsen view {v} by more than "
                                f"{opts['max_worsening_sigma']} sigma; scaled to {scale:g}")
            out["worsening_scale"] = scale
            d = d * scale
            if scale == 0.0:
                out["status"] = "rejected-worsens-view"
    out.update(
        estimate=X.tolist(), displacement=d.tolist(), displacement_full=d_full.tolist(),
        directions=[{"axis": evecs[:, k].tolist(), "std": float(std_data[k]),
                     "component": float(comp[k]),
                     "state": ("unrecovered" if not recovered[k] else
                               "within-noise" if gated[k] else "used")}
                    for k in range(3)])
    unrec = [k for k in range(3) if not recovered[k]]
    if unrec:
        lost = float(np.linalg.norm(comp[unrec]))
        out["notes"].append(f"{len(unrec)} direction(s) not determined by the evidence; "
                            f"{lost:.4g} of the raw shift there was discarded")
        if out["status"] == "ok":
            out["status"] = "partial" if keep.any() else "unrecovered"
    elif not keep.any() and out["status"] == "ok":
        out["status"] = "within-noise"
        out["notes"].append("measured shift is below its own uncertainty: held in place")
    out["std_max_used"] = float(std_data[keep].max()) if keep.any() else None
    return out


# ------------------------------------------------------------------ geometry
def mesh_rms_radius(V):
    c = V.mean(0)
    return float(np.sqrt(((V - c) ** 2).sum(1).mean())) or 1.0


def boundary_vertices(n_verts, faces):
    """Vertices on edges used by exactly one face."""
    count = {}
    for f in faces:
        for i in range(len(f)):
            e = (min(f[i], f[i - 1]), max(f[i], f[i - 1]))
            count[e] = count.get(e, 0) + 1
    mask = np.zeros(n_verts, bool)
    for (a, b), c in count.items():
        if c == 1:
            mask[a] = mask[b] = True
    return mask


def wendland(q):
    q = np.clip(q, 0.0, 1.0)
    return (1 - q) ** 4 * (4 * q + 1)


def _farthest_sample(P, k, min_spacing):
    if len(P) <= 1:
        return np.arange(len(P))
    chosen = [0]
    d = np.linalg.norm(P - P[0], axis=1)
    while len(chosen) < k:
        i = int(np.argmax(d))
        if d[i] < min_spacing:
            break
        chosen.append(i)
        d = np.minimum(d, np.linalg.norm(P - P[i], axis=1))
    return np.array(chosen)


def edges_of(faces):
    es = set()
    for f in faces:
        for i in range(len(f)):
            a, b = f[i], f[i - 1]
            es.add((min(a, b), max(a, b)))
    return np.array(sorted(es), int).reshape(-1, 2)


def fan_triangles(faces):
    return np.array([(f[0], f[j], f[j + 1]) for f in faces for j in range(1, len(f) - 1)],
                    int).reshape(-1, 3)


def face_normals(V, faces):
    """Unnormalised normals of every fan triangle (a fold inside a polygon shows)."""
    T = fan_triangles(faces) if not isinstance(faces, np.ndarray) else faces
    return np.cross(V[T[:, 1]] - V[T[:, 0]], V[T[:, 2]] - V[T[:, 0]])


# ------------------------------------------------------------------ plan
def plan_fit(V, faces, anchors, cams, observations, targets3d=None, limits=None,
             pin_weight=None, region_weight=None, pinned_anchors=(), rigid_groups=(),
             visibility=None):
    """Compute a displacement field for mesh vertices V (world, Nx3).

    anchors: {name: {"index": [i...], "weight": [w...]}} into V.
    pin_weight / region_weight: per-vertex weights in [0, 1] or None.
    rigid_groups: list of index arrays that move as one translation.
    Returns (delta_world Nx3, report dict).
    """
    V = np.asarray(V, float)
    n = len(V)
    rms = mesh_rms_radius(V)
    opts = resolve_options(limits, rms)
    targets3d = targets3d or {}
    pin = np.zeros(n) if pin_weight is None else np.clip(np.asarray(pin_weight, float), 0, 1)
    region = np.ones(n) if region_weight is None else np.clip(np.asarray(region_weight, float), 0, 1)
    if opts["pin_boundary"]:
        pin = np.maximum(pin, boundary_vertices(n, faces).astype(float))
    report = {"schema": SCHEMA + "-report", "options": opts, "mesh_rms_radius": rms,
              "anchors": {}, "unrecoverable": [], "warnings": []}
    for vn, pts in observations.items():
        for a in pts:
            if a not in anchors:
                report["warnings"].append(f"view {vn}: observation {a} names no anchor; ignored")
    X0 = {}
    for name, a in anchors.items():
        idx = np.asarray(a["index"], int)
        w = np.asarray(a.get("weight", np.ones(len(idx))), float)
        if len(idx) == 0 or np.any(idx < 0) or np.any(idx >= n) or w.sum() <= 0:
            raise FitError(f"anchor {name}: bad vertex indices or weights")
        X0[name] = (V[idx] * w[:, None]).sum(0) / w.sum()

    # 1. targets
    est, holdouts = {}, {}
    for name in anchors:
        fit, hold, excl = gather(name, cams, observations, opts, visibility)
        e = estimate_target(name, X0[name], fit, cams, opts, targets3d.get(name))
        e["excluded_obs"] = excl
        e["holdout_views"] = [h["view"] for h in hold]
        e["fit_obs"] = fit
        holdouts[name] = hold
        est[name] = e

    # 2. per-anchor limits
    D = {k: np.asarray(e["displacement"], float) for k, e in est.items()}
    for name, e in est.items():
        mag = float(np.linalg.norm(D[name]))
        if mag > opts["max_shift"]:
            if opts["max_shift_policy"] == "reject":
                e["status"] = "rejected-too-large"
                e["notes"].append(f"wants {mag:.4g}, limit {opts['max_shift']:.4g}: "
                                  "sculpt by hand or check the correspondence")
                D[name] = np.zeros(3)
            else:
                D[name] *= opts["max_shift"] / mag
                e["notes"].append(f"clamped from {mag:.4g} to {opts['max_shift']:.4g}")
                e["clamped"] = True
        a_idx = np.asarray(anchors[name]["index"], int)
        a_pin = float(pin[a_idx].max())
        if name in pinned_anchors or a_pin >= 0.5:
            if np.linalg.norm(D[name]) > 0:
                e["notes"].append(f"pinned; evidence wanted {np.linalg.norm(D[name]):.4g}")
            e["status"] = "pinned"
            D[name] = np.zeros(3)

    # 3. pairwise conflicts (greedy, drop the worst offender)
    names = [k for k in D if np.linalg.norm(D[k]) > 0]
    while True:
        bad = {}
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                dist = np.linalg.norm(X0[a] - X0[b])
                if dist < 2 * opts["radius"]:
                    s = np.linalg.norm(D[a] - D[b]) / max(dist, 1e-12)
                    if s > opts["max_strain"]:
                        bad[a] = bad.get(a, 0) + s
                        bad[b] = bad.get(b, 0) + s
        if not bad:
            break
        worst = max(bad, key=lambda k: (bad[k], est[k].get("std_max_used") or 0))
        est[worst]["status"] = "rejected-conflict"
        est[worst]["notes"].append("its shift conflicts with a nearby anchor (strain "
                                   f"{bad[worst]:.2f} > {opts['max_strain']}): check both")
        D[worst] = np.zeros(3)
        names.remove(worst)

    # 4. pin centres near moving anchors; anchors measured as already right
    #    ("within-noise", every direction determined) hold still as well
    R = opts["radius"]
    moving = [k for k in names if np.linalg.norm(D[k]) > 0]
    held = [k for k, e in est.items() if e["status"] == "within-noise"]
    pin_mask = pin >= 0.5
    for name in anchors:
        if name in pinned_anchors:
            pin_mask[np.asarray(anchors[name]["index"], int)] = True
    pin_centres = np.zeros((0, 3))
    if moving and pin_mask.any():
        P = V[pin_mask]
        near = np.min(np.stack([np.linalg.norm(P - X0[k], axis=1) for k in moving]), 0) < R
        P = P[near]
        if len(P):
            pin_centres = P[_farthest_sample(P, opts["max_pin_centers"], 0.1 * R)]
    if moving and held:
        pin_centres = np.vstack([pin_centres] + [X0[k][None] for k in held])
    # pin clamp: an anchor may not stretch more than max_strain to its nearest pin
    for k in list(moving):
        if len(pin_centres):
            dist = float(np.linalg.norm(pin_centres - X0[k], axis=1).min())
            allowed = opts["max_strain"] * dist
            mag = float(np.linalg.norm(D[k]))
            if mag > allowed:
                if opts["pin_policy"] == "reject" or allowed < 1e-12:
                    est[k]["status"] = "rejected-near-pin"
                    D[k] = np.zeros(3)
                    moving.remove(k)
                else:
                    D[k] *= allowed / mag
                    est[k]["clamped"] = True
                est[k]["notes"].append(f"{dist:.4g} from a pinned vertex: shift limited to {allowed:.4g}")

    # 5. field, 6. folds: halve only the anchors whose support holds a fold
    def build(Dm):
        delta = np.zeros((n, 3))
        if not moving:
            return delta
        C = np.vstack([np.stack([X0[k] for k in moving]), pin_centres])
        T = np.vstack([np.stack([Dm[k] for k in moving]), np.zeros((len(pin_centres), 3))])
        Phi = wendland(np.linalg.norm(C[:, None] - C[None], axis=2) / R)
        Wt = np.linalg.solve(Phi + 1e-9 * np.eye(len(C)), T)
        lo, hi = C.min(0) - R, C.max(0) + R
        cand = np.where(np.all((V >= lo) & (V <= hi), axis=1))[0]
        for s in range(0, len(cand), 20000):
            ids = cand[s:s + 20000]
            phi = wendland(np.linalg.norm(V[ids, None] - C[None], axis=2) / R)
            delta[ids] = phi @ Wt
        delta *= (region * (1.0 - pin))[:, None]
        delta[pin_mask] = 0.0
        for g in rigid_groups:
            g = np.asarray(g, int)
            if len(g):
                delta[g] = delta[g].mean(0)
        mag = np.linalg.norm(delta, axis=1)
        over = mag > opts["max_shift"]
        delta[over] *= (opts["max_shift"] / mag[over])[:, None]
        return delta

    gains = {k: 1.0 for k in moving}
    delta = build(D)
    flips = 0
    if moving and len(faces):
        tris = fan_triangles(faces)
        n0 = face_normals(V, tris)
        ok = np.linalg.norm(n0, axis=1) > 1e-20
        for it in range(opts["max_flip_backtracks"] + 2):
            n1 = face_normals(V + delta, tris)
            bad = (np.einsum("ij,ij->i", n0, n1) <= 0) & ok
            flips = int(bad.sum())
            if flips == 0:
                break
            cent = V[tris[bad]].mean(1)
            hit = [k for k in moving if np.linalg.norm(cent - X0[k], axis=1).min() < R + opts["max_shift"]]
            if not hit:
                hit = list(moving)
            last = it >= opts["max_flip_backtracks"]
            for k in hit:
                gains[k] = 0.0 if last else gains[k] * 0.5
            delta = build({k: D[k] * gains[k] for k in moving})
        for k, g in gains.items():
            if g < 1.0:
                est[k]["notes"].append(f"shift scaled to {g:g} to avoid folded faces; "
                                       "the mesh is too coarse or the shift too sharp here")
                est[k]["clamped"] = True
                if g == 0.0:
                    est[k]["status"] = "rejected-folds"
        if flips:
            report["warnings"].append(f"{flips} triangles still fold: nothing applied")
            delta[:] = 0.0
    gain = min(gains.values()) if gains else 1.0
    E = edges_of(faces) if len(faces) else np.zeros((0, 2), int)
    if len(E):
        l0 = np.linalg.norm(V[E[:, 0]] - V[E[:, 1]], axis=1)
        l1 = np.linalg.norm((V + delta)[E[:, 0]] - (V + delta)[E[:, 1]], axis=1)
        strain = np.abs(l1 / np.maximum(l0, 1e-30) - 1)
        report["max_edge_strain"] = float(strain.max())
    report["gain"] = gain
    report["anchor_gains"] = gains
    report["face_flips"] = flips
    report["pin_centres"] = int(len(pin_centres))
    report["moved_vertices"] = int(np.sum(np.linalg.norm(delta, axis=1) > 1e-9 * rms))
    report["max_vertex_shift"] = float(np.linalg.norm(delta, axis=1).max()) if n else 0.0

    # 7. evaluation
    V1 = V + delta
    for name, e in est.items():
        idx = np.asarray(anchors[name]["index"], int)
        w = np.asarray(anchors[name].get("weight", np.ones(len(idx))), float)
        X1 = (V1[idx] * w[:, None]).sum(0) / w.sum()
        e["before_xyz"] = X0[name].tolist()
        e["after_xyz"] = X1.tolist()
        e["applied_shift"] = float(np.linalg.norm(X1 - X0[name]))
        own = float(np.linalg.norm(D[name]) * gains.get(name, 1.0))
        if e["applied_shift"] > 1e-6 * rms and e["applied_shift"] > 1.5 * own:
            e["notes"].append(f"moved {e['applied_shift']:.4g} by its neighbours' field, "
                              "not by its own evidence")
        e["fit_px"] = _px_eval(X0[name], X1, e.pop("fit_obs"), cams)
        e["holdout_px"] = _px_eval(X0[name], X1, holdouts[name], cams)
        if name in targets3d:
            t = np.asarray(targets3d[name]["xyz"], float)
            e["target3d_err"] = {"before": float(np.linalg.norm(X0[name] - t)),
                                 "after": float(np.linalg.norm(X1 - t))}
        report["anchors"][name] = e
        if e["status"] not in ("ok",):
            report["unrecoverable"].append({"anchor": name, "status": e["status"],
                                            "notes": e["notes"], "excluded": e["excluded_obs"]})
    report["loo_view"] = loo_view_eval(X0, anchors, cams, observations, opts, visibility, targets3d)
    report["summary"] = summarise(report)
    return delta, report


def _px_eval(X0, X1, obs, cams):
    out = []
    for o in obs:
        cam = cams[o["view"]]
        b = float(np.linalg.norm(cam.project(X0)[0] - o["xy"]))
        a = float(np.linalg.norm(cam.project(X1)[0] - o["xy"]))
        out.append({"view": o["view"], "before": b, "after": a, "sigma": o["sigma"]})
    return out


def loo_view_eval(X0, anchors, cams, observations, opts, visibility, targets3d):
    """Predictive check: re-estimate each anchor without one view, then
    measure that view's pixel error at the original and predicted positions."""
    rows = []
    for name in anchors:
        fit, _, _ = gather(name, cams, observations, opts, visibility)
        if len(fit) < 3:
            continue
        for k in range(len(fit)):
            rest = fit[:k] + fit[k + 1:]
            e = estimate_target(name, X0[name], rest, cams, opts, (targets3d or {}).get(name))
            d = np.asarray(e["displacement"], float)
            if e["status"] in ("inconsistent", "behind-camera") or np.linalg.norm(d) > opts["max_shift"]:
                continue
            cam = cams[fit[k]["view"]]
            b = float(np.linalg.norm(cam.project(X0[name])[0] - fit[k]["xy"]))
            a = float(np.linalg.norm(cam.project(X0[name] + d)[0] - fit[k]["xy"]))
            rows.append({"anchor": name, "view": fit[k]["view"], "before": b, "after": a})
    return rows


def _med(xs):
    return float(np.median(xs)) if len(xs) else None


def summarise(rep):
    fit_b, fit_a, ho_b, ho_a = [], [], [], []
    status = {}
    for e in rep["anchors"].values():
        status[e["status"]] = status.get(e["status"], 0) + 1
        for r in e["fit_px"]:
            fit_b.append(r["before"]); fit_a.append(r["after"])
        for r in e["holdout_px"]:
            ho_b.append(r["before"]); ho_a.append(r["after"])
    lv = rep.get("loo_view", [])
    return {"status_counts": status,
            "fit_px_median": [_med(fit_b), _med(fit_a)], "n_fit_obs": len(fit_b),
            "holdout_px_median": [_med(ho_b), _med(ho_a)], "n_holdout_obs": len(ho_b),
            "loo_view_px_median": [_med([r["before"] for r in lv]), _med([r["after"] for r in lv])],
            "n_loo_view": len(lv),
            "note": "[before, after]. fit_px is in-sample and improves by construction; "
                    "holdout and loo_view are the honest checks."}


def text_report(rep):
    s = rep["summary"]
    lines = [f"landmark fit: min anchor gain {rep['gain']}, moved {rep['moved_vertices']} vertices, "
             f"max shift {rep['max_vertex_shift']:.4g}, max edge strain {rep.get('max_edge_strain', 0):.3f}, "
             f"flips {rep['face_flips']}",
             f"status: {s['status_counts']}"]
    def f(p):
        return "n/a" if p[0] is None else f"{p[0]:.2f} -> {p[1]:.2f} px"
    lines.append(f"fit (in-sample) median {f(s['fit_px_median'])} (n={s['n_fit_obs']})")
    lines.append(f"holdout median {f(s['holdout_px_median'])} (n={s['n_holdout_obs']})")
    lines.append(f"leave-one-view-out median {f(s['loo_view_px_median'])} (n={s['n_loo_view']})")
    for w in rep["warnings"]:
        lines.append(f"! {w}")
    for u in rep["unrecoverable"]:
        ex = ", ".join(f"{x['view']}:{x['why']}" for x in u["excluded"])
        lines.append(f"- {u['anchor']}: {u['status']}" + (f" [{'; '.join(u['notes'])}]" if u["notes"] else "")
                     + (f" excluded {ex}" if ex else ""))
    return "\n".join(lines)


def to_json(obj):
    def conv(o):
        if isinstance(o, np.ndarray):
            return o.tolist()
        if isinstance(o, (np.floating, np.integer)):
            return o.item()
        if isinstance(o, np.bool_):
            return bool(o)
        raise TypeError(type(o))
    return json.dumps(obj, indent=1, default=conv)


# ------------------------------------------------------------------ evidence
def write_svg(path, cam, V0, delta, report, observations, max_points=4000, image_href=None):
    """Per-view overlay: mesh vertices coloured by shift, anchors before and
    after, fit observations (+), holdouts (x), excluded (grey)."""
    W, H = cam.size
    rng = np.random.default_rng(0)
    ids = np.arange(len(V0)) if len(V0) <= max_points else rng.choice(len(V0), max_points, replace=False)
    uv = cam.project(V0[ids]) - cam.offset
    mag = np.linalg.norm(delta[ids], axis=1)
    top = max(mag.max(), 1e-30)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}">',
           f'<rect width="{W}" height="{H}" fill="#202020"/>']
    if image_href:
        out.append(f'<image href="{image_href}" width="{W}" height="{H}" opacity="0.55"/>')
    for (x, y), m in zip(uv, mag):
        if np.isfinite(x):
            t = m / top
            col = f"rgb({int(80 + 175 * t)},{int(80 + 60 * (1 - t))},{int(200 * (1 - t))})"
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="1.2" fill="{col}"/>')
    pts = observations.get(cam.name, {})
    for name, e in report["anchors"].items():
        b = cam.project(np.asarray(e["before_xyz"]))[0] - cam.offset
        a = cam.project(np.asarray(e["after_xyz"]))[0] - cam.offset
        if not np.all(np.isfinite(b)):
            continue
        out.append(f'<line x1="{b[0]:.1f}" y1="{b[1]:.1f}" x2="{a[0]:.1f}" y2="{a[1]:.1f}" stroke="#ffffff" stroke-width="1.5"/>')
        out.append(f'<circle cx="{b[0]:.1f}" cy="{b[1]:.1f}" r="4" fill="none" stroke="#ff5050" stroke-width="1.5"/>')
        out.append(f'<circle cx="{a[0]:.1f}" cy="{a[1]:.1f}" r="4" fill="none" stroke="#50ff50" stroke-width="1.5"/>')
        o = pts.get(name)
        if isinstance(o, dict) and o.get("xy") is not None and np.all(np.isfinite(np.asarray(o["xy"], float))):
            x, y = o["xy"]
            use = o.get("use", "fit")
            col = {"fit": "#40a0ff", "holdout": "#ffa020"}.get(use, "#909090")
            if use == "holdout":
                out.append(f'<path d="M{x-5},{y-5}L{x+5},{y+5}M{x-5},{y+5}L{x+5},{y-5}" stroke="{col}" stroke-width="2"/>')
            else:
                out.append(f'<path d="M{x-6},{y}H{x+6}M{x},{y-6}V{y+6}" stroke="{col}" stroke-width="2"/>')
        out.append(f'<text x="{b[0]+6:.1f}" y="{b[1]-6:.1f}" fill="#e0e0e0" font-size="11" font-family="sans-serif">'
                   f'{name} [{e["status"]}]</text>')
    out.append(f'<text x="8" y="18" fill="#ffffff" font-size="14" font-family="sans-serif">{cam.name}: '
               'red=before green=after blue+=fit obs orange x=holdout grey=excluded</text></svg>')
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out))
