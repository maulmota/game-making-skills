# Silhouette agreement (trial utility)

`silhouette_agreement.py` compares the outer outline of a figure in a **reference image** with a **render from a matched camera**. For every image row it measures where the left and right outline sit in both images and reports the signed difference in pixels and in normalized units. It summarizes the result by declared vertical regions, equal sub-bands and named anatomical rows. Rows whose edge cannot be read reliably are flagged, and rows where the outline meets the frame or a declared measuring area are excluded.

It only analyzes images. It does not edit, composite or generate images, and it never launches Blender. It runs offline on a normal CPU with Python 3 (tested on 3.10), NumPy and OpenCV (`opencv-python` or `opencv-python-headless`). One comparison takes about 5–10 s at 1–1.5 megapixels, most of it spent on the optional alignment.

| File | Role |
| --- | --- |
| `silhouette_agreement.py` | CLI and library. Writes `result.json`, `rows.csv`, `report.txt` and `plot.svg`. |
| `tests/test_silhouette.py` | Synthetic tests with known answers, including sign checks. No external images. |

## Commands

Run from `scripts/silhouette`. Supply the original full-resolution reference and an uncropped render with the same aspect ratio.

```sh
python silhouette_agreement.py --reference REF.png --render RENDER.png --out out/front \
    --view front --region whole:0:1 --region head:0:0.15 --row shoulder:0.2 --row knee:0.78

# Cropped portrait: regions in image fractions; the shoulders run out of frame and are censored.
python silhouette_agreement.py --reference REF_PROFILE.png --render RENDER_PROFILE.png --out out/profile \
    --view profile-right --units image --region head:0:0.8 --row nose-tip:0.47 --align scale-translate

python -m unittest discover -s tests -v
```

Use a new output folder for each comparison. Existing outputs are refused unless `--overwrite` is given. The exit code is 0 on success and 2 for unusable input, such as a different aspect ratio, an empty mask or a malformed option. Every run records its own command line, the input SHA-256 hashes and the library versions in `result.json`.

## Inputs

