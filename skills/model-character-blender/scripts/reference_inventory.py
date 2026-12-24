"""Read-only preflight for schema 1 Create Character Reference packs."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import math
import zlib
import sys


def fail_unless(ok, why):
    if not ok:
        raise ValueError(why)


def png_size(path):
    # Check complete chunks, CRC and an actual image data stream without Pillow.
    seen_header = palette = data_started = False
    expected = actual = 0
    decoder = zlib.decompressobj()
    with path.open("rb") as f:
        fail_unless(f.read(8) == b"\x89PNG\r\n\x1a\n", "Invalid PNG signature")
        while True:
            length, tag = struct.unpack(">I4s", f.read(8))
            fail_unless(length <= 1 << 28, "Oversize PNG chunk")
            data = f.read(length)
            fail_unless(len(data) == length, "Incomplete PNG")
            crc, = struct.unpack(">I", f.read(4))
            fail_unless(zlib.crc32(data, zlib.crc32(tag)) == crc, "PNG CRC mismatch")
            if not seen_header:
                fail_unless(tag == b"IHDR" and length == 13, "Invalid header")
                w,h,bits,mode,comp,filt,interlace = struct.unpack(">IIBBBBB",data)
                depth = {0:(1,2,4,8,16),2:(8,16),3:(1,2,4,8),4:(8,16),6:(8,16)}
                fail_unless(w*h > 0 and bits in depth.get(mode, ()) and comp == filt == 0
                            and interlace in (0,1), "Invalid PNG metadata")
                channels = {0:1,2:3,3:1,4:2,6:4}[mode]
                passes = [(0,0,1,1)] if not interlace else [
                    (0,0,8,8),(4,0,8,8),(0,4,4,8),(2,0,4,4),(0,2,2,4),(1,0,2,2),(0,1,1,2)]
                for x,y,dx,dy in passes:
                    if x<w and y<h:
                        ww,hh=(w-x+dx-1)//dx,(h-y+dy-1)//dy
                        expected+=hh*(1+(ww*bits*channels+7)//8)
                fail_unless(expected <= 1 << 31, "Oversize PNG raster")
                seen_header = True
            elif tag == b"PLTE":
                fail_unless(0<length<=768 and length%3 == 0 and not data_started,"Invalid palette")
                palette = True
            elif tag == b"IDAT":
                fail_unless(mode!=3 or palette, "Missing palette")
                data_started = True
                while data:
                    actual += len(decoder.decompress(data, min(2**20, expected-actual+1)))
                    fail_unless(actual <= expected and not decoder.unused_data, "Invalid PNG data")
                    data = decoder.unconsumed_tail
            elif tag == b"IEND":
                fail_unless(not length and decoder.eof and actual == expected and not f.read(1),
                            "Missing PNG pixels or invalid end")
                return w,h
            elif tag in (b"acTL", b"IHDR") or tag[0] < 97:
                raise ValueError(f"Unsupported PNG chunk {tag!r}")


def dimensions(path):
    with path.open("rb") as stream:
        head = stream.read(24)
    if head[:16] == b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR":
        return png_size(path)
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError(f"{path.name} requires Pillow for dimensions") from exc
    with Image.open(path, formats=["JPEG", "WEBP"]) as image:
        fail_unless(getattr(image, "n_frames", 1) == 1, "Expected still image")
        image.load()
        return image.size


def sha256(path):
    state = hashlib.sha256()
    with path.open("rb") as stream:
        for part in iter(lambda: stream.read(1 << 20), b""):
            state.update(part)
    return state.hexdigest()


def inventory(manifest, reserve):
    root = manifest.resolve(strict=True).parent
    src = json.loads(manifest.read_text(encoding="utf-8-sig"))
    fail_unless(src.get("schema") == 1, "Expected schema 1")
    fail_unless(isinstance(src["views"], list) and src["views"], "No views")
    result, ids, hashes, paths = [], set(), {}, set()
    warnings = []
    for row in src["views"]:
        shot, rel = row["shot"], row["file"]
        key = shot["id"]
        fail_unless(isinstance(key, str) and key.strip() and key not in ids, f"Duplicate or empty id {key}")
        fail_unless(not Path(rel).is_absolute() and ".." not in Path(rel).parts, f"Invalid path {rel}")
        path = (root / rel).resolve(strict=True)
        fail_unless(root in path.parents and path.is_file(), f"Expected a file inside the pack for {key}")
        fail_unless(path not in paths, f"File listed twice for {key}")
        ids.add(key)
        paths.add(path)
        digest = sha256(path)
        fail_unless(digest == row["sha256"], f"SHA-256 mismatch for {key}")
        if digest in hashes:
            warnings.append(f"{key} has the same bytes as {hashes[digest]}. Do not treat as a separate observation.")
        hashes[digest] = key
        w, h = dimensions(path)
        fail_unless(w > 0 and h > 0 and (w, h) == (row["width"], row["height"]), f"Dimensions differ for {key}")
        target = shot.get("target")
        if target is not None:
            fail_unless(isinstance(target,dict), f"Invalid camera target for {key}")
            for axis in ("azimuth_deg", "elevation_deg"):
                v=target.get(axis)
                fail_unless(type(v) in (int,float) and math.isfinite(v), f"Invalid {axis} for {key}")
            fail_unless(-90<=target["elevation_deg"]<=90, f"Invalid elevation for {key}")
        role = "reserve" if key in reserve else ("candidate" if target else "detail_or_pose")
        result.append(dict(id=key, file=rel, group=shot.get("group"), width=w, height=h, sha256=digest,
                           role=role, intended_view=target, guide=shot.get("guide"), note=row.get("note")))
    fail_unless(not reserve - ids, f"Unknown reserved views {sorted(reserve - ids)}")
    independent = {r["sha256"] for r in result if r["role"]=="reserve"}
    for r in result:
        if r["sha256"] in independent and r["role"]!="reserve":
            r["role"]="reserve"
            warnings.append(f"Reserved {r['id']} because its bytes duplicate an independent view.")
    if not any(r["role"]=="candidate" for r in result):
        warnings.append("No candidate camera views remain. Revise the split or label the fit as inferred.")
    if src.get("status") != "complete" or src.get("missing"):
        warnings.append("Partial pack. Name the missing coverage in the fit log.")
    if not any(r["role"] == "reserve" for r in result):
        warnings.append("No independent view was reserved. Select one if coverage permits.")
    if not src["brief"].get("height_cm"):
        warnings.append("Specify the assumed height or work in relative units.")
    return dict(schema=1, source_sha256=sha256(manifest), brief=src["brief"],
                camera_convention=src.get("camera_convention"), missing=src.get("missing", []),
                view_count=len(result), unique_sources=len(hashes), warnings=warnings, views=result)


def check_usage(inv, uses):
    """Check declared inputs, including duplicates of held-out file bytes."""
    roles = {v["id"]: v["role"] for v in inv["views"]}
    fail_unless(isinstance(uses, dict) and uses, "Expected a map of purposes to lists of view IDs")
    for purpose, ids in uses.items():
        fail_unless(purpose.strip() and isinstance(ids, list) and ids, "Empty purpose or view list")
        for key in ids:
            fail_unless(isinstance(key, str) and key in roles, f"Unknown view {key} for {purpose}")
            fail_unless(roles[key] != "reserve", f"Reserved view {key} used for {purpose}")
        fail_unless(len(ids) == len(set(ids)), f"Duplicate view within {purpose}")
    inv["declared_usage"] = uses


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("manifest", type=Path)
    args.add_argument("--reserve", nargs="+", default=[], help="IDs excluded from fitting and texture projection")
    args.add_argument("--out", type=Path, help="New inventory file outside the pack. Defaults to stdout.")
    args.add_argument("--usage", type=Path, help="Check a JSON map of actual input view IDs grouped by purpose")
    opt = args.parse_args()
    try:
        inv = inventory(opt.manifest, set(opt.reserve))
        if opt.usage:
            check_usage(inv, json.loads(opt.usage.read_text(encoding="utf-8-sig")))
        data = json.dumps(inv, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        if opt.out:
            fail_unless(opt.manifest.resolve().parent not in opt.out.resolve().parents, "Write outside the input pack")
            opt.out.parent.mkdir(parents=True, exist_ok=True)
            with opt.out.open("x", encoding="utf8") as f:
                f.write(data)
            print(f"{inv['view_count']} views verified, {inv['unique_sources']} unique files, {len(inv['warnings'])} notes")
        else:
            print(data, end="")
        return 0
    except (OSError, ValueError, TypeError, KeyError, AttributeError, struct.error, zlib.error, OverflowError) as exc:
        print(f"Reference check failed. {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
