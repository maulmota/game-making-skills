# Convert two-bone contacts to action keys

`arm_solve.py` turns world-space contact targets into local quaternion keys for a directly parented two-bone chain with coincident joints (upper > lower > end) on an existing armature. A chain can be an arm (shoulder, elbow, wrist) or a leg (hip, knee, ankle). You give it the end transform per key (wrist, foot or a calibrated grip point) and an elbow or knee pole. It adds `quat_wxyz` rotation channels for the three bones to an `action-author/1` spec. The unchanged `author_actions.py` then writes, saves and verifies the Action. The solver adds no constraints, IK, drivers or NLA, and it never saves the scene.

It needs Blender 5.3 and nothing else. The test runner also works with any stock Python 3.9 or later.

## Run

```sh
B="blender --background --factory-startup --disable-autoexec -t 2 --python-exit-code 17"
mkdir -p work
cp scene.blend work/copy.blend
# 1. solve: reads the copy, writes a new spec (base keys + solved chains) and a report
$B work/copy.blend --python scripts/arm_solve.py -- --solve contacts.json --author scripts/author_actions.py \
   --into poses.json --out-spec work/solved.json --report work/solve.json
# 2. author and verify with the existing tool
$B work/copy.blend --python scripts/author_actions.py -- --spec work/solved.json --out work/anim.blend --report work/apply.json
$B work/anim.blend --python scripts/author_actions.py -- --verify --spec work/solved.json --source work/copy.blend --report work/verify.json
# 3. check the contacts in a fresh process
$B work/anim.blend --python scripts/arm_solve.py -- --check --solve contacts.json --author scripts/author_actions.py \
   --solve-report work/solve.json --report work/check.json
```

`--into` is optional. Without it, the solver writes a new spec with one Action. With it, the solver copies the base spec and adds the chain channels to the Action and armature slot that the solve spec names. If that Action is not in the base spec, the solver appends it. You can feed one solve's `--out-spec` into the next solve with `--into`. Exit code 17 means the run was refused or failed, and the report's `error` field says why. A refused run writes no spec.

Keep the original request and solve report together. The checker requires the exact bytes of the request used at solve time. Rerun the solve after any edit, even whitespace or newline changes, or if using an older report that lacks `solve_sha256`. It requires one report entry per chain in request order. It derives lengths, hinge and end axes from the reopened armature, parses any explicit offsets from the request and recalibrates a named marker from the current rig. It compares those values and the binding names with the report. The report never supplies the transforms used to measure contact. Its historical diagnostic maxima are informational. Run the author's separate verification to test the stored animation curves.

The `check` defaults are 0.1 mm and 0.01° at the keys and 0.05° for the pole plane. Change them with `--tol-m`, `--tol-deg` and `--pole-tol-deg`. Add `--between-tol-m` to fail when the end deviates from the target segment at an adjacent pair's midpoint. Without it, that deviation is only reported. Each supplied pair has one midpoint check. Prop and marker comparisons run at supplied target frames. Check the loop wrap, intermediate prop alignment, actual surfaces and faster motion on an independent grid.

## Contact spec (`arm-solve/1`)

```json
{"format": "arm-solve/1", "units": {"length": "m", "angle": "deg"}, "armature": "Rig",
 "action": {"name": "Reach", "kind": "one_shot", "range": [1, 33], "slot": "Rig"},
 "chains": [{
   "name": "arm_L", "upper": "UpperArm.L", "lower": "Forearm.L", "end": "Hand.L", "hinge": "auto",
   "grip": {"from_object": "GripPoint"},
   "prop": {"object": "Tool", "slot": "Tool"},
   "elbow_deg": [5, 160],
   "pole": [0.5, 0.4, 1.2],
   "targets": [{"frame": 1, "location": [0.62, -0.05, 1.04],
                "rotation": {"format": "quat_wxyz", "value": [1, 0, 0, 0]}, "pole": [0.5, 0.4, 1.2]}]}],
 "limits": {"max_extension": 0.999, "fold_margin": 0.01, "pole_min_deg": 2,
            "max_upper_twist_deg": 120, "residual_m": 1e-5, "residual_deg": 1e-3}}
```

- **Targets** are world transforms of the end bone's head frame. If `grip` is given, they are world transforms of the grip frame instead. Rotations use `quat_wxyz` or `euler` with an explicit `order`, as in the author. Frames follow the author's rules. A one-shot needs targets at both ends of its range. A loop starts at the first frame and stops before the duplicate frame, which the author writes. Each chain has its own key frames. `pole` on a chain is the default, and a `pole` on a target overrides it for that key.
- **Grip.** `{"from_object": "Marker"}` calibrates the offset from an unanimated empty that is bone-parented to the end bone, measured in the saved pose. `{"offset_location": [...], "offset_rotation": {...}}` gives the offset in the end bone's pose space. This is the author's grip convention. If a `prop` is given, the solver also writes the author's `grip` channel with the same offset, so the author bakes the prop onto the solved hand.
- **Hinge.** The lower bone bends only about one axis, given in its own rest axes. `auto` takes that axis from the bend in the rest pose and needs at least 1° of rest bend. A chain that is straight at rest needs `X`, `-X`, `Z` or `-Z`. The upper bone's twist is solved so that the elbow lies in the plane of the pole. The end bone takes the remaining orientation. Bone roll and the armature's rotation, translation and uniform scale are handled through the rest and world matrices.
- **Parents.** Ancestor bones are evaluated per key frame. Ancestors keyed in the `--into` spec's Action (same armature slot) are evaluated through the author's own `parse` and `write_channel` in a temporary in-memory Action, so their curves match what the author will write. That temporary Action is then removed. Any other ancestor uses its saved pose, as the author does.

