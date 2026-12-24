# Ground contact and sole slip

`check_contacts.py` runs in stock Blender 5.3 with bundled NumPy. It needs an editable posed armature, shoes skinned by a vertex-group Armature modifier, named actions and a JSON plan. Start a fresh background process for each file. The checker temporarily disables independent action and NLA tracks, assigns the requested object slots, evaluates deformed positions in the active view layer and exits without saving or rendering the scene.

```sh
blender --background --factory-startup --disable-autoexec -t 2 --python-exit-code 17 WORK/animated.blend --python scripts/check_contacts.py -- --spec WORK/contacts.json --report WORK/contacts.report.json
blender --background --factory-startup --disable-autoexec -t 2 --python-exit-code 17 WORK/animated.blend --python scripts/check_contacts.py -- --spec WORK/contacts.json --subdivisions 4 --report WORK/quarter.report.json --trace WORK/quarter.csv
```

Read the exit code and the new report. `PASS` means all **requested** measurements were available and inside their configured limits. `FAIL` means a measured violation. `UNKNOWN` means the available evidence cannot support a conclusion. Either problem causes a nonzero exit. A failed clip may also have unknown steps, so read both `failures` and `unknowns`. Blender can fail before the script starts. Use a fresh report name to avoid mistaking an old file for new evidence.

## Write a plan

These two actions illustrate in-place and baked travel using the same planned contacts. Substitute actual names, scale, support times, speed and shoe selections.

```json
{
  "rig": "Rig", "fps": 24, "ground_m": 0,
  "limits_m": {"ground":0.002, "band":0.004, "step":0.002, "drift":0.003, "seam":0.0001},
  "feet": {
    "R": [{"mesh":"Shoes", "groups":["R sole"]}],
    "L": [{"mesh":"Shoes", "vertices":[8,9,10,11]}]
  },
  "clips": [
    {"action":"Treadmill", "slot":"OBRig", "range":[1,8], "loop":true,
     "travel":{"mode":"in_place", "velocity_mps":[0,1.2]},
     "stance":{"R":[[1,5]], "L":[[5,1]]}},
    {"action":"Root travel", "slot":"OBRig", "range":[1,8], "loop":true,
     "travel":{"mode":"root", "cycle_m":[0,0.4]},
     "stance":{"R":[[1,5]], "L":[[5,1]]}}
  ]
}
```

- Use the armature **object** name and exact action slot identifier. Match actual scene fps including the frame-rate base. Use metres and world XY with +Z up. Set `ground_m` to the intended horizontal contact plane.
- Give each foot an array of mesh selections. Supply explicit zero-based vertex indices or the union of groups with positive weight. Vertex identity and surface connectivity must survive evaluation. Use actual tread points and include any separate sole trim. Do not reuse a point in two feet. Check physical handedness before trusting a suffix.
- Default `"surface": "source"` requires the original topology. Subdivision and thickness create extra points. To check the resulting shoes, save in a known neutral pose, use group selections on every part and set `"surface": "evaluated_groups"` in the plan. The checker selects by positive weight on the evaluated viewport mesh at the saved frame, then requires the same vertex count, polygon sizes and corner indices at every sample. IDs in this report refer to that evaluated surface. This option supports stable Armature, Subdivision Surface and Solidify stacks. Keep modifier settings fixed and verify render levels separately. For arbitrary generated or remeshed geometry establish correspondence independently.
- For broad groups, optional top-level `rest_band_m` keeps only points within that height of each foot's lowest selected source vertex, measured on the selected surface at load time. Dedicated tread groups are preferable on boots with curved or raised toes. The keyed ankle and the outsole have different trajectories.
- `range` is **inclusive playback**. A loop playing 1 through 8 needs a keyed duplicate at 9. The checker measures that duplicate separately. A one-shot uses `loop: false` and plays through the final key.
- For in-place motion, supply planned XY velocity in metres per second, including direction. The checker adds velocity times elapsed seconds before judging slip. A stationary clip uses `[0,0]`. For baked root travel, the evaluated shoes already include translation. Give a looping root clip its expected XY displacement per cycle in `cycle_m` so the wrap can be unrolled and the duplicate aligned. A one-shot with baked travel uses `{"mode":"root"}`.
- Give every measured foot its intended support windows as inclusive frame pairs. They may cross a loop boundary. `[5,1]` in an eight-frame loop means 5, 6, 7, 8 and the next 1. Everything outside a foot's declared stance is treated as swing. Give each stance at least two samples. Include both feet to interpret flight and double support.
- All five `limits_m` are explicit test assumptions. Choose them for character size, shoe compliance, camera distance and frame rate. `ground` bounds signed contact height error. `band` selects the material points close enough to track. `step` limits horizontal travel per frame. `drift` limits horizontal displacement from the first sample of each continuous near-ground run. `seam` bounds three-dimensional error after aligning the duplicate. The example values are diagnostic choices.

## Check between keys

The default grid uses integer frames. Explicit `--subdivisions 1` produces the same JSON. Add `--subdivisions 4` for a quarter-frame grid. At 60 fps this samples 240 poses per second using Blender's own interpolation. A loop playing 1 through 8 yields 32 samples and the duplicate at 9. A section playing 1 through 8 with `loop: false` yields 29 samples including both endpoints. For a short test, clip the planned stance pairs to the section.

Use continuous inclusive stance endpoints when known. For example, `[1,20.78]` on a quarter-frame grid includes 20.75. A decreasing pair wraps across the loop. An exact full-playback pair such as `[1,8]` in an eight-frame loop covers the closing interval too. A stance containing no sampled time is invalid. At a finer grid, use `[]` for a foot in swing for the whole section. At least one foot must have planned support.

