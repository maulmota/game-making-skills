"""Fresh-process measurement. Reads saved Curves and evaluated geometry only."""
import argparse
from bisect import bisect_left, bisect_right
import json
import math
from pathlib import Path
import sys

try:
    import bpy
    from mathutils import Matrix, geometry
except ModuleNotFoundError:
    bpy = None

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from curve_files import hair_stamp, report, skin_stamp, unused


def require(condition, msg):
    if not condition:
        raise RuntimeError(msg)


def sample(mesh, world, uv_name, targets):
    # Reconstruct from the evaluated surface without the generator's mapping code.
    corners = mesh.attributes[uv_name].data
    ordered=sorted(range(len(targets)),key=lambda i:targets[i].x)
    xs=[targets[i].x for i in ordered]
    anchors=[None]*len(targets)
    mesh.calc_loop_triangles()
    for face in mesh.loop_triangles:
        abc = [corners[i].vector.copy() for i in face.loops]
        lo,hi=bisect_left(xs,min(v.x for v in abc)),bisect_right(xs,max(v.x for v in abc))
        if lo==hi:
            continue
        y0,y1=min(v.y for v in abc),max(v.y for v in abc)
        for idx in ordered[lo:hi]:
            uv=targets[idx]
            if uv.y<y0 or uv.y>y1 or not geometry.intersect_point_tri_2d(uv,*abc):
                continue
            require(anchors[idx] is None,f"Ambiguous UV {tuple(uv)}")
            a,b,c = [world @ mesh.vertices[i].co for i in face.vertices]
            root = geometry.barycentric_transform(uv.to_3d(),
                     *(p.to_3d() for p in abc),a,b,c)
            x = (b-a).normalized()
            n = x.cross(c-a).normalized()
            # A quad's active diagonal or first corner can change in a bend.
            # Transport along U as a second estimate that survives edge reorder.
            du,dv = abc[1]-abc[0],abc[2]-abc[0]
            det=du.x*dv.y-du.y*dv.x
            require(det != 0. and n.length_squared > .99, f"Degenerate patch at {tuple(uv)}")
            u=(((b-a)*dv.y-(c-a)*du.y)/det).normalized()
            require(u.length_squared > .99, f"Degenerate U at {tuple(uv)}")
            def basis(t):
                return Matrix((t,n.cross(t),n)).transposed()
            anchors[idx]=root, (basis(x),basis(u),tuple(face.vertices),tuple(uv))
    require(all(a is not None for a in anchors),"Uncovered root on evaluated UV map")
    return anchors


def measured(skin, group, uv_name, graph):
    surface = skin.evaluated_get(graph)
    mesh = surface.data
    ob = bpy.data.objects[group["name"]].evaluated_get(graph)
    attr = ob.data.attributes
    positions = attr["position"].data
    uv = attr["surface_uv_coordinate"].data
    sizes = group["sizes"]
    require(len(uv) == len(sizes) and len(positions) == sum(sizes), "Point count changed")
    anchors=sample(mesh, surface.matrix_world, uv_name,[p.vector.copy() for p in uv])
    offset = 0
    for i,size in enumerate(sizes):
        target, axes = anchors[i]
        a,b = [ob.matrix_world @ positions[j].vector for j in (offset,offset+size-1)]
        yield a,b,target,axes
        offset += size


def metrics(rows, base):
    gaps, roots, tips, turns, lengths, predicted = [],[],[],[],[],[]
    along_u, changed = [], []
    for i, ((a,b,target,axes),(a0,b0,_,initial)) in enumerate(zip(rows,base)):
        R,T,ids,uv=axes
        R0,T0,old,_=initial
        if ids!=old:
            changed.append(i)
        along_u.append((b-(target+T @ T0.transposed() @ (b0-a0))).length)
        v,v0 = b-a,b0-a0
        gaps.append((a-target).length)
        roots.append((a-a0).length)
        tips.append((b-b0).length)
        turns.append(math.degrees(v.angle(v0)))
        lengths.append(abs(v.length-v0.length))
        predicted.append((b-(target+R @ R0.transposed() @ v0)).length)
    mean = lambda x: sum(x)/len(x)
    def detail(i):
        return dict(strand=i,uv=list(rows[i][3][3]),was=list(base[i][3][2]),
                    now=list(rows[i][3][2]),edge_mm=1000*predicted[i],u_mm=1000*along_u[i])
    return dict(count=len(rows), max_root_gap_mm=1000*max(gaps),
                mean_root_travel_mm=1000*mean(roots), min_root_travel_mm=1000*min(roots),
                mean_tip_travel_mm=1000*mean(tips), min_tip_travel_mm=1000*min(tips),
                mean_turn_deg=mean(turns), max_length_drift_mm=1000*max(lengths),
                max_tip_vs_triangle_frame_mm=1000*max(predicted),
                max_tip_vs_uv_frame_mm=1000*max(along_u),
                p99_tip_vs_uv_frame_mm=1000*sorted(along_u)[math.ceil(.99*len(rows))-1],
                triangle_changes=len(changed),
                worst_by_edge=detail(predicted.index(max(predicted))),
                worst_by_uv=detail(along_u.index(max(along_u))))


