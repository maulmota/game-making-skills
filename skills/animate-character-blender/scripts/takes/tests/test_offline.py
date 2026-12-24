"""Offline tests: no Blender. Run from the portable_takes folder:

    python -I -B tests/test_offline.py

Set BLENDER_FBX_ADDON to Blender's io_scene_fbx folder to also check that every
operator option this tool passes exists in that add-on version.
"""
import ast
import json
import os
import re
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

import fbx_binary as fbx  # noqa: E402
import take_core as core  # noqa: E402

K = fbx.KTIME_V7
BONES = {"root": None, "spine": "root", "arm.L": "spine"}


# ---------------------------------------------------------------- tiny FBX 7400 writer
def prop(code, value):
    if code in fbx.SCALAR:
        return code.encode() + struct.pack(fbx.SCALAR[code], value)
    if code in "SR":
        raw = value if isinstance(value, bytes) else value.encode()
        return code.encode() + struct.pack("<I", len(raw)) + raw
    raw = struct.pack("<%d%s" % (len(value), fbx.ARRAY_CODES[code]), *value)
    packed = zlib.compress(raw)
    return code.encode() + struct.pack("<III", len(value), 1, len(packed)) + packed


def node(name, props=(), children=()):
    return (name, list(props), list(children))


def encode(n, start):
    name, props, children = n
    body = b"".join(prop(c, v) for c, v in props)
    head_len = 13 + len(name)
    pos = start + head_len + len(body)
    kids = b""
    for child in children:
        data = encode(child, pos)
        kids += data
        pos += len(data)
    if children:
        kids += b"\0" * 13
    end = start + head_len + len(body) + len(kids)
    return struct.pack("<IIIB", end, len(props), len(body), len(name)) + name.encode() + body + kids


def write_fbx(nodes, version=7400):
    data = fbx.MAGIC + struct.pack("<I", version)
    for n in nodes:
        data += encode(n, len(data))
    return data + b"\0" * 13 + b"\0" * 16


def p70(*entries):
    return node("Properties70", (), [node("P", [("S", n), ("S", t), ("S", ""), ("S", "")] + list(v))
                                     for n, t, *v in entries])


def globals_node(fps, up, unit):
    return node("GlobalSettings", (), [p70(
        ("UpAxis", "int", ("I", up)), ("UpAxisSign", "int", ("I", 1)), ("FrontAxis", "int", ("I", 2)),
        ("FrontAxisSign", "int", ("I", 1)), ("CoordAxis", "int", ("I", 0)), ("CoordAxisSign", "int", ("I", 1)),
        ("UnitScaleFactor", "double", ("D", unit)), ("TimeMode", "enum", ("I", min(fbx.TIME_MODES.get(fps, {fbx.CUSTOM_TIME_MODE})))),
        ("CustomFrameRate", "double", ("D", float(fps))))])


def make_neutral(*, clusters_first=False, rig="Rig", kind="Null", bones=BONES, up=1, unit=100., fault=None):
    """One armature, three bones, two meshes and a separate skin cluster per mesh and bone."""
    objects, hierarchy, binds = [], [], []

    def obj(tag, name, subtype):
        uid = len(objects) + 1
        objects.append(node(tag, [("L", uid), ("S", name.encode() + fbx.SEP + tag.encode()), ("S", subtype)]))
        return uid

    def oo(child, parent):
        return node("C", [("S", "OO"), ("L", child), ("L", parent)])

    arm = obj("Model", rig, kind)
    ids = {b: obj("Model", b, "LimbNode") for b in bones}
    if fault != "no_root":
        hierarchy.append(oo(arm, 0))
    for name, parent in bones.items():
        if fault != "only_clusters" or name != "arm.L":
            hierarchy.append(oo(ids[name], ids[parent] if parent else arm))
    for part in ("Jacket", "Buckle"):
        mesh = obj("Model", part, "Mesh")
        geometry = obj("Geometry", part, "Mesh")
        skin = obj("Deformer", part, "Skin")
        hierarchy.extend((oo(mesh, 0), oo(geometry, mesh), oo(skin, geometry)))
        for name, bone in ids.items():
            cluster = obj("Deformer", name, "Cluster")
            binds.extend((oo(bone, cluster), oo(cluster, skin)))
    if fault == "two_parents":
        hierarchy.append(oo(ids["arm.L"], ids["root"]))
    if fault == "missing_target":
        hierarchy.append(oo(ids["arm.L"], 999))
    if fault == "two_cluster_bones":
        binds.append(oo(ids["spine"], cluster))
    links = binds + hierarchy if clusters_first else hierarchy + binds
    return write_fbx([globals_node(24, up, unit), node("Objects", (), objects), node("Connections", (), links)])


