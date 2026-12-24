"""Read-only inspection of evaluated mesh surfaces in Blender 5.3 background mode."""
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import sys

import bmesh
import bpy
from mathutils.bvhtree import BVHTree
import numpy as np

MODES = ("auto", "closed", "cavity", "open")


def need(ok, message):
    if not ok:
        raise ValueError(message)


def status(row, children=()):
    values = {c.get("status", "UNKNOWN") for c in children}
    row["status"] = ("FAIL" if row.get("failures") or "FAIL" in values else
                     "UNKNOWN" if row.get("unknowns") or "UNKNOWN" in values else "PASS")


def read_values(items, key, dtype, width=1):
    data = np.empty(len(items)*width, dtype=dtype)
    items.foreach_get(key, data)
    return data.reshape((-1, width)) if width > 1 else data


def topology(mesh, row):
    """Group faces by shared edges. Two fans that touch at one vertex are separate shells."""
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        need(len(bm.faces) == len(mesh.polygons), "Face IDs changed during topology inspection")
        row["loose_vertices"] = sum(not v.link_faces for v in bm.verts)
        row["loose_edges"] = sum(e.is_wire for e in bm.edges)
        if row["loose_vertices"] or row["loose_edges"]:
            row["failures"].append("Loose geometry")
        groups, labels = [], np.full(len(bm.faces), -1, dtype=int)
        for seed in bm.faces:
            if labels[seed.index] >= 0:
                continue
            faces, edges, verts, stack, duplicates, seen = [], set(), set(), [seed], [], set()
            labels[seed.index] = len(groups)
            while stack:
                face = stack.pop()
                faces.append(face.index)
                verts.update(face.verts)
                code = tuple(sorted(v.index for v in face.verts))
                if code in seen:
                    duplicates.append(face.index)
                seen.add(code)
                for edge in face.edges:
                    if edge in edges:
                        continue
                    edges.add(edge)
                    for neighbor in edge.link_faces:
                        if labels[neighbor.index] < 0:
                            labels[neighbor.index] = len(groups)
                            stack.append(neighbor)
            info = dict(face=min(faces), faces=len(faces), vertices=len(verts), edges=len(edges),
                        examples={}, failures=[], unknowns=[], nested_in=[], contacts={})
            def add(key, ids):
                ids = sorted(ids)
                info[key] = len(ids)
                if ids:
                    info["examples"][key] = ids[:3]
            add("boundary_edges", (e.index for e in edges if e.is_boundary))
            add("nonmanifold_edges", (e.index for e in edges if len(e.link_faces) > 2))
            add("direction_conflicts", (e.index for e in edges if e.is_manifold and not e.is_contiguous))
            add("nonmanifold_vertices", (v.index for v in verts if not v.is_manifold))
            add("duplicate_faces", duplicates)
            groups.append((info, [v.index for v in verts]))
        return groups, labels
    finally:
        bm.free()


def interiors(a, b):
    """Reject mere shared-edge/vertex hits using a float64 triangle separating-axis test."""
    a, b = (t+(t.mean(axis=0)-t)*1.e-7 for t in (a,b))
    ea, eb = (np.roll(t,-1,axis=0)-t for t in (a,b))
    na, nb = (np.cross(e[0],e[1]) for e in (ea,eb))
    axes = np.vstack([na,nb,np.cross(ea[:,None],eb).reshape(-1,3),
                      np.cross(na,ea),np.cross(nb,eb)])
    u,v = a @ axes.T, b @ axes.T
    return np.all((u.max(0) >= v.min(0)) & (v.max(0) >= u.min(0)))


def intersections(v, tri, poly, owner, parts):
    """Screen candidate pairs before interpreting any signed volume."""
    tree = BVHTree.FromPolygons(v.tolist(), tri.tolist(), all_triangles=True)
    pairs = set()
    for a, b in tree.overlap(tree):
        if a == b:
            continue
        p, q = sorted((int(poly[a]), int(poly[b])))
        if (p, q) in pairs or not interiors(v[tri[a]], v[tri[b]]):
            continue
        pairs.add((p, q))
        i, j = int(owner[p]), int(owner[q])
        if i == j:
            t = parts[i]
            t["self_intersections"] += 1
            t["examples"].setdefault("self_intersections", [p,q])
            t["examples"].setdefault("crossing_triangles", [a,b])
        else:
            for x,y in ((i,j), (j,i)):
                hits = parts[x]["contacts"]
                name = str(parts[y]["face"])
                hits[name] = hits.get(name, 0) + 1
                parts[x]["examples"].setdefault("contact_faces", [p,q] if x == i else [q,p])


def contains(outer, point):
    """Winding number by oriented solid angle for a closed nonintersecting outer shell."""
    a, b, c = (outer-point).transpose(1,0,2)
    la, lb, lc = (np.linalg.norm(t, axis=1) for t in (a,b,c))
    def dot(x,y):
        return np.einsum("ij,ij->i", x,y)
    denom = la*lb*lc + dot(a,b)*lc + dot(b,c)*la + dot(c,a)*lb
    angle = 2*np.arctan2(dot(a,np.cross(b,c)), denom).sum()
    return abs(angle) > 2*math.pi


