"""Assemble a dressed, neutral, editable human from the included CC0 control mesh."""
import argparse
import json
import math
from pathlib import Path
import re
import sys

import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import first_bind

ASSETS = HERE.parent / 'assets' / 'human'
IDENTITY = ('NoseDepth', 'NoseWidth', 'MouthWidth', 'ChinWidth', 'ChinLength', 'FaceWidth')
MOTION = ('BlinkLeft', 'BlinkRight', 'BrowLeft', 'BrowRight', 'Smile', 'JawOpen', 'Pucker')
DEFAULTS = dict(height_m=1.74, frame=.46, age=.18, muscle=.18, build=.13,
                rig_origin='floor', hair='crop', skin='#a66d50', iris='#604833', hair_color='#36231c',
                top='#24465b', trousers='#282c36', trim='#c7944d', shoes='#40281d',
                **dict.fromkeys(IDENTITY, 0.0))


def read_spec(path):
    raw = json.loads(path.read_text(encoding='utf-8-sig')) if path else {}
    if not isinstance(raw, dict) or set(raw)-set(DEFAULTS):
        raise ValueError('Expected a JSON object with supported controls: '+str(list(DEFAULTS)))
    cfg = {**DEFAULTS, **raw}
    for k, v in cfg.items():
        if k == 'rig_origin':
            if v not in ('floor', 'wrists'):
                raise ValueError('rig_origin must be floor or wrists')
        elif k == 'hair':
            if v not in ('crop', 'bald', 'cap'):
                raise ValueError('hair must be crop, bald or cap')
        elif isinstance(DEFAULTS[k], str):
            if not isinstance(v, str) or not re.fullmatch('#[0-9a-fA-F]{6}', v):
                raise ValueError(k+' requires #rrggbb')
        else:
            lo, hi = (1.45, 2.15) if k == 'height_m' else ((-1, 1) if k in IDENTITY else (0, 1))
            if type(v) not in (int, float) or not lo <= v <= hi:
                raise ValueError(f'{k} must be in [{lo}, {hi}]')
    return cfg


def anatomy(a, cfg):
    p = a['base'].astype(float)
    rest = a['rest'].astype(float)
    for frame, mix in [('female', 1-cfg['frame']), ('male', cfg['frame'])]:
        for age, fraction in [('young', 1-cfg['age']), ('old', cfg['age'])]:
            for suffix, strength in [('', 1), ('-muscle', cfg['muscle']), ('-build', cfg['build'])]:
                name = frame+'-'+age+suffix
                p += mix*fraction*strength*a[name]
                rest += mix*fraction*strength*a[name+'-rest']
    for k in IDENTITY:
        name = k+('-incr' if cfg[k] >= 0 else '-decr')
        p += abs(cfg[k])*a[name]
        rest += abs(cfg[k])*a[name+'-rest']
    # Give the garment an allowance at the torso, and narrow the cuffs inside the wrists.
    suit = np.unique(a['faces'][a['groups']=='helper-tights'])
    torso = suit[(abs(a['base'][suit, 0]) < 1.63) & (a['base'][suit, 2] > -.35)]
    p[torso, 1] *= 1.055
    p[torso, 0] *= 1.036
    factor = cfg['height_m']/np.ptp(p[:, 2])
    offset = np.array([0, 0, p[:, 2].min()])
    xyz = (p-offset)*factor
    bones = (rest-offset)*factor
    bones[0, :, 2] = 0.
    return xyz, bones, factor


def colour(value):
    return tuple((int(value[i:i+2],16)/255.)**2.2 for i in (1,3,5))


def material(name, rgb, rough=.55):
    mat = bpy.data.materials.new(name)
    mat.diffuse_color = (*rgb, 1)
    bs = mat.node_tree.nodes.get('Principled BSDF')
    bs.inputs['Base Color'].default_value = (*rgb, 1)
    bs.inputs['Roughness'].default_value = rough
    if name in ('Hair_Color', 'Top', 'Trousers', 'Trim'):
        bs.inputs['Roughness'].default_value = .82
        bs.inputs['Specular IOR Level'].default_value = .18
    if name == 'Skin':
        bs.inputs['Subsurface Weight'].default_value = .23
        bs.inputs['Subsurface Scale'].default_value = .0016
    return mat


