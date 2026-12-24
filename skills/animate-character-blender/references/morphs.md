# Bake a shape-key performance

Use this after authoring and checking the animation. A JSON sidecar carries named weights and playback times for an importer. Keep the original mesh, morph targets, rig and any skeletal animation separately. Verify the resulting deformation again in the destination engine.

## Export and reopen

Use Blender 5.3 in fresh background processes. Run from the skill root. Choose new output paths. Use the mesh object's exact name and the action assigned to its **Key** data. Library actions can be inactive when saved. The helper binds the requested action and a unique matching slot in memory.

```sh
blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 --python scripts/morph_export.py -- export actor.blend greeting.morph.json --object Head --performance Greeting --body Wave --body-object Rig --part Lids --part Teeth --substeps 2
blender -b --factory-startup --disable-autoexec -t 2 --python-exit-code 17 --python scripts/morph_export.py -- verify greeting.morph.json actor.blend --report greeting.verify.json
python scripts/morph_sidecar.py greeting.morph.json
```

- Omit the two body options for a face-only file. Without a companion, any saved body pose or active body animation remains the context for mesh measurements. With a companion, the verifier uses the named armature action at the same source frames. The body entry describes timing only.
- When an action has several matching slots, pass the full identifier with `--slot` or `--body-slot`, including its KE or OB prefix. Use a single keyframe strip with active, resolved curves. Rejecting an empty slot prevents a saved preview from substituting for the requested take.
- List every intended follower with repeated `--part`. Without that list the helper discovers direct shape-key dependencies in the active scene. It cannot discover a completely disconnected mesh. A follower needs a single same-name primary input for each of its non-basis keys. Different shape names, cross-links, second-level dependencies, separate follower actions and NLA mixing are unsupported.
- Use local relative shapes, active key blocks and ordinary keyframe curves. Supported corrective drivers use MIN, MAX, SUM or AVERAGE with direct SINGLE_PROP reads of other values on the same primary Key. Driver mapping keys may remap those values nonlinearly. Scripted drivers, property fallbacks, muted channels, F-curve modifiers and absolute shapes are outside this helper's scope. Bake unsupported logic in a separate reviewed copy before export.
- `--substeps` accepts 1, 2, 4 or 8 uniform samples per frame. Use at least 2 for rapid speech or blinks. The action range must fit that grid. Add `--loop` only with matching endpoint weights. A looping body does not automatically make the face loop.
- Inspect failures in the process log. Set a nonzero Python exit code so failed checks propagate to the caller. The scripts never save a blend. Both the sidecar and the verification report require unused JSON paths. If omitted, the report path replaces the final .morph.json suffix with .verify.json.

## Play the sidecar

```python
from morph_sidecar import load, evaluate  # place scripts on the Python module path
doc = load("greeting.morph.json")
values = evaluate(doc, 0.125, "sparse")
dense_values = evaluate(doc, 0.125, "dense")
```

The reader uses only the standard library. Times are seconds relative to the face action's first frame. The dense grid and sparse key pairs use linear interpolation. Both layouts return every varying morph plus all constants, including nonzero neutral weights. Set weights by original name on the primary mesh and on the subset listed under each follower's `follows`. Driver outputs are already sampled. Recomputing a minimum, sum or corrective from its inputs discards the driver's mapping curve. Importers should never execute metadata.

Clamp one-shots at both ends. Loops use time modulo duration, excluding the repeated endpoint from playback. Keep source frame rate, body offset, clip lengths and loop choices separate. Sparse reduction defaults to at most 0.00001 weight error on the sampled grid. `--tolerance` can tighten that bound. It does not improve time sampling.

## Judge fidelity

Verification reopens the matching source, binds the intended slots, and rebuilds each selected mesh with an independent Key stripped of its action and drivers. It writes the sidecar values into those copies while preserving the pose and modifier context. It compares actual evaluated weights and world vertices using the scene's unit scale. It also checks the rebuilt sample data and bindings against the file. Use the same helper version for export and verification.

1. Both layouts must match the sampled controls, including constants, and pass the mesh limits of 0.001 mm for the primary and 0.005 mm for each follower. A by-name follower can differ slightly from its source. Each part gets its own independently measured mapping error, capped at 0.0001 weight.
2. Check the measured midpoint errors even if the sampled grid passes. Supply project limits such as `--mid-weight 0.02 --mid-mm 0.3` on verify to make those errors fail the run. The default measures and reports midpoints without a limit. Increase sampling or adjust the authored timing if a fast change falls between samples. One midpoint per interval cannot establish continuous accuracy.
3. Check outside-range samples for an actual held endpoint or wrapped pose. These compare face controls and posed copies at the corresponding source pose. Test independently advancing skeletal playback in the destination.
4. Check material response, normal and topology handling, seams and the performance in motion. The comparison uses Blender's evaluated viewport graph. It cannot prove identical results in a renderer, exported mesh or engine. Keep a separate proof of any geometry or drivers outside the named facial surfaces.

## Reproduce the portable test

```sh
python tests/morphs/run_tests.py --blender blender --work new-morph-check
```

The runner makes a tiny original mesh and a follower, then checks a one-shot with body motion, a loop, two mappings, a fractional key, a nonzero constant, both layouts, invalid bindings and overwrite protection. It needs an unused directory and no rendered images.
