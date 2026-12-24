"""Create native hair Curves on a saved mesh. Run in background Blender 5.3."""
import argparse
import json
import math
from pathlib import Path
import random
import sys

try:
    import bpy
    from mathutils import Vector
except ModuleNotFoundError:
    bpy = None  # --help and --check also run in ordinary Python.

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from curve_files import hair_stamp, publish, report, skin_stamp, unused


def recipe_file(path):
    """Validate the small input contract before touching any scene."""
    def fields(d, required, optional=""):
        req = set(required.split())
        if not isinstance(d,dict) or req - d.keys() or d.keys()-req-set(optional.split()):
            raise ValueError(f"Expected {required} with optional {optional or 'no extra fields'}")

    def numbers(vals,n):
        if not isinstance(vals,list) or len(vals)!=n or any(
                type(x) not in (int,float) or not math.isfinite(x) or abs(x)>1e12 for x in vals):
            raise ValueError(f"Expected {n} finite numbers in a practical coordinate range")
        return vals

    def valid_name(x):
        return isinstance(x,str) and bool(x.strip()) and all(ord(c)>=32 for c in x)

    d = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    fields(d,"surface groups","uv_map seed")
    if not valid_name(d["surface"]) or not valid_name(d.get("uv_map","active")):
        raise ValueError("Supply a mesh name and optionally a nonempty UV map name")
    if type(d.get("seed",0)) is not int or not isinstance(d["groups"],list) or not d["groups"]:
        raise ValueError("Use an integer seed and a nonempty groups array")
    used = set()
    for g in d["groups"]:
        fields(g,"name guides diameter dark light","copies scatter_uv turn_deg scale_jitter light_every")
        name = g["name"]
        if not valid_name(name) or len(name.encode())>48 or name in used or name==d["surface"]:
            raise ValueError("Use unique group names up to 48 UTF-8 bytes")
        used.add(name)
        count,step = g.get("copies",1),g.get("light_every",0)
        scatter = numbers(g.get("scatter_uv",[0,0]),2)
        turn,jitter = numbers([g.get("turn_deg",0),g.get("scale_jitter",0)],2)
        width,tip = numbers(g["diameter"],2)
        if (type(count) is not int or not 1<=count<=128 or type(step) is not int or step<0
                or not 0<tip<=width or not 0<=jitter<.9 or not 0<=turn<=180
                or min(scatter)<0 or (count>1 and max(scatter)==0)):
            raise ValueError(f"Check copies, scatter, diameters and variation on {name}")
        for slot in ("dark","light"):
            if any(v<0 or v>1 for v in numbers(g[slot],3)):
                raise ValueError(f"Use linear RGB in [0,1] for {name} {slot}")
        if not isinstance(g["guides"],list) or not g["guides"]:
            raise ValueError(f"Missing guides on {name}")
        for guide in g["guides"]:
            fields(guide,"uv points")
            numbers(guide["uv"],2)
            pts = guide["points"]
            if not isinstance(pts,list) or not 2<=len(pts)<=64:
                raise ValueError("Each guide needs 2 to 64 points")
            for point in pts:
                numbers(point,3)
            if pts[0]!=[0,0,0] or pts[-1]==pts[0] or any(a==b for a,b in zip(pts,pts[1:])):
                raise ValueError("Start at [0,0,0], use distinct consecutive points and a separate tip")
    return d


def cross(a, b):
    return a.x*b.y - a.y*b.x


def triangles(mesh, uv):
    mesh.calc_loop_triangles()
    attr = mesh.attributes[uv].data
    for tri in mesh.loop_triangles:
        a, b, c = [attr[i].vector.copy() for i in tri.loops]
        b, c = b-a, c-a
        det = cross(b,c)
        if abs(det) > 1e-12:
            yield a, b, c, det, tuple(tri.vertices)


class Atlas:
    """Coarse UV bins. Final containment always uses the original triangles."""
    def __init__(self,rows):
        self.bins={}
        self.large=[]
        self.n=64
        for row in rows:
            a,b,c,_,_=row
            v=(a,a+b,a+c)
            # pad for boundary tests and float32 subtractions in the mesh UV
            x0,y0=self.cell(min(p.x for p in v)-2.e-6,min(p.y for p in v)-2.e-6)
            x1,y1=self.cell(max(p.x for p in v)+2.e-6,max(p.y for p in v)+2.e-6)
            if (x1-x0+1)*(y1-y0+1)>1024:
                self.large.append(row)
                continue
            for x in range(x0,x1+1):
                for y in range(y0,y1+1):
                    self.bins.setdefault((x,y),[]).append(row)

    def cell(self,x,y):
        return (math.floor(x*self.n),math.floor(y*self.n))

    def nearby(self,point):
        yield from self.bins.get(self.cell(*point),())
        yield from self.large