def mesh(name, p, f, mats, indices=None, uv=None, smooth=True):
    data = bpy.data.meshes.new(name)
    data.from_pydata(p.tolist(), [], f.tolist())
    data.update()
    if data.validate(verbose=True):
        raise ValueError('Invalid input geometry for '+name)
    ob = bpy.data.objects.new(name, data)
    bpy.context.scene.collection.objects.link(ob)
    for mat in mats:
        data.materials.append(mat)
    if smooth:
        data.polygons.foreach_set('use_smooth', np.ones(len(f), dtype=bool))
    if indices is not None:
        data.polygons.foreach_set('material_index', np.asarray(indices, dtype='i'))
    if uv is not None:
        data.uv_layers.new(name='Surface').data.foreach_set('uv', uv.astype('f').ravel())
    return ob


def shell(ob, depth):
    sub = ob.modifiers.new('Smooth', 'SUBSURF')
    sub.levels, sub.render_levels = 1, 2
    if depth:
        edge = ob.modifiers.new('Return', 'SOLIDIFY')
        edge.thickness = depth
        edge.offset = -1


def iris(center, radius, mats, side):
    # Concentric rings on a closed sphere. Looking forward is -Y.
    angles = np.r_[0, .174, .18, .385, .413, .435, np.linspace(.48, 3.06, 42), np.pi]
    theta = np.linspace(0, 2*np.pi, 64, endpoint=False)
    p, faces, ids = [[0,-1,0]], [], []
    for t in angles[1:-1]:
        p.extend(zip(np.sin(t)*np.cos(theta), np.full(len(theta), -np.cos(t)), np.sin(t)*np.sin(theta)))
    p.append([0,1,0])
    def ring(i,j):
        if i == 0:
            return 0
        if i == len(angles)-1:
            return len(p)-1
        return 1+(i-1)*len(theta)+j%len(theta)
    for i in range(len(angles)-1):
        for j in range(len(theta)):
            a,b,c,d = ring(i,j),ring(i+1,j),ring(i+1,j+1),ring(i,j+1)
            faces.append(list(dict.fromkeys((a,b,c,d))))
            ids.append(0 if i < 2 or i == 4 else (1 if i < 4 else 2))
    return mesh('Eye.'+side, center+np.asarray(p)*radius, np.asarray(faces, dtype=object), mats, ids)


def complexion(obj, base, colors):
    """A vertex wash follows expressions and doesn't need an external texture."""
    x, y, z = base.T
    x = abs(x)
    skin = np.array(colors['skin'].diffuse_color[:3])
    tint = np.tile(skin, (len(x), 1))
    lip = np.exp(-((z-6.589-.022*np.cos(x*23))/.085)**2-(x/.27)**4)*(y < -1.38)
    tint *= 1+lip[:,None]*np.array([-.12,-.50,-.42])
    cheek = np.exp(-((z-6.98)/.24)**2-((x-.44)/.19)**2)*(y < -.96)
    tint *= 1+cheek[:,None]*np.array([.07,-.10,-.07])
    data = obj.data.color_attributes.new('Tint','FLOAT_COLOR','POINT')
    data.data.foreach_set('color',np.column_stack((tint, np.ones(len(x)))).astype('f').ravel())
    tree = colors['skin'].node_tree
    node = tree.nodes.new('ShaderNodeVertexColor')
    node.layer_name = 'Tint'
    node.location = (-440, 350)
    tree.links.new(node.outputs['Color'], tree.nodes['Principled BSDF'].inputs['Base Color'])


