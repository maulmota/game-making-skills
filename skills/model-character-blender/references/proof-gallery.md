# Review a character offline

Use a completed `render_proofs.py` run with `"modes": ["material", "clay"]` and a complete reference pack. A standalone inventory needs the matching pack via `--pack`. For loose pictures without a manifest, compare the rendered pairs manually and record the chosen filenames. Keep `proof_gallery.py` beside `reference_inventory.py` in `scripts/`. PNG packs need only Python's standard library. JPEG or WebP references require Pillow for the inventory check.

Create `work/pairs.json` with one entry for **every** name in `proofs.json` → `spec.views`. Use the exact inventory `id` or manifest `shot.id` for a matching reference. Mark an intentional novel angle with JSON `null`. Pair at least one view.

```json
{
  "reg_front": "head-front",
  "reg_profile_right": "head-profile-right",
  "overhead": null
}
```

From the modeling skill directory, run

```sh
python -B scripts/proof_gallery.py work/proofs/proofs.json --manifest pack/manifest.json --map work/pairs.json --model work/model.blend --out work/review.html
```

To preserve reserved reference labels, replace `--manifest pack/manifest.json` with `--inventory work/views.json --pack pack`. The helper verifies the inventory against the original pack. Omit `--model` if the blend is unavailable. The page then labels the recorded model hash as unchecked.

Choose a new HTML path outside the proof and pack folders. Incomplete pairs, differing camera records, missing textures, bad hashes and existing output cause exit code 2. Run `python -B tests/test_proof_gallery.py` to check the helper without Blender.

Open the HTML directly in a browser. Select an image to enlarge it. Check camera framing, silhouettes and fit warnings by eye. Pairings follow your map and do not establish alignment or an independent holdout. The file embeds original image bytes, including metadata, so share it only where the source images may be shared.