## Safety

The whole spec is validated and every key is solved before anything is written. Each solved key is then set on the rig and evaluated by Blender. If the evaluated contact or elbow is more than `residual_m`/`residual_deg` away from the solver's model, the run is refused. That catches rig features the explicit checks miss. The final spec also goes through the author's own `parse` before it is written. The solver refuses:

- **Reach:** a target the chain cannot reach (stretch is not supported), extension beyond `max_extension` (near-straight singularity), or a fold within `fold_margin` (fold singularity).
- **Pole and hinge:** a pole within `pole_min_deg` of the root-to-target axis, a bend outside `elbow_deg`, an upper twist over `max_upper_twist_deg` (usually a wrong hinge sign), `auto` on a straight rest chain, or an explicit hinge more than 5° from the rest bend axis.
- **Armature object:** non-uniform, mirrored or animated world transforms on the armature or its parent objects, including object constraints, transform drivers and NLA tracks.
- **Parent animation:** an assigned Action on the rig that keys an ancestor bone (ambiguous parent animation).
- **Chain and ancestor bones:** active constraints or IK chains, drivers, pose scale (stretch), disabled rotation inheritance, relative parenting, a non-`QUATERNION` mode or a pose location offset on a chain bone, or a chain with intervening bones or gaps between joint centres.
- **Spec conflicts:** a base spec that already keys a chain bone or the prop, a grip marker that is not rigidly bone-parented, unknown fields, or non-unit quaternions.
- **Files:** an `--out-spec` or `--report` that already exists. The solver also confirms that the loaded file is unchanged on disk.

## Tests

`python tests/limbs/run_tests.py --blender BLENDER --author scripts/author_actions.py --work NEW_DIR` builds a small rig and runs every step in a fresh background Blender, one process at a time. The rig has a rotated and translated armature, rolled bones (37°, −20° and 65° on the arm), a 22° rest elbow bend, a straight rest leg and an off-axis bone-parented `GripPoint` empty. It also has a uniformly scaled (1.3) second armature and a pre-existing Action that must survive. The runner first authors known hinge-consistent FK keys with the staged author. It reads the world contacts that Blender evaluates from those keys. It then solves those contacts back, authors and verifies the result, checks it in a fresh process and compares the result with the known keys.

Blender 5.3.0 ran **74/74 successful checks** in 55 sequential CPU launches, taking 121.5 seconds without rendering. The tested SHA-256 prefixes were `833f10ea` for `author_actions.py` and `9b77b67a` for `arm_solve.py`. Blend files were under 0.62 MB.

| Case | Result |
|---|---|
| Arm, 17 keys, calibrated off-axis grip and a prop, parents animated by the base spec (Root location and rotation, Spine rotation) | Contact error 2.1e-7 m and 2.8e-5° at the keys. Pole plane error 4e-5°. Bone length change 1.3e-7 m. The Blender-evaluated `GripPoint` was within 3.4e-7 m and the author-baked prop within 2.1e-7 m. |
| Leg planted for 33 keys while the pelvis dips, sways and turns, explicit hinge `X` | 2.8e-7 m and 1.7e-5° at the keys. 0.32 mm of slide at half frames. |
| Scaled rig (×1.3), lengths in cm, explicit grip, a 20-frame loop | 3.1e-7 m and 1.7e-5°. The author's seam error was 0. |
| Comparison with the known FK keys | All nine solved bones were within 1e-4° (float32 floor). |
| Author verify | Passed. Key error 7.5e-10. `Existing_Idle` preserved. The author's half-frame check put the prop within 0.73 mm and 0.05°. |
| Solve refusals | 27/27 exited with code 17, gave the intended reason and wrote no spec. These covered 14 spec or file cases and 13 in-memory rig mutations (`tests/limbs/mutate.py`). |
| Check refusals | 19/19 exited with code 17 for mismatched requests or reports, including missing and extra chains, changed axes, offsets and bad bindings. A relocated grip with matching updated metadata still failed on the old motion with a measured 13 mm miss on the scaled rig. |
| Preservation | The fixture, the solver's source copy, the staged author and the solver were all byte-identical after the run. No bytecode cache was written beside the author. |

The results and per-launch logs are in `NEW_DIR/results.json` and `NEW_DIR/logs/`.

## Limits

- The solver keys poses only at the target frames. Between keys, the author's Bézier interpolation of local rotations does not keep the end on a path. The check reports this as drift from the straight line between targets: 9.7 mm with arm keys every 2 frames, 44 mm with keys every 4 frames, and 0.32 mm for a contact keyed every frame. Key holds and contacts densely and look at the motion between keys.
- The elbow is a strict hinge. The solver does not distribute twist to forearm twist bones. The end bone takes the whole wrist rotation, and the report gives it as `max_end_local_deg`. It does not apply joint limits beyond `elbow_deg` and the upper twist limit. It does not check whether the pose looks natural or whether the mesh deforms well.
- No stretch, pose scale, IK or Stretch To support. Chains need direct parenting and coincident child heads and parent tails. The Blender Connected checkbox can be off. The armature object must be static and its scale uniform. Parents can only be animated through the `--into` spec's Action and armature slot.
- Precision is that of mathutils and stored keys (float32), about 1e-7 m. Solving an armature that shares its data with another object uses that object's own pose.
- The test rig is synthetic. It tests the solver's geometry, not how a real character looks, deforms or makes contact. Use `check_clips.py` and `check_contacts.py` for that.
