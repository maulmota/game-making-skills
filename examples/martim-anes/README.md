# Martim Anes

A farmer near Lamego, northern Portugal, around 1150. At 52, Martim still works the fields. The old cut around his right eye is the first clue that he has also fought on foot.

| On the farm | On watch |
| :---: | :---: |
| [![Martim leaning over a wooden hoe handle at sunrise](images/field.png)](images/field.png) | [![Martim with a spear, cloak and wooden shield at a gate in the rain](images/watch.png)](images/watch.png) |

[Head and body](#head-and-body) · [Expressions](#expressions) · [Hands and clothing](#hands-and-clothing) · [Movement](#movement) · [Blender](#blender)

Select any image to open its original PNG. For side-by-side zoom and synchronized turns, [download the repository](https://github.com/maulmota/game-making-skills/archive/refs/heads/main.zip), extract it and open `examples/martim-anes/index.html` in a browser. Choose **Compare angles** and use the arrow keys.

## Head and body

The first two views established Martim’s face and build. Read each column as a pair. Left and right always refer to his own body. In the front view, his scar is on the viewer’s left and his purse is on the viewer’s right.

| Front | Right three-quarter | Right profile | Right rear |
| :---: | :---: | :---: | :---: |
| [![Head seen from the front](images/head-front.png)](images/head-front.png) | [![Head seen from the right three-quarter](images/head-three-quarter-right.png)](images/head-three-quarter-right.png) | [![Head seen from the right profile](images/head-profile-right.png)](images/head-profile-right.png) | [![Head seen from the right rear](images/head-rear-right.png)](images/head-rear-right.png) |
| [![Full body seen from the front](images/body-front.png)](images/body-front.png) | [![Full body seen from the right three-quarter](images/body-three-quarter-right.png)](images/body-three-quarter-right.png) | [![Full body seen from the right profile](images/body-profile-right.png)](images/body-profile-right.png) | [![Full body seen from the right rear](images/body-rear-right.png)](images/body-rear-right.png) |

| Back | Left rear | Left profile | Left three-quarter |
| :---: | :---: | :---: | :---: |
| [![Head seen from the back](images/head-back.png)](images/head-back.png) | [![Head seen from the left rear](images/head-rear-left.png)](images/head-rear-left.png) | [![Head seen from the left profile](images/head-profile-left.png)](images/head-profile-left.png) | [![Head seen from the left three-quarter](images/head-three-quarter-left.png)](images/head-three-quarter-left.png) |
| [![Full body seen from the back](images/body-back.png)](images/body-back.png) | [![Full body seen from the left rear](images/body-rear-left.png)](images/body-rear-left.png) | [![Full body seen from the left profile](images/body-profile-left.png)](images/body-profile-left.png) | [![Full body seen from the left three-quarter](images/body-three-quarter-left.png)](images/body-three-quarter-left.png) |

### Above and below

Use these to check the brow, jaw, shoulder slope and fall of the tunic. The last column shows the crown of his head and the back of his shoulders from above.

| High front | Low front | Crown and back |
| :---: | :---: | :---: |
| [![Head from above the brow](images/head-high.png)](images/head-high.png) | [![Nostrils, beard and throat seen from below](images/head-low.png)](images/head-low.png) | [![Overhead skull outline with the nose at the bottom](images/head-crown.png)](images/head-crown.png) |
| [![Shoulders and shoe tops from above](images/body-high.png)](images/body-high.png) | [![Sleeve openings and hem from below](images/body-low.png)](images/body-low.png) | [![Shoulders and rear belt from above](images/body-back-high.png)](images/body-back-high.png) |

## Expressions

Compare the eyelids, cheek planes and beard with the [neutral portrait](images/head-front.png). Watch how the right cheek lifts the scar as he smiles.

| Blink | Open vowel | Smile |
| :---: | :---: | :---: |
| [![Both lids gently closed](images/blink.png)](images/blink.png) | [![Lower jaw and beard descending as he voices an ah](images/jaw-open.png)](images/jaw-open.png) | [![Crow’s feet and lifted cheeks in a closed-mouth smile](images/smile.png)](images/smile.png) |

## Hands and clothing

The same right hand opens, turns and closes on a shaft. The close views show where the fingers meet the wood and how the thumb presses against the grip. Take the sleeve length from the standing figure.

| Back of hand | Palm | Grip |
| :---: | :---: | :---: |
| [![Right hand, nails and knuckles](images/hand-back.png)](images/hand-back.png) | [![Calluses at the base of the fingers and thumb](images/hand-palm.png)](images/hand-palm.png) | [![Right fingers and thumb closing on a wooden handle](images/grip.png)](images/grip.png) |

| Collar | Belt and purse |
| :---: | :---: |
| [![Wool slit neckline over pale linen](images/collar.png)](images/collar.png) | [![Narrow belt, round buckle and suspended drawstring purse](images/waist.png)](images/waist.png) |

| Shoe profile | Sole |
| :---: | :---: |
| [![Right ankle shoe, tie and flat leather sole](images/foot-side.png)](images/foot-side.png) | [![Sole seen from underneath with wear at toe and heel](images/foot-sole.png)](images/foot-sole.png) |

## Movement

Read the shoulders against the hips. The tunic pulls diagonally during the reach and gathers between the knees in the squat.

| Rest | Reach | Squat |
| :---: | :---: | :---: |
| [![At rest with one foot turned out](images/idle.png)](images/idle.png) | [![Right hand raised with the opposite leg supporting him](images/reach.png)](images/reach.png) | [![Deep squat with both heels down](images/crouch.png)](images/crouch.png) |

| Right heel contact | Passing step | Left heel contact |
| :---: | :---: | :---: |
| [![Right arm behind as the near heel lands](images/walk-contact.png)](images/walk-contact.png) | [![Weight on the right leg, left shoe clear of the ground](images/walk-passing.png)](images/walk-passing.png) | [![Near arm forward and near heel lifted](images/walk-opposite.png)](images/walk-opposite.png) |

These three poses show weight transfer. Set the stride and timing on a rig, then check the feet for sliding and the knees for cloth intersections.

## Blender

[Compare these references with six Blender renders](../blender/README.md#martim-anes) · [Watch Martim in motion](../blender/martim/motion.mp4)

To build the reference board from a clone, run these commands at the repository root with Python 3.10+ and Blender on your path. Use a fresh output filename.

```sh
python skills/create-character-reference/scripts/reference_pack.py verify examples/martim-anes --require-modeling
blender -b --factory-startup --disable-autoexec --python-exit-code 1 -P skills/create-character-reference/scripts/blender_board.py -- examples/martim-anes/manifest.json Martim.blend
```

Open **Head angles** or **Body angles** and enter Camera View with Numpad 0. Frames 1–8 turn in 45° steps. Frames 9–11 show the additional elevations. **Character references** holds the complete board. The cameras are approximate guides for sculpting. Choose a height and fit the landmarks before building geometry.

Martim is fictional. The 40 original AI-generated studies comprise 34 vertical PNGs at 1086 × 1448 and six horizontal PNGs at 1536 × 1024. The repository’s MIT license covers text and code. The pictures are demonstration artwork outside that license.

[Artist handoff](HANDOFF.md) · [Historical context](HISTORY.md) · [Design brief](brief.json) · [Shot list](shots.json) · [Prompts, image inputs and hashes](manifest.json)
