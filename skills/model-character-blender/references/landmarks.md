# Landmark fit for an editable mesh (trial utility)

This tool moves named anchor points on a mesh you own toward evidence, then spreads those moves over a limited region as a smooth, editable correction. The evidence can be 2D points in registered reference views, triangulated in 3D, or 3D targets with stated uncertainty. It is cautious by design. It moves a direction only when the evidence fixes it, and it never moves pinned vertices. It returns a new shape key or a new object copy, together with a report of what it could not recover. The core uses stock Python and NumPy. The Blender side was tested in background Blender 5.3 on the CPU, without rendering.

| File | Role |
| --- | --- |
| `landmark_fit.py` | NumPy core. It handles cameras, target estimation with observability, gating, the deformation field, fold checks, evaluation and SVG evidence. |
| `blender_landmark_fit.py` | Runs inside Blender. It reads the mesh, converts between world and local space, writes the shape key or copy, verifies preservation and saves to a new file. `--verify` checks a reopened file. |
| `run_blender.py` | Starts Blender with a configurable memory check (6.5 GiB by default). It always uses `--background --factory-startup --disable-autoexec --python-exit-code 17` with 1 or 2 threads. |
| `tests/test_core.py` | NumPy known-answer checks (exit 1 on failure). |
| `tests/blender_synthetic.py`, `tests/run_blender_tests.py` | Blender known-answer cases with a save-and-reopen check. |

## Commands

Run these commands from the skill's `scripts/landmarks` folder. Supply absolute paths for the source and work folder when launching from elsewhere. The optional wrapper takes `--blender PATH` and `--min-free-gib`. You can also call Blender directly on `blender_landmark_fit.py` using the standard flags in the skill. Create a new output folder for every run. Never point `--save` at the source file. The script refuses to.

```sh
python -B tests/test_core.py --out out/core
python -B tests/run_blender_tests.py --out out/blender --wait 600
python -B run_blender.py --wait 300 --blend MODEL.blend blender_landmark_fit.py -- \
    --spec WORK/fit.json --out WORK/fit-01 --save WORK/fit-01/model-fit.blend
python -B run_blender.py --blend WORK/fit-01/model-fit.blend blender_landmark_fit.py -- \
    --verify WORK/fit-01/report.json
```

A fit writes `report.json`, `report.txt`, `delta_local.npy` and one `view-NAME.svg` per camera. The verify step writes `reopen.json`. A nonzero exit means a refusal or a failed preservation check. Read the report before you use the result.

## Spec (`landmark-fit/1`)

```json
{
  "schema": "landmark-fit/1",
  "object": "Head",
  "anchors": {
    "pronasale": {"vertex": 1234},
    "chin":      {"vertices": [88, 89, 90], "weights": [1, 2, 1]},
    "brow_mid":  {"group": "lm_brow_mid"}
  },
  "registration": "registration/result.json",
  "camera_sigma": "loo",
  "scene_cameras": [],
  "cameras": {},
  "observations": {"front": {"pronasale": {"xy": [562, 705], "sigma_px": 3, "use": "fit"}}},
  "targets_3d": {"chin": {"xyz": [0.0, 0.16, 1.53], "sigma": [0.001, 0.003, 0.001]}},
  "pins":   {"groups": ["pin_eyes", "pin_mouth_inner"], "anchors": [], "boundary": true},
  "region": {"groups": ["face"], "radius": 0.02},
  "rigid_groups": [],
  "limits": {"max_shift": 0.004, "max_target_std": 0.0015, "max_strain": 0.5},
  "output": {"mode": "shape_key", "name": "LandmarkFit", "value": 0.0}
}
```

