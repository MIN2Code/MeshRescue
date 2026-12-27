"""Bounded STL survey. Select distinct works before any slicing or repair."""
from __future__ import annotations

from collections import defaultdict, deque
from pathlib import Path
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess

import numpy as np
import geometry


# This survey is targeted at small, unsupported figurine parts, not a prevalence study.
KINDS = {
    'hair': r'hair|ahoge|bangs|发丝|头发|刘海',
    'skirt': r'skirt|dress|coat|cape|cloak|cloth|ribbon|flap|裙|斗篷|飘带',
    'wing': r'wing|feather|羽|翼|翅',
    'weapon': r'sword|blade|weapon|spear|bow(?!tie)|(?<![a-z])gun|剑|刀|弓|武器',
}
SKIP = re.compile(r'remielle|ramielle|蕾米|nsfw|(?<!un)(?<!no[ _-])supp(?:ort|[_\W]|$)|hollow|预支撑', re.I)
LIMITS = dict(works=24, directories_per_work=16, max_depth=4, entries_per_dir=256,
              min_faces=4000, max_faces=310000, max_per_kind_per_work=2, max_scans=24,
              max_longest_mm=125, max_height_mm=90, max_sliced=3)


def kind(name):
    return next((k for k, expr in KINDS.items() if re.search(expr, name, re.I)), None)


def entries(path):
    """Skip symlinks and Windows junctions, bound enumeration even on very large disks."""
    with os.scandir(path) as it:
        for i, ent in enumerate(it):
            if i >= LIMITS['entries_per_dir']:
                break
            if SKIP.search(ent.name) or ent.is_symlink():
                continue
            if getattr(ent.stat(follow_symlinks=False), 'st_file_attributes', 0) & 0x400:
                continue
            yield ent


def pool(root):
    works = sorted((Path(e.path) for e in entries(root) if e.is_dir()), key=str)
    groups = defaultdict(list)
    for work in works[:LIMITS['works']]:
        todo = deque([(work, 0)])
        for _ in range(LIMITS['directories_per_work']):
            if not todo:
                break
            parent, depth = todo.popleft()
            for ent in sorted(entries(parent), key=lambda e: e.name.casefold()):
                if ent.is_dir() and depth < LIMITS['max_depth']:
                    todo.append((Path(ent.path), depth+1))
                elif ent.name.lower().endswith('.stl') and ent.is_file():
                    category = kind(ent.name)
                    faces, rem = divmod(ent.stat().st_size-84, 50)
                    if category and not rem and LIMITS['min_faces'] <= faces <= LIMITS['max_faces']:
                        groups[(work.name, category)].append((abs(faces-115000), ent.path))
    # Round robin, one per work/category before a second from the same group.
    picks = []
    for i in range(LIMITS['max_per_kind_per_work']):
        for key, candidates in groups.items():
            if len(candidates) > i:
                picks.append(dict(work=key[0], category=key[1], source=sorted(candidates)[i][1]))
    return picks[:LIMITS['max_scans']], sum(map(len, groups.values()))


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for data in iter(lambda: stream.read(1 << 20), b''):
            h.update(data)
    return h.hexdigest()


def measure(row):
    tri = geometry.load_stl(row['source'])
    size = np.ptp(tri.reshape(-1, 3).astype(float), axis=0)
    row.update(faces=len(tri), size_mm=size.tolist())
    if size.max() > LIMITS['max_longest_mm'] or size[2] > LIMITS['max_height_mm'] or size.min() < .2:
        row.update(skip='outside size bounds')
        return
    scan = geometry.scan(tri)
    area = scan.area[scan.src]
    # Estimate local XY section width under a parallel-sheet approximation.
    # Used for ranking only. Confirmation uses actual paths in the original placement.
    xy = scan.width / np.maximum(np.hypot(scan.axis[:, 0], scan.axis[:, 1]), 1e-6)
    a10, a20, a35 = [float(area[xy < t].sum()) for t in (.10, .20, .35)]
    row.update(area_under_045_mm2=float(area[scan.width < .45].sum()),
               estimated_xy_under_010_mm2=a10, estimated_xy_under_020_mm2=a20,
               estimated_xy_under_035_mm2=a35, risk_score=a10 + .3*a20 + .05*a35)


