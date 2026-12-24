"""Camera-to-UV diffuse guide baking: the NumPy core.

Projects registered perspective images onto a mesh's existing UV layout and
merges them into one base-colour *draft* plus a per-texel coverage and
confidence record. The result is an inferred colour guide: it carries the
lighting, shading, highlights, compression and registration error of its
source images. It is not a measured albedo and must not be reported as a
scan.

This module needs only NumPy. Blender, image files and command lines are
handled by bake_projection.py (inside Blender) and projection_cli.py
(plain Python with OBJ and PNG input).

Conventions
-----------
* World space is the mesh's world space. Camera matrices are Blender
  `matrix_world` (camera looks along local -Z, local +Y is image up), in
  the same units as the mesh.
* Image coordinates are continuous: the origin is the upper-left corner of
  the upper-left pixel, +x right, +y down; pixel (i, j) has its centre at
  (i + 0.5, j + 0.5).
* Lens follows Blender: focal length and sensor size in mm, sensor fit
  AUTO, HORIZONTAL or VERTICAL, shift in units of the fitted sensor side,
  square pixels, no lens distortion.
* UV (0, 0) is the lower-left corner of the texture; texel (i, j) of an
  R x R texture is centred at ((i + 0.5) / R, (j + 0.5) / R), and image
  row 0 is the top (v = 1).
* Colours: images are given as float arrays in [0, 1] in their stored
  encoding. Blending happens in linear light when `srgb=True` (the default
  for 8-bit images) and the draft is re-encoded on output.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

SCHEMA = "uv-projection-bake/1"
LABEL = ("inferred base-colour draft projected from images; contains baked lighting, "
         "shadow, specular, exposure and registration error; not a measured albedo or scan")


class BakeError(ValueError):
    """Input that cannot produce a meaningful bake."""


# ------------------------------------------------------------------ colour
def srgb_to_linear(c):
    c = np.asarray(c, np.float32)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4).astype(np.float32)


def linear_to_srgb(c):
    c = np.clip(np.asarray(c, np.float32), 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(c, 1 / 2.4) - 0.055).astype(np.float32)


# ------------------------------------------------------------------ camera
@dataclass
class Camera:
    """A Blender-style perspective camera bound to an image size."""
    matrix_world: np.ndarray          # 4x4, camera to world
    lens_mm: float
    sensor_width_mm: float = 36.0
    sensor_height_mm: float = 24.0
    sensor_fit: str = "AUTO"
    shift_x: float = 0.0
    shift_y: float = 0.0
    width: int = 1920
    height: int = 1080
    clip_start: float = 1e-4

    def __post_init__(self):
        M = np.asarray(self.matrix_world, np.float64)
        if M.shape != (4, 4) or not np.all(np.isfinite(M)):
            raise BakeError("camera matrix_world must be a finite 4x4 matrix")
        R = M[:3, :3]
        scale = np.linalg.norm(R, axis=0)
        if np.any(scale < 1e-12):
            raise BakeError("camera matrix_world has a zero axis")
        Rn = R / scale
        if abs(np.linalg.det(Rn) - 1.0) > 1e-3 or not np.allclose(Rn.T @ Rn, np.eye(3), atol=1e-3):
            raise BakeError("camera matrix_world rotation must be orthonormal and right-handed "
                            "(non-uniform scale, shear or mirroring is not supported)")
        self.matrix_world = M
        self._R = Rn                     # columns: camera x, y, z in world
        self._C = M[:3, 3].copy()
        if self.lens_mm <= 0 or self.width <= 0 or self.height <= 0:
            raise BakeError("camera lens and resolution must be positive")
        fit = self.sensor_fit.upper()
        if fit == "AUTO":
            fit = "HORIZONTAL" if self.width >= self.height else "VERTICAL"
            sensor = self.sensor_width_mm
        elif fit == "HORIZONTAL":
            sensor = self.sensor_width_mm
        elif fit == "VERTICAL":
            sensor = self.sensor_height_mm
        else:
            raise BakeError(f"unknown sensor_fit {self.sensor_fit}")
        side = self.width if fit == "HORIZONTAL" else self.height
        self.f_px = self.lens_mm / sensor * side
        self.cx = self.width / 2.0 - self.shift_x * side
        self.cy = self.height / 2.0 + self.shift_y * side

    @property
    def center(self):
        return self._C

    def scaled(self, width, height):
        """The same camera for a uniformly resized image."""
        sx, sy = width / self.width, height / self.height
        if abs(sx - sy) > 2.0 / min(width, height) + 1e-3:
            raise BakeError(f"image size {width}x{height} does not match camera aspect "
                            f"{self.width}x{self.height}; only uniform resizing is supported")
        return Camera(self.matrix_world, self.lens_mm, self.sensor_width_mm, self.sensor_height_mm,
                      self.sensor_fit, self.shift_x, self.shift_y, int(width), int(height), self.clip_start)

    def to_camera(self, X):
        """World points to camera coordinates with +z forward (depth)."""
        Xc = (np.asarray(X, np.float64) - self._C) @ self._R
        Xc[..., 1] *= -1.0
        Xc[..., 2] *= -1.0
        return Xc                        # x right, y down, z forward

    def project(self, X):
        """World points -> (pixel xy continuous, depth). Depth <= 0 is behind."""
        Xc = self.to_camera(X)
        z = Xc[..., 2]
        zs = np.where(np.abs(z) < 1e-12, 1e-12, z)
        xy = np.stack([self.f_px * Xc[..., 0] / zs + self.cx, self.f_px * Xc[..., 1] / zs + self.cy], -1)
        return xy, z


# -------------------------------------------------------------- rasteriser
def _bbox_pairs(tri_xy, width, height, max_pairs=1_000_000):
    """Yield (tri_index, px, py) arrays of candidate pixel centres inside each
    triangle's bounding box, in chunks of at most max_pairs (a single larger
    triangle forms its own chunk)."""
    lo = np.floor(tri_xy.min(1) - 0.5).astype(np.int64) + 1
    hi = np.ceil(tri_xy.max(1) - 0.5).astype(np.int64) - 1
    lo = np.maximum(lo, 0)
    hi[:, 0] = np.minimum(hi[:, 0], width - 1)
    hi[:, 1] = np.minimum(hi[:, 1], height - 1)
    nx = np.maximum(hi[:, 0] - lo[:, 0] + 1, 0)
    ny = np.maximum(hi[:, 1] - lo[:, 1] + 1, 0)
    counts = nx * ny
    idx = np.nonzero(counts)[0]
    if idx.size == 0:
        return
    csum = np.cumsum(counts[idx])
    start = 0
    while start < idx.size:
        base = csum[start - 1] if start else 0
        stop = int(np.searchsorted(csum, base + max_pairs, side="right"))
        stop = max(stop, start + 1)
        sel = idx[start:stop]
        c = counts[sel]
        t = np.repeat(sel, c)
        off = np.arange(c.sum()) - np.repeat(np.cumsum(c) - c, c)
        nxs = np.repeat(nx[sel], c)
        px = lo[t, 0] + off % nxs
        py = lo[t, 1] + off // nxs
        yield t, px, py
        start = stop


def _barycentric(tri_xy, t, px, py, eps=1e-9):
    a, b, c = tri_xy[t, 0], tri_xy[t, 1], tri_xy[t, 2]
    p = np.stack([px + 0.5, py + 0.5], -1)
    v0, v1, v2 = b - a, c - a, p - a
    den = v0[:, 0] * v1[:, 1] - v1[:, 0] * v0[:, 1]
    ok = np.abs(den) > 1e-20
    den = np.where(ok, den, 1.0)
    l1 = (v2[:, 0] * v1[:, 1] - v1[:, 0] * v2[:, 1]) / den
    l2 = (v0[:, 0] * v2[:, 1] - v2[:, 0] * v0[:, 1]) / den
    l0 = 1.0 - l1 - l2
    inside = ok & (l0 >= -eps) & (l1 >= -eps) & (l2 >= -eps)
    return np.stack([l0, l1, l2], -1), inside


def rasterize_uv(uv_tris, res):
    """Map each texel centre of a res x res texture to a triangle.

    uv_tris: (T, 3, 2) UV coordinates. Returns tri_id (res, res) int (-1 =
    empty), bary (res, res, 3) and the number of overlapping texels.
    Two triangles meeting along an exact UV edge can tie at its centreline
    without overlapping. Where triangles overlap, the lowest
    triangle index wins, so the result is deterministic.
    Rows are image rows (row 0 = v near 1)."""
    return _rasterize_uv(uv_tris, res, None)[:3]


def _shared_edge(uv, tris, a, b, ba, bb):
    """Classify two claims only at a common edge with opposite third corners."""
    ia, ib = ba.argmin(1), bb.argmin(1)
    ea, eb = (ia[:, None] + [1, 2]) % 3, (ib[:, None] + [1, 2]) % 3
    x, y = uv[a, ia], uv[b, ib]
    p, q = uv[a[:, None], ea], uv[b[:, None], eb]
    if tris is None:
        # UV-only callers have no connectivity evidence for tolerating a seam.
        aligned = (p == q).all((1, 2)) | (p == q[:, ::-1]).all((1, 2))
    else:
        u, v = tris[a[:, None], ea], tris[b[:, None], eb]
        flip = (u == v[:, ::-1]).all(1)
        aligned = (flip | (u == v).all(1)) & (tris[a, ia] != tris[b, ib])
        q[flip] = q[flip, ::-1]
        # Blender may subdivide the two sides of one UV edge one float32
        # step apart. Only allow that single step on a known mesh edge.
        f, g = p.astype(np.float32), q.astype(np.float32)
        adjacent = (p == f) & (q == g) & (np.nextafter(f, g) == g) & (np.abs(p - q) <= 1e-7)
        aligned &= ((p == q) | adjacent).all((1, 2))

    def opposite(edge):
        o, d = edge[:, 0], edge[:, 1] - edge[:, 0]
        def side(t):
            return d[:, 0] * (t[:, 1] - o[:, 1]) - d[:, 1] * (t[:, 0] - o[:, 0])
        return side(x) * side(y) < 0

    return aligned & opposite(p) & opposite(q)


def _rasterize_uv(uv_tris, res, tris):
    xy = np.empty_like(uv_tris, dtype=np.float64)
    xy[..., 0] = uv_tris[..., 0] * res
    xy[..., 1] = (1.0 - uv_tris[..., 1]) * res
    tri_id = np.full(res * res, -1, np.int64)
    bary = np.zeros((res * res, 3), np.float64)
    hits = np.zeros(res * res, np.int32)
    ties = []
    edge_eps = 1e-6 if tris is not None else 1e-9
    for t, px, py in _bbox_pairs(xy, res, res):
        bc, inside = _barycentric(xy, t, px, py)
        t, px, py, bc = t[inside], px[inside], py[inside], bc[inside]
        flat = py * res + px
        np.add.at(hits, flat, 1)
        # lowest triangle index wins: process in descending order, last write wins
        order = np.argsort(-t, kind="stable")
        cur = tri_id[flat[order]]
        keep = (cur < 0) | (t[order] < cur)
        sel = order[keep]
        tri_id[flat[sel]] = t[sel]
        bary[flat[sel]] = bc[sel]
        # Count the losing claim once, even when a pair spans raster chunks.
        other = (hits[flat] == 2) & (t != tri_id[flat])
        if other.any():
            k = np.flatnonzero(other)
            k = k[(bc[k].min(1) <= edge_eps) & (bary[flat[k]].min(1) <= edge_eps)]
            if k.size:
                f = flat[k]
                shared = _shared_edge(uv_tris, tris, tri_id[f], t[k], bary[f], bc[k])
                ties.append(f[shared])
    # Any third claim, including one arriving in a later chunk, stays suspect.
    n_ties = sum(int((hits[f] == 2).sum()) for f in ties)
    overlap = int((hits > 1).sum()) - n_ties
    return tri_id.reshape(res, res), bary.reshape(res, res, 3), overlap, n_ties


def zbuffer(cam, world_tris, owner, near=None):
    """Depth buffer of world triangles seen by cam.

    owner: (T,) int label per triangle (0 = target mesh, 1 = occluder).
    Returns depth (H, W) (inf = empty), label (H, W) (-1 = empty), the
    number of triangles dropped because they cross the near plane, and the
    visible triangle index per pixel (-1 = empty)."""
    W, H = cam.width, cam.height
    near = cam.clip_start if near is None else near
    xy, z = cam.project(world_tris.reshape(-1, 3))
    xy = xy.reshape(-1, 3, 2)
    z = z.reshape(-1, 3)
    front = (z > near).all(1)
    crossing = int(((z > near).any(1) & ~front).sum())
    tidx = np.nonzero(front)[0]
    depth = np.full(W * H, np.inf)
    label = np.full(W * H, -1, np.int64)
    tri = np.full(W * H, -1, np.int64)
    if tidx.size == 0:
        return depth.reshape(H, W), label.reshape(H, W), crossing, tri.reshape(H, W)
    sxy, sz, sown = xy[tidx], z[tidx], np.asarray(owner)[tidx]
    # perspective-correct depth: interpolate 1/z in screen space
    iz = 1.0 / sz
    for t, px, py in _bbox_pairs(sxy, W, H):
        bc, inside = _barycentric(sxy, t, px, py)
        t, px, py, bc = t[inside], px[inside], py[inside], bc[inside]
        d = 1.0 / (bc * iz[t]).sum(1)
        flat = py * W + px
        order = np.lexsort((d, flat))
        flat, d, t = flat[order], d[order], t[order]
        first = np.ones(flat.size, bool)
        first[1:] = flat[1:] != flat[:-1]
        flat, d, t = flat[first], d[first], t[first]
        better = d < depth[flat]
        depth[flat[better]] = d[better]
        label[flat[better]] = sown[t[better]]
        tri[flat[better]] = tidx[t[better]]
    return depth.reshape(H, W), label.reshape(H, W), crossing, tri.reshape(H, W)


# ------------------------------------------------------------ image helpers
def box_downsample(img, factor):
    """Integer box downsample of (H, W, C) by `factor` (crops the remainder)."""
    if factor <= 1:
        return img
    H, W = img.shape[:2]
    h, w = H // factor, W // factor
    v = img[:h * factor, :w * factor].reshape(h, factor, w, factor, -1)
    return v.mean((1, 3)).astype(np.float32)


def pyramid(img, levels):
    out = [img.astype(np.float32)]
    for _ in range(levels):
        p = out[-1]
        if min(p.shape[:2]) < 4:
            break
        H, W = p.shape[:2]
        p = np.pad(p, ((0, H % 2), (0, W % 2), (0, 0)), mode="edge")
        out.append(box_downsample(p, 2))
    return out


def bilinear(img, x, y):
    """Sample (H, W, C) at continuous coordinates (edges clamp)."""
    H, W = img.shape[:2]
    fx = np.clip(x - 0.5, 0, W - 1)
    fy = np.clip(y - 0.5, 0, H - 1)
    x0 = np.floor(fx).astype(np.int64)
    y0 = np.floor(fy).astype(np.int64)
    x1 = np.minimum(x0 + 1, W - 1)
    y1 = np.minimum(y0 + 1, H - 1)
    ax = (fx - x0)[:, None]
    ay = (fy - y0)[:, None]
    return ((img[y0, x0] * (1 - ax) + img[y0, x1] * ax) * (1 - ay)
            + (img[y1, x0] * (1 - ax) + img[y1, x1] * ax) * ay)


def sample_lod(pyr, x, y, lod):
    """Trilinear sample of an image pyramid; lod 0 = full resolution."""
    lod = np.clip(lod, 0, len(pyr) - 1)
    out = np.zeros((x.size, pyr[0].shape[2]), np.float32)
    l0 = np.floor(lod).astype(np.int64)
    fr = (lod - l0)[:, None]
    for L in np.unique(l0):
        m = l0 == L
        s = 2.0 ** L
        a = bilinear(pyr[L], x[m] / s, y[m] / s)
        if L + 1 < len(pyr):
            b = bilinear(pyr[L + 1], x[m] / (2 * s), y[m] / (2 * s))
            a = a * (1 - fr[m]) + b * fr[m]
        out[m] = a
    return out


def erosion_distance(valid, steps):
    """Chessboard distance (in pixels, capped at `steps`) from each valid
    pixel to the nearest invalid pixel or the image border."""
    dist = np.zeros(valid.shape, np.float32)
    cur = valid.copy()
    for k in range(steps):
        dist[cur] = k + 1
        p = np.pad(cur, 1, constant_values=False)
        nxt = cur.copy()
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                nxt &= p[1 + dy:1 + dy + cur.shape[0], 1 + dx:1 + dx + cur.shape[1]]
        cur = nxt
        if not cur.any():
            break
    return dist


def dilate_fill(color, filled, steps):
    """Grow colour into empty texels by averaging filled 8-neighbours.
    Returns colour and the mask of texels filled by this padding."""
    color = color.copy()
    have = filled.copy()
    grown = np.zeros_like(filled)
    H, W = filled.shape
    for _ in range(steps):
        p = np.pad(color * have[..., None], ((1, 1), (1, 1), (0, 0)))
        ph = np.pad(have.astype(np.float32), 1)
        acc = np.zeros_like(color)
        cnt = np.zeros(filled.shape, np.float32)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dx == dy == 0:
                    continue
                acc += p[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
                cnt += ph[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
        new = (~have) & (cnt > 0)
        if not new.any():
            break
        color[new] = acc[new] / cnt[new][:, None]
        have |= new
        grown |= new
    return color, grown


# ------------------------------------------------------------------- mesh
@dataclass
class Mesh:
    """Triangulated mesh in world space with per-corner UVs."""
    verts: np.ndarray                 # (V, 3)
    tris: np.ndarray                  # (T, 3) vertex indices
    uvs: np.ndarray                   # (T, 3, 2) per-corner UV
    corner_normals: np.ndarray | None = None   # (T, 3, 3) optional smooth normals

    def __post_init__(self):
        self.verts = np.asarray(self.verts, np.float64)
        self.tris = np.asarray(self.tris, np.int64)
        self.uvs = np.asarray(self.uvs, np.float64)
        if self.tris.ndim != 2 or self.tris.shape[1] != 3 or self.tris.size == 0:
            raise BakeError("mesh has no triangles")
        if self.uvs.shape != (len(self.tris), 3, 2):
            raise BakeError("mesh UVs must be one (u, v) per triangle corner")
        if not np.all(np.isfinite(self.verts)) or not np.all(np.isfinite(self.uvs)):
            raise BakeError("mesh contains non-finite coordinates")
        if self.tris.min() < 0 or self.tris.max() >= len(self.verts):
            raise BakeError("triangle index out of range")

    @property
    def world_tris(self):
        return self.verts[self.tris]

    def face_normals(self):
        t = self.world_tris
        n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        a = np.linalg.norm(n, axis=1)
        return n / np.maximum(a, 1e-30)[:, None], 0.5 * a

    def smooth_corner_normals(self):
        if self.corner_normals is not None:
            n = np.asarray(self.corner_normals, np.float64)
            return n / np.maximum(np.linalg.norm(n, axis=-1, keepdims=True), 1e-30)
        fn, area = self.face_normals()
        vn = np.zeros_like(self.verts)
        for k in range(3):
            np.add.at(vn, self.tris[:, k], fn * area[:, None])
        vn /= np.maximum(np.linalg.norm(vn, axis=1, keepdims=True), 1e-30)
        return vn[self.tris]


# ------------------------------------------------------------------- views
@dataclass
class View:
    name: str
    camera: Camera
    image: np.ndarray                 # (H, W, 3 or 4) float32 in [0, 1]
    mask: np.ndarray | None = None    # (H, W) float in [0, 1]; 1 = usable
    use_alpha: bool = True
    weight: float = 1.0
    kind: str = "unspecified"         # photo | generated | render | painted | ...
    registration_px: float | None = None   # median registration error, if known
    meta: dict = field(default_factory=dict)


@dataclass
class Options:
    resolution: int = 512
    max_angle_deg: float = 80.0       # reject views beyond this angle to the surface normal
    facing_power: float = 2.0         # weight ~ cos(angle) ** power
    sharpness: float = 4.0            # weights are raised to this power before blending
    alpha_threshold: float = 0.5
    feather_px: float | None = None   # None: auto from registration error (min 3 px)
    depth_bias_px: float = 1.0        # depth tolerance: this many pixel footprints x tan(slope)
    depth_bias_rel: float = 5e-4      # plus this fraction of depth
    crease_deg: float = 60.0          # visible normal change treated as an edge (concave contacts)
    edge_px: float = 1.0              # ignore pixels this close to a depth discontinuity
    disc_slope_px: float = 25.0       # neighbour jump > this many pixel footprints = discontinuity
    border_px: float = 2.0            # off-screen margin
    min_weight: float = 1e-3
    padding: int = 4                  # gutter texels grown around UV islands
    srgb: bool = True
    match_exposure: bool = False
    exposure_reference: str | None = None   # view kept at gain 1 (default: largest total weight)
    agree_sigma: float = 0.08         # linear colour std for agreement factor 1/e^0.5
    single_view_factor: float = 0.7   # confidence scale when only one view contributes
    max_image_px: int = 2048          # downsample larger images for depth and sampling
    strand_reject: float = 0.5        # reject samples where strands hide more of the pixel than this


@dataclass
class Strands:
    """Thin occluders (hair, fur, fibres) as world-space line segments with a
    radius each. They are treated as partly transparent: each segment covers
    width x length of a pixel, and the summed optical density gives the
    fraction of a pixel hidden by strands in front of the surface."""
    p0: np.ndarray        # (S, 3)
    p1: np.ndarray        # (S, 3)
    radius: np.ndarray    # (S,)

    def __post_init__(self):
        self.p0 = np.asarray(self.p0, np.float64).reshape(-1, 3)
        self.p1 = np.asarray(self.p1, np.float64).reshape(-1, 3)
        if len(self.p1) != len(self.p0):
            raise BakeError("strand segment arrays differ in length")
        self.radius = np.broadcast_to(np.asarray(self.radius, np.float64), (len(self.p0),)).copy()
        if not (np.all(np.isfinite(self.p0)) and np.all(np.isfinite(self.p1))
                and np.all(np.isfinite(self.radius))) or np.any(self.radius < 0):
            raise BakeError("strand segments need finite points and radii >= 0")

    @staticmethod
    def from_polylines(points, offsets, radius):
        """points (N, 3), offsets (C + 1,) curve start indices, radius (N,) per point."""
        points = np.asarray(points, np.float64).reshape(-1, 3)
        radius = np.broadcast_to(np.asarray(radius, np.float64), (len(points),))
        offsets = np.asarray(offsets, np.int64)
        starts = np.zeros(len(points) + 1, bool)
        starts[offsets[(offsets >= 0) & (offsets <= len(points))]] = True
        i = np.nonzero(~starts[1:len(points)])[0]        # i -> i + 1 within one curve
        return Strands(points[i], points[i + 1], 0.5 * (radius[i] + radius[i + 1]))

    @staticmethod
    def concat(items):
        items = [x for x in items if x is not None and len(x.p0)]
        if not items:
            return None
        return Strands(np.concatenate([x.p0 for x in items]), np.concatenate([x.p1 for x in items]),
                       np.concatenate([x.radius for x in items]))


def strand_density(cam, strands, depth, opts, chunk=500_000):
    """Optical density (H, W) of strands lying in front of the depth buffer,
    and the number of strand samples that counted."""
    H, W = depth.shape
    dens = np.zeros(H * W, np.float64)
    if strands is None or len(strands.p0) == 0:
        return dens.reshape(H, W), 0
    a, za = cam.project(strands.p0)
    b, zb = cam.project(strands.p1)
    ok = (za > cam.clip_start) & (zb > cam.clip_start)
    L = np.linalg.norm(b - a, axis=1)
    n = np.clip(np.ceil(L / 0.5).astype(np.int64), 1, 256)
    n[~ok] = 0
    idx = np.nonzero(n)[0]
    used = 0
    cs = np.cumsum(n[idx])
    start = 0
    while start < idx.size:
        base = cs[start - 1] if start else 0
        stop = max(int(np.searchsorted(cs, base + chunk, side="right")), start + 1)
        sel = idx[start:stop]
        c = n[sel]
        s = np.repeat(sel, c)
        cc = np.repeat(c, c)
        k = np.arange(c.sum()) - np.repeat(np.cumsum(c) - c, c)
        t = (k + 0.5) / cc
        X = strands.p0[s] + (strands.p1[s] - strands.p0[s]) * t[:, None]
        xy, z = cam.project(X)
        px = np.floor(xy[:, 0]).astype(np.int64)
        py = np.floor(xy[:, 1]).astype(np.int64)
        inb = (px >= 0) & (px < W) & (py >= 0) & (py < H) & (z > cam.clip_start)
        px, py, z, s, cc = px[inb], py[inb], z[inb], s[inb], cc[inb]
        dz = depth[py, px]
        front = z < dz - opts.depth_bias_rel * z - 2.0 * z / cam.f_px
        width_px = 2.0 * strands.radius[s] * cam.f_px / z
        area = np.minimum(width_px * L[s] / cc, 0.999)
        flat = py * W + px
        dens += np.bincount(flat[front], weights=-np.log1p(-area[front]), minlength=H * W)
        used += int(front.sum())
        start = stop
    return dens.reshape(H, W), used


def strand_cover(dens):
    """Fraction of each pixel hidden by strands, widened by one pixel of blur."""
    H, W = dens.shape
    dp = np.pad(dens, 1, mode="edge")
    blur = sum(dp[1 + dy:1 + dy + H, 1 + dx:1 + dx + W] for dy in (-1, 0, 1) for dx in (-1, 0, 1)) / 9.0
    return 1.0 - np.exp(-np.maximum(dens, blur))


def view_feather(view, opts):
    if opts.feather_px is not None:
        return float(opts.feather_px)
    r = view.registration_px or 0.0
    return max(3.0, 2.0 * r)


# -------------------------------------------------------------------- bake
def texel_geometry(mesh, res):
    tri_id, bary, overlap, ties = _rasterize_uv(mesh.uvs, res, mesh.tris)
    covered = tri_id >= 0
    t = tri_id[covered]
    b = bary[covered]
    P = (mesh.world_tris[t] * b[..., None]).sum(1)
    fn, _ = mesh.face_normals()
    Ng = fn[t]
    Ns = (mesh.smooth_corner_normals()[t] * b[..., None]).sum(1)
    Ns /= np.maximum(np.linalg.norm(Ns, axis=1, keepdims=True), 1e-30)
    # flip smooth normals that disagree with the geometric side
    Ns = np.where(((Ns * Ng).sum(1) < 0)[:, None], -Ns, Ns)
    # UV area per triangle in texels, for footprint
    uv = mesh.uvs * res
    uv_area = 0.5 * np.abs((uv[:, 1, 0] - uv[:, 0, 0]) * (uv[:, 2, 1] - uv[:, 0, 1])
                           - (uv[:, 2, 0] - uv[:, 0, 0]) * (uv[:, 1, 1] - uv[:, 0, 1]))
    return dict(tri_id=tri_id, covered=covered, t=t, P=P, Ng=Ng, Ns=Ns, uv_area=uv_area,
                overlap=overlap, shared_edge_ties=ties)


def evaluate_view(view, mesh, occluder_tris, geo, opts, strands=None):
    """Per-texel sample colour and weight for one view (over covered texels)."""
    img = np.asarray(view.image, np.float32)
    if img.ndim != 3 or img.shape[2] not in (3, 4):
        raise BakeError(f"view {view.name}: image must be H x W x 3 or 4")
    H0, W0 = img.shape[:2]
    cam = view.camera.scaled(W0, H0)
    mask = None if view.mask is None else np.asarray(view.mask, np.float32)
    if mask is not None and mask.shape != (H0, W0):
        raise BakeError(f"view {view.name}: mask size {mask.shape[::-1]} differs from image {W0}x{H0}")
    factor = max(1, int(math.ceil(max(H0, W0) / opts.max_image_px)))
    if factor > 1:
        img = box_downsample(img, factor)
        if mask is not None:
            mask = box_downsample(mask[..., None], factor)[..., 0]
        cam = cam.scaled(img.shape[1], img.shape[0])
    H, W = img.shape[:2]
    rgb = img[..., :3]
    if opts.srgb:
        rgb = srgb_to_linear(rgb)
    valid = np.ones((H, W), np.float32)
    if img.shape[2] == 4 and view.use_alpha:
        a = img[..., 3]
        valid *= np.where(a >= opts.alpha_threshold, a, 0.0)
    if mask is not None:
        valid *= np.clip(mask, 0, 1)

    # depth buffer of target + occluders
    tris = mesh.world_tris
    owner = np.zeros(len(tris), np.int64)
    if occluder_tris is not None and len(occluder_tris):
        tris = np.concatenate([tris, occluder_tris])
        owner = np.concatenate([owner, np.ones(len(occluder_tris), np.int64)])
    depth, label, crossing, vis_tri = zbuffer(cam, tris, owner)
    tn = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    tn /= np.maximum(np.linalg.norm(tn, axis=1, keepdims=True), 1e-30)
    nmap = np.zeros((H, W, 3))
    hitm = vis_tri >= 0
    nmap[hitm] = tn[vis_tri[hitm]] @ cam._R * np.array([1.0, -1.0, -1.0])   # camera-space normals
    gx, gy = np.meshgrid(np.arange(W) + 0.5, np.arange(H) + 0.5)
    zf = np.where(np.isfinite(depth), depth, 0.0)
    pmap = np.stack([(gx - cam.cx) / cam.f_px * zf, (gy - cam.cy) / cam.f_px * zf, zf], -1)

    # discontinuities: pixel jumps far beyond the local footprint, or background
    finite = np.isfinite(depth)
    dpad = np.pad(np.where(finite, depth, np.inf), 1, constant_values=np.inf)
    foot = np.where(finite, depth, 0) / cam.f_px
    disc = np.zeros((H, W), bool)
    for dy, dx in ((0, 1), (1, 0), (0, -1), (-1, 0)):
        nb = dpad[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
        with np.errstate(invalid="ignore"):
            disc |= finite & (~np.isfinite(nb) | (np.abs(nb - depth) > opts.disc_slope_px * foot))
    lab_pad = np.pad(label, 1, constant_values=-1)
    n_pad = np.pad(nmap, ((1, 1), (1, 1), (0, 0)))
    p_pad = np.pad(pmap, ((1, 1), (1, 1), (0, 0)))
    cos_crease = math.cos(math.radians(opts.crease_deg))
    for dy, dx in ((0, 1), (1, 0), (0, -1), (-1, 0)):
        nb = lab_pad[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
        disc |= finite & (nb != label)
        # concave crease: the neighbouring surface turns toward this pixel's front side,
        # so a nearer surface meets it there and sub-pixel samples can come from it
        nn = n_pad[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
        pn = p_pad[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
        crease = (nn * nmap).sum(2) < cos_crease
        concave = ((pn - pmap) * nmap).sum(2) > 0.05 * foot
        disc |= finite & (nb == label) & crease & concave
    good_px = (valid > 0) & ~disc & (label == 0)
    feather = view_feather(view, opts) / factor
    steps = int(math.ceil(feather + opts.edge_px / factor)) + 1
    dist = erosion_distance(good_px, steps)
    edge_w = np.clip((dist - opts.edge_px / factor) / max(feather, 1e-6), 0.0, 1.0)

    P, Ng, Ns = geo["P"], geo["Ng"], geo["Ns"]
    n = len(P)
    xy, z = cam.project(P)
    C = cam.center
    vdir = C - P
    vdir /= np.maximum(np.linalg.norm(vdir, axis=1, keepdims=True), 1e-30)
    cos_g = (vdir * Ng).sum(1)
    cos_s = (vdir * Ns).sum(1)
    reasons = {}
    ok = z > cam.clip_start
    reasons["behind_camera"] = int((~ok).sum())
    m = opts.border_px / factor
    on = ok & (xy[:, 0] >= m) & (xy[:, 0] <= W - m) & (xy[:, 1] >= m) & (xy[:, 1] <= H - m)
    reasons["off_screen"] = int((ok & ~on).sum())
    cos_min = math.cos(math.radians(opts.max_angle_deg))
    facing = on & (cos_g > 0) & (cos_s > cos_min)
    reasons["back_or_grazing"] = int((on & ~facing).sum())
    px = np.clip(np.floor(xy[:, 0]).astype(np.int64), 0, W - 1)
    py = np.clip(np.floor(xy[:, 1]).astype(np.int64), 0, H - 1)
    zb = depth[py, px]
    footw = np.maximum(z, 1e-12) / cam.f_px
    tan_g = np.sqrt(np.maximum(1 - cos_g ** 2, 0)) / np.maximum(np.abs(cos_g), 0.1)
    tol = opts.depth_bias_rel * z + opts.depth_bias_px * footw * (1.0 + tan_g)
    visible = facing & np.isfinite(zb) & (z <= zb + tol)
    reasons["occluded"] = int((facing & ~visible).sum())
    w_mask = np.zeros(n, np.float32)
    w_mask[visible] = edge_w[py[visible], px[visible]]
    reasons["masked_or_edge"] = int((visible & (w_mask <= 0)).sum())

    # footprint: image pixels per texel (linear) from the triangle's affine map
    t = geo["t"]
    tri_world = mesh.world_tris
    xy_t, _ = cam.project(tri_world.reshape(-1, 3))
    xy_t = xy_t.reshape(-1, 3, 2)
    img_area = 0.5 * np.abs((xy_t[:, 1, 0] - xy_t[:, 0, 0]) * (xy_t[:, 2, 1] - xy_t[:, 0, 1])
                            - (xy_t[:, 2, 0] - xy_t[:, 0, 0]) * (xy_t[:, 1, 1] - xy_t[:, 0, 1]))
    ppt = np.sqrt(img_area / np.maximum(geo["uv_area"], 1e-20))[t]
    lod = np.log2(np.maximum(1.0 / np.maximum(ppt, 1e-6), 1.0))  # minify when a texel spans >1 px
    w_res = np.clip(ppt, 0.0, 1.0) ** 2

    # thin strands in front of the surface
    dens, n_strand = strand_density(cam, strands, depth, opts)
    w_strand = np.ones(n, np.float32)
    hidden = 0
    if n_strand:
        cv = strand_cover(dens)[py, px]
        w_strand = np.where(cv > opts.strand_reject, 0.0, (1.0 - cv) ** 2).astype(np.float32)
        hidden = int((visible & (w_mask > 0) & (cv > opts.strand_reject)).sum())
    reasons["strands"] = hidden

    w = (w_mask * w_strand * np.clip(cos_s, 0, 1) ** opts.facing_power * w_res
         * float(view.weight)).astype(np.float32)
    w[~visible] = 0.0
    w[w < opts.min_weight] = 0.0
    col = np.zeros((n, 3), np.float32)
    use = w > 0
    if use.any():
        pyr = pyramid(rgb, int(np.ceil(lod[use].max())) + 1)
        col[use] = sample_lod(pyr, xy[use, 0], xy[use, 1], lod[use])
    stats = {"texels_used": int(use.sum()), "mean_weight_used": float(w[use].mean()) if use.any() else 0.0,
             "rejected": reasons, "near_plane_triangles_dropped": crossing,
             "working_size": [W, H], "downsample": factor, "feather_px_full_res": feather * factor,
             "median_px_per_texel": float(np.median(ppt[use])) if use.any() else None}
    return col, w, stats


def solve_exposure(cols, ws, ref):
    """Per-view, per-channel log gains so overlapping samples agree.
    The reference view keeps gain 1. Returns (V, 3) gains."""
    V = len(cols)
    gains = np.ones((V, 3))
    for ch in range(3):
        rows, rhs, wts = [], [], []
        for i in range(V):
            for j in range(i + 1, V):
                m = (ws[i] > 0) & (ws[j] > 0)
                if m.sum() < 20:
                    continue
                a = np.log(np.maximum(cols[i][m, ch], 1e-4))
                b = np.log(np.maximum(cols[j][m, ch], 1e-4))
                r = np.zeros(V)
                r[i], r[j] = 1.0, -1.0
                rows.append(r)
                rhs.append(float(np.median(b - a)))
                wts.append(math.sqrt(m.sum()))
        if not rows:
            continue
        A = np.array(rows) * np.array(wts)[:, None]
        y = np.array(rhs) * np.array(wts)
        keep = [k for k in range(V) if k != ref]
        sol, *_ = np.linalg.lstsq(A[:, keep], y, rcond=None)
        g = np.zeros(V)
        g[keep] = sol
        gains[:, ch] = np.exp(g)
    return gains


def bake(mesh, views, opts=None, occluder_tris=None, progress=None, strands=None):
    """Bake views onto mesh UVs. Returns a dict of arrays and a report."""
    opts = opts or Options()
    if not views:
        raise BakeError("no views given")
    names = [v.name for v in views]
    if len(set(names)) != len(names):
        raise BakeError("view names must be unique")
    if opts.resolution < 8 or opts.resolution > 16384:
        raise BakeError("resolution must be between 8 and 16384")
    R = opts.resolution
    geo = texel_geometry(mesh, R)
    if not geo["covered"].any():
        raise BakeError("the UV layout covers no texel centres at this resolution (missing or "
                        "degenerate UVs?)")
    uv = mesh.uvs
    if uv.min() < -1e-6 or uv.max() > 1 + 1e-6:
        out_of_range = True
    else:
        out_of_range = False
    cols, ws, vstats = [], [], {}
    for v in views:
        if progress:
            progress(f"view {v.name}")
        c, w, s = evaluate_view(v, mesh, occluder_tris, geo, opts, strands)
        cols.append(c)
        ws.append(w)
        s.update(kind=v.kind, weight=v.weight, registration_px=v.registration_px, **v.meta)
        vstats[v.name] = s
    gains = np.ones((len(views), 3))
    if opts.match_exposure and len(views) > 1:
        if opts.exposure_reference:
            if opts.exposure_reference not in names:
                raise BakeError(f"exposure reference {opts.exposure_reference} is not a baked view")
            ref = names.index(opts.exposure_reference)
        else:
            ref = int(np.argmax([w.sum() for w in ws]))
        gains = solve_exposure(cols, ws, ref)
        cols = [c * g.astype(np.float32) for c, g in zip(cols, gains)]
        for v, g in zip(views, gains):
            vstats[v.name]["exposure_gain"] = g.tolist()
        vstats[names[ref]]["exposure_reference"] = True
    Wt = np.stack(ws)                          # (V, n)
    Cs = np.stack(cols)                        # (V, n, 3)
    Wb = Wt ** opts.sharpness
    tot = Wb.sum(0)
    has = tot > 0
    mean = np.zeros((Wt.shape[1], 3), np.float32)
    mean[has] = (Wb[:, has, None] * Cs[:, has]).sum(0) / tot[has, None]
    # disagreement uses the unsharpened weights, so a confident but conflicting
    # second view still lowers confidence
    var = np.zeros(Wt.shape[1], np.float32)
    traw = Wt.sum(0)
    var[has] = ((Wt[:, has, None] * (Cs[:, has] - mean[None, has]) ** 2).sum((0, 2))
                / traw[has] / 3.0)
    std = np.sqrt(var)
    nviews = (Wt > 0).sum(0)
    best = np.where(has, Wt.argmax(0), -1)
    qbest = Wt.max(0)
    agree = np.where(nviews >= 2, np.exp(-0.5 * (std / opts.agree_sigma) ** 2), opts.single_view_factor)
    conf = np.where(has, np.clip(qbest, 0, 1) * agree, 0.0).astype(np.float32)

    covered = geo["covered"]
    color = np.zeros((R, R, 3), np.float32)
    color[covered] = mean
    filled = np.zeros((R, R), bool)
    filled[covered] = has
    color, gutter = dilate_fill(color, filled, opts.padding)

    def put(vals, fill=0):
        a = np.full((R, R), fill, dtype=np.asarray(vals).dtype)
        a[covered] = vals
        return a

    out = {
        "color_linear": color,
        "color": linear_to_srgb(color) if opts.srgb else np.clip(color, 0, 1),
        "alpha": (filled | gutter).astype(np.float32),
        "projected": filled,
        "gutter": gutter,
        "uv_covered": covered,
        "confidence": put(conf),
        "quality": put(qbest.astype(np.float32)),
        "agreement": put(np.where(has, agree, 0).astype(np.float32)),
        "std_linear": put(std),
        "n_views": put(nviews.astype(np.int32)),
        "best_view": put(best.astype(np.int32), -1),
        "per_view_weight": {v.name: put(w) for v, w in zip(views, ws)},
    }
    n_cov = int(covered.sum())
    n_proj = int(filled.sum())
    report = {
        "schema": SCHEMA + "-report",
        "label": LABEL,
        "evidence": {"inferred": True, "measured_albedo": False,
                     "view_kinds": sorted({v.kind for v in views}),
                     "note": "colours are image samples under the capture lighting; generated or "
                             "painted views are interpretation, not physical evidence"},
        "resolution": R,
        "texels": {"uv_covered": n_cov, "projected": n_proj, "unprojected_in_uv": n_cov - n_proj,
                   "gutter": int(gutter.sum()), "projected_fraction_of_uv": n_proj / max(n_cov, 1),
                   "overlapping_uv_texels": geo["overlap"],
                   "shared_edge_uv_texels": geo["shared_edge_ties"],
                   "multi_view_fraction": float((nviews >= 2).sum() / max(n_proj, 1))},
        "confidence": {"mean_projected": float(conf[has].mean()) if n_proj else 0.0,
                       "p10": float(np.percentile(conf[has], 10)) if n_proj else 0.0,
                       "p50": float(np.percentile(conf[has], 50)) if n_proj else 0.0},
        "uv_out_of_unit_square": out_of_range,
        "views": vstats,
        "view_index": {i: v.name for i, v in enumerate(views)},
        "strand_segments": 0 if strands is None else len(strands.p0),
        "options": opts.__dict__.copy(),
        "warnings": [],
    }
    if geo["overlap"]:
        report["warnings"].append(f"{geo['overlap']} texels are claimed by overlapping UV triangles; "
                                  "the lowest triangle index was used (mirrored or stacked UVs share colour)")
    if out_of_range:
        report["warnings"].append("UVs extend outside [0, 1]; texels outside were ignored (no tiling/UDIM)")
    for v in views:
        s = vstats[v.name]
        if s["texels_used"] == 0:
            report["warnings"].append(f"view {v.name} contributed no texels "
                                      f"(rejections: {s['rejected']})")
        if s["near_plane_triangles_dropped"]:
            report["warnings"].append(f"view {v.name}: {s['near_plane_triangles_dropped']} triangles cross the "
                                      "camera near plane and were left out of its depth test")
    if n_proj == 0:
        report["warnings"].append("no texel received a projection")
    return out, report


# --------------------------------------------------------------- reference
def render_reference(mesh, texture, cam, occluder_tris=None, occluder_color=(1, 0, 0), background=(0, 0, 0, 0)):
    """Tiny reference renderer for tests: unlit UV-textured mesh (nearest
    texel lookup, perspective-correct UV) plus flat-coloured occluders.
    Returns an (H, W, 4) float image in the texture's encoding."""
    W, H = cam.width, cam.height
    tris = mesh.world_tris
    owner = np.zeros(len(tris), np.int64)
    if occluder_tris is not None and len(occluder_tris):
        tris = np.concatenate([tris, occluder_tris])
        owner = np.concatenate([owner, np.ones(len(occluder_tris), np.int64)])
    xy, z = cam.project(tris.reshape(-1, 3))
    xy, z = xy.reshape(-1, 3, 2), z.reshape(-1, 3)
    front = np.nonzero((z > cam.clip_start).all(1))[0]
    img = np.tile(np.asarray(background, np.float32), (H * W, 1))
    depth = np.full(H * W, np.inf)
    TH, TW = texture.shape[:2]
    nT = len(mesh.tris)
    for t, px, py in _bbox_pairs(xy[front], W, H):
        bc, inside = _barycentric(xy[front], t, px, py)
        t, px, py, bc = front[t[inside]], px[inside], py[inside], bc[inside]
        iz = 1.0 / z[t]
        d = 1.0 / (bc * iz).sum(1)
        flat = py * W + px
        order = np.lexsort((d, flat))
        flat, d, t, bc, iz = flat[order], d[order], t[order], bc[order], iz[order]
        first = np.ones(flat.size, bool)
        first[1:] = flat[1:] != flat[:-1]
        flat, d, t, bc, iz = flat[first], d[first], t[first], bc[first], iz[first]
        better = d < depth[flat]
        flat, d, t, bc, iz = flat[better], d[better], t[better], bc[better], iz[better]
        depth[flat] = d
        is_mesh = owner[t] == 0
        pc = bc * iz
        pc /= pc.sum(1, keepdims=True)
        tm = np.minimum(t, nT - 1)
        uvp = (mesh.uvs[tm] * pc[..., None]).sum(1)
        tx = np.clip((uvp[:, 0] * TW).astype(np.int64), 0, TW - 1)
        ty = np.clip(((1 - uvp[:, 1]) * TH).astype(np.int64), 0, TH - 1)
        c = np.ones((flat.size, 4), np.float32)
        c[:, :3] = np.where(is_mesh[:, None], texture[ty, tx, :3], np.asarray(occluder_color, np.float32))
        img[flat] = c
    return img.reshape(H, W, 4)


def look_at(eye, target, up=(0, 0, 1)):
    """Blender-style camera matrix_world looking from eye to target."""
    eye, target, up = (np.asarray(a, np.float64) for a in (eye, target, up))
    f = target - eye
    f /= np.linalg.norm(f)
    if abs(f @ up / np.linalg.norm(up)) > 0.999:
        up = np.array([0.0, 1.0, 0.0])
    x = np.cross(f, up)
    x /= np.linalg.norm(x)
    y = np.cross(x, f)
    M = np.eye(4)
    M[:3, 0], M[:3, 1], M[:3, 2], M[:3, 3] = x, y, -f, eye
    return M