def hair_surface(ob, eyes, height, cap, color):
    # Radiate outwards from inside the skull. Keep the lower ring clear of the pinna.
    tree = BVHTree.FromPolygons([v.co for v in ob.data.vertices], [q.vertices[:] for q in ob.data.polygons])
    origin = Vector(eyes.mean(0)) + Vector((0, .091, .021))*height
    cols, levels = 144, 40
    points, faces = [], []
    for j in range(levels):
        f = j/levels
        for k in range(cols):
            t = k*math.tau/cols
            front = math.cos(t)
            limit = 1.58-.41*front if cap else 1.56-.36*front-.075*math.sin(4*t)*max(0,front)
            # Lower the nape behind the ears, give the temples a short point.
            if not cap:
                limit += .35*max(0,-front)**2 + .18*math.exp(-((front-.39)/.11)**2)
            d = (1-f)*limit
            ray = Vector((.79*math.sin(t)*math.sin(d), -math.cos(t)*math.sin(d), math.cos(d))).normalized()
            hit, normal, _, _ = tree.ray_cast(origin, ray)
            if hit is None:
                raise ValueError('Open scalp along hair ray')
            ridge = .00085*math.sin(31*t+f*4) if cap else .0017*math.sin(23*t+f*7+1.3*math.cos(7*t))
            edge = min(1., j*.48)
            lift = (.012 if cap else .007) + ridge*math.sin(d)
            if not cap:
                lift += .016*max(0,front+.22)*math.sin(d*2.4)*(.84+.32*math.sin(t))
            points.append(hit + ray*(height*(.001+edge*lift)))
            if j:
                nxt = (k+1)%cols
                i = (j-1)*cols
                faces.append([i+k,i+nxt,i+nxt+cols,i+k+cols])
    faces.append(list(range((levels-1)*cols, levels*cols)))
    crown = mesh('Crown', np.array(points), np.array(faces, dtype=object), [color])
    shell(crown, .004)
    return crown


def brows(obj, eyes, height, color):
    # Project a tapered strip for each brow. Reproject each morph on the same face triangles.
    from mathutils.geometry import barycentric_transform
    me = obj.data
    me.calc_loop_triangles()
    triangles = [t.vertices[:] for t in me.loop_triangles]
    tree = BVHTree.FromPolygons([v.co for v in me.vertices], triangles, all_triangles=True)
    points, faces, anchors = [], [], []
    for sign, center in zip([1,-1],eyes):
        for i in range(25):
            u = i/24
            x = center[0]+sign*(-.022+.049*u)*height
            z = center[2]+(.018+.005*math.sin(3.7*u)-.0008*u)*height
            span = height*(.00032+.0031*(1-u)**.57)*min(1,.33+i*.52)
            for side in [-1,1]:
                hit, n, tri, _ = tree.ray_cast((x,center[1]-.13,z+span*side),(0,1,0))
                if hit is None:
                    raise ValueError('Brow ray missed the face')
                anchors.append((hit,triangles[tri]))
                points.append(hit+Vector((0,-.0012,0)))
            k = len(points)-2
            if i:
                quad = [k-2,k,k+1,k-1]
                faces.append(quad if sign==1 else quad[::-1])
    ob = mesh('Brows', np.array(points), np.asarray(faces), [color])
    ob.shape_key_add(name='Basis',from_mix=False).value=0
    for src in list(me.shape_keys.key_blocks)[1:]:
        dst = ob.shape_key_add(name=src.name,from_mix=False)
        dst.value = 0
        for e,(hit,tri) in enumerate(anchors):
            v = barycentric_transform(hit, *[me.vertices[k].co for k in tri], *[src.data[k].co for k in tri])
            dst.data[e].co = v+Vector((0,-.0012,0))
        driver = dst.driver_add('value').driver
        driver.type='AVERAGE'
        var = driver.variables.new()
        var.type='SINGLE_PROP'
        var.targets[0].id_type='KEY'
        var.targets[0].id=me.shape_keys
        var.targets[0].data_path=src.path_from_id('value')
    shell(ob,.001)
    return ob