def choose(rows, limit=3):
    selected = []
    for row in sorted(rows, key=lambda r: -r.get('risk_score', 0)):
        if len(selected) >= min(limit, LIMITS['max_sliced']) or row.get('risk_score', 0) <= 0:
            break
        if any(x['work'] == row['work'] or x['category'] == row['category'] for x in selected):
            continue
        selected.append(row)
    return selected


def shortlist(selected):
    """Keep screening attempts in the manifest, including post-selection exclusions."""
    included, excluded = [], {}
    for row in selected:
        key = row['id']
        if any(SKIP.search(x) for x in Path(row['source']).parts):
            excluded[key] = 'Excluded path, including pre-supported geometry'
        elif 'verification' not in row:
            excluded[key] = 'Missing original slice'
        elif not row['verification']['missing']:
            excluded[key] = 'No missing thin-wall midpoints'
        else:
            included.append(key)
    return dict(included=included, excluded=excluded)


def confirm(scan, gcode):
    from paths import Toolpath
    tool = Toolpath.from_gcode(gcode)
    offset = tool.offset_for(scan.bounds)
    indices = np.flatnonzero(scan.width < .45)
    misses = ~tool.covered(scan.mid[indices], offset, tolerance=.04)
    ids = indices[misses]
    area = scan.area[scan.src[ids]]
    return dict(samples=len(indices), missing=len(ids), missing_area_mm2=float(area.sum()),
                missing_under_020=int((scan.width[ids] < .2).sum()),
                model_layers=len(tool.z), translation_mm=offset.tolist())


def screen(root, out, limit=3):
    import bbs
    out.mkdir(parents=True, exist_ok=False)
    rows, eligible = pool(root)
    for row in rows:
        try:
            measure(row)
        except (OSError, ValueError) as error:
            row.update(skip=str(error))
        print(row['work'], Path(row['source']).name, row.get('risk_score', row.get('skip')), flush=True)
    selected = choose(rows, limit)
    summary = dict(limits=LIMITS, eligible=eligible, surveyed=rows, selected=selected, mode='arachne',
                   layer_height=.08, nozzle=.4, scale=1, target_mm=.45, tolerance_mm=.04,
                   profile_sha256=digest(bbs.DEFAULT_PROFILE),
                   ranking='XY area under 0.1 mm + 0.3×area under 0.2 mm + 0.05×area under 0.35 mm')

    def save():
        temp = out/'manifest.part'
        temp.write_text(json.dumps(summary, ensure_ascii=False, allow_nan=False, indent=2), encoding='utf8')
        temp.replace(out/'manifest.json')

    for i, row in enumerate(selected, 1):
        key = f'{i:02d}'
        row.update(id=key, source_sha256=digest(row['source']), scan=f'{key}/source/scan.npz',
                   gcode=f'{key}/baseline/plate_1.gcode')
    save()
    for row in selected:
        print('SELECTED', row['id'], row['source'], flush=True)
    for row in selected:
        case = out/row['id']
        folder = case/'source'
        folder.mkdir(parents=True)
        original = folder/'original.stl'
        shutil.copyfile(row['source'], original)
        if digest(original) != row['source_sha256']:
            raise RuntimeError('Source changed while taking the snapshot')
        scan = geometry.scan(geometry.load_stl(original))
        scan.save(folder/'scan.npz')
        scan.flags().tofile(folder/'initial.bin')
        try:
            gcode = bbs.slice_stl(original, case/'baseline', mode='arachne', layer_height=.08, nozzle=.4)
            row['verification'] = confirm(scan, gcode)
            print('VERIFIED', row['id'], row['verification'], flush=True)
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
            row['error'] = str(error)
        save()
    summary['shortlist'] = shortlist(selected)
    save()
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('out', type=Path)
    parser.add_argument('--limit', type=int, choices=(1, 2, 3), default=3)
    args = parser.parse_args()
    report = screen(args.root, args.out, args.limit)
    if not report['selected'] or any('verification' not in r for r in report['selected']):
        raise SystemExit(1)
