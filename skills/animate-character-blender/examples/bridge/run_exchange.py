"""Test a bent first pose and a simultaneous shape on the imported, skinned mesh.

Run run_bridge.py first, then run_exchange.py --blender BLENDER BRIDGE_DIR NEW_DIR.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ANIM = HERE.parents[1]
MODEL = ANIM.parent / 'model-character-blender'


def read(f):
    return json.loads(f.read_text(encoding='utf8'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bridge', type=Path)
    parser.add_argument('out', type=Path)
    parser.add_argument('--blender', default=os.environ.get('BLENDER', 'blender'))
    a = parser.parse_args()
    out = a.out.resolve()
    src = a.bridge.resolve()/'sample/rig.blend'
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    out.mkdir(parents=True, exist_ok=False)
    sys.path.insert(0, str(ANIM/'tests'))
    from ramgate import available_bytes

    def launch(name, script, *args, scene=None, negative=False):
        free = available_bytes()
        if free is not None and free < 2000*1024**2:
            raise RuntimeError('Less than 2000 MiB available before '+name)
        cmd = [a.blender, '-b', '--factory-startup', '--disable-autoexec', '-t', '2', '--python-exit-code', '17']
        if scene:
            cmd.append(scene)
        cmd.extend(['-P',script,'--',*args])
        log = out/(name+'.log')
        with log.open('xb') as stream:
            code = subprocess.run(cmd, stdout=stream, stderr=subprocess.STDOUT).returncode
        if (code != 0) != negative:
            print(log.read_text(encoding='utf8', errors='replace')[-1600:])
            raise RuntimeError(f'{name} exited {code}')
        print(name, 'expected rejection' if negative else 'passed', flush=True)

    spec = read(HERE/'fixtures/swing_actions.json')
    clip = spec['actions'][0]
    spec['actions'] = [clip]
    clip['name'] = 'BentStart'
    for row, angle in zip(clip['slots'][0]['channels'][0]['keys'], [25,0,-25,0]):
        row[1][2] = angle
    # Store an explicit duplicate endpoint so the morph take is self-contained
    # and uses no Cycles modifier.
    clip['kind'] = 'one_shot'
    for slot in clip['slots']:
        for channel in slot['channels']:
            channel['keys'].append([25, channel['keys'][0][1]])
    path = out/'actions.json'
    path.write_text(json.dumps(spec, indent=2), encoding='utf8')
    source = out/'motion.blend'
    neutral = out/'neutral'
    face = out/'flare.json'
    scripts = ANIM/'scripts'
    body = scripts/'takes/portable_take.py'
    receiver = scripts/'takes/check_receiving.py'
    export = MODEL/'scripts/fbx/portable_fbx.py'
    launch('author', scripts/'author_actions.py', '--spec', path, '--out', source, '--report', out/'author.json', scene=src)
    launch('motion', scripts/'author_actions.py', '--verify', '--spec', path, '--source', src, '--report', out/'motion.json', scene=source)
    launch('neutral', export, 'export', src, '--armature', 'Pivot', '--mesh', 'Tube', '--out', neutral, '--allow-dropped-modifiers')
    launch('skin', export, 'verify', neutral)
    launch('shape', scripts/'morph_export.py', 'export', source, face, '--object', 'Tube', '--performance', 'BentStart',
           '--slot', 'KETubeKeys', '--body', 'BentStart', '--body-object', 'Pivot', '--body-slot', 'OBPivot', '--loop', '--substeps', '8')
    launch('weights', scripts/'morph_export.py', 'verify', face, source, '--report', out/'shape-check.json')
    results = {}
    for rate in ['4','8']:
        directory = out/('motion'+rate)
        launch('export'+rate, body, 'export', source, directory, '--rig', 'Pivot', '--fps', '24',
               '--substeps', rate, '--take', 'BentStart', 'OBPivot', '1', '25')
        launch('take'+rate, body, 'verify', directory, source, '--neutral', neutral/'character.fbx', '--mid-mm', '1')
        target = out/('received'+rate+'.json')
        launch('receive'+rate, receiver, source, neutral, directory, 'BentStart', '--morph', face,
               '--shape-slot', 'Tube', 'KETubeKeys', '--report', target, negative=rate=='4')
        entry = results[rate] = read(target)
        if entry['rest_max_element'] > 1e-4 or entry['samples'] != 48*int(rate)+1:
            raise ValueError(entry)
        if rate=='4' and (entry['status']!='FAIL' or entry['worst']['mm'] <= .05):
            raise ValueError('The negative control must fail specifically on mesh error')
        if rate=='8' and entry['status']!='PASS':
            raise ValueError(entry)
        print('Peak error in mm', entry['worst']['mm'])
    if sha != hashlib.sha256(src.read_bytes()).hexdigest():
        raise ValueError('Source changed')
    print('PASS Skinned replay, bent start, in-between samples, simultaneous shape, unchanged input')


if __name__ == '__main__':
    main()