- **Anchors** name the mesh's rest (basis) vertices: one vertex, a weighted set or a vertex group. Use the same names as the 2D points. Vertex indices must refer to the mesh you are fitting. Re-check them after any topology edit.
- **Frames.** Everything is measured in world space, in the scene's units. The object's `matrix_world` is applied, including parents, rotation, non-uniform and negative scale. A zero or degenerate scale is refused. A mirrored transform produces a warning, because left and right then refer to world space. Modifiers are not evaluated. The fit uses the base mesh, so check the evaluated surface separately.
- **Cameras.** There are three sources, and they can be combined. A `multiview-registration` result (`registration`, with `registration_to_world` if its model frame is not the scene's world) is the first. Named Blender cameras (`scene_cameras`) are the second. Explicit Blender-style `cameras` (`matrix_world`, `lens_mm`, `sensor_width_mm`, `sensor_height_mm`, `sensor_fit`, `shift_x`, `shift_y`, `resolution`, `pixel_convention`) are the third. The model is a pinhole camera with square pixels and no distortion. With a registration result, `camera_sigma: "loo"` adds each view's median leave-one-out error to its pixel sigma, because a camera fitted to the same mesh is only known that well. The report checks how far the registration's 3D landmarks lie from your anchors. A large gap means a different frame or a different feature.
- **Observations.** Pixels have their origin at the upper left, with +x to the right and +y down. With `index` (the default), an integer is a pixel centre. Only `use: "fit"` is optimised. `holdout` is scored but never fitted. `ignore`, `occluded`, `missing`, a missing or non-finite `xy`, and any `conf` in `limits.exclude_conf` (by default `occluded-estimate`, `occluded` and `guess`) are never used. Points the mesh itself hides from a camera are excluded too (`limits.occlusion`: `exclude`, `warn` or `off`).
- **Pins** are hard zeros. Vertices with a pin weight of 0.5 or more never move, and lower weights scale the motion down. Pins near a moving anchor also become zero-displacement field centres, so the correction fades smoothly instead of tearing. Use pins for eyes and lids, the inner mouth, seams with other parts (`boundary: true` pins every open-boundary vertex) and anything that must stay fixed. `rigid_groups` move as a single translation.
- **Region.** The field has compact support. Nothing moves farther than `radius` from a moving anchor, and with `region.groups` nothing moves outside those weights.
- **Output.** `shape_key` adds a new key relative to the basis, with the given slider `value` (default 0, so the file looks unchanged until you raise it). `copy` makes a new object with copied mesh data. It adds the shift to the basis and to every existing key, so each key's offsets stay as they were. In both modes the tool verifies vertex count and order, edges and loops, every UV layer, every vertex group and the offsets of the other shape keys before it saves.

## How a target is decided

1. **Estimate.** For each anchor, a maximum a posteriori point is computed from its usable views (and its 3D target, if any), with a weak prior at the current position.
2. **Outliers.** With 3 or more views, one observation whose leave-one-out prediction misses by more than `outlier_sigma` (4) is dropped. If the views then still disagree by more than `max_residual_sigma` (3), the anchor is rejected as `inconsistent`. Two views can catch a wrong correspondence only through this residual.
3. **Observability.** The information matrix is split into directions. A direction whose standard deviation exceeds `max_target_std` (default `max_shift`/3) is `unrecovered`, and its part of the shift is discarded. If the widest pair of rays meets at less than `min_ray_angle_deg` (5°), depth is not trusted. A single view therefore moves only within the image plane. A component smaller than `noise_gate` × its σ is dropped.
4. **Do no harm.** An update that would worsen any used view by more than `max_worsening_sigma` (1, measured in that point's own sigma) is halved repeatedly, then refused.
5. **Limits.** A shift above `max_shift` is rejected (or clamped with `max_shift_policy: "clamp"`). Neighbouring anchors whose shifts imply more than `max_strain` are resolved by rejecting the worst one. An anchor near a pin is clamped to `max_strain` × its distance from the pin. Anchors measured as already right (`within-noise`) are held still. Pinned anchors report the shift the evidence wanted.
6. **Field.** Wendland C2 radial basis functions are interpolated through the accepted shifts and the zero centres. They are masked by the region and pins, and capped at `max_shift` per vertex. If any triangle flips, only the anchors near the fold are scaled down (by half, up to `max_flip_backtracks` times, then removed).

## Reading the report

`report.txt` gives the summary, and `report.json` holds every number.

- **status** for each anchor can be `ok`, `partial`, `within-noise`, `unrecovered`, `no-evidence`, `inconsistent`, `pinned`, `rejected-too-large`, `rejected-conflict`, `rejected-near-pin`, `rejected-folds` or `rejected-worsens-view`. Every anchor other than `ok` is listed under `unrecoverable`, with the excluded observations and the reason. This list shows the artist what the references cannot settle. Sculpt those areas by eye, add a view, or re-measure.
- **directions** give each anchor's three axes, with their σ, the raw component and whether the axis was used, unrecovered or within noise.
- **Pixel errors** are given before and after, as medians. `fit_px` is in-sample and improves by construction. `holdout_px` and `loo_view_px` are the honest checks. The latter re-estimates each anchor without one view and scores that view. After an accepted fit, re-register the cameras with the moved landmarks and compare the held-out pixels again. Cameras fitted to the old shape are biased toward it.
- `max_edge_strain`, `face_flips`, `anchor_gains`, `moved_vertices` and `max_vertex_shift` describe the field.
- **SVGs** show, for each view, the vertices coloured by shift, each anchor before (red) and after (green), fit observations (+), holdouts (×) and each anchor's status.

## Limits

- The fit is only as good as the cameras and the correspondences. A low residual proves consistency at the chosen points. It does not prove likeness. Generated reference images need not agree with one another geometrically.
- There is no silhouette or contour term. Model-based occlusion is a single ray per anchor and camera.
- The field is a smooth interpolation, not a sculpt. Sharp creases, lids and lip lines need pins or manual work. Mesh density limits how sharp a correction can be. Check the fold and strain figures.
- The fit is measured on the basis. It is not measured on the evaluated mesh, active shape keys or poses.
