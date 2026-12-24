# Pack workflow

Do this work for the user. Place each new character in its own project output directory. Keep private sources and rejected attempts outside the deliverable. The helper reads local files only. It never generates images, installs packages or sends data.

## Prepare

After the style is settled, write a UTF-8 JSON brief. Replace every example value with the actual design. Use a short name for an unnamed character. The style kind is `ultra-realistic` or `artistic`. Record the concrete direction in either case.

```json
{
  "name": "Pip",
  "description": "An adult canal courier with a broad rain cape, short boots and a small waxed pouch.",
  "style": {"kind": "artistic", "direction": "Ink outlines and flat gouache shapes in moss green and brick red."},
  "identity": ["Wide triangular cape", "Red pouch at the character's left hip", "Round face and close dark curls"],
  "generator": "OpenAI built-in image generator",
  "height_cm": null,
  "assumptions": ["Cape closure and boots are design choices."],
  "limitations": []
}
```

Use the actual generator name or state that generation is pending. If the user supplies a height or requests a chosen design height, set `height_cm` and give its origin in `height_basis`. Never estimate real-world height from pixel counts. Update the brief with checked details and limitations as work progresses. Keep the exact prompt for each earlier image.

## Plan

In these commands, replace `TOOL` with the path to this skill's `scripts/reference_pack.py`, and `PACK` with a **new folder**. Run with Python 3.10 or later. Quote paths containing spaces.

```text
python TOOL init PACK --brief brief.json --set full
python TOOL plan PACK
python TOOL prompt PACK head-front
```

| Preset | Coverage |
| --- | --- |
| `portrait` | 5 head views, front and both three-quarter and profile sides |
| `study` | 7 views, face and body front and right profile, body back, hand detail and walking contact |
| `modeling` | 22 neutral views, two 8-angle turns plus six views from above and below |
| `full` | 38 views, all 22 neutral views plus costume, hands, footwear, expressions, gait and interactions |

Edit `PACK/shots.json` to fit the brief before recording the affected views. Keep the requested scope, even when it is one shot. Each entry has a unique lowercase hyphenated `id`, a `group`, a specific `guide` and an ordered `references` list of earlier IDs. Optionally add a `framing` string to override the group camera instructions, especially for nonhuman subjects. Remove unused dependencies when trimming a set. The group choices are Source, Head, Body, Detail, Expression and Motion.

For a neutral Head or Body shot, the optional `target` object stores `azimuth_deg` from −180 to 180 and `elevation_deg` from −90 to 90. Use 0 for front, +90 for the character's right, −90 for left and 180 for back. Elevation is positive above level. These are requested angles. Use the actual references to judge alignment. A source or pose of unknown angle needs no target.

For an approved supplied portrait, record it as `head-front` with `--provided`. For another included source, prepend a Source entry and add its ID to the views that actually use it. State its role explicitly in those prompts. Keep credit and permission notes in the source description. If a source cannot travel, keep the working pack private. Describe any omitted external source and the resulting reproducibility limit in the authorized handoff.

For a plan-only request, return the output of `plan` as UTF-8 JSON, labeled as proposed prompts. No generated views or completed gallery are implied.

## Generate and record

1. Read the guide and use `prompt` as a starting point. Attach the originals from `PACK/images` in the order declared for the shot. Use the host image tool. Preserve the user's style and revise the text to suit the specific view.
2. Inspect the actual image. Retry defects with the approved sources. Accept only a reviewed result. Save the exact final prompt in a UTF-8 text file. Keep credentials, private paths and unrelated chat out of prompts and notes.
3. Record that original. The helper copies the bytes without resampling. Give one concrete observation or caveat for each view.

```text
python TOOL record PACK head-front portrait.png --prompt-file front.txt --note "Both ears visible. Use this for eye spacing."
python TOOL record PACK body-front body.png --prompt-file body.txt --note "The pouch sits on the left hip. Keep the right hand clear."
```

