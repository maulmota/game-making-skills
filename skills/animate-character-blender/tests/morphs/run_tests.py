"""Stock Python 3.10+. Use --blender PATH --work NEW_FOLDER. No assets or rendering."""
from pathlib import Path
import argparse
import copy
import hashlib
import json
import subprocess
import sys

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parents[1]/"scripts"
TOOL = SCRIPTS/"morph_export.py"
sys.dont_write_bytecode = True
sys.path.insert(0,str(SCRIPTS))
import morph_sidecar as reader


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def launch(args, tag, script, argv, blend=None, error=None):
    cmd = [args.blender, "-b", "--factory-startup", "--disable-autoexec", "-t", "2", "--python-exit-code", "17"]
    if blend:
        cmd.append(str(blend))
    r = subprocess.run(cmd+["--python",str(script),"--",*map(str,argv)], cwd=args.work,
                       text=True, capture_output=True, encoding="utf-8", errors="replace")
    log = r.stdout+r.stderr
    (args.work/(tag+".log")).write_text(log,encoding="utf-8")
    expected = [error] if isinstance(error,str) else error
    ok = (r.returncode == 17 and any(msg in log for msg in expected)) if expected else r.returncode == 0
    if not ok:
        raise RuntimeError(f"{tag} exited {r.returncode}, expected {error or 'success'}\n{log[-1200:]}")
    print(tag, r.returncode, flush=True)
    args.results[tag] = dict(exit=r.returncode, expected=expected)


def reader_tests(path):
    doc = reader.load(path)
    saved = copy.deepcopy(doc)
    for t in (-.25, 0., .113, .25, 1.25):
        for layout in ("dense","sparse"):
            assert reader.evaluate(doc,t,layout)["Bias"] == .125
    assert saved == doc
    bad = [
        (("loop",), True), (("_split",), {}), (("constants","Bias"), float("inf")),
        (("dense","values","Pulse",1), float("nan")), (("dense","times",3), .12345),
        (("channels","Cap","keys",1,1), .0123), (("channel_order",), ["Pulse"]),
        (("precision","sparse_tolerance"), .1), (("parts","Band","follows"), ["Stray"]),
        (("body","offset_s"), .1), (("body","duration_s"), 0)]
    for keys,v in bad:
        data = copy.deepcopy(saved)
        part = data
        for key in keys[:-1]:
            part = part[key]
        part[keys[-1]] = v
        try:
            reader.validate(data)
        except ValueError:
            continue
        raise AssertionError(f"Malformed sidecar accepted {keys}")
    return len(bad)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--blender", required=True)
    p.add_argument("--work", type=Path, required=True)
    a = p.parse_args()
    w = a.work = a.work.resolve()
    w.mkdir(parents=True,exist_ok=False)
    a.results = {}
    launch(a,"fixture",HERE/"fixture.py",[w])
    source = w/"clean.blend"
    initial = {f:digest(f) for f in w.glob("*.blend")}
    base = ["--object","Prism","--part","Band"]
    paired = ["--body","Sway","--body-object","Pivot","--slot","KEDisplay","--body-slot","OBPivot"]
    thresholds = ["--mid-weight",".05","--mid-mm",".6"]
    files = []
    for label,perf,steps,more in (("coarse","Greeting",2,paired), ("fine","Greeting",8,paired),
                                  ("loop","Pulse loop",8,["--loop"])):
        out = w/(label+".morph.json")
        files.append(out)
        launch(a,"export_"+label,TOOL,["export",source,out,*base,"--performance",perf,"--substeps",steps,*more])
        launch(a,"verify_"+label,TOOL,["verify",out,source,*(thresholds if steps == 8 else [])])
        r = read(w/(label+".verify.json"))
        assert r["status"] == "PASS" and r["results"]["grid_dense"]["samples"] == 6*steps+1
        assert r["results"]["outside_sparse"]["samples"] == 3
        assert r["results"]["mid_dense"]["samples"] == 6*steps
        assert r["loop"] == (label=="loop")
        assert reader.self_test(out)["status"] == "PASS"
    launch(a,"oracle",HERE/"oracle.py",[w/"truth.json",*files],blend=source)
    malformed = reader_tests(files[0])
    strict = w/"strict.json"
    launch(a,"missed_midpoint",TOOL,["verify",files[0],source,"--report",strict,*thresholds],error="Verification failed")
    flags = read(strict)["checks"]
    assert not flags["mid_dense_weight"] and not flags["mid_sparse_mesh"]
    assert flags["grid_dense_primary_mesh"] and flags["grid_sparse_parts_mesh"]
    for tag,scene,perf,extra,reason in (
            ("scripted","scripted","Greeting",[],"Unsupported driver"),
            ("crossed","crossed","Greeting",[],"Dependency mismatch"),
            ("broken","broken","Greeting",[],["Invalid driver source","Unsupported driver"]),
            ("detached","detached","Greeting",[],"Dependent parts differ"),
            ("missing","clean","Absent",[],"No local action"),
            ("empty","clean","Empty",[],"No curves"),
            ("stray","clean","Stray",[],"Unbound shape curve"),
            ("slot","clean","Greeting",["--slot","KEUnknown"],"Choose one KEY slot"),
            ("body","clean","Greeting",["--body","Silent","--body-object","Pivot"],"No local action"),
            ("seam","clean","Greeting",["--loop"],"Loop endpoint mismatch"),
            ("precision","clean","Greeting",["--tolerance","nan"],"Tolerance must be positive")):
        out = w/(tag+".refused.json")
        launch(a,tag,TOOL,["export",w/(scene+".blend"),out,*base,"--performance",perf,*extra],error=reason)
        assert not out.exists()
    launch(a,"wrong_source",TOOL,["verify",files[1],w/"detached.blend","--report",w/"wrong.json"],
           error="Different source file")
    for tag in ("follow","constant"):
        doc = read(files[1])
        if tag == "follow":
            doc["parts"]["Band"]["max_follow_error"] = .00009
        else:
            doc["constants"]["Bias"] = .2
        altered = w/(tag+".morph.json")
        altered.write_text(json.dumps(doc),encoding="utf-8")
        launch(a,tag,TOOL,["verify",altered,source],error="Verification failed")
        assert not read(w/(tag+".verify.json"))["checks"]["rebuilt_samples_and_bindings"]
    before = [digest(f) for f in (files[1],w/"fine.verify.json")]
    launch(a,"keep_output",TOOL,["export",source,files[1],*base,"--performance","Greeting"],error="new .json")
    launch(a,"keep_report",TOOL,["verify",files[1],source],error="new .json")
    assert before == [digest(f) for f in (files[1],w/"fine.verify.json")]
    assert all(digest(f)==v for f,v in initial.items())
    summary = dict(launches=a.results, rejected_reader_cases=malformed, truth=read(w/"truth.json"),
                   scripts={f.name:digest(f) for f in (TOOL,SCRIPTS/"morph_sidecar.py")}, status="PASS")
    (w/"results.json").write_text(json.dumps(summary,indent=1)+"\n",encoding="utf-8")
    print("PASS",len(a.results),"Blender launches and",malformed,"reader refusals")


if __name__ == "__main__":
    main()
