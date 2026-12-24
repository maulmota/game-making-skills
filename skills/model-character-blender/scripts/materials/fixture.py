"""Make a fresh portable smoke-test folder. This script never renders."""
import json
from pathlib import Path
import struct
import sys
import zlib


def tile(path, sample):
    def chunk(kind,data):
        return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data))
    rgb = b''.join(b'\0'+b''.join(bytes(sample(x,y)) for x in range(8)) for y in range(8))
    header = struct.pack('>IIBBBBB',8,8,8,2,0,0,0)
    png = b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',header)+chunk(b'IDAT',zlib.compress(rgb))+chunk(b'IEND',b'')
    with path.open('xb') as out:
        out.write(png)


def maps(root):
    images = root/'maps'
    images.mkdir()
    tile(images/'paint.png',lambda x,y: (218,84,33) if (x//4+y//4)%2 else (25,141,175))
    tile(images/'fade.png',lambda x,y: (round(255*x/7),)*3)
    tile(images/'grain.png',lambda x,y: (64+96*(y%2),)*3)
    tile(images/'slope.png',lambda x,y: (128,150 if y%2 else 105,253))
    tile(images/'raised.png',lambda x,y: (240 if 2<=x<=5 and 2<=y<=5 else 15,)*3)
    row = dict(mesh='Sample',uv='PaintUV',color='maps/paint.png')
    doc = dict(version=1,materials=[
        dict(row,slot=0,confidence='maps/fade.png',fallback=[.12,.025,.08],
             roughness='maps/grain.png',normal_gl='maps/slope.png'),
        dict(row,slot=1,height=dict(image='maps/raised.png',distance_m=.00025),
             roughness=.48,metallic='maps/fade.png')])
    with (root/'maps.json').open('x',encoding='utf8') as out:
        json.dump(doc,out,indent=2)
    return doc


def scene(bpy,root):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.scale_length = .01
    mesh = bpy.data.meshes.new('Panels')
    verts = [(x,y,0.) for y in (0.,1.) for x in range(4)]
    mesh.from_pydata(verts,[],[(i,i+1,i+5,i+4) for i in range(3)])
    mesh.update()
    mesh.uv_layers.new(name='Inactive')
    uv = mesh.uv_layers.new(name='PaintUV')
    for i in range(len(mesh.loops)):
        uv.uv[i].vector = [(0.,0.),(1.,0.),(1.,1.),(0.,1.)][i%4]
    mesh.uv_layers.active_index = 0
    old = bpy.data.materials.new('Original')
    tree = old.node_tree
    paint = tree.nodes.new('ShaderNodeRGB')
    paint.outputs[0].default_value = (.11,.37,.04,1.)
    bsdf = next(n for n in tree.nodes if n.type=='BSDF_PRINCIPLED')
    tree.links.new(paint.outputs[0],bsdf.inputs['Base Color'])
    for i in range(3):
        mesh.materials.append(old)
        mesh.polygons[i].material_index = i
    sample = bpy.data.objects.new('Sample',mesh)
    control = bpy.data.objects.new('Control',mesh)
    scene.collection.objects.link(sample)
    scene.collection.objects.link(control)
    control.location.y = 1.25
    original = old.copy()
    original.name = 'Single user'
    sample.material_slots[1].link = 'OBJECT'
    sample.material_slots[1].material = original
    target = root/'source.blend'
    if target.exists() or 'FINISHED' not in bpy.ops.wm.save_as_mainfile(filepath=str(target)):
        raise RuntimeError('Cannot save new sample source')


if __name__ == '__main__':
    import bpy
    if not bpy.app.background:
        raise SystemExit('This fixture runs in a clean background process')
    root = Path(sys.argv[sys.argv.index('--')+1]).absolute()
    root.mkdir()
    maps(root)
    scene(bpy,root)
