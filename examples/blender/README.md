# Two characters, from references to motion

[Martim Anes](#martim-anes) · [Bento Maré](#bento-maré) · [Try the starter](#try-the-starter) · [What we learned](#what-we-learned)

For the interactive comparison, open [index.html](index.html) from the extracted repository. Keep the neighboring Martim reference folder. Select a character and an angle, then use **Wipe** to drag between the images. Arrow keys browse views. On GitHub select an image below to see the original resolution. Left and right are the character’s own sides.

These are two original fictional character studies. The left images are generated design targets. The right images and silent films come from custom Blender builds. Both studies needed character-specific modeling and code. The beta includes these comparisons and a separate reproducible rig exercise. The full production scenes, custom build scripts and working textures for the two studies stay outside the distribution.

## Martim Anes

A farmer and veteran near Lamego, northern Portugal, around 1150. Follow the old injury around his right eye, then compare the cranium, jaw angle and neck width in both profiles. The clothing and scars tell his story. They are artistic interpretations.

[Watch Martim in motion](martim/motion.mp4) · 22.4 seconds at 30 fps · [Browse all 40 references](../martim-anes/README.md) · [Read the design notes](../martim-anes/HANDOFF.md)

The film starts with facial motion, cuts to the whole character at 9.6 seconds and rotates around the head at 16 seconds. Look at how the eyelids follow the eyes and how the outline of the beard changes.

| View | Generated reference | Blender render |
|:---|:---:|:---:|
| Front | [![Front reference](../martim-anes/images/head-front.png)](../martim-anes/images/head-front.png) | [![Front render](martim/head-front.png)](martim/head-front.png) |
| Right three-quarter | [![Right three-quarter reference](../martim-anes/images/head-three-quarter-right.png)](../martim-anes/images/head-three-quarter-right.png) | [![Right three-quarter render](martim/head-three-quarter-right.png)](martim/head-three-quarter-right.png) |
| Right profile | [![Right profile reference](../martim-anes/images/head-profile-right.png)](../martim-anes/images/head-profile-right.png) | [![Right profile render](martim/head-profile-right.png)](martim/head-profile-right.png) |
| Left three-quarter | [![Left three-quarter reference](../martim-anes/images/head-three-quarter-left.png)](../martim-anes/images/head-three-quarter-left.png) | [![Left three-quarter render](martim/head-three-quarter-left.png)](martim/head-three-quarter-left.png) |
| Left profile | [![Left profile reference](../martim-anes/images/head-profile-left.png)](../martim-anes/images/head-profile-left.png) | [![Left profile render](martim/head-profile-left.png)](martim/head-profile-left.png) |
| Full body | [![Full body reference](../martim-anes/images/body-front.png)](../martim-anes/images/body-front.png) | [![Full body render](martim/body-front.png)](martim/body-front.png) |

## Bento Maré

A singer and percussionist in Salvador, Brazil. Look for the silver moustache, the high curls and the stud on his left ear. Compare the outline of the hair before judging individual curls. Inspect the garment neckline, wrists and hands in the full-body view.

[Watch Um Sinal](bento/motion.mp4) · 6 seconds at 24 fps

This trial started from a fresh design and an independent copy of the draft instructions. Camera fitting, texture projection, curl placement, tailoring, weights, eyelid corrections and performance all needed separate work. The public selection includes five face views and one standing view. The original trial reserved elevated views for independent review.

| View | Generated reference | Blender render |
|:---|:---:|:---:|
| Front | [![Front reference](bento/head-front-reference.png)](bento/head-front-reference.png) | [![Front render](bento/head-front.png)](bento/head-front.png) |
| Right three-quarter | [![Right three-quarter reference](bento/head-three-quarter-right-reference.png)](bento/head-three-quarter-right-reference.png) | [![Right three-quarter render](bento/head-three-quarter-right.png)](bento/head-three-quarter-right.png) |
| Right profile | [![Right profile reference](bento/head-profile-right-reference.png)](bento/head-profile-right-reference.png) | [![Right profile render](bento/head-profile-right.png)](bento/head-profile-right.png) |
| Left three-quarter | [![Left three-quarter reference](bento/head-three-quarter-left-reference.png)](bento/head-three-quarter-left-reference.png) | [![Left three-quarter render](bento/head-three-quarter-left.png)](bento/head-three-quarter-left.png) |
| Left profile | [![Left profile reference](bento/head-profile-left-reference.png)](bento/head-profile-left-reference.png) | [![Left profile render](bento/head-profile-left.png)](bento/head-profile-left.png) |
| Full body | [![Full body reference](bento/body-front-reference.png)](bento/body-front-reference.png) | [![Full body render](bento/body-front.png)](bento/body-front.png) |

## Try the starter

These frames show what you can reproduce directly with the [greeting exercise](../../skills/animate-character-blender/examples/greeting/README.md). The neutral actor, expression sliders, skinned clothes and playback scene are generated locally with Blender 5.3. The recipe has no reference portraits. Customize its proportions and palette, then fit it to your own views.

| Neutral · 1 | Blink · 10 | Turn and smile · 32 | Full body |
|:---:|:---:|:---:|:---:|
| ![Neutral](starter/neutral.png) | ![Blink](starter/blink.png) | ![Turn and smile](starter/smile.png) | ![Dressed starter](starter/body.png) |

## What we learned

1. **Keep an independent view.** Write down every image used for geometry, hair, texture and costume. Keep the same reserved IDs from the initial inventory through final review. A reserve used to move a hairline becomes another fitting input. Duplicate bytes under a new name still count.
2. **Check geometry and light separately.** A bright line across Bento’s eye came from a reflected light card. Check glossy reflections with one light at a time before changing the iris. Use untextured renders and silhouettes for shape. A projected portrait can look convincing from the camera that supplied it.
3. **Check contacts between frames.** A set of planted feet can still slide between checked frames. Track the same material points through support. Inspect a second sample grid across fingertips, handles, cloth and moving knees. Keep unknown intervals visible.
4. **Test the skin after import.** In Bento’s early walk, separate checks passed for a neutral FBX, skeletal animation and facial tracks. Playing the take on the actual imported body displaced an outsole by about 311 mm. The first keyed pose had affected the rest transform. The [exchange exercise](../../skills/animate-character-blender/examples/bridge/README.md#play-the-take-on-the-receiving-mesh) isolates that issue and tests the imported mesh between samples.
5. **Rerun on a different character.** An independent four-view trial exposed camera handedness, active action assignment and the difference between raw shoe vertices and the subdivided contact surface. The [human guide](../../skills/model-character-blender/references/human.md) identifies both sides. The greeting now activates a separate preview and samples the evaluated soles. A convincing head, hairline and wardrobe still need visual review and manual adjustment.

The illustrated comparisons are qualitative. The lenses, expressions, lighting and crops can differ. The [asset notice](../../skills/model-character-blender/assets/human/NOTICE.md) records the starter’s MakeHuman community data. The example artwork and films are provided for demonstration and excluded from the repository’s MIT license.
