# Multiview landmark registration (trial utility)

This tool registers reference images to named landmarks on the current 3D character. For each view it solves one bounded perspective camera, reports the fit residuals against the held-out and leave-one-out residuals, and diagnoses poor fits. It can then create the matching Blender camera objects and check them numerically. The core runs on stock Python and NumPy. The Blender side was tested with Blender 5.3 in the background on the CPU, without rendering.

| File | Role |
| --- | --- |
| `register_views.py` | Solver and CLI. NumPy only. Reads a case JSON and writes a result JSON, a text report and optional SVG residual overlays. |
| `blender_cameras.py` | Runs inside Blender. Creates new camera objects from a result, then checks them with Blender's own projection, both before and after a save and reopen. |
| `blender_roundtrip.py` | Runs inside Blender on a tiny synthetic scene: native cameras → pixels → solver → new cameras, compared with the originals. |
| `synthetic_check.py` | NumPy diagnostics with planted defects: clean recovery, an outlier, a left/right swap, a local mesh error, a wrong tight prior, a weak lens and too few points. |

## Commands

Use the skill's `scripts` directory for these examples. Create a new output folder for each trial. The JSON input is prepared for this subject and supplied by the artist or modeling agent. Run `synthetic_check.py` to generate a complete working example in `out/synthetic/case_clean.json`. For live references, replace the model, pixel coordinates, priors and images together. Synthetic points must never count as evidence for a real subject.

```sh
python register_views.py CASE.json --out out/result.json --svg-dir out/svg
python synthetic_check.py --out out/synthetic                     # exit 1 on a failed check
blender -b -t 1 --factory-startup --disable-autoexec --python-exit-code 17 \
    --python blender_roundtrip.py -- --out out/roundtrip [--noise-px 0.3]
blender -b -t 1 --factory-startup --disable-autoexec --python-exit-code 17 [MODEL.blend] \
    --python blender_cameras.py -- --result out/result.json --save out/cameras.blend \
    --report out/blender_verify.json [--background-images] [--set-resolution VIEW]
```

Useful solver options include `--robust cauchy|huber|none`, `--warn-px` (default 6) for the median that counts as a poor fit, `--lens-rel` (0.15), `--cluster-radius` (0.45 × the landmark RMS radius), `--no-loo` and `--no-side-test`.

## Case file (`multiview-registration/1`)

The example below only illustrates selected fields. Complete every named view and add well-spaced visible points with depth variation before fitting. The script rejects underspecified cameras.

```json
{
  "schema": "multiview-registration/1",
  "model": {"units": "m", "up": "+Z", "forward": "-Y", "left": "+X",
            "landmarks": {"eye_left_pupil": [0.032, -0.09, 1.63], "pronasale": [0, -0.12, 1.6]}},
  "sigma_px": 3, "model_sigma_px": 0, "pixel_convention": "index", "sensor_width_mm": 36,
  "views": {
    "front": {"image": "refs/front.png", "size": [1086, 1448],
              "points": {"eye_left_pupil": {"xy": [715, 531], "sigma_px": 2},
                         "pronasale": {"xy": [562, 705], "use": "holdout"}},
              "prior": {"azimuth_deg": {"mean": 0, "sigma": 15, "min": -35, "max": 35},
                        "elevation_deg": [0, 8, -25, 25],
                        "focal_mm": {"min": 20, "max": 1000}}}
  },
  "shared": {"focal_mm": [["front", "profile_right"]]}
}
```

