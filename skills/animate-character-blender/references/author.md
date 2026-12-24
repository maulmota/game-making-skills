# Author Blender Actions from key-pose JSON

`scripts/author_actions.py` turns key poses that an artist has already chosen into named Blender 5.3 Actions. Each Action gets explicit slots. It does not rig or choreograph, and it does not invent in-betweens. It writes the keys you give it, pins every clip to its frame range and reports what it changed.

## What it writes

| Channel | Spec | Stored as |
|---|---|---|
| Pose-bone translation | `{"bone": "Root", "property": "location", ...}` | `pose.bones["Root"].location`, bone-local rest axes |
| Pose-bone rotation | `{"bone": "Spine", "property": "rotation", "format": "euler", "order": "XYZ", ...}` or `"format": "quat_wxyz"` | `rotation_quaternion`, sign-continuous |
| Object translation/rotation | the same without `bone`, on an object slot | `location`, `rotation_quaternion` |
| Shape key | `{"shape": "Smile_L", ...}` | `key_blocks["Smile_L"].value` |
| Paired shape keys | `{"shape_pair": ["Blink_L", "Blink_R"], "second_offset": 2, "second_scale": 1}` | two value curves, the second shifted in time |
| Rigid prop held by a bone | `{"property": "grip", "armature": "Rig", "bone": "Hand", ...}` | the prop's `location` and `rotation_quaternion`, baked from the same action's armature slot |

Paths are built only from whitelisted property names and escaped names from the scene. The tool does not accept a raw `data_path`, run an expression, or create a driver, constraint, NLA track or assignment.

## Rules

- **Units are explicit.** `"units": {"time": "frame", "length": "m" | "cm", "angle": "deg" | "rad"}`. Lengths are converted through the scene's unit scale. `fps` has to match the scene, because the tool never retimes anything.
- **Loops use a duplicate end frame.** `"kind": "loop", "range": [1, 25]` is a 24-frame cycle. You key frames 1 to 24. The tool writes frame 25 as a copy of frame 1, adds a Cycles modifier so the handles are cycle-aware, and sets `use_cyclic`. Playback covers 1–24. If you key frame 25 yourself, the spec is rejected.
- **One-shots are keyed at both ends.** `"kind": "one_shot", "range": [1, 30]` needs keys at frames 1 and 30 on every channel. Each action is independent and saved unassigned with a fake user.
- **Sparse or dense keys.** Blender stores key times as single-precision numbers. The verifier checks that the exact stored time matches the rounded source time and reports the largest rounding difference. Two keys that become indistinguishable at that precision are refused. Sparse keys are `"keys": [[frame, value], ...]`, and fractional frames are kept. Dense samples are `"samples": {"start": 1, "step": 4, "values": [...]}`.
- **Quaternions.** Each quaternion key is put in the same hemisphere as the one before it, and the report counts the flips. A loop closes on the first key in the matching hemisphere. A non-unit quaternion (more than 1e-3 off) is an error, not something to normalize silently. Targets must already use the `QUATERNION` rotation mode.
- **Pairs.** In a pair, the second curve keeps the clip's endpoint keys. Its interior keys shift by `second_offset` frames and scale by `second_scale`. A shift that reaches an endpoint is an error.
- **Grip.** The offset is the prop's transform in the bone's space. The prop is keyed at every `frames.step` across the whole range, using that action's armature slot (`source_slot`). The prop must have no parent and no active constraint.

## Refusals

The tool validates the whole spec before it changes anything. Any of these refusals leaves no output:

- an unknown object, bone, shape key or slot source
- an unknown JSON field
- a non-numeric value
- the reference (Basis) key, a muted key, or a value outside the slider range
- a channel with a driver
- an active constraint, or an IK/Spline IK chain, on a keyed bone or object
- a target in Euler rotation mode
- non-unit world scale when lengths would be ambiguous
- delta transforms
- an action name that already exists, unless `"replace": true` and this tool made that action and it is not in use
- a duplicate channel
- an fps mismatch
- an `--out` path that exists or is the loaded file

## Run

```sh
B="blender -b -t 1 --factory-startup --disable-autoexec --python-exit-code 17"
cp scene.blend work/scene_copy.blend
$B work/scene_copy.blend --python scripts/author_actions.py -- \
   --spec poses.json --out work/authored.blend --report work/apply.json
$B work/authored.blend --python scripts/author_actions.py -- \
   --verify --spec poses.json --source work/scene_copy.blend --report work/verify.json
```