The optional `--trace` CSV records the lowest point and near-plane point count at each sampled time for each foot, including the loop duplicate. The CSV can also be requested for the integer grid. The recorded lowest point can change during a step. Use the persistent vertex identifiers in the JSON for slip analysis.

## Read a result

For each foot, inspect `lowest` across the whole clip, each stance's signed `low` and `high` with frame numbers, and `peak_swing`. Negative clearance means penetration. Positive clearance during swing is expected. Compare planned `no_support_frames` and `multiple_support_frames` with measured `airborne_frames` and `multiple_touch_frames`. Measured contact counts use the ground tolerance. Penetration is reported separately.

The horizontal check follows the **same mesh vertex** across consecutive samples within the tracking band. Entering or leaving that band starts or ends an individual track. This allows pressure to transfer from heel to forefoot without comparing different vertices. Each worst `step` or `drift` contains the vertex, frame pair, XY displacement vector and its length in metres. A missing pair is listed in `untracked_steps` and prevents a pass. Narrow the band and compare the same clip if a rolling bevel is dominating the result. Missing coverage is never evidence of zero slip.

With subdivisions above one, each `step.m` is the actual length of the reported XY vector across one grid interval. The value checked against the original per-frame limit is `step.m_per_frame`, that length multiplied by the subdivisions. For example, 0.6 mm in one quarter frame is a rate of 2.4 mm per source frame. Drift remains an actual displacement. Compare the tracking band and the ground tolerance separately. A toe can remain within the ground tolerance while leaving a narrower tracking band. Preserve both results when comparing bands.

On a finer grid, `stance_frames` and `swing_frames` count sampled times excluding the loop duplicate. The clip's `samples` count includes the duplicate. Each window retains its `planned_window` and the first and last sampled times in `window`. Each foot's `penetration` and `lost_support` list inclusive runs of affected sample times. Fine-grid comparisons allow 0.0001 mm for floating-point noise. Reported values keep their original precision.

Use the report to locate the defect, then inspect the foot and shadow in a moving camera and a lateral view. Large signed gaps during double support can be hidden by checking only the lower foot. Reconcile the gait's effective frame count with its intended speed before changing leg targets. Inspect heel and ball pivots, contact weights and knee reach if horizontal movement persists through toe roll.

## Diagnose slip and double support

Build the ground-space travel from the **actual playback frame count divided by fps**. A rounded duration in a brief can change the apparent slip by several millimetres. For a stationary loop, add intended travel only once. For a moving root, use its actual transform.

1. Save the near-sole sample IDs and planned support intervals before changing the motion. Choose the tracking band from the shoe profile. Test a narrow tread band and at least one wider band. Document if the conclusion changes when the curved sides enter the measurement.
2. During double support compare the two signed minima at the same moment. A common pelvis shift leaves their difference unchanged. If the difference exceeds twice the height tolerance, there is no common shift that places both inside tolerance. Solve the departing toe about its loaded pivot while the incoming heel takes weight. Preserve exact release times and recheck interpolation on either side.
3. Keep coverage, height, drift and velocity separate. A toe can touch without taking weight. Look at the actual lowest height of the material points causing the largest residual. Include the wider test in the report even if the planned contact band passes.
4. Recheck dependent channels in the full actor. Inspect the back of the boot and the underside of the hem, including cuffs, stitching, trim, loose threads and props. A short knee breakthrough can fall between preview frames. For a local garment response use an eased pulse on the affected existing controls, zero at both ends. Resample all contacts and the loop. Compare the exported and reopened joint curves to the source.

## Limits

This samples isolated armature actions against a level floor. It assumes constant in-place XY speed or already baked world travel, translational loop closure, stable mesh IDs and keyed pose or object curves. It checks a changing rig channel and skin bindings. Contact at sampled times cannot guarantee continuous clearance or exact engine playback. Unkeyed controls start from the saved pose. Custom drivers, animated parents, unbaked simulation, topology changes, root turns, action blending and NLA need separate checks. Memory use grows with the number of selected points and times. Start with a short section and verify the entire loop before approval.

## Hand and prop surfaces

On a copy with the intended action, hand and prop active, run this from the animation skill. Replace the names and contact frames. Repeat the group argument to combine regions. Omit it for the whole mesh. Run separately per required pad so one fingertip cannot satisfy another fingertip’s check.

```sh
blender -b --factory-startup --disable-autoexec --python-exit-code 17 grip.blend -P scripts/check_surfaces.py -- --hand Hand --group ThumbPad --prop Handle --range 1 24 --subdivisions 7 --touch 8 8.5 9 10 --gap-mm 1 --report thumb.json
```

A crossing fails anywhere on the grid or at a listed touch. At each touch at least one selected vertex must also come within the requested distance of the tool. Triangles incident on any positive group weight count. The tree is rebuilt from the evaluated meshes in world space at every sample. Broad weights can include neighbors. Inspect reported frames for grazing contact and separately check for full containment, which can occur without a surface crossing. The test measures proximity and intersections, never grip pressure or slip.

Repeat with a different denominator. The [synthetic test](../tests/test_surfaces.py) passes at four subdivisions per frame yet finds a crossing at seven, eight and ten. For soles altered by subdivision or thickness, a surface sweep can check floor clearance. Drift requires stable point correspondence. If the tracked index set changes, keep that result unknown until a separate assessment establishes correspondence.
