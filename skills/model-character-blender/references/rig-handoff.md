# Check the modeling handoff

Use Blender 5.3 to compare the saved rest data in a model and a separate animated copy. Both files must use the same active scene contents for the character. The current frame may show a presentation pose. Capture the file used as the basis for animation.

Run from the directory containing `rig_handoff.py`. Substitute your armature **object** and primary morph mesh **object** names. Quote names containing spaces.

```sh
blender --background --factory-startup --disable-autoexec -t 2 --python-exit-code 17 Model.blend --python rig_handoff.py -- --capture Rig --primary Face --report model-rig.json
blender --background --factory-startup --disable-autoexec -t 2 --python-exit-code 17 Animated.blend --python rig_handoff.py -- --check model-rig.json --report motion-rig.json
```

Omit `--primary` only for a skeleton and skin comparison. This excludes all morph channels and their followers. The script reads the active scene, never selects a pose or action and never saves a Blender file. Each output must be a new JSON file in an existing directory. Keep the approved model and its report together. The file digest identifies the saved source. The static digest detects accidental report changes. Neither authenticates the sender.

## Verify a neutral build

For a deliverable at rest add `--require-neutral` to capture. It rejects nonidentity bone channels and nonzero relative keys on the recorded meshes at the saved frame. Check that the rig is also free of unintended animation, constraints or simulation. This test only reads the pose and shape channels.

Use `--check model-rig.json --rebuild` on an independently regenerated neutral file from the same recipe. Start with a fresh neutral capture. Blender may enumerate the same edges in a different order. The rebuild test compares all unordered endpoint pairs with their multiplicity, records any reordered meshes under `reindexed` and rejects additional skinned parts or followers. All other stored comparisons still apply. Use plain `--check` on an animation copy to require the original edge order while allowing a pose. Older captures support that strict comparison only.

## Read the result

Require process success and a fresh report with `status` equal to `pass`. A reported mismatch exits with code 4. On failure inspect `error` or `differences` and the corresponding fields in both reports. Compare the source digest on the capture to `baseline_sha256` in the check. A capture describes the supplied data. It does not certify how well the character was built.

- `static` holds the contract. It compares unit system and scene scale, exact named bone set, parents, connectivity, deformation and inheritance flags, rest heads and tails, and armature-local rest matrices. Matrices use row-major order rounded to seven decimal places. Object bind data includes local basis, direct parent, parent bone and inverse parenting matrix where present.
- All meshes bound by an Armature modifier on the selected rig must retain their object names, bind flags, named bone weights, relevant mask weights, counts, indexed edges, face sizes, ordered corner vertices and local rest coordinates. Geometry and weight digests compare stored single-precision values. Reindexing or reordering faces can fail even if the surface looks identical.
- With a primary mesh, the report compares its full relative shape stack and each mesh in the scene sharing primary channel names, sharing the same Key datablock or directly targeting that datablock. This includes unskinned parts. It measures each part against **its own** baseline. It checks key order, names, relative targets, slider limits, mute flags, masks and each key's stored coordinates. Names are exact with no side convention.
- `morph.kind` distinguishes the primary, shared data, directly driven and name-only matches. `named_only` lists matching channels without a measured direct link. They can have their own actions. A matching name alone gives no evidence of coordinated motion. Avoid unrelated namesakes in the capture scene.
- `current` describes the saved frame, playback rate, pose mode, rig and primary active action slots, file action count, nonidentity pose channels and active primary values. These can change. They are observations at load time and do not enter the rest comparison.
- `outside` lists extra skinned objects, extra morph matches and auxiliary skin shape stacks. New props are allowed. A garment without shared channels can acquire independent fold keys while retaining its stored neutral mesh and skin. Those auxiliary channels are outside the comparison. Adding bones to the selected armature fails.

`current.controls` includes rotation mode, distance from parent tail to child head in metres and constraints for each bone at load time. Look up each intended arm or leg before picking a solver. Check any active stretch, drivers and control-space conventions separately. A bind comparison can pass while the available controls have changed.

## Supported subset

Use a free-standing armature and static object transforms. Required meshes may be unparented, directly parented to an object or bone on that rig, or parented to a single free-standing placement Empty. For that Empty, keep the transform static and invertible. Avoid instancing, physics, actions, drivers, constraints or NLA tracks. The capture includes the Empty’s name, transform and the child’s parent inverse. The script rejects object constraints, object NLA tracks and active object transform animation. Animate pose bones and relative key values. Each skinned part uses one vertex-group Armature modifier without bone envelopes.

Drivers on checked shape stacks use direct single-property inputs from primary key values. Supported operations are sum, minimum, maximum, average or one variable passed through verbatim. A follower driver must read its matching channel. The report records inputs and curve point coordinates, handles, interpolation and extrapolation. Complex scripted controls, driver modifiers and indirect relays need a different check.

Review the actual animation separately. This test does not evaluate deformation over time, driver output, bone constraints, other modifiers, intersections, visual appearance, UVs, materials, grooming or export and engine behavior. A newly added prop can still interfere with a performance.

## Optional self-test

From the skill root, run this in a new Blender process **without** a character file. The test writes its own small generated fixtures to a new directory, reopens them and records the expected positive and negative cases in `results.json`.

```sh
blender --background --factory-startup --disable-autoexec -t 2 --python-exit-code 17 --python tests/test_rig_handoff.py -- scratch-rig-test
```
