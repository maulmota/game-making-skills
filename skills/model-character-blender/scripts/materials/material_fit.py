"""Assemble a packed, opaque Blender material per selected object slot.

Only main() imports bpy. The schema and path checks run on stock Python too.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import uuid


def require(ok, why):
    if not ok:
        raise ValueError(why)


def unique_keys(pairs):
    result = {}
    for k, v in pairs:
        require(k not in result, f"Duplicate JSON key {k!r}")
        result[k] = v
    return result


def number(x):
    return type(x) in (int, float) and math.isfinite(x)


def unit(x):
    return number(x) and 0 <= x <= 1


def text(x):
    return type(x) is str and x and x == x.strip() and all(ord(c) >= 32 for c in x)


def texture(root, ref):
    require(text(ref) and not any(c in ref for c in '\\:<>*?"|'), f"Invalid texture path {ref!r}")
    pieces = ref.split('/')
    require(all(s and s not in ('.', '..') and not s.endswith((' ', '.')) for s in pieces),
            f"Expected a relative texture path under the JSON folder, got {ref!r}")
    resolved = root.joinpath(*pieces).resolve(strict=True)
    require(resolved.is_relative_to(root) and resolved.is_file(), f"External or invalid texture {ref!r}")
    return resolved


def recipes(spec):
    spec = Path(spec).resolve(strict=True)
    doc = json.loads(spec.read_text(encoding='utf-8-sig'), object_pairs_hook=unique_keys)
    require(type(doc) is dict and set(doc) == {'version', 'materials'}
            and type(doc['version']) is int and doc['version'] == 1, "Expected version 1 and materials")
    require(type(doc['materials']) is list and doc['materials'], "Expected a nonempty materials list")
    result = {}
    required = {'mesh', 'slot', 'uv', 'color'}
    allowed = required | {'confidence', 'fallback', 'roughness', 'metallic', 'normal_gl', 'height'}
    for i, row in enumerate(doc['materials']):
        require(type(row) is dict and required <= row.keys() <= allowed, f"Invalid fields in entry {i}")
        require(text(row['mesh']) and text(row['uv']) and type(row['slot']) is int and row['slot'] >= 0,
                f"Invalid mesh, slot or UV in entry {i}")
        key = row['mesh'], row['slot']
        require(key not in result, f"Duplicate target {key}")
        require(('confidence' in row) == ('fallback' in row), f"{key} needs confidence and fallback together")
        if 'fallback' in row:
            rgb = row['fallback']
            require(type(rgb) is list and len(rgb) == 3 and all(map(unit, rgb)), f"Invalid fallback on {key}")
        require(not ('normal_gl' in row and 'height' in row), f"Choose one normal source for {key}")
        if 'height' in row:
            h = row['height']
            require(type(h) is dict and set(h) == {'image','distance_m'} and number(h['distance_m'])
                    and h['distance_m'] > 0, f"Invalid physical bump height on {key}")
            row['distance_m'], row['height'] = h['distance_m'], h['image']
        row.setdefault('roughness', .55)
        row.setdefault('metallic', 0.)
        for k in ('color', 'confidence', 'roughness', 'metallic', 'normal_gl', 'height'):
            if k in row and not (k in ('roughness', 'metallic') and unit(row[k])):
                row[k] = texture(spec.parent, row[k])
        result[key] = row
    return result


def paths(mode, original, output):
    src = Path(original).resolve(strict=True)
    dst = Path(output).absolute()
    require(src.suffix.lower() == dst.suffix.lower() == '.blend' and src.is_file(),
            "Supply an existing source .blend and a second .blend path")
    require(dst.parent.is_dir(), f"Missing output parent {dst.parent}")
    if mode == 'build':
        require(not os.path.lexists(dst), f"Refusing to overwrite {dst}")
    else:
        require(dst.is_file() and not dst.samefile(src), "Check needs a separate assembled file")
    return src, dst


def target(bpy, row):
    name, i, uv = row['mesh'], row['slot'], row['uv']
    obj = bpy.data.objects.get(name)
    require(obj and obj.type == 'MESH' and not obj.library and obj.users_scene,
            f"Expected a local mesh object in a scene named {name!r}")
    require(i < len(obj.material_slots), f"Missing slot {i} on {name!r}")
    mesh = obj.data
    layer = mesh.uv_layers.get(uv)
    require(layer and len(layer.uv) == len(mesh.loops), f"Missing UV layer {uv!r} on {name!r}")
    used = 0
    for face in mesh.polygons:
        if face.material_index != i:
            continue
        coords = [tuple(layer.uv[j].vector) for j in face.loop_indices]
        area = sum(x*v-y*u for (x,y),(u,v) in zip(coords, coords[1:]+coords[:1]))
        require(math.isfinite(area) and abs(area) > 1.e-14,
                f"Invalid UV face {face.index} on {name!r} slot {i}")
        used += 1
    require(used, f"No faces on {name!r} slot {i}")
    if 'height' in row:
        scales = {s.unit_settings.scale_length for s in obj.users_scene}
        require(len(scales) == 1 and min(scales) > 0, f"Inconsistent scene unit scales for {name!r}")
        row['distance'] = row['distance_m'] / min(scales)
    return obj.material_slots[i]


def socket(sockets, name):
    active = [s for s in sockets if s.name == name and s.enabled]
    require(len(active) == 1, f"Expected one enabled socket {name!r}")
    return active[0]


def space(role):
    return 'sRGB' if role == 'color' else 'Non-Color'


def assign(bpy, row, slot, cache):
    mat = bpy.data.materials.new(f"Surface {row['mesh']} {row['slot']}")
    mat['packed_surface_v1'] = True
    tree = mat.node_tree
    tree.nodes.clear()

    def node(kind, name, x, y):
        n = tree.nodes.new('ShaderNode'+kind)
        n.name = n.label = name
        n.location = x, y
        return n

    def wire(src, output, dst, inp):
        tree.links.new(socket(src.outputs,output), socket(dst.inputs,inp))

    def image(role, y):
        path, cs = row[role], space(role)
        key = path, cs
        if key not in cache:
            im = bpy.data.images.load(str(path), check_existing=False)
            require(im.source == 'FILE' and min(im.size) > 0, f"Cannot decode still image {path}")
            im.colorspace_settings.name = cs
            im.alpha_mode = 'NONE'
            im.pack()
            cache[key] = im
        n = node('TexImage',role,-870,y)
        n.image = cache[key]
        wire(uv, 'UV', n, 'Vector')
        return n

    def scalar(role, y):
        separate = node('SeparateColor',role+'_R',-520,y)
        separate.mode = 'RGB'
        wire(image(role,y),'Color',separate,'Color')
        return separate

    uv = node('UVMap','UV',-1150,0)
    uv.uv_map = row['uv']
    bsdf = node('BsdfPrincipled','Surface',0,340)
    out = node('OutputMaterial','Output',330,340)
    wire(bsdf,'BSDF',out,'Surface')
    rgb = image('color',680)
    if 'confidence' in row:
        mix = node('Mix','Pigment',-270,550)
        mix.data_type = 'RGBA'
        mix.blend_type = 'MIX'
        socket(mix.inputs,'A').default_value = (*row['fallback'],1.)
        wire(scalar('confidence',340),'Red',mix,'Factor')
        wire(rgb,'Color',mix,'B')
        wire(mix,'Result',bsdf,'Base Color')
    else:
        wire(rgb,'Color',bsdf,'Base Color')
    for role,y in [('roughness',0),('metallic',-340)]:
        if number(row[role]):
            bsdf.inputs[role.title()].default_value = row[role]
        else:
            wire(scalar(role,y),'Red',bsdf,role.title())
    if 'normal_gl' in row:
        normal = node('NormalMap','Relief',-270,-680)
        normal.space, normal.uv_map = 'TANGENT',row['uv']
        normal.inputs['Strength'].default_value = 1.
        wire(image('normal_gl',-680),'Color',normal,'Color')
        wire(normal,'Normal',bsdf,'Normal')
    elif 'height' in row:
        bump = node('Bump','Relief',-270,-680)
        bump.inputs['Distance'].default_value = row['distance']
        bump.inputs['Strength'].default_value = 1.
        wire(scalar('height',-680),'Red',bump,'Height')
        wire(bump,'Normal',bsdf,'Normal')
    previous = slot.material
    slot.link = 'OBJECT'
    slot.material = mat
    if previous and not previous.users:
        previous.use_fake_user = True


def inspect_slot(bpy, row, cache):
    """Walk the saved graph, even if source textures happen to remain online."""
    slot = target(bpy,row)
    mat = slot.material
    require(slot.link == 'OBJECT' and mat and mat.get('packed_surface_v1') and mat.node_tree is not None,
            f"Expected a generated object material on {row['mesh']} / {row['slot']}")
    tree = mat.node_tree
    seen = set()
    checked = set()

    def node(name, kind):
        n = tree.nodes.get(name)
        require(n and n.bl_idname == 'ShaderNode'+kind and not n.mute, f"Invalid node {name}")
        seen.add(name)
        return n

    def source(dst, inp, name, kind, output):
        links = socket(dst.inputs,inp).links
        n = node(name,kind)
        require(len(links)==1 and links[0].is_valid and not links[0].is_muted
                and links[0].from_socket == socket(n.outputs,output), f"Bad link to {dst.name}.{inp}")
        checked.add((dst.name,inp))
        return n

    def value(n, inp, want):
        s = socket(n.inputs,inp)
        got = s.default_value
        ok = math.isclose(got,want,rel_tol=1.e-5,abs_tol=1.e-9) if number(want) else (
             len(got)==len(want) and all(abs(x-y)<1.e-6 for x,y in zip(got,want)))
        require(not s.is_linked and ok, f"Unexpected value on {n.name}.{inp}")

    def mapped(dst, inp, role, scalar=False):
        if scalar:
            dst = source(dst,inp,role+'_R','SeparateColor','Red')
            require(dst.mode == 'RGB', f"Expected RGB separation on {role}")
            inp = 'Color'
        tex = source(dst,inp,role,'TexImage','Color')
        uv = source(tex,'Vector','UV','UVMap','UV')
        require(uv.uv_map == row['uv'] and not uv.from_instancer, f"Bad UV link on {role}")
        im = tex.image
        key = row[role],space(role)
        require(im and im.colorspace_settings.name == key[1] and im.alpha_mode == 'NONE'
                and len(im.packed_files)==1 and min(im.size)>0, f"Bad packed image on {role}")
        if key not in cache:
            require(hashlib.sha256(im.packed_file.data).digest() == hashlib.sha256(key[0].read_bytes()).digest(),
                    f"Packed bytes differ from {key[0]}")
            cache[key] = im
        require(im == cache[key], f"Duplicate image for {key[0]}")

    out = node('Output','OutputMaterial')
    require(out.is_active_output and out.target=='ALL', "Missing active material output")
    bsdf = source(out,'Surface','Surface','BsdfPrincipled','BSDF')
    value(bsdf,'Alpha',1.)
    if 'confidence' in row:
        mix = source(bsdf,'Base Color','Pigment','Mix','Result')
        require(mix.data_type=='RGBA' and mix.blend_type=='MIX', "Expected an RGB pigment blend")
        value(mix,'A',(*row['fallback'],1.))
        mapped(mix,'B','color')
        mapped(mix,'Factor','confidence',True)
    else:
        mapped(bsdf,'Base Color','color')
    for role in ('roughness','metallic'):
        if number(row[role]):
            value(bsdf,role.title(),row[role])
        else:
            mapped(bsdf,role.title(),role,True)
    if 'normal_gl' in row:
        n = source(bsdf,'Normal','Relief','NormalMap','Normal')
        require(n.space=='TANGENT' and n.uv_map==row['uv'], "Expected a tangent normal on the chosen UV")
        value(n,'Strength',1.)
        mapped(n,'Color','normal_gl')
    if 'height' in row:
        n = source(bsdf,'Normal','Relief','Bump','Normal')
        require(not n.invert, "Inverted bump")
        value(n,'Distance',row['distance'])
        value(n,'Strength',1.)
        mapped(n,'Height','height',True)
    require(len(tree.nodes)==len(seen) and len(tree.links)==len(checked), f"Unexpected graph on {mat.name}")
    return mat.name


def identity(data, rows):
    """Scene membership, original mesh slots, UV data and untouched object bindings."""
    from array import array
    def ref(x):
        return x.name_full if x else None
    def stamp(items, key, width, kind):
        buf = array(kind,[0]) * (len(items)*width)
        items.foreach_get(key, buf)
        return hashlib.sha256(buf).digest()
    scenes = {ref(s):(ref(s.camera),s.frame_start,s.frame_end,s.unit_settings.scale_length,
                      sorted(map(ref,s.objects))) for s in data.scenes}
    objects = {ref(o):(o.type,ref(o.data),ref(o.parent),[(i,s.link,ref(s.material))
               for i,s in enumerate(o.material_slots) if (o.name,i) not in rows]) for o in data.objects}
    meshes = {ref(m):([ref(x) for x in m.materials],stamp(m.vertices,'co',3,'f'),
              stamp(m.loops,'vertex_index',1,'i'),stamp(m.polygons,'material_index',1,'i'),
              [(uv.name,stamp(uv.uv,'vector',2,'f')) for uv in m.uv_layers]) for m in data.meshes if m.users}
    return scenes,objects,meshes


def existing_graphs(data):
    """Retain original top-level nodes, wiring, image roles and socket defaults."""
    def default(s):
        v = getattr(s,'default_value',None)
        if v is None or type(v) in (bool,int,float,str):
            return v
        if hasattr(v,'name_full'):
            return v.name_full
        try:
            return tuple(float(x) for x in v)
        except (TypeError, ValueError):
            return type(v).__name__

    def signature(n):
        im = getattr(n,'image',None)
        image = (im.name_full,im.colorspace_settings.name,im.alpha_mode) if im else None
        return (n.name,n.bl_idname,n.mute,image,tuple(default(s) for s in n.inputs),
                tuple(default(s) for s in n.outputs if n.type in ('RGB','VALUE')))

    result = {}
    for m in data.materials:
        if not m.users:
            continue
        t = m.node_tree
        nodes = sorted(signature(n) for n in t.nodes) if t else []
        links = sorted((a.from_node.name,a.from_socket.identifier,a.to_node.name,a.to_socket.identifier)
                       for a in t.links) if t else []
        result[m.name_full] = (bool(t),nodes,links)
    return result


def run(bpy, mode, original, spec, output):
    src,dst = paths(mode, original, output)
    rows = recipes(spec)
    def open_file(p):
        status = bpy.ops.wm.open_mainfile(filepath=str(p),load_ui=False,use_scripts=False)
        require('FINISHED' in status, f"Cannot open {p}")
    open_file(src)
    before = identity(bpy.data,rows)
    old = existing_graphs(bpy.data)
    for row in rows.values():
        m = target(bpy,row).material
        require(not m or not m.get('packed_surface_v1'), "Target already assembled. Use the original file.")

    def verify(file):
        open_file(file)
        require(identity(bpy.data,rows) == before, "Scene, mesh, UV or untargeted slot changed")
        current = existing_graphs(bpy.data)
        require(all(current.get(k)==v for k,v in old.items()), "An original shader was lost or rewired")
        seen = {}
        generated = {inspect_slot(bpy,row,seen) for row in rows.values()}
        require(len(generated)==len(rows) and not generated.intersection(old), "Unexpected material sharing")
        print(f"Verified {len(rows)} slots and {len(seen)} packed images")

    if mode == 'check':
        verify(dst)
        return
    cache = {}
    for row in rows.values():
        assign(bpy,row,target(bpy,row),cache)
    # Stage beside the requested file so relative paths remain valid. Publish
    # only a reopened and verified copy, without an overwrite race.
    stage = dst.with_name('.material-'+uuid.uuid4().hex+'.blend')
    try:
        status = bpy.ops.wm.save_as_mainfile(filepath=str(stage),copy=True,relative_remap=True)
        require('FINISHED' in status, "Could not save staged file")
        verify(stage)
        if os.name == 'nt':
            os.rename(stage,dst)
        else:
            os.link(stage,dst)
        print(f"Wrote {dst}")
    finally:
        stage.unlink(missing_ok=True)


def main():
    import bpy
    require(bpy.app.background, "Use a separate background Blender process")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['build','check'])
    parser.add_argument('original')
    parser.add_argument('spec')
    parser.add_argument('output')
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
    run(bpy, **vars(args))


if __name__ == '__main__':
    main()