Instead of `--prompt-file`, use `--suggested` only when the proposed prompt was used verbatim, or `--provided "source and usage note"` for an existing image. PNG works with standard Python. JPEG and WebP need Pillow in the checking environment. Use single images, with orientation baked in. Where scripts are unavailable, preserve the same records manually and disclose which checks could not run.

A reviewed shot retains its guide and the hashes of the references it used. Use a fresh revision folder if a reviewed source changes. Reuse only unaffected views with their original records and inputs. Preserve earlier work.

## Deliver

```text
python TOOL build PACK
python TOOL verify PACK
```

For the standard biped modeling or full set, add `--require-modeling` to the verify command. This independently checks for all 22 neutral camera targets, even after edits to the plan. Substituting an action shot or a second front for a missing profile will leave a gap. A passing check confirms the metadata. Inspect every image for the actual direction and visible landmarks.

Use `--partial` on **both** commands to show an unfinished set. The output lists missing views. When the 22 modeling views are ready but other shots in a larger plan are pending, use `python TOOL verify PACK --partial --require-modeling`. Report the outstanding shots. For a completed custom selection use ordinary `verify` and name the missing coverage for the next artist. With no accepted image, deliver a plan. Rebuild after updating notes. Verify again after transfer.

- Open `index.html` locally. Use **Compare angles** to step the head and body through matching level views. With fewer than two pairs this control stays hidden. For a manual comparison, choose a group, pin a view, open a second and pan at shared zoom. Use the caption links for the original pixels. Arrow keys switch views and Escape closes comparison.
- Give the user the pack folder, the gallery and `HANDOFF.md`. Keep `brief.json`, `shots.json`, `records/` and `images/` alongside them. Review the files for anything private before sharing. Publishing is a separate user decision.
- A downstream model can read `manifest.json` schema 1. Read `status` and `missing`, then `brief` and ordered `views`. Each view has a relative `file`, pixel `width` and `height`, `sha256`, `shot` with its guide and ordered references, input hashes, a `prompt` or `source` and a review `note`. A neutral shot can also contain its `target`. The `camera_convention` and `coverage` fields give the axes, missing level directions and camera IDs in frame order for each group. Complete means all planned files are present. Image quality still needs judgment.

### Optional Blender board

When useful for a Blender handoff, run this with a complete verified PNG pack in a **fresh background process**. Replace `BOARD` with `scripts/blender_board.py` and choose a new output path outside the pack.

```text
blender -b --factory-startup --disable-autoexec --python-exit-code 1 -P BOARD -- PACK/manifest.json references.blend
```

The initial scene has named image empties grouped by purpose. Open Front Orthographic and frame all if needed. For shots with targets, select **Head angles** or **Body angles** in the scene menu. Switch to Camera View (Numpad 0), then step through the timeline. Each frame selects an orthographic camera with the matching packed image behind the mesh. Frames are viewpoints, not animation time. Camera backgrounds appear in the viewport. They are not part of a final render.

The character faces −Y, +Z is up and the right profile camera is on −X. Each scene has its own origin and a starting camera scale of two units. The head and body have independent framing. Fit the projected size and position of a candidate mesh to stable landmarks before evaluating silhouettes. Never infer real height from that starting scale. Use the renderer's transparent output and the original image file for pixel comparisons in background jobs.

A Blender Python agent can select the view by ID with no dependence on collection order. With `pack` loaded from the manifest, use the following in the opened file.

```python
import bpy

scene = bpy.data.scenes["Head angles"]
view_id = "head-profile-right"
frame = pack["coverage"]["Head"]["camera_frames"].index(view_id) + 1
scene.frame_set(frame)
assert scene.camera["reference_id"] == view_id
original = scene.camera.data.background_images[0].image
```

The helper saves to a new file and reopens it to verify packed bytes, camera directions, image assignments and switching. Only use the 22-view check when those angles fit the subject. A general pack does not require Blender.
