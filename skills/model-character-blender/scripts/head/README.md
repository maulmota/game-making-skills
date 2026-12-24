# Head start (trial helper for Blender 5.3)

Head start turns a rights-cleared humanoid quad OBJ into an editable **head-and-neck** study for fitting from supplied portraits. It crops the cage, puts it in a stated metric frame, keeps every source vertex ID and UV, and adds a neutral Basis key and a scale reference. It also writes an exact map from source IDs to Blender vertex indices and world positions. It does not fit, sculpt, texture or rig. Downstream tools, such as camera registration or a landmark-fit shape key, consume its output.

Only head and neck geometry is built. A crop whose height falls outside `selection.height_range_m` (0.12–0.40 m by default) or whose extent exceeds `max_extent_m` (0.45 m) is refused, so a full body never enters the study.

| File | Role |
| --- | --- |
| `head_start.py` | Stock Python 3.9+. Validates the spec, parses the OBJ, transforms and crops it, and resolves landmarks. `check` runs all of this without Blender. |
| `blender_head_start.py` | Runs inside Blender. `build` writes a new output folder, and `verify` reopens it in a clean process. |
| `run_blender.py` | Launches one background Blender process after checking free physical memory (5.5 GiB by default). |
| `sample_spec.json` | A complete spec for the synthetic fixture. Copy it for a new source. |
| `tests/` | `make_fixture.py` (an original generated OBJ, 153 vertices), `test_core.py` (stdlib), `run_blender_tests.py`. |

## Launch sequence

Run each step only after the previous one succeeds. Give every build a new output folder. Build refuses an existing folder, and verify refuses to replace `reopen.json`.

```sh
python -B head_start.py check SPEC.json                 # parse + crop + landmarks, writes nothing
python -B run_blender.py --blender BLENDER -- build SPEC.json --out OUT
python -B run_blender.py --blender BLENDER --blend OUT/head.blend -- verify OUT
```

`run_blender.py` always passes `--background --factory-startup --disable-autoexec -t 2 --python-exit-code 17`. Use `--threads 1`, `--min-free-gib N` and `--timeout SECONDS` to adjust it. `BLENDER` may be set as an environment variable instead. Exit codes: 0 ok, 1 refusal or failed check, 2 usage, 3 not enough free memory, 4 timeout, 17 uncaught Python error. To call Blender directly, use those flags with `--python blender_head_start.py -- build SPEC --out OUT`.

Tests:

```sh
python -B tests/test_core.py
python -B tests/run_blender_tests.py --blender BLENDER --out NEW_DIR
```

## Spec `head-start/1`

Relative paths are resolved from the spec's folder.

```json
{
 "schema": "head-start/1",
 "source": {"obj": "tests/fixture/head_fixture.obj", "units": "dm", "sha256": "optional 64-hex digest"},
 "frame": {
  "axes": ["+x", "-z", "+y"],
  "origin": {"group_centroids": ["joint-l-eye", "joint-r-eye"]},
  "translate_m": [0, 0, 0]
 },
 "selection": {
  "groups": ["body"],
  "keep_above": {"axis": "z", "value_m": -0.145, "rule": "all_corners"},
  "height_range_m": [0.12, 0.40], "max_extent_m": 0.45
 },
 "uv": {"required": true},
 "object": {"name": "Head", "uv_name": "UVMap", "id_attribute": "source_id", "scale_reference": "Scale reference"},
 "landmarks": {
  "index_base": 0,
  "midline": {"tip": 80, "chin": 64, "crown": 128},
  "paired": {"cheek": 92},
  "given_side": "right", "suffixes": ["_r", "_l"],
  "midline_tol_m": 0.002, "mirror_tol_m": 0.00005
 },
 "expect": {"vertices": 80, "faces": 64, "boundary_edges": 32}
}
```

Each step runs in this order:

