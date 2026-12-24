"""Check declared use of an independent source, including an identical duplicate."""
import hashlib
import json
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import unittest
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
from reference_inventory import inventory, check_usage


def pixel(gray):
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name+data))
    header = struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(bytes([0, gray]))) + chunk(b"IEND", b""))


class Usage(unittest.TestCase):
    def test_holdout(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            views = []
            for name, gray in [("front", 31), ("rear", 83), ("other", 83)]:
                data = pixel(gray)
                path = root/(name+".png")
                path.write_bytes(data)
                views.append(dict(shot=dict(id=name), file=path.name, width=1, height=1,
                                  sha256=hashlib.sha256(data).hexdigest()))
            manifest = root/"manifest.json"
            manifest.write_text(json.dumps(dict(schema=1, brief={}, views=views)), encoding="utf8")
            doc = inventory(manifest, {"rear"})
            check_usage(doc, {"fit":["front"], "texture":["front"]})
            self.assertEqual(doc["declared_usage"]["fit"], ["front"])
            for ids in [["other"], ["rear"], ["unknown"], ["front","front"], [], "front"]:
                with self.assertRaises(ValueError):
                    check_usage(doc, {"groom":ids})


if __name__ == "__main__":
    unittest.main()