def main():
    parser = argparse.ArgumentParser(prog="verify_roots.py", allow_abbrev=False,
        description="Measure the reopened result against its build record. The demo also exercises motion.")
    parser.add_argument("--build",required=True,help="Build JSON from make_curves.py")
    parser.add_argument("--report",required=True,help="Unused .json filename for measured results")
    parser.add_argument("--frames",nargs="+",type=int,help="Additional timeline poses to check on a custom skin")
    parser.add_argument("--min-travel-mm",type=float,help="Require every group to move this far at a sampled frame")
    args = parser.parse_args(sys.argv[sys.argv.index("--")+1:] if "--" in sys.argv else sys.argv[1:])
    if bpy is None or not bpy.app.background or not bpy.data.filepath:
        parser.error("Reopen the saved result in background Blender")
    log = unused(args.report, ".json")
    data = json.loads(Path(args.build).read_text(encoding="utf-8-sig"))
    require(type(data["demo"]) is bool and data["groups"] and
            len({g["name"] for g in data["groups"]})==len(data["groups"]) and
            all(g["sizes"] and all(type(n) is int and n>=2 for n in g["sizes"]) for g in data["groups"]),
            "Invalid build record")
    skin = bpy.data.objects[data["surface"]]
    scene=bpy.context.scene
    scale=scene.unit_settings.scale_length
    require(abs(scale-data["unit_m"])<1e-9,"Scene scale changed")
    if args.frames:
        require(not data["demo"] and len(set(args.frames))==len(args.frames)
                and all(scene.frame_start<=f<=scene.frame_end for f in args.frames),
                "Use distinct frames in a real skin's saved timeline")
    if args.min_travel_mm is not None:
        require(args.frames and math.isfinite(args.min_travel_mm) and args.min_travel_mm>0,
                "Provide --frames and a positive --min-travel-mm")
    require(skin_stamp(skin) == data["source"] and skin.add_rest_position_attribute,
            "Skin, UVs, materials or rest position flag changed")
    for g in data["groups"]:
        ob = bpy.data.objects[g["name"]]
        require(ob.type == "CURVES" and ob.parent == skin and ob.data.surface == skin and
                ob.data.surface_uv_map == data["uv"], f"Lost binding on {ob.name}")
        require(hair_stamp(ob) == g["stamp"], f"Strand data changed on {ob.name}")
        slots = [x.value for x in ob.data.attributes["material_index"].data]
        require(slots.count(1) == g["light"] and set(slots) <= {0,1}, "Lost colour variation")
    states = [("saved",0,0)]
    if data["demo"]:
        states = [("rest",0,0),("smile",1,0),("bend",0,18),("combined",1,18)]
    elif args.frames:
        states.extend((str(f),0,0) for f in args.frames)
    samples, results, failures = {},{},[]
    for label,smile,angle in states:
        if data["demo"]:
            skin.data.shape_keys.key_blocks["Smile"].value = smile
            bpy.data.objects["Patch rig"].pose.bones["Flex"].rotation_euler.x = math.radians(angle)
        elif label!="saved":
            scene.frame_set(int(label))
        bpy.context.view_layer.update()
        graph = bpy.context.evaluated_depsgraph_get()
        require(len(skin.evaluated_get(graph).data.vertices)==data["rest_vertices"],"Subdivision or topology changed")
        results[label] = {}
        for g in data["groups"]:
            name = g["name"]
            rows = list(measured(skin,g,data["uv"],graph))
            m = metrics(rows,samples.setdefault(name,rows))
            for field in m:
                if field.endswith("_mm"):
                    m[field] *= scale
                elif field.startswith("worst_by_"):
                    for key in ("edge_mm","u_mm"):
                        m[field][key] *= scale
            results[label][name] = m
            ok = m["max_root_gap_mm"] < .03
            if smile or angle:
                ok &= (m["min_root_travel_mm"] > .1 and m["min_tip_travel_mm"] > .1
                       and m["max_length_drift_mm"] < .03
                       and m["max_tip_vs_triangle_frame_mm"] < .65)
            if angle:
                ok &= m["mean_turn_deg"] > 1.
            if not ok:
                failures.append([label,name])
    if args.min_travel_mm is not None:
        for name in samples:
            best=max(min(state[name]["min_tip_travel_mm"],state[name]["min_root_travel_mm"])
                     for state in results.values())
            if best<args.min_travel_mm:
                failures.append(["insufficient motion",name])
    report(log,dict(passed=not failures, failures=failures, measures=results,unit_m=scale,
                    required_travel_mm=args.min_travel_mm))
    require(not failures, f"Motion check failed for {failures}. See {log}")
    print("Passed", list(results), "in",log)


if __name__ == "__main__":
    main()
