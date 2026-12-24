#!/usr/bin/env python3
"""End-to-end tests for fit_weights.py and verify_bind.py on a generated fixture.

    python run_tests.py [--out NEW_DIR] [--blender PATH]

Builds an original fixture, then runs positive, negative and verification
cases one Blender process at a time. Writes everything (logs, specs, reports,
outputs) under a new directory and prints a pass/fail line per case.
"""
import argparse
import hashlib
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts")
sys.path.insert(0, SCRIPTS)
import run_blender  # noqa: E402

FIT = os.path.join(SCRIPTS, "fit_weights.py")
VERIFY = os.path.join(SCRIPTS, "verify_bind.py")
CHECKS = os.path.join(HERE, "fixture_checks.py")
REGIONS = [{"target_group": "upper_sleeve", "donor_group": "arm_zone"},
           {"target_group": "cuff", "donor_group": "arm_zone", "bones": ["forearm.L", "hand.L"]}]


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.dirname(HERE)), "runs",
                                                  time.strftime("tests-%Y%m%d-%H%M%S")))
    ap.add_argument("--blender")
    a = ap.parse_args()
    os.makedirs(a.out)
    log = os.path.join(a.out, "blender.log")
    fixture = os.path.join(a.out, "fixture.blend")
    results = []

    def blender(script, args, blend=None):
        return run_blender.run(script, args, blend=blend, blender=a.blender, log=log)

    def record(name, ok, detail=""):
        results.append((name, bool(ok), detail))
        print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}", flush=True)

    def fit(name, spec, expect, extra=None):
        sp = os.path.join(a.out, name + ".spec.json")
        with open(sp, "w", encoding="utf-8") as fh:
            json.dump(spec, fh, indent=1)
        out, rep = os.path.join(a.out, name + ".blend"), os.path.join(a.out, name + ".fit.json")
        args = ["--spec", sp, "--out", out, "--report", rep] + (extra or [])
        code = blender(FIT, args, fixture)
        r = json.load(open(rep, encoding="utf-8")) if os.path.exists(rep) else {}
        ok = code == expect and (expect != 3 or not os.path.exists(out))
        ok = ok and (not r or r["input"]["unchanged"])
        return ok, code, r, out, rep

    def verify(name, blend, rep, expect=0, frames="1,12,24"):
        vr = os.path.join(a.out, name + ".verify.json")
        code = blender(VERIFY, ["--fit-report", rep, "--report", vr, "--frames", frames], blend)
        v = json.load(open(vr, encoding="utf-8")) if os.path.exists(vr) else {"checks": {}}
        mv = v["checks"].get("movement", {})
        return code == expect, code, v, f"exit {code}, drift {mv.get('max_drift')}"

    code = blender(os.path.join(HERE, "make_fixture.py"), [fixture])
    if code != 0 or not os.path.exists(fixture):
        record("fixture", False, f"exit {code}")
        return 1
    fixture_sha = sha(fixture)
    record("fixture", True, fixture_sha[:12])

    # Positive: explicit regions, cuff restricted to forearm and hand.
    ok, code, r, out, rep = fit("ok_regions", {"donor": "Body", "target": "Sleeve", "regions": REGIONS,
                                               "unmapped": "fail"}, 0)
    t = r.get("target", {})
    record("fit with regions", ok and t.get("bound") == 990 and r["result"]["modifier_index"] == 0
           and r["result"]["modifier_added"], f"exit {code}, dist max {t.get('distance', {}).get('max')}")
    vok, vcode, v, d = verify("ok_regions", out, rep)
    record("verify reopened bind + movement + action frames", vok and v["status"] == "pass", d)
    acc = os.path.join(a.out, "ok_regions.accuracy.json")
    blender(CHECKS, ["accuracy", rep, acc], out)
    ac = json.load(open(acc)) if os.path.exists(acc) else {}
    record("weights match analytic donor", ac.get("max_abs_error", 1) < 0.03 and ac.get("spine_beyond_shoulder") == 0,
           str(ac))

    # Normal check alone keeps the inner sleeve off the torso.
    ok, code, r, out, rep = fit("normal_only", {"donor": "Body", "target": "Sleeve"}, 0)
    acc2 = os.path.join(a.out, "normal_only.accuracy.json")
    if ok:
        blender(CHECKS, ["accuracy", rep, acc2], out)
    ac2 = json.load(open(acc2)) if os.path.exists(acc2) else {}
    record("normal check alone avoids torso", ok and ac2.get("max_abs_error", 1) < 0.03, str(ac2))

    # Negative: without normal check or regions the armpit is ambiguous.
    ok, code, r, *_ = fit("ambiguous", {"donor": "Body", "target": "Sleeve", "max_normal_angle": 180}, 3)
    br = r.get("failures", {}).get("by_reason", {})
    record("ambiguity fails closed", ok and br.get("ambiguous", 0) > 0 and set(br) == {"ambiguous"}, str(br))
    ok, code, r, *_ = fit("region_no_normal", {"donor": "Body", "target": "Sleeve", "max_normal_angle": 180,
                                               "regions": REGIONS, "unmapped": "fail"}, 0)
    record("donor region resolves the ambiguity", ok, f"exit {code}")

    ok, code, r, *_ = fit("too_far", {"donor": "Body", "target": "Sleeve_loose", "regions": REGIONS}, 3)
    br = r.get("failures", {}).get("by_reason", {})
    record("loose flap beyond max distance fails", ok and br == {"too_far": 90}, str(br))
    ok, code, r, *_ = fit("flipped", {"donor": "Body", "target": "Sleeve_flipped", "regions": REGIONS}, 3)
    br = r.get("failures", {}).get("by_reason", {})
    record("reversed garment normals fail", ok and br == {"normal": 990}, str(br))
    ok, code, r, *_ = fit("bone_restriction", {"donor": "Body", "target": "Sleeve", "regions": [
        dict(REGIONS[0], bones=["forearm.L", "hand.L"]), REGIONS[1]]}, 3)
    br = r.get("failures", {}).get("by_reason", {})
    record("bone allowlist rejects upper arm weights", ok and br.get("bone_restriction", 0) > 300, str(br))
    ok, code, r, *_ = fit("unmapped", {"donor": "Body", "target": "Sleeve", "regions": REGIONS[1:],
                                       "unmapped": "fail"}, 3)
    br = r.get("failures", {}).get("by_reason", {})
    record("vertices outside listed regions fail", ok and br == {"unmapped": 882}, str(br))

    # Existing deform weights are protected unless replacement is explicit.
    ok, code, r, *_ = fit("existing_deform", {"donor": "Body", "target": "Sleeve_bound", "regions": REGIONS}, 3)
    record("existing deform weights refuse", ok and r.get("refusal", {}).get("reason") == "existing_deform_weights")
    ok, code, r, out, rep = fit("replace_deform", {"donor": "Body", "target": "Sleeve_bound", "regions": REGIONS,
                                                   "replace_existing_deform": True}, 0)
    vok, vcode, v, d = verify("replace_deform", out, rep)
    record("explicit replacement binds and verifies", ok and vok, d)

    ok, code, r, out, rep = fit("cuff_band", {"donor": "Body", "target": "Cuff_band",
                                              "bones": ["forearm.L", "hand.L"], "max_distance": 0.01}, 0)
    bones = r.get("result", {}).get("bones", [])
    vok, vcode, v, d = verify("cuff_band", out, rep)
    record("parented cuff band, bone allowlist", ok and vok and set(bones) <= {"forearm.L", "hand.L"},
           f"{bones}; {d}")

    for name, spec, reason in (
            ("envelope_donor", {"donor": "Body_envelope", "target": "Sleeve"}, "unsupported"),
            ("unrigged_donor", {"donor": "Body_unrigged", "target": "Sleeve"}, "unsupported"),
            ("empty_target", {"donor": "Body", "target": "Marker"}, "unsupported"),
            ("bad_bone", {"donor": "Body", "target": "Sleeve", "deny_bones": ["ctrl_ik"]}, "bad_spec"),
            ("bad_key", {"donor": "Body", "target": "Sleeve", "max_dist": 1}, "bad_spec")):
        ok, code, r, *_ = fit(name, spec, 3)
        record(f"refuses {name}", ok and r.get("refusal", {}).get("reason") == reason,
               str(r.get("refusal", {}).get("why", r.get("refusal"))))

    # Output safety: existing output and the source itself are refused before any work.
    sp = os.path.join(a.out, "ok_regions.spec.json")
    code = blender(FIT, ["--spec", sp, "--out", os.path.join(a.out, "ok_regions.blend"),
                         "--report", os.path.join(a.out, "again.fit.json")], fixture)
    record("refuses an existing output", code == 2 and not os.path.exists(os.path.join(a.out, "again.fit.json")))
    code = blender(FIT, ["--spec", sp, "--out", fixture, "--report", os.path.join(a.out, "self.fit.json")], fixture)
    record("refuses the source as output", code == 2)

    # A deliberately wrong bind must fail verification on weights and movement.
    bad = os.path.join(a.out, "corrupt.blend")
    blender(CHECKS, ["corrupt", os.path.join(a.out, "ok_regions.fit.json"), bad],
            os.path.join(a.out, "ok_regions.blend"))
    vok, vcode, v, d = verify("corrupt", bad, os.path.join(a.out, "ok_regions.fit.json"), expect=4)
    c = v["checks"]
    record("verify rejects a wrong bind", vok and not c.get("movement", {}).get("ok", True)
           and not c.get("weights_match_report", {}).get("ok", True), d)

    record("fixture unchanged by every run", sha(fixture) == fixture_sha)
    failed = [n for n, ok, _ in results if not ok]
    summary = {"out": a.out, "passed": len(results) - len(failed), "failed": failed,
               "cases": [{"name": n, "ok": ok, "detail": d} for n, ok, d in results]}
    with open(os.path.join(a.out, "summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=1)
    print(f"{summary['passed']}/{len(results)} passed; {a.out}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
