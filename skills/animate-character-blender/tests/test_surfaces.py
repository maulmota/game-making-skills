"""A moving hand crosses a thin prop entirely between quarter-frame keys."""
import bpy
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from check_surfaces import inspect

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
bpy.ops.mesh.primitive_cube_add(size=.1)
prop = bpy.context.object
bpy.ops.mesh.primitive_cube_add(size=.02)
hand = bpy.context.object
hand.vertex_groups.new(name='Pad').add(list(range(8)), 1., 'REPLACE')
for t, x in [(1,.0604),(1.125,.055),(1.25,.0604),(2,.0604)]:
    hand.location.x = x
    hand.keyframe_insert(data_path='location', frame=t)


def check(rate):
    return inspect(scene, hand, prop, 1, 2, rate, ['Pad'], [1., 2.], 1.)


assert check(4)['status'] == 'PASS'
for div in [7, 8, 10]:
    report = check(div)
    assert report['status']=='FAIL' and report['crossings'] and not report['missed']
assert inspect(scene, hand, prop, 1, 2, 4, [], [1.], .1)['missed']==[1.]
print('PASS caught crossings between keys and missed contact')
