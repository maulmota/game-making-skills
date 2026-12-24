# Game Making Skills

Take an original character from a written brief to paired reference views, an editable Blender model and a playable animation. Each skill lives in its own folder.

**Blender beta** · [Get started](#get-started) · [Run the human demo](#run-the-human-demo) · [Compare Martim and Bento](examples/blender/README.md)

| Skill | Start with | Result |
| --- | --- | --- |
| [Create Character Reference](skills/create-character-reference/SKILL.md) | A brief and visual style | A consistent set of image targets, source records and an offline gallery |
| [Model Character Blender](skills/model-character-blender/SKILL.md) · beta | A reference pack, drawings or photos | A workflow for fitting a mesh, materials and rig, with an optional offline [dressed human starter](skills/model-character-blender/references/human.md) |
| [Animate Character Blender](skills/animate-character-blender/SKILL.md) · beta | An editable rig | Named actions, a playable review scene and tests for expressions, contacts and FBX playback |

## From image to character

| Martim · reference | Blender | Bento · reference | Blender |
|:---:|:---:|:---:|:---:|
| ![Martim reference](examples/martim-anes/images/head-front.png) | ![Martim render](examples/blender/martim/head-front.png) | ![Bento reference](examples/blender/bento/head-front-reference.png) | ![Bento render](examples/blender/bento/head-front.png) |

[All twelve comparisons](examples/blender/README.md) · [Martim in motion](examples/blender/martim/motion.mp4) · [Bento in Um Sinal](examples/blender/bento/motion.mp4)

These studies used custom sculpting, grooming, clothing and animation. For a closer look, open `examples/blender/index.html` after downloading. Use the slider to inspect the images at matching angles. The [reproducible demo](#run-the-human-demo) below shows the simpler starting point built into the skills.

## Create Character Reference

Give [the first skill](skills/create-character-reference/SKILL.md) a description. It designs one original character, generates separate high-resolution views and collects the accepted images in an offline gallery for artists and models. Use it before building a mesh or rig.

### Martim Anes · Farmer and foot soldier

<p>
  <a href="examples/martim-anes/README.md"><img src="examples/martim-anes/images/field.png" width="49%" alt="Martim working a hillside field near Lamego in the morning"></a>
  <a href="examples/martim-anes/README.md"><img src="examples/martim-anes/images/watch.png" width="49%" alt="The same man on watch at a gate, holding a spear in the rain"></a>
</p>

**[Browse Martim’s 40-image gallery](examples/martim-anes/README.md)** · [Modeling notes](examples/martim-anes/HANDOFF.md) · [Prompts and image references](examples/martim-anes/manifest.json)

A farmer’s callused hands grip a hoe in one scene and a spear in the other. The full set includes 22 neutral head and body views, seven close-ups, three expressions, six movement studies and these two scenes.

### Edda Vale · Lighthouse keeper

<p>
  <img src="examples/edda-vale/images/head-front.png" width="24%" alt="Edda Vale, neutral portrait">
  <img src="examples/edda-vale/images/head-profile-right.png" width="24%" alt="Edda's right profile with a silver streak at her temple">
  <img src="examples/edda-vale/images/body-front.png" width="24%" alt="Standing front view in the ochre jacket">
  <img src="examples/edda-vale/images/walk-contact.png" width="24%" alt="Side view of a heel strike">
</p>

[Explore Edda’s 24-view study](examples/edda-vale/HANDOFF.md) · [Read the exact prompts](examples/edda-vale/manifest.json) · [Try a stylized creature plan](examples/rill/README.md)

## Get started

[Download the beta ZIP](https://github.com/maulmota/game-making-skills/archive/refs/heads/beta/blender-character-skills.zip) and extract it, or clone the public repository.

```sh
git clone --branch beta/blender-character-skills --single-branch https://github.com/maulmota/game-making-skills.git
cd game-making-skills
```

To skip the example images on a slow connection, use a sparse clone instead.

```sh
git clone --branch beta/blender-character-skills --single-branch --filter=blob:none --sparse https://github.com/maulmota/game-making-skills.git
cd game-making-skills
git sparse-checkout set skills
```

From the repository directory, use Python 3.10 or later. Run one command per skill you want. Install both Blender skills for the joint examples.

```sh
python install.py create-character-reference
python install.py model-character-blender
python install.py animate-character-blender
```

Each command copies the selected skill and the MIT license to `$CODEX_HOME/skills`, defaulting to `~/.codex/skills`. It refuses to overwrite a previous copy. Use `--dest PATH` for a different parent directory. To install manually, copy the complete folder for each [skill](skills) and include [LICENSE](LICENSE) inside it.

Start a fresh Codex session. Select Astra if available and use the skill name followed by your brief.

```text
$create-character-reference A strong, bald farmer and veteran foot soldier from medieval northern Portugal. Show years in the fields and old battle scars in his face. Ultra-realistic photography. Add two scenes to the full set, working the soil and standing watch.
```

```text
$create-character-reference Edda Vale, a 49-year-old lighthouse keeper with a silver streak at her right temple. Ochre work jacket, teal kerchief. Ultra-realistic photography. Prepare a modeling set for Blender CLI.
```

```text
$create-character-reference Rill, a six-legged marsh courier with a notch on the right antenna. Hand-cut watercolor paper collage. Plan the main design and two walking poses. Prompts only.
```

```text
$create-character-reference A fantasy blacksmith who repairs clock towers in a flooded capital.
```

The last example prompts you to choose ultra-realistic photography or a specific artistic style. If you only say “stylized”, the skill asks which look you have in mind. You can supply images and identify what each should guide.

## Run the human demo

With Python and Blender 5.3 you can run the [greeting example](skills/animate-character-blender/examples/greeting/README.md) directly from this checkout. Use a new output folder. Change `blender` after `--blender` to the executable path if needed. The demo works offline without image generation or additional add-ons.

```sh
python skills/animate-character-blender/examples/greeting/run_greeting.py --blender blender output/greeting
```

Open `output/greeting/play.blend` and press **Space**. You get 60 frames at 24 fps with a gaze shift, blink, turn and smile. Open `output/greeting/study/actor.blend` for the neutral version. Select **Face** for the 19 expression and proportion controls, or **Actor** for the 55-bone rig.

| Neutral · 1 | Blink · 10 | Turn and smile · 32 | Full body |
|:---:|:---:|:---:|:---:|
| ![Neutral](examples/blender/starter/neutral.png) | ![Blink](examples/blender/starter/blink.png) | ![Turn and smile](examples/blender/starter/smile.png) | ![Dressed starter](examples/blender/starter/body.png) |

For a separate interchange test, repeat the command with a fresh directory and add `--exchange`. The test reimports the character and skeletal take into Blender and compares the deformed control meshes with the native animation. Unreal Engine import and gameplay need separate verification. See [the beta checks and limitations](examples/blender/VALIDATION.md).

### Try your own references

```text
$model-character-blender Use my reference gallery and its manifest. Fit an editable neutral human in Blender 5.3, reserve a high view, and show front, profile and three-quarter comparisons. Keep a rig handoff report.
```

```text
$animate-character-blender Use the approved model and handoff report. Make a 2.5 second greeting with a glance, blink, small smile and a return to rest. Keep the original intact and save a separate playable scene. Verify the expression and the planted feet.
```

## Reference sets

| Starting point | Views | Useful for |
| --- | ---: | --- |
| Portrait | 5 | Front, both three-quarter angles and both profiles |
| Study | 7 | Testing one identity across the face, body, hand and a step |
| Modeling | 22 | Two complete 360° turns, plus six high, low and overhead views |
| Full, the default | 38 | All modeling views plus clothing, hands, footwear, expressions, foot contacts and joint movement |

Ask for a different selection when you need one. The skill adapts these human starting points to the actual character. Each image uses the approved references for the details it needs. Close-ups are generated separately so a hand or eyelid gets its own image.

After downloading, open `examples/martim-anes/index.html` or `examples/edda-vale/index.html` in a browser. Choose **Compare angles** and use the arrow keys to turn the face and body together. To compare any two views, pin one, open another and drag at a shared zoom. On GitHub, use [Martim’s illustrated gallery](examples/martim-anes/README.md) to view the originals directly.

- `HANDOFF.md` identifies the design choices and visible discrepancies.
- `manifest.json` carries ordered image references, file hashes, actual dimensions and prompts for the next tool or model.
- The optional [Blender helper](skills/create-character-reference/scripts/blender_board.py) packs the verified PNG originals into a standalone reference board. It was tested in Blender 5.3.

The selected assistant directs and reviews the work. Image generation needs a host with image creation and image reference support. Without those tools the skill returns a labeled prompt plan. The local scripts make no network calls. Keep private references and generated packs out of public commits.

The images are visual guides. A later modeling pass must reconcile differences between angles and test movement on a rig. This skill does not produce a playable mesh or measured motion data.

## Try the example in Blender

From the repository root with Blender on your path, choose a fresh output filename.

```sh
python skills/create-character-reference/scripts/reference_pack.py verify examples/edda-vale --require-modeling
blender -b --factory-startup --disable-autoexec --python-exit-code 1 -P skills/create-character-reference/scripts/blender_board.py -- examples/edda-vale/manifest.json Edda.blend
```

For Martim’s full set, replace `examples/edda-vale` with `examples/martim-anes` in both commands and save as `Martim.blend`.

In either Blender file, choose **Head angles** or **Body angles** and enter Camera View with Numpad 0. Step through frames 1–8 to turn through 360° in 45° increments. Frames 9–11 check the forms from above and below. Each camera has its original image packed as a viewport background. Return to **Character references** for the full board.

For Blender CLI, use the [frame selection example](skills/create-character-reference/references/pack-workflow.md#optional-blender-board). The manifest records signed camera targets and the exact frame order. The camera transforms are starting estimates. Fit landmarks and scale before modeling.

PNG packs work with the Python standard library. JPEG and WebP checking also needs Pillow. The [pack workflow](skills/create-character-reference/references/pack-workflow.md) covers custom views and source records. The [directing guide](skills/create-character-reference/references/directing-views.md) explains consistency checks.

## Contribute

Add each new skill under `skills/<skill-name>/` with its own `SKILL.md`. Include a short invocation, output expectations and a reproducible check. Keep large media outside the installable folder. Small runnable exercises and fixtures can travel with their skill. Use `output/` or a separate workspace for local experiments.

```sh
python -m unittest discover -s tests -v
```

To exercise gallery controls, run the following with Playwright and Chromium. Set `CHROMIUM_BIN` if needed.

```sh
python tests/check_gallery.py examples/martim-anes/index.html
python tests/check_gallery.py examples/edda-vale/index.html
python tests/check_blender_gallery.py
```

## License

The [MIT license](LICENSE) covers the skill instructions, documentation, prompt text and code. The example images and films, including generated references and Blender renders, are included for demonstration and fall outside this license. The [human starter data](skills/model-character-blender/assets/human/NOTICE.md) derive from CC0 assets. The license does not grant rights to user-supplied references or other artwork.
