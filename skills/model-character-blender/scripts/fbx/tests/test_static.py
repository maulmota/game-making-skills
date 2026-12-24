"""Static (AST) checks on portable_fbx.py. No Blender needed: python -I -B tests/test_static.py

When run with Blender's bundled interpreter it also checks every exporter and importer keyword against the
stock io_scene_fbx operator source next to that interpreter. Otherwise that test is skipped.
"""
import ast
from pathlib import Path
import re
import sys
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "portable_fbx.py"
MODULES = [SCRIPT, ROOT / "portable_core.py"]
TREE = ast.parse(SCRIPT.read_text("utf-8"))
ALLOWED = {"argparse", "contextlib", "json", "math", "pathlib", "sys", "copy", "hashlib", "re", "__future__",
           "bpy", "mathutils", "numpy", "portable_core", "io_scene_fbx", "addon_utils"}


def literal(name):
    for node in TREE.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
            call = node.value
            return {k.arg: ast.literal_eval(k.value) for k in call.keywords}
    raise KeyError(name)


def addon_dir():
    exe = Path(sys.executable).resolve()  # .../<version>/python/bin/python(.exe)
    candidate = exe.parents[2] / "scripts" / "addons_core" / "io_scene_fbx" if len(exe.parents) > 2 else None
    return candidate if candidate and (candidate / "__init__.py").is_file() else None


def operator_props(source, cls):
    tree = ast.parse(source)
    node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls)
    return {s.target.id for s in node.body if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name)}


class Settings(unittest.TestCase):
    def test_required_export_settings(self):
        s = literal("EXPORT_SETTINGS")
        want = dict(axis_forward="-Z", axis_up="Y", apply_scale_options="FBX_SCALE_UNITS", apply_unit_scale=True,
                    add_leaf_bones=False, bake_anim=False, use_armature_deform_only=False, use_mesh_modifiers=False,
                    use_subsurf=False, use_selection=True, path_mode="STRIP", embed_textures=False,
                    primary_bone_axis="Y", secondary_bone_axis="X", global_scale=1.0, bake_space_transform=False)
        for k, v in want.items():
            self.assertEqual(s[k], v, k)
        self.assertEqual(s["object_types"], {"ARMATURE", "MESH"})

    def test_import_mirrors_bone_axes(self):
        i, e = literal("IMPORT_SETTINGS"), literal("EXPORT_SETTINGS")
        self.assertEqual((i["primary_bone_axis"], i["secondary_bone_axis"]),
                         (e["primary_bone_axis"], e["secondary_bone_axis"]))
        for k, v in dict(use_anim=False, automatic_bone_orientation=False, ignore_leaf_bones=False,
                         use_manual_orientation=False, global_scale=1.0, use_subsurf=False).items():
            self.assertEqual(i[k], v, k)

    @unittest.skipUnless(addon_dir(), "run with Blender's bundled Python to check operator keywords")
    def test_keywords_exist_in_stock_operators(self):
        src = (addon_dir() / "__init__.py").read_text("utf-8")
        mixins = {"filepath", "axis_forward", "axis_up", "path_mode"}
        self.assertLessEqual(set(literal("EXPORT_SETTINGS")), operator_props(src, "ExportFBX") | mixins)
        self.assertLessEqual(set(literal("IMPORT_SETTINGS")), operator_props(src, "ImportFBX") | mixins)


class Safety(unittest.TestCase):
    def calls(self):
        for node in ast.walk(TREE):
            if isinstance(node, ast.Call):
                yield ast.unparse(node.func), node

    def test_never_saves_a_blend(self):
        for name, _ in self.calls():
            self.assertNotRegex(name, r"save_(as_)?mainfile|save_userpref|wm\.save|\.save\b", name)

    def test_writes_only_new_files(self):
        for name, node in self.calls():
            if name.endswith(".open") and node.args and isinstance(node.args[0], ast.Constant):
                self.assertIn(node.args[0].value, ("x", "rb", "r"), ast.unparse(node))
            if name.endswith("mkdir"):
                self.assertFalse(node.keywords or node.args, "mkdir must fail on an existing folder")
            self.assertNotRegex(name, r"write_text|write_bytes|unlink|rmtree|rmdir|^os\.remove|^shutil|replace\(|rename", name)

    def test_imports_are_stock(self):
        for path in MODULES:
            for node in ast.walk(ast.parse(path.read_text("utf-8"))):
                if isinstance(node, ast.Import):
                    names = [a.name.split(".")[0] for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [(node.module or "").split(".")[0]]
                else:
                    continue
                for n in names:
                    self.assertIn(n, ALLOWED, f"{path.name}: {n}")

    def test_no_absolute_paths_or_subject_names(self):
        drive = re.compile(r"[A-Za-z]:[\\/]|/Users/|/home/|/Documents/|/Downloads/|/AppData/|/Volumes/")
        for path in MODULES:
            for node in ast.walk(ast.parse(path.read_text("utf-8"))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    self.assertIsNone(drive.search(node.value), f"{path.name}: {node.value[:60]!r}")

    def test_core_has_no_blender_dependency(self):
        text = (ROOT / "portable_core.py").read_text("utf-8")
        self.assertNotRegex(text, r"^\s*(import|from)\s+(bpy|mathutils)", "core must stay Blender-free")

    def test_failure_paths_exit_nonzero(self):
        text = SCRIPT.read_text("utf-8")
        self.assertIn("raise SystemExit(4)", text)
        self.assertIn('bpy.app.background and not bpy.data.filepath', text)


if __name__ == "__main__":
    unittest.main(verbosity=1)