1. **Units.** `source.units` is one of `m dm cm mm in ft`. Coordinates are multiplied into metres. A wrong declaration usually fails the height check, and the message names units as the likely cause.
2. **Axes.** Output X, Y, Z take the listed signed source axes. `["+x","-z","+y"]` turns a Y-up, +Z-facing source into Blender's Z-up frame, facing −Y with the character's left at +X. The registration case declares this frame as `up +Z, forward -Y, left +X`.
3. **Origin.** `point_m` gives an explicit point in the converted frame. `group_centroids` takes the centroid of the unique vertices of each named group's faces, then the mean of those centroids. With exactly two groups, the segment between them becomes the scale reference.
4. **Crop.** The crop keeps faces in any of `groups` whose corners all (`all_corners`) or any (`any_corner`) lie above `value_m` on `axis`. The crop is measured in the centred frame, before `translate_m`. Every kept face must be a quad. Non-manifold edges and duplicate faces are refused. The cut leaves an open boundary, and `boundary_edges` counts it.
5. **Translate.** `translate_m` is added last. It changes world positions, but not the crop, midline or mirror tests.
6. **UVs.** Per-corner `vt` references are copied unchanged into the named UV layer. If any kept face lacks them, the build is refused. Set `uv.required: false` only for a source without UVs. It then builds with no UV layer. A partly UV'd selection is always refused.

### IDs and index conventions

- A **source ID** is the zero-based order of a `v` line in the OBJ. It is stored on every vertex as an INT point attribute (`object.id_attribute`). The object's custom properties record `source_id_base = 0`, the attribute name and the source hash.
- The **Blender vertex index** is the rank of the source ID among the kept IDs, in ascending order. Face corner order follows the OBJ.
- `landmarks.index_base` states how the landmark numbers in the spec are counted. Use 0 for zero-based numbering, as from NumPy, and 1 for OBJ-native numbering. Any non-negative offset is accepted. Both describe the same vertex. Faces in the OBJ always use the OBJ's own one-based or negative relative indices.
- Landmark numbers are checked. An index outside the OBJ or the selection is refused. A `midline` vertex must lie within `midline_tol_m` of x = 0. A `paired` vertex must lie on its `given_side`, with right at −X. Its mirror partner is the nearest kept vertex to the reflected position, within `mirror_tol_m`. These tests catch most off-by-one and wrong-side mistakes. They cannot catch a plausible vertex at the wrong anatomical feature.

## Output folder

| File | Contents |
| --- | --- |
| `head.blend` | The metric scene at scale 1. The head object has an identity transform, a `Basis` key only, the UV layer and the ID attribute. The `Scale reference` is a two-vertex edge with `length_m` and render hidden. The file is compressed and has no external data. |
| `mapping.json` | `head-start-map/1`. `vertices` rows are `[source_id, blender_index, x_m, y_m, z_m]`, taken from Blender's stored float32 coordinates. `faces` lists the Blender vertex indices per quad. |
| `landmarks.json` | Each landmark's `source_id`, `index` and `world_m`. The ready-made `register_views_model` block holds units, frame and landmarks for a `multiview-registration/1` case's `model`. `landmark_fit_anchors` is a `landmark-fit/1` `anchors` block. |
| `qa.json` | The source hash and counts, frame and origin, crop bounds and extent, boundary edge count, scale reference, float32 drift and object summary. |
| `reopen.json` | Written by `verify`. It compares counts, IDs, coordinates (exact), faces, the single Basis, UV layer names, landmark consumer blocks, the scale reference and scene units. It records the `.blend` hash. |

To consume the head, copy `register_views_model` into the case's `model` and add your views and pixels. Point a landmark fit at the object named in `mapping.json`, using `landmark_fit_anchors`, before any further key is added. If the topology is edited later, the indices are void. Match by the ID attribute instead.

## Limits

- The tool reads Wavefront `v`, `vt`, `g` and `f` only. It ignores normals, materials, `o` and smoothing groups. Every name on a `g` line is a group membership, and repeated `g` blocks accumulate.
- It handles one planar crop on a single axis. Irregular cuts, separate eye or teeth meshes and scalp completion are out of scope.
- The sanity limits are coarse. They catch decimetre/metre/millimetre slips and full-body crops, but not a 10–20 % scale error. The scale reference is an assumption carried from the source, not a measurement of the subject.
- Coordinates are stored as float32. Drift above 1 µm is refused, so place the origin near the head.
- The tool does not check rights. Use only sources whose licence you have checked, and keep their provenance next to the output.
