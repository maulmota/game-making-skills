# Dressed human starter

Use this optional base for a new adult human when a generic body is suitable. Prefer an existing rig or a supplied model when the subject requires it. It runs offline with Blender 5.3 and its bundled NumPy. The [asset notice](../assets/human/NOTICE.md) describes the CC0 inputs. No add-on installation or script auto-execution is needed.

From the modeling skill directory, choose a new output folder. With no spec you get a complete demonstration. Remove the views option to build without rendering.

```sh
blender -b --factory-startup --disable-autoexec --python-exit-code 17 -P scripts/human_starter.py -- study --views Front Quarter Profile Body High Back
blender -b --factory-startup --disable-autoexec --python-exit-code 17 study/actor.blend -P scripts/rig_handoff.py -- --capture Actor --primary Face --require-neutral --report study/bind.json
```

## Make a new identity

Copy the emitted recipe.json and adjust the measurements and palette. The file below is also sufficient. Unspecified keys keep defaults. Supply it with `--spec person.json` after the output directory. A second build needs its own new folder.

```json
{
  "height_m": 1.65,
  "frame": 0.28,
  "age": 0.65,
  "build": 0.38,
  "muscle": 0.3,
  "ChinWidth": 0.35,
  "NoseDepth": 0.25,
  "hair": "crop",
  "hair_color": "#665a4b",
  "top": "#306065"
}
```

- **Body.** Height ranges from 1.45 to 2.15 metres on the unmodified cage, excluding hair. Frame interpolates from the female to the male donor, age from younger to older adult. Build and muscle add donor deltas. All four are normalized from 0 to 1. Combined extremes may need tailoring.
- **Face.** NoseDepth, NoseWidth, MouthWidth, ChinWidth, ChinLength and FaceWidth take signed values between −1 and 1. The recipe updates the rest joints. The Plus and Minus sliders on Face are local refinements after the build. Keep only one direction active and check the eyes, teeth, brows and scalp after large edits.
- **Palette.** Use six-digit sRGB hex for skin, iris, hair_color, top, trousers, trim and shoes. Hair accepts crop, bald or cap. These are simple blocking shapes. The workwear is one weighted proxy with material zones. The oral surfaces are simplified. Covered anatomy is omitted.
- **Controls.** Actor has 55 bones including eye_l and eye_r. The left side of the body faces +X. The actor looks along −Y. Select Face for BlinkLeft, BlinkRight, BrowLeft, BrowRight, Smile, Pucker and JawOpen. Brows has matching follower keys. JawOpen moves the mouth through shape keys. Inspect full closure and mouth contact on each build. No script needs to run in the saved scene.

## From base to likeness

Start with a front, three-quarter and profile. Set real or assumed height. Compare chin, cranium, ear and eye lines before narrowing a nose or shifting the mouth. The six starter cameras have approximate framing. Use [camera registration](registration.md) to compare references from different lenses. Keep at least one independent view when the pack permits it. Finish with custom sculpting, expression corrections, fitted clothing, grooming and a material pass. The starter supplies a rigged blockout rather than a photo reconstruction.

To compare an independent build against a prior capture, use `--check study/bind.json --rebuild --report second/rebuilt.json` on its saved file. Only edge enumeration may differ. A changed face order, vertex, weight, morph or rest joint fails the comparison. For animation handoffs use ordinary `--check` without either neutral option. See [rig handoff](rig-handoff.md).
