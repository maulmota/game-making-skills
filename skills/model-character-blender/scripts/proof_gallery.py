"""Build one offline reference, material and clay proof gallery."""
import argparse
from base64 import b64encode
from hashlib import sha256 as digest
from html import escape
import json
import math
from pathlib import Path, PureWindowsPath
import re
import shutil
import struct
import sys
import tempfile
import zlib

from reference_inventory import fail_unless as need, inventory, png_size, sha256


def unique(items):
    result = dict(items)
    need(len(result) == len(items), "Duplicate JSON key")
    return result


def read(path, sources):
    data = path.read_bytes()
    sources[path] = digest(data).hexdigest()
    obj = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique)
    need(isinstance(obj, dict), f"Expected an object in {path.name}")
    # Reject NaN, Infinity and numbers outside the finite JSON range.
    json.dumps(obj, allow_nan=False)
    return obj


def inside(root, name):
    need(isinstance(name, str) and not PureWindowsPath(name).anchor
         and not re.search(r'[\x00-\x1f\\:*?"<>|]', name)
         and all(p and not p.endswith((".", " "))
                 and not re.fullmatch(r"(?i:CON|AUX|PRN|NUL|COM[1-9]|LPT[1-9])", p.split(".")[0].strip())
                 for p in name.split("/")), "Invalid relative image path")
    path = (root / name).resolve(strict=True)
    need(root in path.parents and path.is_file(), "Image outside its source folder")
    return path


def references(opt, sources):
    saved = None
    if opt.inventory:
        need(opt.pack, "Supply --pack with --inventory")
        saved = read(opt.inventory, sources)
        manifest = inside(opt.pack.resolve(strict=True), "manifest.json")
    else:
        need(not opt.pack, "Use --pack only with --inventory")
        manifest = opt.manifest
    pack = read(manifest, sources)
    root = manifest.resolve(strict=True).parent
    need(pack["status"] == "complete" and not pack.get("missing"), "Incomplete reference pack")
    if saved is not None:
        need(saved["source_sha256"] == sources[manifest], "Inventory source hash differs")
    for row in pack["views"]:
        inside(root, row["file"])
    reserve = {r["id"] for r in saved["views"] if r["role"] == "reserve"} if saved is not None else set()
    verified = inventory(manifest, reserve)
    need(verified["source_sha256"] == sources[manifest], "Manifest changed during inspection")
    if saved is not None:
        for key in ("schema", "views", "view_count", "unique_sources", "missing", "brief", "camera_convention"):
            need(saved[key] == verified[key], f"Inventory {key} differs from pack")
    by_id = {}
    for row in verified["views"]:
        path = inside(root, row["file"])
        sources[path] = row["sha256"]
        by_id[row["id"]] = (row, path)
    return by_id, sources[manifest]