def make_take(fps=24, first=1, last=73, substeps=1, bones=BONES, rig="Rig", stack="Signal across the water",
              unit=100.0, up=1, extra_strings=(), drop_key=False, shift=0, geometry=False, value_offset=0.,
              created="2026-12-22 10:00:00:000"):
    frames = [first + i / substeps for i in range((last - first) * substeps + 1)]
    ticks = [int(f / fps * K) for f in frames]
    if shift:
        ticks[len(ticks) // 2] += shift
    settings = globals_node(fps, up, unit)
    objects, links, uid = [], [], [1000]

    def new():
        uid[0] += 1
        return uid[0]

    ids = {}
    for name, kind in [(rig, "Null")] + [(b, "LimbNode") for b in bones]:
        ids[name] = new()
        objects.append(node("Model", [("L", ids[name]), ("S", name.encode() + fbx.SEP + b"Model"), ("S", kind)]))
    for b, parent in bones.items():
        links.append(node("C", [("S", "OO"), ("L", ids[b]), ("L", ids[parent or rig])]))
    links.append(node("C", [("S", "OO"), ("L", ids[rig]), ("L", 0)]))
    stack_id = new()
    objects.append(node("AnimationStack", [("L", stack_id), ("S", stack.encode() + fbx.SEP + b"AnimStack"), ("S", "")],
                        [p70(("LocalStart", "KTime", ("L", ticks[0])), ("LocalStop", "KTime", ("L", ticks[-1])))]))
    for name in ids:
        for prop_name, short in (("Lcl Translation", "T"), ("Lcl Rotation", "R"), ("Lcl Scaling", "S")):
            cn = new()
            objects.append(node("AnimationCurveNode", [("L", cn), ("S", short.encode() + fbx.SEP + b"AnimCurveNode"),
                                                       ("S", "")]))
            links.append(node("C", [("S", "OP"), ("L", cn), ("L", ids[name]), ("S", prop_name)]))
            for axis in "XYZ":
                cid = new()
                t = ticks[:-1] if drop_key else ticks
                values = [float(i) + value_offset for i in range(len(t))]
                objects.append(node("AnimationCurve", [("L", cid), ("S", b"" + fbx.SEP + b"AnimCurve"), ("S", "")],
                                    [node("KeyTime", [("l", t)]), node("KeyValueFloat", [("f", values)])]))
                links.append(node("C", [("S", "OP"), ("L", cid), ("L", cn), ("S", "d|" + axis)]))
    if geometry:
        objects.append(node("Geometry", [("L", new()), ("S", b"Body" + fbx.SEP + b"Geometry"), ("S", "Mesh")]))
    header = node("FBXHeaderExtension", (), [node("SceneInfo", [("S", "GlobalInfo" + "\0\1SceneInfo"), ("S", "UserData")],
                                                  [p70(("DocumentUrl", "KString", ("S", fbx.BLENDER_DUMMY_PATH)),
                                                       *[("Original|ApplicationNativeFile", "KString", ("S", s))
                                                         for s in extra_strings])])])
    return write_fbx([header, node("CreationTime", [("S", created)]), settings,
                      node("Objects", (), objects), node("Connections", (), links)])


def check(data, **kw):
    args = dict(stack="Signal across the water", fps=24, first=1, last=73, substeps=1, unit_factor=100.0,
                root="Rig", bones=BONES)
    args.update(kw)
    return fbx.check_take(fbx.summarize(data), **args)


class Reader(unittest.TestCase):
    def test_summary(self):
        s = fbx.summarize(make_take())
        self.assertEqual(s["version"], 7400)
        self.assertEqual(s["models"]["arm.L"], dict(type="LimbNode", parent="spine"))
        self.assertEqual(s["models"]["Rig"], dict(type="Null", parent=None))
        self.assertEqual(s["stacks"][0]["name"], "Signal across the water")
        self.assertEqual(len(s["tracks"]), 4 * 9)
        self.assertEqual(len(s["tracks"]["spine/Lcl Rotation/d|Y"]["times"]), 73)

    def test_valid_takes_pass(self):
        self.assertEqual(check(make_take()), [])
        for n in (4, 8):
            self.assertEqual(check(make_take(substeps=n), substeps=n), [])
        self.assertEqual(check(make_take(substeps=2, fps=30), substeps=2, fps=30), [])
        self.assertEqual(check(make_take(first=0, last=62, fps=60), first=0, last=62, fps=60), [])

    def test_negative_cases(self):
        cases = {
            "UpAxis": make_take(up=2),
            "UnitScaleFactor": make_take(unit=1.0),
            "Animation stacks": make_take(stack="Other"),
            "keys, expected": make_take(drop_key=True),
            "leave the": make_take(shift=K // 1000),
            "Not armature-only": make_take(geometry=True),
            "path-like": make_take(extra_strings=["F:\\private\\scene.blend"]),
            "Bone set differs": make_take(bones={"root": None, "spine": "root"}),
            "parent": make_take(bones={"root": None, "spine": "root", "arm.L": "root"}),
        }
        for needle, data in cases.items():
            with self.subTest(needle):
                self.assertTrue(any(needle in e for e in check(data)), check(data))
        self.assertTrue(check(make_take(), substeps=2))          # declared density differs from file
        self.assertTrue(check(make_take(), last=72))             # declared endpoint differs
        self.assertTrue(check(make_take(), fps=25))              # wrong rate

    def test_posix_paths_flagged_but_blender_dummy_allowed(self):
        self.assertEqual(fbx.summarize(make_take())["private_paths"], [])
        self.assertTrue(fbx.summarize(make_take(extra_strings=["/home/me/a.blend"]))["private_paths"])

    def test_corrupt_files(self):
        data = bytearray(make_take())
        with self.assertRaises(fbx.FBXError):
            fbx.summarize(b"not an fbx" + bytes(40))
        data[40] ^= 0xFF  # damage a node end offset
        with self.assertRaises((fbx.FBXError, struct.error, zlib.error, IndexError, UnicodeDecodeError)):
            fbx.summarize(bytes(data))

    def test_compare_ignores_creation_time_only(self):
        a = fbx.summarize(make_take())
        b = fbx.summarize(make_take(created="2027-01-01 00:00:00:000"))
        self.assertEqual(fbx.compare_takes(a, b)[0], [])
        c = fbx.summarize(make_take(value_offset=0.5))
        self.assertTrue(fbx.compare_takes(a, c)[0])

    def test_pairing(self):
        take = fbx.summarize(make_take())
        self.assertEqual(fbx.compare_pair(take, take), [])
        self.assertTrue(fbx.compare_pair(fbx.summarize(make_take(rig="Armature")), take))
        self.assertTrue(fbx.compare_pair(fbx.summarize(make_take(unit=1.0)), take))
        extra = dict(BONES, hand="arm.L")
        self.assertTrue(fbx.compare_pair(fbx.summarize(make_take(bones=extra)), take))

    def test_skin_links_do_not_replace_hierarchy(self):
        take = fbx.summarize(make_take())
        for first in (False, True):
            with self.subTest(clusters_first=first):
                neutral = fbx.summarize(make_neutral(clusters_first=first))
                self.assertEqual(neutral["models"]["Rig"], dict(type="Null", parent=None))
                for bone, parent in BONES.items():
                    self.assertEqual(neutral["models"][bone]["parent"], parent or "Rig")
                self.assertEqual(fbx.compare_pair(neutral, take), [])

    def test_skin_links_cannot_hide_real_mismatches(self):
        take = fbx.summarize(make_take())
        for message, options in [
            ("UnitScaleFactor", dict(unit=1.)),
            ("UpAxis", dict(up=2)),
            ("Armature root names", dict(rig="Other")),
            ("top-level armature Null", dict(kind="Mesh")),
            ("Different parents", dict(bones={**BONES, "arm.L": "root"})),
            ("hierarchy cycle", dict(bones={**BONES, "spine": "arm.L"})),
        ]:
            with self.subTest(message):
                problems = fbx.compare_pair(fbx.summarize(make_neutral(**options)), take)
                self.assertTrue(any(message in p for p in problems), problems)

    def test_ambiguous_or_missing_hierarchy_is_invalid(self):
        for fault, message in [
            ("only_clusters", "Missing hierarchy parent"),
            ("no_root", "Missing hierarchy parent"),
            ("two_parents", "Multiple hierarchy parents"),
            ("two_cluster_bones", "ambiguous bone link"),
            ("missing_target", "Unknown connection target"),
        ]:
            with self.subTest(fault), self.assertRaisesRegex(fbx.FBXError, message):
                fbx.summarize(make_neutral(fault=fault))


class Core(unittest.TestCase):
    def test_grid_and_endpoints(self):
        self.assertEqual(len(core.grid(1, 73, 1)), 73)
        self.assertEqual(len(core.grid(1, 73, 4)), 289)
        self.assertEqual(float(core.grid(1, 73, 4)[1]), 1.25)
        self.assertEqual(core.split(core.grid(1, 3, 4)[5]), (2, 0.25))
        self.assertEqual(float(core.midpoints(core.grid(1, 3, 2))[0]), 1.25)
        core.check_endpoints(1, 73, (1.0, 73.0), 1)
        for args in [(1, 72, (1., 73.), 1), (1, 73, (0.5, 73.), 1), (1, 73, (1., 73.), 3), (5, 5, (5., 5.), 1),
                     (1.0, 73, (1., 73.), 1), (-2, 5, (-2., 5.), 1)]:
            with self.subTest(args), self.assertRaises(ValueError):
                core.check_endpoints(*args)
        self.assertEqual(core.off_grid([1, 1.5, 2.25], 1), 2)
        self.assertEqual(core.off_grid([1, 1.5, 2.25], 4), 0)

    def test_ticks_match_exporter_truncation(self):
        ticks = fbx.expected_ticks(1, 73, 4, 24)
        written = [int((1 + i / 4) / 24 * K) for i in range(289)]
        self.assertLessEqual(max(abs(a - b) for a, b in zip(written, ticks)), 1)

    def test_rate_units_names(self):
        self.assertEqual(core.check_rate(24, 1.0, 24), 24)
        for args in [(24, 1.001, None), (24, 1.0, 30), (23.5, 1.0, None)]:
            with self.subTest(args), self.assertRaises(ValueError):
                core.check_rate(*args)
        self.assertEqual(core.fbx_unit_factor("METRIC", 1.0), 100.0)
        self.assertEqual(core.fbx_unit_factor("METRIC", 0.01), 1.0)
        self.assertEqual(core.fbx_unit_factor("NONE", 0.01), 100.0)
        self.assertEqual(core.safe_stem("Signal across the water"), "Signal_across_the_water")
        with self.assertRaises(ValueError):
            core.safe_stem("???")

    def test_errors_local_stretch_root(self):
        rng = np.random.default_rng(3)
        q, _ = np.linalg.qr(rng.normal(size=(3, 3)))
        m = np.tile(np.eye(4), (5, 3, 1, 1))
        m[:, :, :3, :3] = q
        m[:, 1, :3, 3] = [0, 0, 1]
        m[:, 2, :3, 3] = [0, 1, 1]
        m[-1, :, :3, 3] += [2, 0, 0]  # root motion
        moved = m.copy()
        moved[2, 2, 0, 3] += 0.0005
        e = core.errors(m, moved)
        self.assertAlmostEqual(e["position_m"], 0.0005)
        self.assertEqual(e["worst"], [2, 2])
        same = core.compare(m, m.copy(), [0, 0, 1])
        self.assertLess(same["parent_relative"]["position_m"], 1e-12)
        self.assertLess(core.stretch(m), 1e-12)
        stretched = m.copy()
        stretched[1, 2, :3, 1] *= 1.01
        self.assertGreater(core.stretch(stretched), 0.009)
        self.assertEqual(core.metric(m, 0.01)[0, 1, 2, 3], 0.01)
        rm = core.root_motion(m, ["Rig", "root", "child"], [0, 0, 1])
        self.assertEqual(sorted(rm), ["Rig", "root"])
        self.assertAlmostEqual(rm["root"]["displacement_m"], 2.0)


class Manifest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=HERE)
        d = Path(self.tmp.name)
        self.source = d / "scene.blend"
        self.source.write_bytes(b"BLENDER-v503 fake")
        self.folder = d / "takes"
        self.folder.mkdir()
        take = self.folder / "Walk.fbx"
        take.write_bytes(make_take(first=1, last=25))
        self.tools = core.tool_hashes(ROOT)
        row = {k: None for k in core.TAKE_FIELDS}
        row.update(action="Walk", slot="OBRig", file="Walk.fbx", sha256=core.sha256(take), bytes=take.stat().st_size,
                   first=1, last=25, substeps=1, samples=25)
        self.doc = dict(schema=core.SCHEMA, tool=self.tools, blender="5.3.0",
                        source=dict(file="scene.blend", sha256=core.sha256(self.source)), rig={},
                        export_settings=core.jsonable(core.EXPORT_SETTINGS), import_settings=core.IMPORT_SETTINGS,
                        takes=[row])

    def tearDown(self):
        self.tmp.cleanup()

    def run_check(self, doc=None):
        doc = json.loads(json.dumps(doc or self.doc))  # as if read from disk
        return core.check_manifest(doc, self.folder, self.source, self.tools)

    def test_fresh_manifest_passes(self):
        self.assertEqual(len(self.run_check()), 1)

    def test_tampering_is_refused(self):
        def edited_fbx():
            p = self.folder / "Walk.fbx"
            data = bytearray(p.read_bytes())
            data[-40] ^= 1
            p.write_bytes(bytes(data))

        def extra_fbx():
            (self.folder / "Old.fbx").write_bytes(b"x")

        def changed_source():
            self.source.write_bytes(b"BLENDER-v503 edited")

        for label, change in {"fbx": edited_fbx, "extra": extra_fbx, "source": changed_source}.items():
            with self.subTest(label):
                self.tearDown()
                self.setUp()
                change()
                with self.assertRaises(ValueError):
                    self.run_check()
        for label, edit in {
            "tool": lambda d: d["tool"].update({"take_core.py": "0" * 64}),
            "settings": lambda d: d["export_settings"].update(add_leaf_bones=True),
            "samples": lambda d: d["takes"][0].update(samples=24),
            "path": lambda d: d["takes"][0].update(file="../Walk.fbx"),
            "schema": lambda d: d.update(schema="other"),
        }.items():
            with self.subTest(label):
                doc = json.loads(json.dumps(self.doc))
                edit(doc)
                with self.assertRaises(ValueError):
                    self.run_check(doc)


class Hygiene(unittest.TestCase):
    FILES = [ROOT / n for n in core.TOOL_FILES]
    ALLOWED = {"__future__", "argparse", "datetime", "json", "sys", "pathlib", "bpy", "numpy", "fbx_binary",
               "take_core", "io_scene_fbx", "hashlib", "math", "re", "fractions", "struct", "zlib", "dataclasses"}
    PRIVATE = re.compile(r"[A-Za-z]:[\\/]|/home/|/Users/|\\Users\\", re.I)

    def test_imports_and_literals(self):
        for path in self.FILES:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for n in ast.walk(tree):
                if isinstance(n, (ast.Import, ast.ImportFrom)):
                    mods = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module]
                    for m in mods:
                        self.assertIn(m.split(".")[0], self.ALLOWED, f"{path.name} imports {m}")
                if isinstance(n, ast.Constant) and isinstance(n.value, str):
                    self.assertIsNone(self.PRIVATE.search(n.value), f"{path.name}: {n.value!r}")
                if isinstance(n, ast.Attribute):  # no deleting, spawning or networking
                    self.assertNotIn(n.attr, {"popen", "Popen", "rmtree", "unlink", "rmdir", "urlopen", "startfile"},
                                     f"{path.name} uses {n.attr}")

    def test_export_settings_required_values(self):
        s = core.EXPORT_SETTINGS
        self.assertEqual((s["axis_forward"], s["axis_up"], s["apply_scale_options"]), ("-Z", "Y", "FBX_SCALE_UNITS"))
        self.assertFalse(s["add_leaf_bones"] or s["use_armature_deform_only"] or s["bake_anim_use_all_actions"]
                         or s["bake_anim_use_nla_strips"] or s["use_custom_props"])
        self.assertEqual(s["object_types"], {"ARMATURE"})
        self.assertEqual(s["bake_anim_simplify_factor"], 0.0)
        self.assertEqual(core.IMPORT_SETTINGS["anim_offset"], 0.0)

    @unittest.skipUnless(os.environ.get("BLENDER_FBX_ADDON"), "set BLENDER_FBX_ADDON to check option names")
    def test_options_exist_in_addon(self):
        tree = ast.parse((Path(os.environ["BLENDER_FBX_ADDON"]) / "__init__.py").read_text(encoding="utf-8"))
        found = {}
        for cls in (n for n in tree.body if isinstance(n, ast.ClassDef) and n.name in {"ImportFBX", "ExportFBX"}):
            found[cls.name] = {a.target.id for a in cls.body if isinstance(a, ast.AnnAssign)}
            found[cls.name] |= {"axis_forward", "axis_up", "filepath"}  # orientation_helper, ImportHelper
        self.assertLessEqual(set(core.EXPORT_SETTINGS) | {"bake_anim_step"}, found["ExportFBX"])
        self.assertLessEqual(set(core.IMPORT_SETTINGS), found["ImportFBX"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
