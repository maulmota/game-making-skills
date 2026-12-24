"""Build, activate and check the dressed starter. Optionally test the FBX and morph handoff."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ANIM = HERE.parents[1]
MODEL = ANIM.parent / 'model-character-blender'
sys.path.insert(0, str(ANIM/'tests'))
from ramgate import available_bytes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('--blender', default=os.environ.get('BLENDER', 'blender'))
    parser.add_argument('--exchange', action='store_true', help='Also check the exported control meshes')
    args = parser.parse_args()
    a, m = ANIM/'scripts', MODEL/'scripts'
    if not (m/'human_starter.py').is_file():
        parser.error('Install model-character-blender beside animate-character-blender')
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    logs = out/'logs'
    logs.mkdir()
    actor = out/'study/actor.blend'
    library = out/'library.blend'
    play = out/'play.blend'
    passed = []

    def launch(name, tool, *params, scene=None):
        free = available_bytes()
        if free is not None and free < 2000*1024**2:
            raise SystemExit('Less than 2000 MiB free before '+name)
        cmd = [args.blender, '-b', '--factory-startup', '--disable-autoexec', '-t', '4', '--python-exit-code', '17']
        if scene:
            cmd.append(scene)
        cmd.extend(['-P', tool, '--', *params])
        log = logs/(name+'.log')
        with log.open('xb') as stream:
            result = subprocess.run(cmd, stdout=stream, stderr=subprocess.STDOUT)
        if result.returncode:
            print(log.read_text(encoding='utf8', errors='replace')[-1200:], file=sys.stderr)
            raise SystemExit(f'{name} failed. See {log}')
        passed.append(name)
        print('PASS', name, flush=True)

    launch('build', m/'human_starter.py', out/'study', '--spec', HERE/'character.json')
    digest = hashlib.sha256(actor.read_bytes()).hexdigest()
    launch('controls', MODEL/'tests/test_starter.py', scene=actor)
    launch('capture', m/'rig_handoff.py', '--capture', 'Actor', '--primary', 'Face',
           '--require-neutral', '--report', out/'bind.json', scene=actor)
    launch('author', a/'author_actions.py', '--spec', HERE/'action.json', '--out', library,
           '--report', out/'author.json', scene=actor)
    launch('reopen', a/'author_actions.py', '--verify', '--source', actor, '--spec', HERE/'action.json',
           '--report', out/'verify.json', scene=library)
    launch('activate', HERE.parent/'bridge/make_playable.py', '--action', 'Greeting',
           '--copy-as', 'Preview_Greeting', '--rig', 'Actor', '--rig-slot', 'OBActor', '--keys', 'Face',
           '--keys-slot', 'KEFace', '--range', '1', '60', '--out', play, scene=library)
    launch('active', a/'character_qa.py', '--mode', 'animation', '--spec', HERE/'active.json',
           '--report', out/'active.json', scene=play)
    launch('library', a/'check_clips.py', '--spec', HERE/'library.json', '--report', out/'library.json', scene=play)
    launch('bind', m/'rig_handoff.py', '--check', out/'bind.json', '--report', out/'motion-bind.json', scene=play)
    launch('feet', a/'check_contacts.py', '--spec', HERE/'contacts.json', '--subdivisions', '4',
           '--report', out/'feet.json', '--trace', out/'feet.csv', scene=play)

    if args.exchange:
        neutral, takes, face = out/'neutral', out/'takes', out/'morph.json'
        fbx, bone, morph = m/'fbx/portable_fbx.py', a/'takes/portable_take.py', a/'morph_export.py'
        launch('neutral', fbx, 'export', actor, '--armature', 'Actor', '--out', neutral, '--allow-dropped-modifiers')
        launch('stock', fbx, 'verify', neutral)
        launch('take', bone, 'export', library, takes, '--rig', 'Actor', '--fps', '24', '--substeps', '8',
               '--take', 'Greeting', 'OBActor', '1', '60')
        launch('bones', bone, 'verify', takes, library, '--neutral', neutral/'character.fbx', '--mid-mm', '1')
        launch('morph', morph, 'export', library, face, '--object', 'Face', '--performance', 'Greeting',
               '--slot', 'KEFace', '--part', 'Brows', '--body', 'Greeting', '--body-object', 'Actor',
               '--body-slot', 'OBActor', '--substeps', '8')
        launch('weights', morph, 'verify', face, library, '--report', out/'shapes.json')
        launch('mesh', a/'takes/check_receiving.py', library, neutral, takes, 'Greeting', '--morph', face,
               '--shape-slot', 'Face', 'KEFace', '--report', out/'received.json')
    if hashlib.sha256(actor.read_bytes()).hexdigest() != digest:
        raise SystemExit('Neutral source changed')
    summary = dict(passed=passed, exchange=args.exchange, neutral_sha256=digest)
    (out/'summary.json').write_text(json.dumps(summary, indent=2)+'\n', encoding='utf8')
    print('Open', play, 'and press Space.')


if __name__ == '__main__':
    main()
