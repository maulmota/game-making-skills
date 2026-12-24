"""Run with python -B tests/test_proof_gallery.py. No Blender or reference art needed."""
from base64 import b64decode
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import proof_gallery as gallery

BADGE = 'front & "</strong><script>alert(1)</script>'
SIZE = [16, 24]


def tile(path, tone):
    def chunk(tag, body):
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))
    ihdr = struct.pack(">IIBBBBB", *SIZE, 8, 6, 0, 0, 0)
    row = b"\0" + bytes((tone, 30, 4, 255)) * SIZE[0]
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
                     + chunk(b"IDAT", zlib.compress(row * SIZE[1])) + chunk(b"IEND", b""))
    return gallery.sha256(path)


class Images(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.urls, self.links, self.ids = [], set(), set()
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag in ("script", "iframe", "object", "link", "base", "svg"):
            raise AssertionError(tag)
        if tag == "img":
            prefix, data = attr["src"].split(",", 1)
            if prefix != "data:image/png;base64":
                raise AssertionError(prefix)
            self.urls.append(sha256(b64decode(data, validate=True)).hexdigest())
        if tag == "a":
            self.links.add(attr["href"])
        if "id" in attr:
            self.ids.add("#" + attr["id"])


class GalleryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = root = Path(folder.name)
        self.pack, self.run = root / "pack", root / "run"
        self.pack.mkdir()
        self.run.mkdir()
        self.model = root / "source.blend"
        self.model.write_bytes(b"source digest fixture")
        self.output = root / "review.html"
        self.mapping = root / "map.json"
        self.manifest = self.pack / "manifest.json"
        self.inv = root / "views.json"
        self.proofs = self.run / "proofs.json"
        self.write(self.mapping, {"a": BADGE, "b": "rear"})
        refs, renders = [], []
        self.hashes = []
        views = [{"name": "a", "camera": "Frame"}, {"name": "b", "orbit": {
            "azimuth_deg": 160, "elevation_deg": 25}, "withheld": True}]
        for i, key in enumerate((BADGE, "rear")):
            ref = self.pack / f"{i}.png"
            sig = tile(ref, 40 + i)
            refs.append(dict(shot={"id": key}, file=ref.name, width=16, height=24, sha256=sig))
            self.hashes.append(sig)
            cam = dict(object="Frame" if not i else "Temporary", lens_mm=50, type="PERSP", temporary=bool(i),
                       matrix_world=[[int(r == c) for c in range(4)] for r in range(4)])
            if i:
                cam["spec"] = dict(views[i]["orbit"], focal_mm=50, target="bounds", distance="fit", margin=.1)
            else:
                cam["registration"] = {"registration_resolution": SIZE, "registration_flags": BADGE}
            for j, mode in enumerate(("material", "clay")):
                name = views[i]["name"]
                path = self.run / f"{name}.{mode}.png"
                sig = tile(path, 60 + 10*i + j)
                self.hashes.append(sig)
                renders.append(dict(view=name, file=path.name, mode=mode, sha256=sig, size_px=SIZE,
                                    size_from="spec" if i else "registration_resolution", camera=deepcopy(cam),
                                    withheld=bool(i), kind="orbit" if i else "camera", bbox_px=[0, 0, 16, 24],
                                    lighting="studio", hair="none", coverage=1., touches_edge=True))
        self.data = dict(schema="render-proofs-evidence/1", source="source.blend", frame=1,
                         source_sha256=gallery.sha256(self.model), source_bytes=self.model.stat().st_size,
                         spec=dict(schema="render-proofs/1", modes=["clay", "material"], forward="+Y",
                                   size=SIZE, views=views),
                         notes=[BADGE], render={"percent": 100}, renders=renders[::-1], missing_images_allowed=[])
        self.write(self.proofs, self.data)
        self.write(self.manifest, dict(schema=1, status="complete", brief={}, views=refs, missing=[]))
        self.write(self.inv, gallery.inventory(self.manifest, {BADGE}))

    def write(self, path, data):
        path.write_text(json.dumps(data), encoding="utf-8")

    def check(self, success=False, inventory=False, out=None, model=True):
        out = out or self.output
        def hashes():
            return {p: gallery.sha256(p) for p in self.root.rglob("*") if p.is_file() and not (success and p == out)}
        before = hashes()
        src = ["--inventory", self.inv, "--pack", self.pack] if inventory else ["--manifest", self.manifest]
        args = [self.proofs, *src, "--map", self.mapping, "--out", out]
        if model:
            args.extend(["--model", self.model])
        log = io.StringIO()
        with redirect_stderr(log), redirect_stdout(log):
            result = gallery.main([str(x) for x in args])
        self.assertEqual(result, 0 if success else 2, log.getvalue())
        self.assertEqual(before, hashes())
        if success:
            page = out.read_text(encoding="utf-8")
            self.assertNotIn(str(self.root), page)
            self.assertIn("&lt;script&gt;", page)
            parsed = Images(page)
            self.assertTrue(parsed.links <= parsed.ids)
            return page, parsed.urls

    def test_complete_from_manifest(self):
        page, images = self.check(success=True)
        self.assertEqual(images, self.hashes)
        self.assertIn("2 paired", page)
        self.assertIn("Model checked", page)
        self.check()  # Existing HTML stays intact.

    def test_novel_from_inventory(self):
        self.write(self.mapping, {"a": BADGE, "b": None})
        page, images = self.check(success=True, inventory=True, model=False)
        self.assertIn("Model as recorded only", page)
        self.assertEqual(images, self.hashes[:3] + self.hashes[4:])
        self.assertIn("Novel angle", page)
        self.assertIn("reserve", page)
        self.assertIn("Withheld", page)

    def test_map_refusals(self):
        for obj in ({"a": BADGE}, {"a": "missing", "b": "rear"}, {"a": None, "b": None},
                    {"a": BADGE, "b": None, "c": None}):
            with self.subTest(obj=obj):
                self.write(self.mapping, obj)
                self.check()
        self.mapping.write_text('{"a":"rear","a":"rear","b":null}', encoding="utf-8")
        self.check()

    def test_evidence_refusals(self):
        changes = (lambda d: d["renders"].pop(), lambda d: d["renders"].append(d["renders"][0]),
                   lambda d: d["renders"][0]["camera"].update(lens_mm=42),
                   lambda d: d["spec"]["views"][1]["orbit"].update(target=[0, 0, 1]),
                   lambda d: d["spec"]["views"][1]["orbit"].update(azimuth_deg=60),
                   lambda d: d["spec"].update(modes=["material"]),
                   lambda d: d["renders"][0].update(hair="as saved"),
                   lambda d: d["renders"][0].update(withheld=False),
                   lambda d: d["renders"][0].update(file="../0.png"),
                   lambda d: d["renders"][0].update(sha256="0"*64),
                   lambda d: d["renders"][0].update(size_px=[18, 24]),
                   lambda d: d["renders"][0].update(coverage=0.),
                   lambda d: d.update(missing_images_allowed=["missing"]),
                   lambda d: d.update(source_sha256="1"*64))
        for i, change in enumerate(changes):
            with self.subTest(i=i):
                data = deepcopy(self.data)
                change(data)
                self.write(self.proofs, data)
                self.check()

    def test_pack_refusals(self):
        for k in ("source_sha256", "views"):
            self.write(self.inv, dict(gallery.inventory(self.manifest, set()), **{k: []}))
            self.check(inventory=True)
        original = json.loads(self.manifest.read_text())
        self.write(self.manifest, dict(original, status="partial"))
        self.check()
        for name in ("../pack/0.png", "..\\pack\\0.png", "D:drive.png", "/0.png", "//server/x", "CON.png"):
            with self.subTest(name=name):
                data = deepcopy(original)
                data["views"][0]["file"] = name
                self.write(self.manifest, data)
                self.check()
        self.write(self.manifest, original)
        tile(self.pack / "0.png", 220)
        self.check()

    def test_missing_proof_image_and_unpaired_reference(self):
        self.write(self.mapping, {"a": BADGE, "b": None})
        ref, image = self.pack / "1.png", self.run / "b.clay.png"
        stored = ref.read_bytes()
        ref.unlink()
        self.check()
        ref.write_bytes(stored)
        image.unlink()
        self.check()

    def test_corrupt_png_and_output_location(self):
        for folder in self.pack, self.run:
            self.check(out=folder / "review.html")
        row = self.data["renders"][0]
        path = self.run / row["file"]
        path.write_bytes(path.read_bytes()[:-8])
        row["sha256"] = gallery.sha256(path)
        self.write(self.proofs, self.data)
        self.check()


if __name__ == "__main__":
    unittest.main()