def features(a, cfg, p, bones, factor, colors, bindings):
    f, kinds, base = a['faces'], a['groups'], a['base']
    names = list(a['bones'])
    wts = a['weights']
    def bind(ob, ids):
        bindings[ob.name] = [{names[k]:float(wts[i,k]) for k in np.flatnonzero(wts[i])} for i in ids]
    # The oral surfaces and skin share one expression owner.
    use = kinds != 'helper-tights'
    ids, ix = np.unique(f[use], return_inverse=True)
    mat_ids = np.where(kinds[use]=='body', 0, np.where(kinds[use]=='helper-tongue', 1, 2))
    ob = mesh('Face', p[ids], ix.reshape(-1,4), [colors[k] for k in ('skin','tongue','ivory')], mat_ids, a['uv'][use])
    bind(ob, ids)
    complexion(ob, base[ids], colors)
    ob.data.attributes.new('donor_id', 'INT', 'POINT').data.foreach_set('value', a['ids'][ids].astype('i'))
    ob.shape_key_add(name='Basis', from_mix=False).value = 0
    for key in MOTION:
        channel = ob.shape_key_add(name=key, from_mix=False)
        channel.data.foreach_set('co', (p[ids]+factor*a[key][ids]).astype('f').ravel())
        channel.value = 0
    for key in IDENTITY:
        for tag, suffix in [('incr','Plus'), ('decr','Minus')]:
            channel = ob.shape_key_add(name=key+suffix, from_mix=False)
            channel.data.foreach_set('co', (p[ids]+factor*a[key+'-'+tag][ids]).astype('f').ravel())
            channel.value = 0
    shell(ob, 0)
    suit = kinds=='helper-tights'
    idx, remap = np.unique(f[suit], return_inverse=True)
    centres = base[f[suit]].mean(1)
    z = centres[:, 2]
    # Follow the proxy's lower front waist loop rather than breaking it with a plane.
    waist = 1.05 - .36*np.clip(-centres[:,1]-.75, 0, 1)
    cut = np.where(z < -7.0, 2, np.where(z < waist, 1, 0))
    # Colour exactly the face ring abutting each open cuff and the collar.
    loops = f[suit]
    edges = np.sort(np.stack((loops, np.roll(loops, -1, axis=1)), axis=-1), axis=-1)
    _, inv, counts = np.unique(edges.reshape(-1, 2), axis=0, return_inverse=True, return_counts=True)
    cut[(counts[inv].reshape(-1, 4) == 1).any(axis=1)] = 3
    coat = mesh('Workwear', p[idx], remap.reshape(-1,4), [colors[k] for k in ('top','trousers','shoes','trim')], cut, a['uv'][suit])
    bind(coat, idx)
    shell(coat, .0025)
    for side in 'lr':
        label = 'eye_'+side
        center = bones[names.index(label), 0]
        eye = iris(center, .1375*factor, [colors[k] for k in ('pupil','iris','white')], side)
        bindings[eye.name] = [{label:1.}]*len(eye.data.vertices)
    eyes = bones[-2:,0]
    piece = brows(ob, eyes, factor*10, colors['hair_color'])
    bindings[piece.name] = [{'head':1.}]*len(piece.data.vertices)
    if cfg['hair'] != 'bald':
        crown = hair_surface(ob, eyes, factor*10, cfg['hair']=='cap', colors['hair_color'])
        bindings[crown.name] = [{'head':1.}]*len(crown.data.vertices)
    return ob


def point(obj, target):
    obj.rotation_euler = (Vector(target)-obj.location).to_track_quat('-Z','Y').to_euler()


def studio(scene, eye, height):
    def add(obj, xyz, focus):
        scene.collection.objects.link(obj)
        obj.location = xyz
        point(obj, focus)
        return obj
    for name, loc, power, size, rgb in [
        ('Softbox',(-1.32,-1.6,2.48),76,1.32,(1.,.9,.79)), ('Fill',(1.39,-1.48,1.65),43,1.43,(.79,.9,1.)),
        ('Edge',(.8,.8,2.36),90,1.,(1.,.94,.83))]:
        light = bpy.data.lights.new(name,'AREA')
        light.energy, light.size, light.color = power, size, rgb
        add(bpy.data.objects.new(name, light), loc, (0,0,height*.8))
    scene.world = bpy.data.worlds.new('Paper')
    scene.world.color = (.27,.28,.29)
    for name, az, high, width in [('Front',0,0,.38), ('Quarter',45,0,.42), ('Profile',90,0,.43),
                                  ('QuarterLeft',-45,0,.42), ('ProfileLeft',-90,0,.43),
                                  ('High',-42,24,.43), ('Body',0,0,height*1.15), ('Back',180,0,height*1.15)]:
        wide = width > 1
        aim = (0,0,height*.5) if wide else (0,eye[1]+.055,eye[2]-.014)
        el, a = math.radians(high), math.radians(az)
        offset = np.array([-math.sin(a)*math.cos(el),-math.cos(a)*math.cos(el),math.sin(el)])
        lens = bpy.data.cameras.new(name)
        lens.lens = 80
        lens['azimuth_deg'], lens['elevation_deg'] = az, high
        cam = add(bpy.data.objects.new(name,lens), aim + offset*width*lens.lens/36, aim)
        if name=='Quarter':
            scene.camera=cam
    scene.render.engine = 'CYCLES'
    scene.cycles.samples = 10
    scene.cycles.use_denoising = True
    scene.render.resolution_x, scene.render.resolution_y = 640, 800
    scene.render.resolution_percentage = 100
    scene.render.fps = 24
    scene.frame_start, scene.frame_end = 1, 96
    scene.render.filepath = '//review_'
    scene.unit_settings.system='METRIC'
    scene.unit_settings.scale_length=1