def frame(rest, atlas, uv):
    """Find one interior hit. Use increasing U, orthogonalized V and outward N."""
    hits = []
    candidates=atlas.nearby(uv) if isinstance(atlas,Atlas) else atlas
    for a,b,c,det,ids in candidates:
        delta = uv-a
        s,t = cross(delta,c)/det, cross(b,delta)/det
        if min(s,t,1.-s-t) >= -1e-6:
            hits.append((b,c,det,ids,s,t))
    if len(hits) != 1 or min(hits[0][-2:]) < 1e-5 or sum(hits[0][-2:]) > .99999:
        raise ValueError(f"Move UV {tuple(uv)} into a unique triangle interior ({len(hits)} hits)")
    b,c,det,ids,s,t = hits[0]
    p,q,r = [rest[i] for i in ids]
    e,f = q-p, r-p
    n = e.cross(f).normalized()
    u = ((e*c.y-f*b.y)/det).normalized()
    v = n.cross(u) * (1. if det > 0. else -1.)
    if min(n.length, u.length, v.length) < .99:
        raise ValueError("Degenerate surface triangle")
    return p+e*s+f*t, u, v, n


def strands(rest, atlas, group, rng):
    count = group.get("copies",1)
    scatter = Vector(group.get("scatter_uv",[0,0]))
    turn = group.get("turn_deg",0)
    jitter = group.get("scale_jitter",0)
    width, tip = Vector(group["diameter"])
    every = group.get("light_every",0)
    index = 0
    for guide in group["guides"]:
        centre = Vector(guide["uv"])
        offsets = [Vector(x) for x in guide["points"]]
        for i in range(count):
            uv = centre.copy()
            angle, scale = 0., 1.
            if i:
                a = rng.random()*math.tau
                radius = math.sqrt(rng.random())
                uv += Vector((scatter.x*math.cos(a), scatter.y*math.sin(a))) * radius
                angle = math.radians(rng.uniform(-turn,turn))
                scale += rng.uniform(-jitter,jitter)
            p,u,v,n = frame(rest,atlas,uv)
            x = u*math.cos(angle) + v*math.sin(angle)
            y = v*math.cos(angle) - u*math.sin(angle)
            points = [p+(x*a+y*b+n*c)*scale for a,b,c in offsets]
            radii = [.5*(width+(tip-width)*k/(len(points)-1)) for k in range(len(points))]
            index += 1
            yield uv, points, radii, int(bool(every) and index % every == 0)


def node_group():
    tree = bpy.data.node_groups.new("Surface motion", "GeometryNodeTree")
    for side in ("INPUT","OUTPUT"):
        tree.interface.new_socket(name="Geometry", in_out=side, socket_type="NodeSocketGeometry")
    src = tree.nodes.new("NodeGroupInput")
    deform = tree.nodes.new("GeometryNodeDeformCurvesOnSurface")
    dst = tree.nodes.new("NodeGroupOutput")
    src.location.x, dst.location.x = -240., 260.
    tree.links.new(src.outputs[0], deform.inputs[0])
    tree.links.new(deform.outputs[0], dst.inputs[0])
    return tree


def add(skin, rest, atlas, uv_name, group, seed, tree):
    name = group["name"]
    if name in bpy.data.objects:
        raise ValueError(f"Choose an unused short object name: {name!r}")
    rows = list(strands(rest, atlas, group, random.Random(seed)))
    hair = bpy.data.hair_curves.new(name)
    ob = bpy.data.objects.new(name, hair)
    bpy.context.scene.collection.objects.link(ob)
    ob.parent = skin  # Same local coordinates, with no inverse bind or double skinning.
    hair.surface, hair.surface_uv_map = skin, uv_name
    for slot in ("dark","light"):
        rgb = Vector(group[slot])
        mat = bpy.data.materials.new(name+" "+slot)
        mat.diffuse_color = (*rgb,1.)
        if mat.node_tree is None:
            mat.use_nodes = True
        bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        bsdf.inputs["Base Color"].default_value = mat.diffuse_color
        bsdf.inputs["Roughness"].default_value = .53
        hair.materials.append(mat)
    hair.add_curves([len(row[1]) for row in rows])
    hair.attributes["position"].data.foreach_set("vector", [v for _,ps,_,_ in rows for p in ps for v in p])
    for key, kind, domain, field, values in [
        ("radius","FLOAT","POINT","value",[r for _,_,rs,_ in rows for r in rs]),
        ("surface_uv_coordinate","FLOAT2","CURVE","vector",[v for uv,_,_,_ in rows for v in uv]),
        ("material_index","INT","CURVE","value",[i for *_,i in rows])]:
        attr = hair.attributes.get(key) or hair.attributes.new(key,kind,domain)
        attr.data.foreach_set(field,values)
    ob.modifiers.new("Follow UV surface", "NODES").node_group = tree
    hair.update_tag()
    return dict(name=ob.name, sizes=[len(row[1]) for row in rows],
                light=sum(row[3] for row in rows), stamp=hair_stamp(ob))