- **3D landmarks.** Give them in the frame of the evaluated mesh, using the world coordinates the Blender scene shows. Declare `units`, `up`, `forward` (the direction the character faces) and `left` (the axis of the character's anatomical left). The tool requires `left = up × forward`. A mirrored, left-handed data set is rejected rather than reflected. Names that contain the token `left`/`right` (or `l`/`r`) are checked against that axis.
- **2D points.** Use original image pixels, with the origin at the upper left, +x to the right and +y down. With `"pixel_convention": "index"` (the default), an integer coordinate is a pixel centre. With `"continuous"`, the pixel edges fall on integers. Include only features that are actually visible in the image. Do not create far-side points by reflection. `use` can be `fit`, `holdout` or `ignore`. The combined standard deviation is `sqrt(sigma_px² + model_sigma_px²)`.
- **Camera.** Azimuth 0 is the front view. A positive azimuth moves the camera toward the character's own right side, so a right profile is about +90. Elevation is positive above the subject. Roll is about the view axis. The distance runs from the landmark centroid plus a free in-plane target offset (`target_x`, `target_y`, in model units). The lens follows Blender: `focal_mm` on `sensor_width_mm` with `sensor_fit` AUTO, where the sensor spans the longer image side. `shift_x` and `shift_y` are in units of the longer side. Pixels are square and there is no lens distortion.
- **Priors.** Each parameter takes `{mean, sigma, min, max}`, a list `[mean, sigma, min, max]`, a bare number to fix it, or `{"fixed": true}`. Bounds are hard limits, applied through a smooth logit mapping. `sigma` adds a Gaussian pull. `"sigma": null` keeps the bounds alone. Only `azimuth_deg` is required. It defaults to σ 15 with bounds ±45. The other defaults are: elevation 0 ± 10 in [−60, 60]; roll 0 ± 5 in [−30, 30]; shift 0 ± 0.02 in [−0.25, 0.25]; focal 10–1200 mm with no pull; and distance from 1.5 to 400 × the landmark RMS radius. `fov_deg` may replace `focal_mm`.
- **`shared`.** This makes one parameter common to a group of views. Use it for a lens when the images came from the same camera or generator. The views are first solved independently and then refined jointly. Each view's independent solution is kept in `independent_fit`.

## Result

For each view, the result gives:

- `pose`, `distance_m`, `lens` (focal mm and px, horizontal and vertical FOV, shift, principal point, full-frame equivalent), `blender` (`matrix_world` in the model frame in metres, plus lens, sensor, shift, resolution and clip range) and `std` (the posterior σ, and σ without the parameter's own prior);
- `correlation` for the focal~distance, target~shift and azimuth~target pairs;
- `summary`: median, RMS and maximum fit error, median leave-one-out error and median held-out error;
- `points`: the observed and predicted pixels, the residual vector, the error in px and in σ, the robust weight, the leave-one-out residual and the depth;
- `groups`, `flags` and `side_swap_test`.

`overall` pools the medians across views. Each leave-one-out residual comes from fitting again after omitting a measured point. A shared lens, bounds and fixed prior decisions can still leak information between fits. Also reserve a completely independent image for visual inspection.

## Reading the flags

| Flag | Meaning | Usual action |
| --- | --- | --- |
| `poor-fit` | The median fit error is above `--warn-px`. | Read the other flags before blaming the camera. |
| `unstable` | The leave-one-out median is well above the fit median. The camera is overfitting too few or too clustered points. | Add spread-out landmarks or tighten priors that are physically justified. |
| `holdout` | Held-out points miss much more than fit points. | The mesh or the landmark definitions disagree in those places. |
| `outlier` | A point is more than 3 σ out. The robust loss has already down-weighted it. | Re-measure it, or check that its 2D and 3D definitions mean the same feature. |
| `region` / `cluster` | 3D neighbours, or points sharing a name group, miss in the same direction. | Make a local sculpt or correct the definition. A camera change will not absorb it. |
| `drift` / `scale` | The mean residual or a radial trend survives the fit. | A bound or a tight prior is holding the camera. |
| `at-bound` | A parameter sits on its bound. | Widen the bound or question the data. |
| `prior-dominated` | Without its own prior the parameter would be poorly determined, so the result follows the prior. | Report it as assumed. |
| `lens-undetermined` | Focal and distance trade off (r > 0.98) and the focal σ is above `--lens-rel`. | Share the lens across views or give a lens prior. |
| `few-points` | Fewer than 6 fit points. | — |
| `side-swap` | Swapping the left/right labels fits clearly better (tested with 7 or more points). | Check image mirroring, `model.left` and the anatomical naming. |
| `behind-camera` | A point projects from behind the camera. | — |

## Camera proof

The camera check compares the solver's projections with Blender's own projection calculation. A small difference confirms the conversion. The fit residual measures a different error against the original pixels. Save to a fresh copy with a unique camera prefix. Background images are optional viewport guides and external dependencies. Leave them off the delivered scene, or account for them in the dependency report. Check the printed per-view flags, overlay arrows and the entire outline before sculpting corrections.

A problem with an ear outline might be a change of yaw, an inaccurate 3D landmark, or a different head in the source. First check the landmark definition and what really is visible. Compare the two profiles and a three-quarter angle. Change one variable at a time, then measure more than the selected points.

## Limits

- There is no lens distortion, no rolling or skewed pixels, and no silhouette or occlusion term. A landmark marked visible is trusted. Compare silhouettes separately with the fitted cameras.
- Generated reference images need not be geometrically consistent. A low fit residual proves consistency with the mesh at the landmarks only. It does not prove likeness.
- Elevation is limited by its bounds. The basis degenerates at ±90° (top and bottom views). Set `elevation_deg` bounds inside ±85°.
- On heads at portrait distances, perspective is weak. Focal and distance, and shift and in-plane translation, are close to degenerate. Read `std` and `correlation`, and prefer a shared lens.
- The side-swap test fits a relabelled copy of the view. It is skipped below 7 fit points because it is unreliable there.