def judge(t, expect, basis, front):
    t["expected"] = expect
    issues = t["failures"]
    if not issues:
        side = t[basis+"_winding"]
        if expect == "auto":
            if side != "outward" or t["nested_in"]:
                t["unknowns"].append("Specify open, closed or cavity intent")
        elif expect == "open":
            if not t["boundary_edges"]:
                issues.append("Expected an open sheet")
            elif front is not None:
                direction = t["mean_normal_world"]
                if direction is None:
                    t["unknowns"].append("No stable mean normal")
                elif np.dot(front, direction) <= 0:
                    issues.append("Mean world normal faces away from requested front")
        elif t["boundary_edges"]:
            issues.append("Expected a closed surface")
        elif side != ("outward" if expect == "closed" else "inward"):
            issues.append(f"Unexpected {basis} winding ({side})")
    status(t)


def inspect(obj, plan, graph, unit, area_eps, row):
    if isinstance(plan, str):
        plan = dict(expect=plan)
    need(isinstance(plan, dict) and not set(plan)-{"expect","by_face","count","basis","front","separate"},
         "Use expect, by_face, count, basis, front and/or separate")
    need(type(plan.get("separate", False)) == bool, "separate must be boolean")
    need(isinstance(plan.get("by_face",{}),dict), "by_face must map face indices to expectations")
    mode, basis = plan.get("expect", "auto"), plan.get("basis", "world")
    need(mode in MODES and basis in ("world","mesh"), "Unknown expectation or basis")
    front = plan.get("front")
    if front is not None:
        front = np.asarray(front, float)
        need(mode == "open" and front.shape == (3,) and np.isfinite(front).all() and
             np.linalg.norm(front) > 0, "Use a nonzero world front direction for open sheets")
    ev = obj.evaluated_get(graph)
    mesh = ev.data
    need(mesh and len(mesh.polygons), "Empty surface")
    matrix = np.asarray(ev.matrix_world, dtype=float)
    linear, translation = matrix[:3,:3], matrix[:3,3]*unit
    det = float(np.linalg.det(linear))
    need(np.isfinite(matrix).all() and det != 0., "Nonfinite or singular transform")
    # Keep the world translation out of the triangle products and BVH for precision.
    verts = read_values(mesh.vertices,"co",np.float32,3) @ linear.T * unit
    need(np.isfinite(verts).all(), "Nonfinite vertices")
    origin = verts.mean(axis=0)
    verts -= origin
    translation += origin
    triangles = read_values(mesh.loop_triangles,"vertices",np.int32,3)
    polygons = read_values(mesh.loop_triangles,"polygon_index",np.int32)
    need(len(triangles), "No surface triangles")
    groups, owners = topology(mesh, row)
    parts = [g[0] for g in groups]
    row.update(basis=basis, reflected=det < 0, determinant=det, visible=obj.visible_get(),
               evaluated_faces=len(mesh.polygons), count=len(parts))
    if "count" in plan:
        need(type(plan["count"]) == int and plan["count"] > 0, "Expected positive component count")
        if len(parts) != plan["count"]:
            row["failures"].append(f"Expected {plan['count']} components, found {len(parts)}")
    overrides = {}
    for name, kind in plan.get("by_face", {}).items():
        face = int(name)
        need(0 <= face < len(owners) and kind in MODES, "Invalid by_face selector")
        index = int(owners[face])
        need(index not in overrides, "Two selectors point into the same component")
        overrides[index] = kind
    row["parts"] = parts
    for part in parts:
        part["self_intersections"] = 0
    intersections(verts, triangles, polygons, owners, parts)
    row["cross_component_face_pairs"] = sum(sum(t["contacts"].values()) for t in parts)//2
    if row["cross_component_face_pairs"] and plan.get("separate"):
        row["failures"].append("Components intersect")
    order = np.argsort(owners[polygons], kind="stable")
    indices = np.split(order, np.cumsum(np.bincount(owners[polygons], minlength=len(groups)))[:-1])
    bounds = []
    for (t,ids), ii in zip(groups, indices):
        points = verts[ids]
        lo, hi = points.min(axis=0), points.max(axis=0)
        bounds.append((lo,hi))
        t["bounds_m"] = [(lo+translation).tolist(), (hi+translation).tolist()]
        t["sample_m"] = (verts[mesh.polygons[t["face"]].vertices[0]]+translation).tolist()
        t.update(signed_volume_m3=None, world_winding=None, mesh_winding=None)
        if not len(ii):
            t["failures"].append("Missing triangulation")
            continue
        a,b,c = (verts[triangles[ii]]-(lo+hi)/2).transpose(1,0,2)
        normals = np.cross(b-a,c-a)
        areas = np.linalg.norm(normals, axis=1)*.5
        t["area_m2"] = float(areas.sum())
        bad = np.unique(polygons[ii][areas <= area_eps])
        t["degenerate_faces"] = len(bad)
        if len(bad):
            t["examples"]["degenerate_faces"] = bad[:3].tolist()
        for key, sample in t["examples"].items():
            if key in ("boundary_edges","crossing_triangles"):
                continue
            if key in ("direction_conflicts","nonmanifold_edges"):
                group = mesh.edges[sample[0]].vertices
            elif key == "nonmanifold_vertices":
                group = [sample[0]]
            else:
                group = mesh.polygons[sample[0]].vertices
            t.setdefault("locations_m",{})[key] = (verts[list(group)].mean(axis=0)+translation).tolist()
        for field in ("nonmanifold_edges","direction_conflicts","nonmanifold_vertices",
                      "duplicate_faces","degenerate_faces","self_intersections"):
            if t[field]:
                t["failures"].append(field)
        if t["boundary_edges"]:
            avg = normals.sum(axis=0)
            length = float(np.linalg.norm(avg))
            t["mean_normal_world"] = (avg/length).tolist() if length > 2.e-6*t["area_m2"] else None
        elif not t["failures"]:
            volume = float(np.einsum("ij,ij->", a, normals))/6
            if abs(volume) <= np.linalg.norm(hi-lo)**3 * 1.e-13:
                t["failures"].append("Indeterminate enclosed volume")
                continue
            t.update(signed_volume_m3=volume, world_winding="outward" if volume>0 else "inward",
                     mesh_winding="outward" if (volume>0)==(det>0) else "inward")
    closed = np.array([t["signed_volume_m3"] is not None for t in parts])
    lower,upper = np.asarray(bounds).transpose(1,0,2)
    for i in np.flatnonzero(closed):
        low, high = bounds[i]
        candidates = closed & (lower <= low).all(1) & (upper >= high).all(1)
        for j in np.flatnonzero(candidates):
            if i == j or str(parts[j]["face"]) in parts[i]["contacts"]:
                continue
            if contains(verts[triangles[indices[j]]], verts[groups[i][1][0]]):
                parts[i]["nested_in"].append(parts[j]["face"])
    for i,t in enumerate(parts):
        judge(t, overrides.get(i, mode), basis, front)
    row["summary"] = dict(Counter(t["world_winding"] or ("invalid" if t["failures"] and
                                  not t["boundary_edges"] else "open") for t in parts))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--frame", type=int)
    args = parser.parse_args(sys.argv[sys.argv.index("--")+1:] if "--" in sys.argv else [])
    need(bpy.app.background and bpy.data.filepath, "Open a saved blend in background mode")
    source = Path(bpy.data.filepath)
    need(args.report.suffix.lower() == ".json" and all(
        args.report.resolve() != p.resolve() and not (args.report.exists() and args.report.samefile(p))
        for p in (source,args.spec)), "Supply a distinct JSON report path")
    report = dict(status="UNKNOWN", source=source.name, blender=bpy.app.version_string, objects={})
    try:
        with source.open("rb") as stream:
            report["source_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        raw = args.spec.read_bytes()
        report["spec_sha256"] = hashlib.sha256(raw).hexdigest()
        spec = json.loads(raw.decode("utf-8-sig"))
        need(not set(spec)-{"objects","area_epsilon_m2"} and isinstance(spec["objects"],dict)
             and spec["objects"], "Specify nonempty objects and optional area_epsilon_m2")
        area_eps = spec.get("area_epsilon_m2", 1.e-16)
        need(type(area_eps) in (int,float) and math.isfinite(area_eps) and area_eps>=0, "Bad area epsilon")
        scene = bpy.context.scene
        if args.frame is not None:
            scene.frame_set(args.frame)
        unit = scene.unit_settings.scale_length
        graph = bpy.context.evaluated_depsgraph_get()
        report.update(frame=scene.frame_current+scene.frame_subframe, metres_per_unit=unit, area_epsilon_m2=area_eps)
        for name,plan in spec["objects"].items():
            row = report["objects"][name] = dict(failures=[], unknowns=[], parts=[])
            try:
                obj = bpy.context.view_layer.objects.get(name)
                need(obj and obj.type == "MESH", "No mesh in active view layer")
                inspect(obj,plan,graph,unit,area_eps,row)
            except (ValueError,TypeError,KeyError,IndexError) as exc:
                row["unknowns"].append(str(exc))
            status(row, row["parts"])
            print("ORIENTATION", row["status"], name, row.get("summary",{}), *row["failures"],
                  *row["unknowns"], flush=True)
        status(report, report["objects"].values())
    except Exception as exc:
        report.update(error=str(exc),status="UNKNOWN")
        raise
    finally:
        args.report.write_text(json.dumps(report,indent=2,allow_nan=False)+"\n", encoding="utf8")
    if report["status"] != "PASS":
        raise RuntimeError("Orientation check "+report["status"]+". Inspect the report.")


if __name__ == "__main__":
    main()
