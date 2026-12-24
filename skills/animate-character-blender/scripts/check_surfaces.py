"""Inspect an active take's deformed hand and prop surfaces, including between keys."""
import argparse
import json
import math
from pathlib import Path
import sys

import bpy
from mathutils.bvhtree import BVHTree


def surface(obj, graph, groups=()):
    ev = obj.evaluated_get(graph)
    data = ev.to_mesh()
    try:
        data.calc_loop_triangles()
        points = [ev.matrix_world @ v.co for v in data.vertices]
        faces = [tuple(t.vertices) for t in data.loop_triangles]
        if groups:
            weights = {obj.vertex_groups[g].index for g in groups}
            selected = {v.index for v in data.vertices if any(w.group in weights and w.weight > 0 for w in v.groups)}
            faces = [tri for tri in faces if selected.intersection(tri)]
        else:
            selected = range(len(points))
        if not faces or not selected or any(not math.isfinite(x) for pt in points for x in pt):
            raise ValueError('Missing or invalid evaluated surface on '+obj.name)
        return BVHTree.FromPolygons(points, faces, all_triangles=True), [points[i] for i in selected]
    finally:
        ev.to_mesh_clear()


def inspect(scene, hand, prop, first, last, subdivisions, groups, touches, max_gap):
    if hand == prop or hand.type != 'MESH' or prop.type != 'MESH':
        raise ValueError('Use two distinct mesh objects')
    if last < first or subdivisions < 1 or not math.isfinite(max_gap) or max_gap < 0:
        raise ValueError('Invalid range, sampling rate or contact distance')
    if any(not first <= t <= last for t in touches):
        raise ValueError('Contact frame outside the test range')
    mm = 1000 * (scene.unit_settings.scale_length if scene.unit_settings.system != 'NONE' else 1.)
    times = {i/subdivisions for i in range(first*subdivisions, last*subdivisions+1)} | set(touches)
    report = dict(samples=len(times), subdivisions=subdivisions, hand=hand.name, prop=prop.name,
                  groups=groups, limit_mm=max_gap, crossings=[], touches=[], missed=[])
    for t in sorted(times):
        scene.frame_set(math.floor(t), subframe=t-math.floor(t))
        graph = bpy.context.evaluated_depsgraph_get()
        skin, samples = surface(hand, graph, groups)
        tool, _ = surface(prop, graph)
        pairs = skin.overlap(tool)
        if pairs:
            report['crossings'].append(dict(frame=t, triangle_pairs=len(pairs)))
        if t in touches:
            distance = min(tool.find_nearest(p)[3] for p in samples)*mm
            report['touches'].append(dict(frame=t, closest_vertex_mm=distance))
            if distance > max_gap:
                report['missed'].append(t)
    report['status'] = 'FAIL' if report['crossings'] or report['missed'] else 'PASS'
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hand', required=True)
    parser.add_argument('--prop', required=True)
    parser.add_argument('--range', nargs=2, type=int, required=True)
    parser.add_argument('--subdivisions', type=int, default=1)
    parser.add_argument('--group', action='append', default=[])
    parser.add_argument('--touch', type=float, nargs='+', default=[])
    parser.add_argument('--gap-mm', type=float, default=1.)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
    scene = bpy.context.scene
    data = inspect(scene, scene.objects[args.hand], scene.objects[args.prop], *args.range,
                   args.subdivisions, args.group, args.touch, args.gap_mm)
    with args.report.open('x', encoding='utf8') as f:
        json.dump(data, f, indent=2, allow_nan=False)
    print('SURFACE', data['status'], data['samples'], 'samples')
    if data['status'] != 'PASS':
        raise SystemExit(4)


if __name__ == '__main__':
    main()