- **A pair.** `--reference` defines the measurement frame. `--render` must have the same aspect ratio (within 0.5%). It is resampled to the reference resolution, so all pixel values are **reference pixels**. If the cameras are not matched, crop or pad explicitly before running. The tool will not guess a frame mapping.
- **Background.** With `--background auto` (the default), an image with any transparency uses its alpha channel. Otherwise a plain background is assumed. Use `alpha` or `plain` to force a mode.
- **Plain backgrounds.** The background colour is tracked down both image sides, so a studio sweep that brightens or darkens towards the floor is followed. A smooth surface is then interpolated from confident background pixels, which absorbs vignettes and soft halos. A pixel is figure when its colour distance from the background exceeds `max(--min-tol, --tol-k × background noise)`. Near the outline, coverage is estimated to sub-pixel precision from the unblurred colour relative to the local figure contrast.
- **Shadows and cards.** Pixels that are a darker, neutral version of the background (`--shadow-min` ≤ brightness ratio < 1, with little colour change) are read as shadow, not figure. Only the largest connected part is kept, so separate cards, props and debris are excluded and listed under `parts_dropped`. Use `--keep-parts 0.2` to keep detached parts of at least 20% of the largest. A card or shadow that **overlaps** the figure cannot be separated automatically: supply masks.
- **Explicit masks.** `--reference-mask` and `--render-mask` take precedence over background detection (white or opaque = figure, any resolution with the image's aspect ratio). Use them for a busy background, for a costume that matches the backdrop and for a declared outline that should be measured instead of the full silhouette, such as a skull without a beard.
- **Measuring area.** `--roi X0,Y0,X1,Y1` (image fractions) or `--roi-mask` (white = use, reference frame) limits the comparison. An outline that meets the image frame or the measuring area is **censored**: it is reported but never measured.
- **Regions and rows.** `--region NAME:TOP:BOTTOM` (repeatable) and `--row NAME:POS` (repeatable) use `--units`:
  - `figure` (default): 0 at the top of the reference silhouette and 1 at its bottom. This is crown to sole for a full figure.
  - `image`: fractions of the image height. Use this for crops, where the visible figure extent depends on the frame.
  - `px`: reference rows.

  Without a region, the whole figure is used. A named row is the median over ±`--row-band` rows. Choose rows from the reference, such as chin, shoulder, waist, hem, knee and ankle, and record why.
- **View.** `--view front|back|profile-right|profile-left|other` labels which anatomical side each image side shows. A front view's image-left outline is the subject's right. A right profile faces image right. Labels never change the measurement.

## Signs, units and flags

- `left_px = reference_left − render_left` and `right_px = render_right − reference_right`. **Positive means the render lies outside the reference outline** on that side; negative means it lies inside.
- `width_px = left_px + right_px`. `shift_px` is the horizontal movement of the render's row centre (+ = toward image right).
- Equal signs on both sides mean a width (scale) difference. Opposite signs of equal size mean a sideways shift. A residual confined to a few bands is a local shape difference.
- Normalized values divide by the length unit: the reference silhouette height inside `--norm-region` (default: the first region). `--physical-length 1.75 --physical-unit m` records the physical size of that unit, so `norm × length` estimates a physical difference. This assumes an orthographic-like view at the figure's depth.
- Edges are measured with sub-pixel precision. Pixel *k* spans [*k*, *k*+1], and *y* is the row index from the top.
- **Ambiguity.** Each edge is located again with a strict (1.6×) and a loose (0.6×) threshold. The loose threshold also counts shadow-like pixels. The distance between the two positions, measured in **the source image's own pixels**, is the edge ambiguity. Above `--ambiguous-px` (default 4), the row side is flagged `ambiguous`. This flags grey hair or a beard against a grey backdrop, soft contact shadows, a fading rim light and an alpha fringe. Summaries are given over clear rows (`residual`) and over all measured rows (`residual_incl_ambiguous`), together with the median ambiguity.
- Row flags are `clear`, `ambiguous`, `censored` (frame or measuring area) and `missing` (figure present in only one image). `rows_part_count_differs` counts rows where the number of separate figure runs differs, for example when an arm gap is open in only one image.

## Alignment

Without `--align`, the comparison trusts the matched cameras. `--align translate` or `--align scale-translate` (isotropic scale, no rotation) fits the render to the reference outline inside `--align-region`. It uses a truncated symmetric chamfer distance over uncensored outline points, a coarse grid within ±`--align-range` of the length unit and a pattern-search refinement. The **unaligned result is always kept**. The aligned measurements are added under `aligned`, with:

- `scale`, `tx_px`, `ty_px`, the pivot and `matrix_render_to_reference` (2×3, reference pixels);
- `uncertainty`: the standard deviation over `--bootstrap` block-bootstrap refits of the outline points. This covers sampling of the outline, but not segmentation bias or a pose difference.
- the RMS outline distance before and after alignment.

A large fitted scale or translation usually means the camera, the lens or the framing differs. Fix the camera before reading shape residuals. The fitted transform absorbs a real global size difference along with a framing error: compare unaligned and aligned results and decide which one the modelling question needs.

## Outputs

- `report.txt`: a readable summary per region, with band tables, named rows, extents (crown and sole, + = render extends further), the alignment and warnings.
- `result.json` (`silhouette-agreement/1`): all numbers, segmentation details per image, the command, hashes and versions.
- `rows.csv`: one line per measured row, with edges, residuals, ambiguity and flags, plus aligned columns when requested.
- `plot.svg`: outlines (reference dark, render orange, aligned render dashed blue) beside the signed left and right residuals along the same rows. Grey bands mark ambiguous rows, and regions and named rows are labelled.

## Limits

- It compares outer row extents only. Interior gaps, holes, overlapping limbs and concavities hidden behind a wider part of the same row are not measured. `rows_part_count_differs` only hints at them.
- Agreement in one view does not prove volume. Use several matched views and at least one view not used for fitting.
- Pose, lens and costume differences appear as outline residuals. The tool cannot separate a modelling error from a reference that is wrong or invented, such as a generated image.
- Segmentation is not semantic. Hair, beard, cloth and props count as figure. Neutral dark garments close to the background value can be read as shadow when their brightness ratio is above `--shadow-min`. Inspect flags and use masks when in doubt.
- Background detection assumes a plain backdrop that is visible along both image sides. A busy background or a figure that fills both sides needs masks.
- Alignment has no rotation or perspective, and its range is limited to `--align-range`.
- Results depend on thresholds. Keep the recorded command with any conclusion.