def pairs(proof, mapping):
    spec = proof["spec"]
    need(proof["schema"] == "render-proofs-evidence/1" and spec["schema"] == "render-proofs/1",
         "Expected render_proofs.py evidence")
    need(proof["missing_images_allowed"] == [], "Material pass has missing images")
    need(isinstance(proof["notes"], list) and all(isinstance(note, str) for note in proof["notes"]),
         "Invalid run notes")
    need(isinstance(spec.get("modes"), list) and sorted(spec["modes"]) == ["clay", "material"],
         "Render both clay and material")
    need(type(proof["frame"]) in (float, int) and proof["frame"] == spec.get("frame", proof["frame"])
         and type(proof["source_bytes"]) is int and proof["source_bytes"] > 0
         and re.fullmatch("[0-9a-f]{64}", proof["source_sha256"]), "Invalid source record")
    views = spec["views"]
    names = [v["name"] for v in views]
    need(names and all(re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,47}", n) for n in names)
         and len(set(n.lower() for n in names)) == len(names), "Invalid or duplicate view name")
    need(set(mapping) == set(names), "Map every declared view once. Use null for a novel angle")
    need(any(v is not None for v in mapping.values()), "Pair at least one reference")
    rows = proof["renders"]
    table = {(r["view"], r["mode"]): r for r in rows}
    need(len(rows) == len(table) == 2 * len(views) and
         set(table) == {(n, m) for n in names for m in spec["modes"]}, "Incomplete or duplicate proof pair")
    percent = proof["render"]["percent"]
    need(type(percent) is int and percent == int(spec.get("percent", 100)) and 1 <= percent <= 100,
         "Invalid render percentage")
    for view in views:
        name = view["name"]
        kind, = [k for k in ("orbit", "look_at", "camera") if k in view]
        material, clay = table[name, "material"], table[name, "clay"]
        cam = material["camera"]
        matrix = cam["matrix_world"]
        need(cam == clay["camera"] and cam["temporary"] is (kind != "camera")
             and len(matrix) == 4 and matrix[-1] == [0, 0, 0, 1]
             and all(len(r) == 4 and all(type(x) in (int, float) for x in r) for r in matrix)
             and type(cam["lens_mm"]) in (float, int) and cam["lens_mm"] > 0, f"{name} camera mismatch")
        if kind == "camera":
            need(cam["object"] == view["camera"], f"{name} wrong camera")
        else:
            need(cam["type"] == "PERSP" and math.isclose(cam["lens_mm"], view.get("focal_mm", 50),
                                                         rel_tol=1e-6), f"{name} wrong lens")
            pose = view[kind]
            recipe = cam["spec"]
            target = pose.get("target", "bounds")
            if target == "bounds":
                need(recipe["target"] == target, f"{name} wrong target")
            else:
                need(len(target) == 3 and math.dist(recipe["target"], target) <= 1e-6 * max(1, math.hypot(*target)),
                     f"{name} wrong target")
            if kind == "orbit":
                need(all(recipe[k] == pose[k] for k in ("azimuth_deg", "elevation_deg"))
                     and recipe["distance"] == pose.get("distance", "fit")
                     and recipe["margin"] == pose.get("margin", .1),
                     f"{name} wrong orbit")
            else:
                distance = math.dist(recipe["location"], pose["location"])
                need(distance <= 1e-6 * max(1, math.hypot(*pose["location"])), f"{name} wrong viewpoint")
        if "size" in view:
            size, origin = view["size"], "view"
        elif kind == "camera":
            size, origin = cam["registration"]["registration_resolution"], "registration_resolution"
        else:
            size, origin = spec.get("size", [192, 256]), "spec"
        need(all(type(v) is int and 16 <= v <= 8192 for v in size), f"{name} invalid resolution")
        w, h = (v * percent // 100 for v in size)
        for row in (material, clay):
            mode = row["mode"]
            light = spec.get("lighting", "studio")
            if isinstance(light, dict):
                light = light.get(mode, "studio")
            hair = "hidden" if mode == "clay" and spec.get("clay_hair", "hide") == "hide" else "as saved"
            need(row["kind"] == kind and row["withheld"] is view.get("withheld", False)
                 and row["lighting"] == light and light in ("studio", "scene")
                 and row["hair"] == ("none" if material["hair"] == "none" else hair)
                 and row["file"] == f"{name}.{mode}.png" and row["size_from"] == origin
                 and row["size_px"] == [w, h], f"{name} inconsistent {mode} record")
            need(row["bbox_px"] and all(type(v) is int for v in row["bbox_px"]), f"{name} empty {mode} render")
            l, t, r, b = row["bbox_px"]
            need(0 <= l < r <= w and 0 <= t < b <= h
                 and type(row["coverage"]) in (int, float)
                 and 0 < row["coverage"] <= (r - l) * (b - t) / (w * h) + .0000005
                 and row["touches_edge"] is (l == 0 or t == 0 or r == w or b == h),
                 f"{name} empty or inconsistent {mode} frame")
        yield name, cam, material, clay


HEAD = """<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Character proof gallery</title>
<style>
*{box-sizing:border-box}body{margin:auto;max-width:1580px;padding:3vh 3vw 10vh;color:#192826;background:#f7f6f1;
font:16px/1.5 system-ui,sans-serif;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
h1{font:normal clamp(2rem,4vw,3.7rem)/1.06 Georgia,serif;letter-spacing:-.04em;margin:0 0 .3em}
h2{display:inline;font-size:1.35rem}small,summary,code{font-size:.85rem}small{color:#455b54}
a,summary{color:#146452;cursor:pointer}a{text-underline-offset:.18em}summary{width:fit-content}
nav{display:flex;gap:.45em;flex-wrap:wrap;margin-top:1em}nav a{padding:.36em .8em;background:#e4ece5;border-radius:5px;text-decoration:none}
nav a:hover,nav a:focus-visible{background:#146452;color:white}
section{margin-top:2rem;padding-top:1.2rem;border-top:1px solid #a8b2aa}
em{font-style:normal;color:#93431c;margin-left:.7em;font-size:.89rem}p{margin:.3rem 0}
.strip{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:1em;margin:.9rem 0}
figure{margin:0;min-width:0}figcaption{display:flex;justify-content:space-between;gap:.65em;align-items:baseline;margin-bottom:.4em}
img{display:block;width:100%;height:clamp(250px,38vw,65vh);background:#acafad;object-fit:contain;border-radius:4px}
#dark:checked~main img{background:#323638}#dark{margin:.6em .5em 0 0;accent-color:#146452}label{font-size:.88em;cursor:pointer}
.zoom{cursor:zoom-in}.back{display:none}figure:target{position:fixed;inset:0;z-index:2;background:#f7f6f1;padding:12px;overflow:auto}
figure:target img{height:calc(100vh - 84px)}figure:target .back{display:block}figure:target .zoom{pointer-events:none}
.novel{grid-template-columns:repeat(2,minmax(0,1fr))}.absent{color:#695331}
@media(max-width:760px){.strip{grid-template-columns:1fr}img{height:min(100vw,60vh)}}
@media print{nav,.back,input,label{display:none}section{break-inside:avoid}.strip{grid-template-columns:repeat(3,1fr)}img{height:30vh}}
</style><body id="top">
<header><h1>Character proof gallery</h1>"""


def figure(n, slot, title, path, row, note):
    src = f"v{n}-{slot}"
    with path.open("rb") as stream:
        head = stream.read(32)
        mime = "png" if head.startswith(b"\x89PNG") else "jpeg" if head.startswith(b"\xff\xd8") else "webp"
        need(mime != "webp" or (head[:4] == b"RIFF" and head[8:12] == b"WEBP"), "Unexpected image type")
        if slot == "ref":
            w, h = row["width"], row["height"]
        else:
            w, h = row["size_px"]
            need(mime == "png" and head[24:26] == b"\x08\x06" and png_size(path) == (w, h),
                 f"{slot} expected a complete RGBA render at the recorded size")
        yield (f'<figure id="{src}"><figcaption><strong>{title}</strong>'
               f'<small>{w} × {h}</small><a class="back" href="#v{n}">Back to comparison</a></figcaption>'
               f'<a class="zoom" href="#{src}"><img alt="{title} for view {n}" loading="lazy" '
               f'src="data:image/{mime};base64,')
        stream.seek(0)
        actual = digest()
        for chunk in iter(lambda: stream.read(3 * 65536), b""):
            actual.update(chunk)
            yield b64encode(chunk).decode("ascii")
        need(actual.hexdigest() == row["sha256"], f"SHA-256 mismatch in {title} for view {n}")
        yield f'"></a><small>{escape(note)}</small></figure>'


def page(proof, views, mapping, refs, root, sources, hashes):
    yield HEAD
    count = sum(v is not None for v in mapping.values())
    yield (f'<p>{count} paired · {len(views)-count} novel · Frame {proof["frame"]:g} · '
           f'{proof["render"]["percent"]}% render scale</p>'
           '<small>Pairings follow your map. Check the framing by eye. Select any image to enlarge it.</small>')
    yield '<details><summary>Source hashes and run notes</summary>'
    for title, sha in hashes.items():
        yield f'<p>{title} <code>{sha}</code></p>'
    for note in proof["notes"]:
        yield f'<p>{escape(note)}</p>'
    yield '</details><nav aria-label="Proof views">'
    for n, (name, *_) in enumerate(views, 1):
        yield f'<a href="#v{n}">{n:02} {escape(name)}</a>'
    yield '</nav></header><input id="dark" type="checkbox"><label for="dark">Dark background for transparency</label><main>'
    for n, (name, cam, material, clay) in enumerate(views, 1):
        linked = mapping[name]
        withheld = "Withheld in render spec" if material["withheld"] else ""
        kind = {"camera": "Saved camera", "orbit": "Orbit", "look_at": "Look at target"}[material["kind"]]
        yield (f'<section id="v{n}"><h2>{n:02} · {escape(name)}</h2><em>{withheld}</em>'
               f'<p><small>{kind} · {escape(cam["type"])} · {cam["lens_mm"]:.1f} mm')
        if "measured_azimuth_deg" in cam:
            yield ' · From bounds center'
        for key, label in (("measured_azimuth_deg", "azimuth"), ("measured_elevation_deg", "elevation")):
            if key in cam:
                yield f' {round(cam[key], 1) or 0:.1f}° {label}'
        reg = cam.get("registration", {})
        if "registration_median_fit_px" in reg:
            yield f' · Median fit {reg["registration_median_fit_px"]:.2f} px'
        if reg.get("registration_flags", "none") != "none":
            yield f'<em>Fit flags · {escape(reg["registration_flags"])}</em>'
        yield '</small></p>'
        checksums = {}
        if linked is None:
            yield '<small class="absent">Novel angle · No reference assigned</small><div class="strip novel">'
        else:
            ref, path = refs[linked]
            checksums["Reference"] = ref["sha256"]
            note = f'{linked} · {ref["role"].replace("_", " ")}'
            target = ref["intended_view"]
            if target:
                note += f' · Requested {target["azimuth_deg"]:g}° azimuth, {target["elevation_deg"]:g}° elevation'
            w, h = material["size_px"]
            if abs(w*ref["height"] - h*ref["width"]) > max(ref["width"], ref["height"]):
                yield '<em>Reference and render aspect ratios differ</em>'
            yield '<div class="strip">'
            yield from figure(n, "ref", "Reference", path, ref, note)
        for row, title in ((material, "Full color"), (clay, "Clay")):
            path = inside(root, row["file"])
            checksums[title] = sources[path] = row["sha256"]
            hair = "no hair" if row["hair"] == "none" else "hair " + row["hair"]
            note = f'{row["lighting"]} light · {hair} · {row["coverage"]:.1%} coverage'
            if row["touches_edge"]:
                note += " · touches edge"
            yield from figure(n, row["mode"], title, path, row, note)
        yield '</div><details><summary>Image hashes</summary>'
        for title, sha in checksums.items():
            yield f'<p>{title} <code>{sha}</code></p>'
        yield '</details></section>'
    yield '</main><p><a href="#top">Back to views</a></p></body></html>'


def build(opt):
    out = opt.out
    need(out.suffix.lower() == ".html" and ":" not in out.name and not out.exists() and not out.is_symlink(),
         "Choose a new .html output file")
    sources = {}
    proof = read(opt.proofs, sources)
    mapping = read(opt.mapping, sources)
    views = list(pairs(proof, mapping))
    refs, manifest_hash = references(opt, sources)
    need(all(v is None or isinstance(v, str) and v in refs for v in mapping.values()), "Unknown reference id")
    root = opt.proofs.resolve().parent
    pack = opt.pack.resolve() if opt.pack else opt.manifest.resolve().parent
    need(not {root, pack}.intersection(out.resolve().parents), "Write outside the proof and reference folders")
    hashes = {"Proofs": sources[opt.proofs], "Mapping": sources[opt.mapping], "Manifest": manifest_hash}
    if opt.inventory:
        hashes["Inventory"] = sources[opt.inventory]
    if opt.model:
        need(opt.model.stat().st_size == proof["source_bytes"], "Source model size differs")
        sources[opt.model] = proof["source_sha256"]
    hashes["Model checked" if opt.model else "Model as recorded only"] = proof["source_sha256"]
    # Stage the page before creating the destination. Recheck all input files,
    # including images outside the map. Exclusive creation also covers races.
    with tempfile.TemporaryFile() as tmp:
        for text in page(proof, views, mapping, refs, root, sources, hashes):
            tmp.write(text.encode("utf-8"))
        for path, sha in sources.items():
            need(sha256(path) == sha, f"Source hash differs for {path.name}")
        tmp.seek(0)
        out.parent.mkdir(exist_ok=True, parents=True)
        file = out.open("xb")
        try:
            with file:
                shutil.copyfileobj(tmp, file)
        except BaseException:
            out.unlink(missing_ok=True)
            raise
    return len(views)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("proofs", type=Path, help="The completed proofs.json")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--manifest", type=Path, help="Original complete manifest.json")
    src.add_argument("--inventory", type=Path, help="Verified reference_inventory.py output")
    p.add_argument("--pack", type=Path, help="Original pack directory for --inventory")
    p.add_argument("--map", dest="mapping", type=Path, required=True, help="Proof view to reference ID or null")
    p.add_argument("--model", type=Path, help="Also verify the source .blend against proofs.json")
    p.add_argument("--out", type=Path, required=True, help="New .html file outside both input folders")
    opt = p.parse_args(argv)
    try:
        print(f"Gallery ready with {build(opt)} views")
        return 0
    except (ValueError, OSError, KeyError, TypeError, AttributeError, OverflowError, RuntimeError,
            struct.error, zlib.error) as exc:
        print(f"Gallery refused. {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
