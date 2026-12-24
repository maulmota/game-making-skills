"""Bake the offline, dressed starting geometry from a local MPFB data directory.

python tools/build_human_data.py PATH/TO/mpfb2/src/mpfb/data OUTPUT.npz
Uses NumPy. No Blender or add-on code is required. Read the asset notice for the pinned revision.
"""
from pathlib import Path
import argparse
import gzip
import hashlib
import json

import numpy as np

SOURCES = Path(__file__).with_name('human_sources.json')
SHAPES = dict(NoseDepth='nose-scale-depth', NoseWidth='nose-scale-horiz', MouthWidth='mouth-scale-horiz',
              ChinWidth='chin-width', ChinLength='chin-height', FaceWidth='head-scale-horiz')
FACES = dict(BlinkLeft='eye-left-closure', BlinkRight='eye-right-closure', Smile='mouth-corner-puller',
             JawOpen='mouth-open', Pucker='mouth-pursing', BrowLeft='eyebrows-left-up', BrowRight='eyebrows-right-up')


def bake(root, dest):
    sources = json.loads(SOURCES.read_text(encoding='utf8'))
    for name, expected in sources.items():
        if hashlib.sha256((root/name).read_bytes()).hexdigest() != expected:
            raise ValueError('Unexpected data revision for ' + name)

    def read(path):
        return json.loads((root/path).read_text(encoding='utf8'))

    def convert(points):
        return np.asarray(points, float)[:, [0, 2, 1]] * [1, -1, 1]

    coords, uv, indices, corners, parts = [], [], [], [], []
    for line in (root/'3dobjs/base.obj').read_text(encoding='utf8').splitlines():
        fields = line.split()
        if not fields:
            continue
        key, values = fields[0], fields[1:]
        if key == 'v':
            coords.append(values)
        elif key == 'vt':
            uv.append(values[:2])
        elif key == 'g':
            group = values[0]
        elif key == 'f':
            indices.append([int(s.split('/')[0])-1 for s in values])
            corners.append([int(s.split('/')[1])-1 for s in values])
            parts.append(group)
    base, faces = convert(coords), np.array(indices)
    tex = np.asarray(uv, 'f')[np.array(corners)]
    groups = read('mesh_metadata/basemesh_vertex_groups.json')
    rig = read('rigs/standard/rig.game_engine.json')
    weights = read('rigs/standard/weights.game_engine.json')['weights']
    names = list(weights)

    def group_ids(tag):
        return np.concatenate([np.arange(i, j+1) for i, j in groups[tag]])

    def endpoints(p):
        def at(row):
            ids = group_ids(row['cube_name']) if row['strategy'] == 'CUBE' else row['vertex_indices']
            return p[ids].mean(0)
        bones = [[at(rig[k]['head']), at(rig[k]['tail'])] for k in names]
        for side in 'lr':
            pivot = p[group_ids('joint-'+side+'-eye')].mean(0)
            bones.append([pivot, pivot + [0, -.31, 0]])
        return np.asarray(bones)

    def target(stem):
        name = 'targets/' + stem + '.target.gz'
        if name not in sources:
            raise ValueError(name)
        values = np.zeros_like(base)
        with gzip.open(root/name) as f:
            rows = [line for line in f if line.strip() and not line.lstrip().startswith(b'#')]
        if rows:
            table = np.loadtxt(rows, ndmin=2)
            values[table[:, 0].astype(int)] = convert(table[:, 1:])
        return values

    # Use the garment proxy for all covered regions. Keep the visible skin, oral geometry
    # and the control vertices required to resize the outfit and articulate the figure.
    parts = np.asarray(parts)
    head = (base[:, 2] > 5.55) & (abs(base[:, 0]) < 1.02)
    hands = (abs(base[:, 0]) > 3.94) & (base[:, 2] < 3.1)
    include = ((parts == 'body') & np.all((head | hands)[faces], axis=1)) | np.isin(
        parts, ['helper-tights', 'helper-upper-teeth', 'helper-lower-teeth', 'helper-tongue'])
    ids, reindex = np.unique(faces[include], return_inverse=True)
    skin = np.zeros((len(base), len(names)), 'f')
    for i, name in enumerate(names):
        for vertex, value in weights[name]:
            skin[vertex, i] = value
    skin = skin[ids]
    if np.min(skin.sum(1)) <= 0:
        raise ValueError('Found unweighted vertex')
    data = dict(ids=ids.astype('i'), faces=reindex.reshape(-1, 4).astype('i'), uv=tex[include],
                groups=parts[include], weights=skin/skin.sum(1, keepdims=True),
                bones=np.array(names+['eye_l','eye_r']),
                parents=np.array([rig[k]['parent'] or '' for k in names]+['head','head']),
                base=base[ids].astype('f'), rest=endpoints(base).astype('f'))
    # Mix the three donor families evenly. Keep body controls independent of material colour.
    families = ['african', 'asian', 'caucasian']
    for sex in ('female', 'male'):
        for age in ('young', 'old'):
            variant = sex+'-'+age
            common = 'macrodetails/universal-'+variant+'-'
            neutral = target(common+'averagemuscle-averageweight')
            offset = sum(target('macrodetails/'+k+'-'+variant) for k in families)/3 + neutral
            for suffix, field in [('', offset), ('-muscle', target(common+'maxmuscle-averageweight')-neutral),
                                  ('-build', target(common+'averagemuscle-maxweight')-neutral)]:
                data[variant+suffix] = field[ids].astype('f')
                data[variant+suffix+'-rest'] = (endpoints(field)-endpoints(np.zeros_like(base))).astype('f')
    for key, stem in SHAPES.items():
        for sign in ['incr','decr']:
            delta = target(stem.split('-')[0]+'/'+stem+'-'+sign)
            data[key+'-'+sign] = delta[ids].astype('f')
            data[key+'-'+sign+'-rest'] = (endpoints(delta)-endpoints(np.zeros_like(base))).astype('f')
    for key, stem in FACES.items():
        delta = sum(target('expression/units/'+k+'/'+stem) for k in families)/3
        data[key] = delta[ids].astype('f')
    with dest.open('xb') as f:
        np.savez_compressed(f, **data)
    print(len(ids), 'vertices,', len(reindex.ravel())//4, 'quads,', len(data['bones']), 'bones')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('data', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    bake(args.data, args.output)