def main():
    parser = argparse.ArgumentParser(prog="make_curves.py",allow_abbrev=False,
        description="Bind a JSON groom to the open mesh in background Blender 5.3.",
        epilog="After --python make_curves.py -- pass --recipe, --out and --report. Use unused filenames.")
    parser.add_argument("--recipe", required=True, help="UTF-8 JSON guide recipe")
    parser.add_argument("--check", action="store_true", help="Validate the recipe only, even without Blender")
    parser.add_argument("--demo", action="store_true", help="Create a test skin in an empty factory startup")
    parser.add_argument("--out", help="New .blend in an existing directory")
    parser.add_argument("--report", help="New .json build record for verify_roots.py")
    args = parser.parse_args(sys.argv[sys.argv.index("--")+1:] if "--" in sys.argv else sys.argv[1:])
    try:
        recipe = recipe_file(args.recipe)
        if args.check:
            if args.demo or args.out or args.report:
                parser.error("--check only accepts --recipe")
            print("Valid recipe,",sum(len(g["guides"])*g.get("copies",1) for g in recipe["groups"]),
                  "strands. UV coverage requires the mesh.")
            return
        if not args.out or not args.report or bpy is None or not bpy.app.background:
            parser.error("Build in background Blender with --out and --report")
        dst = unused(args.out, ".blend")
        log = unused(args.report, ".json")
    except (OSError,ValueError,OverflowError) as error:
        parser.error(str(error))
    if args.demo:
        import curve_demo
        curve_demo.build()
    elif not bpy.data.filepath:
        raise ValueError("Open a saved skin .blend or pass --demo")
    skin = bpy.context.view_layer.objects[recipe["surface"]]
    if skin.type != "MESH" or skin.mode != "OBJECT" or skin.library or not skin.data.uv_layers.active:
        raise ValueError("Use a local mesh in object mode with an active UV map")
    if any(m.type not in {"ARMATURE","SUBSURF"} for m in skin.modifiers) or "rest_position" in skin.data.attributes:
        raise ValueError("Use a clean base cage with shape keys and optional armature and subdivision modifiers")
    for m in skin.modifiers:
        if not (m.show_viewport and m.show_render):
            raise ValueError("Enable matching viewport and render modifiers for the target")
        if m.type=="SUBSURF" and (m.levels!=m.render_levels or getattr(m,"use_adaptive_subdivision",False)):
            raise ValueError("Use fixed matching subdivision levels on the target")
    if bpy.context.scene.render.use_simplify:
        raise ValueError("Disable render simplification to keep the same subdivision levels")
    before = skin_stamp(skin)
    uv = recipe.get("uv_map", before["active_uv"])
    if uv not in skin.data.uv_layers or not recipe["groups"]:
        raise ValueError("Missing UV map or groups")
    skin.add_rest_position_attribute = True
    bpy.context.view_layer.update()
    mesh=skin.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
    attr=mesh.attributes.get("rest_position")
    if attr is None or attr.domain!="POINT" or len(attr.data)!=len(mesh.vertices):
        raise ValueError("Missing evaluated rest_position on the target skin")
    # The deformation node looks up the *source* UV on the unmodified
    # surface. It then moves the strand to the evaluated UV on its own.
    # Using the subdivided rest_position for both adds the smoothing offset
    # twice. A posed local vertex likewise applies the saved pose twice.
    rest=[v.co.copy() for v in skin.data.vertices]
    atlas = Atlas(triangles(skin.data,uv))
    evaluated_count=len(mesh.vertices)
    tree = node_group()
    groups = [add(skin,rest,atlas,uv,g,int(recipe.get("seed",0))+i,tree)
              for i,g in enumerate(recipe["groups"])]
    bpy.context.view_layer.update()
    if skin_stamp(skin) != before:
        raise RuntimeError("Skin geometry, UVs or material slots changed")
    publish(bpy,dst)
    report(log,dict(demo=args.demo, surface=skin.name, uv=uv, source=before, groups=groups,
                    cage_vertices=len(rest), rest_vertices=evaluated_count,
                    unit_m=bpy.context.scene.unit_settings.scale_length))
    print("Saved",dst,"with",sum(len(g["sizes"]) for g in groups),"strands")


if __name__ == "__main__":
    main()