Exit code 17 means the run was refused or failed, and the report's `error` field says why. Verify opens the saved file in a new process and links the untouched source. It then checks:

- Pre-existing actions match the source in keys, handle positions, interpolation, modifier types and slots. The set of driver paths and types remains unchanged.
- Authored slots, channels, key times, values and interpolation match the plan. Bézier keys require auto-clamped handles. Ordinary loops require unrestricted repeating Cycles modifiers. Full turns with a negated closing quaternion omit Cycles on the affected rotation channels.
- Quaternion keys stay in one hemisphere.
- Each loop's duplicate matches its first key, and its evaluated seam matches.
- Constraints don't override any keyed bone.
- A grip's baked keys cover the specified frame grid. At half-frame intervals and explicit control keys, the prop must follow the requested grip within both `--grip-tolerance-m` (default 0.001 m) and `--grip-tolerance-deg` (default 1°). Both limits are configurable on verification.

The report gives the first sampled maximum signed value for each shape name, including controls that stay at zero or below. It checks channel delivery and grip alignment at the sampled times. Use `scripts/check_clips.py` for evaluated deformation and reset checks and `scripts/check_contacts.py` for foot contact. Inspect intermediate poses and the rendered performance separately.

## Example

```json
{
 "format": "action-author/1",
 "units": {"time": "frame", "length": "m", "angle": "deg"},
 "fps": 24,
 "actions": [
  {"name": "Sway", "kind": "loop", "range": [1, 25],
   "slots": [{"object": "Rig", "slot": "Rig", "channels": [
     {"bone": "Root", "property": "location",
      "keys": [[1, [0, 0, 0]], [7, [0, 0, -0.02]], [13, [0, 0, 0]], [19, [0, 0, -0.02]]]},
     {"bone": "Spine", "property": "rotation", "format": "euler", "order": "XYZ",
      "keys": [[1, [0, 0, -6]], [13, [0, 0, 6]]]}]}]},
  {"name": "Blink_Smile", "kind": "one_shot", "range": [1, 40],
   "slots": [{"shape_keys": "Face", "slot": "FaceKeys", "channels": [
     {"shape_pair": ["Blink_L", "Blink_R"], "second_offset": 2,
      "keys": [[1, 0], [10, 0], [12.5, 1], [15, 0], [40, 0]]},
     {"shape": "Smile_L", "keys": [[1, 0], [18, 0], [24, 0.8], [40, 0]]}]}]},
  {"name": "Reach", "kind": "one_shot", "range": [1, 30],
   "slots": [
    {"object": "Rig", "slot": "Rig", "channels": [
     {"bone": "Arm", "property": "rotation", "format": "euler", "order": "XYZ",
      "keys": [[1, [0, 0, 0]], [12, [0, -35, 20]], [30, [0, 0, 0]]]}]},
    {"object": "Tool", "slot": "Tool", "channels": [
     {"property": "grip", "armature": "Rig", "bone": "Hand", "source_slot": "Rig",
      "offset_location": [0, 0.1, 0],
      "offset_rotation": {"format": "euler", "order": "XYZ", "value": [90, 0, 0]},
      "frames": {"start": 1, "end": 30, "step": 1}}]}]}
 ]
}
```

Slot identifiers are `OB<slot>` for objects and `KE<slot>` for shape keys, for example `OBRig` and `KEFaceKeys`. Use these identifiers in a clip checker such as `check_clips.py`. For a loop, the checker's range includes the duplicate frame (`[1, 25]`).

## Activate a preview

The author saves library actions unassigned. For one rig and one shape owner, [make_playable.py](../examples/bridge/make_playable.py) assigns both slots to the action and saves another file. Add `--copy-as Preview_Greeting` to retain the unassigned action and activate a copy. Use the [human example](../examples/greeting/README.md) to check both in separate processes. For more owners, explicitly assign every additional slot. Inspect any drivers on the followers.

## Limits

- It writes keys only. It does not handle scale, custom properties, Euler/axis-angle storage, IK targets, NLA, root-motion extraction, retiming or export.
- Grip baking assumes the armature object's own transform is static during the action. It also uses the scene's saved values for bones the action does not key.
- Interpolation is Bézier with auto-clamped handles or `LINEAR` or `CONSTANT`. Inspect motion between keys as well as at the keys.
- A loop whose rotation ends in the opposite hemisphere (a full turn) is closed with the negated key and gets no Cycles modifier. The report flags this with `loop_closes_negated`.
- `tests/run_tests.py` runs the synthetic fixture end to end. It does not test how a real character looks, how it deforms or how it makes contact.
