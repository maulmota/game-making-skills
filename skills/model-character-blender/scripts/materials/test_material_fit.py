"""Offline checks. No Blender, input models or third-party modules required."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as Obj
import unittest
import fixture
import material_fit as fit


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/'example'
        self.root.mkdir()
        self.doc = fixture.maps(self.root)
        self.spec = self.root/'maps.json'

    def parse(self, **row):
        test = dict(self.doc['materials'][0],**row)
        self.spec.write_text(json.dumps(dict(version=1,materials=[test])),encoding='utf8')
        return fit.recipes(self.spec)

    def test_fixture(self):
        a,b = fit.recipes(self.spec).values()
        self.assertEqual(a['metallic'],0.)
        self.assertEqual(a['confidence'],b['metallic'])
        self.assertEqual(b['distance_m'],.00025)
        self.assertEqual(a['color'],b['color'])
        self.assertEqual(fit.space('color'),'sRGB')
        self.assertEqual(fit.space('normal_gl'),'Non-Color')

    def test_minimal(self):
        item = dict(mesh='Sample',slot=0,uv='PaintUV',color='maps/paint.png')
        self.spec.write_text(json.dumps(dict(version=1,materials=[item])),encoding='utf8')
        row = fit.recipes(self.spec)['Sample',0]
        self.assertEqual(row['roughness'],.55)
        self.assertEqual(row['metallic'],0.)
        self.assertNotIn('confidence',row)

    def test_height_constraints(self):
        entry = self.doc['materials'][1]
        for distance in [0,-.1,False,'0.1',float('inf')]:
            entry['height']['distance_m'] = distance
            self.spec.write_text(json.dumps(self.doc),encoding='utf8')
            with self.subTest(distance=distance),self.assertRaises(ValueError):
                fit.recipes(self.spec)

    def test_reject_invalid(self):
        for override in [dict(slot=-1),dict(slot=True),dict(uv=''),dict(roughness=-.1),
                         dict(metallic=True),dict(metallic=1.1),dict(fallback=[1,0]),
                         dict(fallback=[.2,float('nan'),.1]),dict(foo=1),dict(confidence=None),
                         dict(height={'image':'maps/grain.png','distance_m':.001})]:
            with self.subTest(override=override),self.assertRaises(ValueError):
                self.parse(**override)
        for key in ('fallback','confidence'):
            row = self.doc['materials'][0].copy()
            del row[key]
            self.spec.write_text(json.dumps(dict(version=1,materials=[row])),encoding='utf8')
            with self.assertRaises(ValueError):
                fit.recipes(self.spec)

    def test_no_duplicates(self):
        self.doc['materials'][1]['slot']=0
        self.spec.write_text(json.dumps(self.doc),encoding='utf8')
        with self.assertRaisesRegex(ValueError,'Duplicate target'):
            fit.recipes(self.spec)
        self.spec.write_text('{"version":1,"version":1,"materials":[]}',encoding='utf8')
        with self.assertRaisesRegex(ValueError,'Duplicate JSON'):
            fit.recipes(self.spec)

    def test_reject_external_refs(self):
        external = self.root.parent/'external.png'
        external.write_bytes(b'x')
        for path in ['../external.png',str(external),'/absolute.png','C:/file.png','//server/file',
                     r'maps\file.png','maps/../maps/paint.png','https://example.invalid/test',
                     'maps/paint.png:stream','maps//paint.png']:
            with self.subTest(path=path),self.assertRaises(ValueError):
                self.parse(color=path)
        with self.assertRaises(FileNotFoundError):
            self.parse(color='maps/missing.png')

    def test_indirect_escape(self):
        external = self.root.parent/'external.png'
        external.write_bytes(b'x')
        try:
            (self.root/'escape.png').symlink_to(external)
        except OSError:
            self.skipTest('No local symlink permission')
        with self.assertRaisesRegex(ValueError,'External'):
            self.parse(color='escape.png')

    def test_no_clobber(self):
        src = self.root/'input.blend'
        dst = self.root/'output.blend'
        src.write_bytes(b'source')
        fit.paths('build',src,dst)
        dst.write_bytes(b'output')
        for mode,path in [('build',src),('build',dst),('check',src)]:
            with self.assertRaises(ValueError):
                fit.paths(mode,src,path)
        self.assertEqual(src.read_bytes(),b'source')
        self.assertEqual(dst.read_bytes(),b'output')

    def test_uv_slot_and_units(self):
        row = fit.recipes(self.spec)['Sample',1]
        uv = Obj(uv=[Obj(vector=v) for v in [(0,0),(1,0),(0,1)]])
        face = Obj(index=0,material_index=1,loop_indices=range(3))
        data = Obj(loops=range(3),uv_layers={'PaintUV':uv},polygons=[face])
        sample = Obj(data=data,type='MESH',library=None,material_slots=['first','second'],
                     users_scene=[Obj(unit_settings=Obj(scale_length=.01))])
        bpy = Obj(data=Obj(objects={'Sample':sample}))
        self.assertEqual(fit.target(bpy,row),'second')
        self.assertAlmostEqual(row['distance'],.025)
        for key,value in [('mesh','Missing'),('slot',2),('slot',0),('uv','Wrong')]:
            with self.assertRaises(ValueError):
                fit.target(bpy,dict(row,**{key:value}))
        uv.uv[2].vector=(.5,0)
        with self.assertRaisesRegex(ValueError,'UV face'):
            fit.target(bpy,row)


if __name__ == '__main__':
    unittest.main()
