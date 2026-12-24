# Decide what to change after a visual review

Use this when a reviewer identifies a likeness or proportion problem. Start with one observation, a comparison that could disprove it and a saved baseline. Use the same pose, light and camera for both candidates. Mark other changes in the comparison captions.

| Observation | Check before revising the mesh |
|---|---|
| Short fingers or a second thumb | Trace each digit from its own root. Compare wrist crease to middle knuckle with the sum of the three middle-finger segments. Project the ratio again with fingers comfortably open, palm facing the camera. Check webbing, fingernails and clearance. Fix curl and foreshortening before changing bone length. |
| Narrow neck or limbs | Normalize each body image to the same crown-to-floor height. Check several stations normal to the local limb axis. Compare front and rear, then section thickness in profile. Inspect the actual sleeve edge, collar and hair roots when broadening a joint. |
| An unfamiliar nose or jaw | Compare both profile outlines at the original resolution. Keep the absolute location of the tip or chin as well as the curve relative to it. Brow hair and moustache can own the silhouette above or below the nose. Fit the shared surface, using held-out marks to check whether the camera or shape moved. |
| Open mouth or eyelid | Measure true visibility from the camera through the evaluated opening. A black line can include shaded inner returns, painted shadow and actual empty space. Compare the width of each. Use a plain surface pass, side light and a view from below. Check teeth, whiskers and wet lines over the whole control range. |
| Skin looks orange, flat or shiny | Hold exposure and white balance. Sample several clean regions separately, including the flanks of the nose and both sides of a scar. Compare their lightness and hue across angles and under reversed lighting. Deepen physical relief only where the feature exists under different illumination. |
| The character looks right only in front | Render at least one low rear and one elevated side view with a material override. Check the skull, eyelids, chin, ear attachments, belt depth and backs of the cuffs. Compare the same camera before and after improvement. |

## Apply only supported changes

Keep the source geometry, correspondences and reversible deltas. For a fitted, shape-keyed surface, check whether all relative targets require the **same local offset** as the base. Preserve the original deltas unless you intend to change the expression. Shape locations, transforms and normal directions can use different coordinate systems. Validate finite positions, triangle orientation, strain, clearances, UV landmarks, bind positions and live driver outputs after a clean reopen.

Test first with isolated controls, then with combinations where surfaces meet. A rest-only change may require a named corrective morph and an explicit rule for turning it off. Confirm the exported combination at intermediate weights. Include the actual evaluated weights in a handoff if the recipient cannot reproduce the original driver.

Use the [proof gallery](proof-gallery.md) for fixed comparisons. Write one paragraph naming the measured changes, the residuals that got worse, which camera or pose was independent, and what remains a matter of visual judgment. Report a disagreement between views explicitly.
