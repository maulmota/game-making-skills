"""Stock-Python checks of the crop, mapping and refusals on the synthetic fixture.

    python -B tests/test_core.py        exit 1 on any failure; writes only to a temp folder
"""
import copy
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import head_start as hs  # noqa: E402

SPEC = json.loads((HERE.parent / "sample_spec.json").read_text(encoding="utf8"))
OBJ = (HERE / "fixture/head_fixture.obj").read_text(encoding="utf8")
fails = []
tmp = Path(tempfile.mkdtemp(prefix="head-start-test-"))


def run(spec=None, obj=None, name="case"):
    d = tmp / name
    d.mkdir()
    s = copy.deepcopy(spec or SPEC)
    (d / "src.obj").write_text(obj if obj is not None else OBJ, encoding="utf8")
    s["source"]["obj"] = "src.obj"
    (d / "spec.json").write_text(json.dumps(s), encoding="utf8")
    return hs.plan(hs.load_spec(d / "spec.json"))


def ok(cond, what):
    print(("PASS " if cond else "FAIL ") + what)
    if not cond:
        fails.append(what)


def refused(what, needle, **kw):
    try:
        run(name=what.replace(" ", "_"), **kw)
    except hs.SpecError as e:
        ok(needle in str(e), f"refuses {what}: {str(e).splitlines()[0][:110]}")
        return
    ok(False, f"refuses {what} (was accepted)")


def edit(fn):
    s = copy.deepcopy(SPEC)
    fn(s)
    return s


p = run(name="base")
c = p["selection"]["counts"]
ok(c == {"vertices": 80, "faces": 64, "boundary_edges": 32}, f"counts {c}")
ok(p["ids"][0] == 64 and p["ids"] == sorted(p["ids"]), "source IDs ascending, first kept ring starts at 64")
ok(abs(p["scale_reference"]["length_m"] - 0.064) < 1e-12, "scale reference 64 mm between eye centroids")
ok(all(abs(v) < 1e-12 for v in p["frame"]["origin_source_m"][:1]) and abs(p["frame"]["origin_source_m"][2] - 1.66) < 1e-12,
   "origin at eye-centroid midpoint")
lm = p["landmarks"]
ok(lm["tip"]["index"] == 16 and abs(lm["tip"]["world_m"][1] + 0.02) < 1e-12, "tip: source 80 -> index 16, forward -Y")
ok(lm["cheek_r"]["world_m"][0] < 0 < lm["cheek_l"]["world_m"][0] and lm["cheek_l"]["source_id"] == 84,
   "paired mirror: right at -X, left source 84 at +X")
ok(min(v[2] for v in p["verts"]) > -0.145, "no kept vertex below the crop plane")
ok(len(p["corner_uv"]) == 64 and all(len(f) == 4 for f in p["corner_uv"]), "per-corner UVs kept")

one = run(edit(lambda s: s["landmarks"].update(index_base=1, midline={k: v + 1 for k, v in SPEC["landmarks"]["midline"].items()},
                                                paired={k: v + 1 for k, v in SPEC["landmarks"]["paired"].items()})), name="base1")
ok(one["landmarks"] == p["landmarks"], "OBJ-native one-based IDs give the same mapping")
t = run(edit(lambda s: s["frame"].update(translate_m=[0, 0, 1.6])), name="translated")
ok(abs(t["landmarks"]["tip"]["world_m"][2] - p["landmarks"]["tip"]["world_m"][2] - 1.6) < 1e-12
   and t["selection"]["counts"] == c, "translate_m shifts world after an origin-relative crop")

refused("off-by-one index base", "landmark problems",
        spec=edit(lambda s: s["landmarks"].update(index_base=1)))
refused("index outside OBJ", "outside the OBJ", spec=edit(lambda s: s["landmarks"]["midline"].update(tip=10_000)))
refused("index outside selection", "outside the selection", spec=edit(lambda s: s["landmarks"]["midline"].update(tip=3)))
refused("paired ID on the wrong side", "wrong side", spec=edit(lambda s: s["landmarks"]["paired"].update(cheek=84)))
refused("midline ID off the midline", "off the midline", spec=edit(lambda s: s["landmarks"]["midline"].update(tip=81)))
refused("declared metres for decimetre data", "units", spec=edit(lambda s: s["source"].update(units="m")))
refused("declared millimetres", "units", spec=edit(lambda s: s["source"].update(units="mm")))
refused("crop keeping the torso", "head-and-neck", spec=edit(lambda s: s["selection"]["keep_above"].update(value_m=-1.0)))
refused("missing group", "not in OBJ", spec=edit(lambda s: s["selection"].update(groups=["skin"])))
refused("hash mismatch", "sha256", spec=edit(lambda s: s["source"].update(sha256="0" * 64)))
refused("wrong expected counts", "expected counts", spec=edit(lambda s: s["expect"].update(vertices=81)))
refused("bad axes", "frame.axes", spec=edit(lambda s: s["frame"].update(axes=["+x", "+x", "+y"])))
refused("bool index", "integer", spec=edit(lambda s: s["landmarks"]["midline"].update(tip=True)))

lines = OBJ.splitlines()
strip = "\n".join(l if not l.startswith("f ") or "/" not in l else " ".join(t.split("/")[0] for t in l.split())
                  for l in lines) + "\n"
refused("missing UVs", "lack per-corner UVs", obj=strip)
nouv = run(edit(lambda s: s["uv"].update(required=False)), obj=strip, name="nouv")
ok(nouv["corner_uv"] is None and not nouv["selection"]["has_uv"], "uv.required false builds without a UV layer")
first_f = next(i for i, l in enumerate(lines) if l.startswith("f "))
part = lines[:]
part[first_f + 70] = " ".join(t.split("/")[0] for t in part[first_f + 70].split())
refused("partly missing UVs even when optional", "lack per-corner UVs",
        spec=edit(lambda s: s["uv"].update(required=False)), obj="\n".join(part) + "\n")
bad = lines[:]
bad[first_f + 70] = "f 1/1 2/2 999/3 4/4"
refused("face index past the vertex list", "outside 1..", obj="\n".join(bad) + "\n")
bad = lines[:]
bad[3] = "v 0.1 nan-ish 0.2"
refused("non-numeric vertex", "non-numeric", obj="\n".join(bad) + "\n")
bad = lines[:]
bad[first_f + 70] = " ".join(bad[first_f + 70].split()[:4])
refused("triangle in the selection", "must be quads", obj="\n".join(bad) + "\n")
bad = lines[:]
bad.insert(first_f + 71, lines[first_f + 70])
refused("duplicate face", "duplicate", obj="\n".join(bad) + "\n")
refused("empty OBJ", "no vertices", obj="# nothing\n")

print("FAILED" if fails else "ALL PASS", len(fails))
sys.exit(1 if fails else 0)