def main():
    ps = argparse.ArgumentParser(description=__doc__)
    ps.add_argument('out', type=Path)
    ps.add_argument('--spec', type=Path)
    ps.add_argument('--views', nargs='+', choices=('Front','Quarter','Profile','QuarterLeft','ProfileLeft','High','Body','Back'))
    args = ps.parse_args(sys.argv[sys.argv.index('--')+1:])
    cfg = read_spec(args.spec)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    colors = {key:material(key.title(), colour(cfg[key]), .26 if key=='iris' else .55)
              for key in ('skin','iris','hair_color','top','trim','trousers','shoes')}
    colors.update(tongue=material('Tongue',(.18,.04,.036)), ivory=material('Ivory',(.6,.51,.4)),
                  pupil=material('Pupil',(.006,.005,.004),.24),white=material('Sclera',(.56,.49,.43),.23))
    with np.load(ASSETS/'starter.npz', allow_pickle=False) as base:
        a = dict(base)
    p,bones,scale = anatomy(a, cfg)
    bindings = {}
    actor = features(a,cfg,p,bones,scale,colors,bindings)
    rows = [dict(name=str(n), parent=str(parent) or None, head=head.tolist(), tail=tail.tolist(),
                 roll=0., connected=False, deform=n!='Root')
            for n,parent,(head,tail) in zip(a['bones'],a['parents'],bones)]
    spec = dict(format='first-bind/1', rig='Actor', max_influences=8, bones=rows, meshes=bindings)
    info = first_bind.validate(spec)
    first_bind.create(spec,info,1.)
    rig = scene.objects['Actor']
    first_bind.check_rig(rig, info, 1.)
    for name, weights in bindings.items():
        first_bind.check_skin(scene.objects[name],weights,info,rig)
    if cfg['rig_origin'] == 'wrists':
        # Short phalanges are sensitive to rounding when the FBX importer
        # reconnects bones. Center their local coordinates before authoring.
        rest = {b.name: (b.head_local.copy(), b.tail_local.copy()) for b in rig.data.bones}
        origin = (rest['hand_l'][0]+rest['hand_r'][0])*.5
        rig.data.transform(Matrix.Translation(-origin))
        rig.location = origin
        bpy.context.view_layer.update()
        for b in rig.data.bones:
            for v, expected in zip((b.head_local, b.tail_local), rest[b.name]):
                if (rig.matrix_world @ v - expected).length > 1.e-6:
                    raise ValueError('Recentring changed the world bind on '+b.name)
    studio(scene,bones[-2:,0].mean(0),cfg['height_m'])
    scene['recipe'] = json.dumps(cfg, sort_keys=True)
    if any(abs(k.value)>1.e-7 for k in actor.data.shape_keys.key_blocks):
        raise ValueError('Nonzero expression at rest')
    for area in bpy.context.screen.areas:
        if area.type=='VIEW_3D':
            view=area.spaces.active
            view.overlay.show_overlays=False
            view.shading.color_type='MATERIAL'
            view.region_3d.view_perspective='CAMERA'
    (out/'recipe.json').write_text(json.dumps(cfg,indent=2)+'\n',encoding='utf8')
    bpy.ops.wm.save_as_mainfile(filepath=str(out/'actor.blend'), compress=True)
    for name in args.views or []:
        scene.camera = scene.objects[name]
        scene.render.filepath = str(out/(name+'.png'))
        bpy.ops.render.render(write_still=True)
    print('Human starter', len(bindings), 'meshes,',len(rows),'bones')


if __name__ == '__main__':
    main()
