"""Recovery when Classic removes the entire bed contact before the first slice."""
from dataclasses import dataclass
import json
import zipfile

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
import shapely

from audit import _section, _probes, _status
import bbs
from paths import Toolpath


def _connected_pairs(scan, z, target):
    """Select thin patches meeting the bed, without activating distant thin features."""
    pairs = np.flatnonzero(scan.width < target)
    keep = np.zeros(len(scan.width), bool)
    if not len(pairs):
        return keep
    faces = np.c_[scan.f[scan.src[pairs]], scan.f[scan.dst[pairs]]]
    height = scan.v[faces, 2]
    touches = (height.min(1) <= z) & (height.max(1) >= z)
    # Each opposing triangle pair connects its six vertex indices.
    first = np.repeat(faces[:, 0], 5)
    graph = coo_matrix((np.ones(len(first), bool), (first, faces[:, 1:].ravel())),
                       shape=(len(scan.v), len(scan.v)))
    labels = connected_components(graph, directed=False, return_labels=True)[1][faces[:, 0]]
    keep[pairs] = np.isin(labels, labels[touches])
    return keep


@dataclass
class Contact:
    height: float
    width: float
    goal: float
    translation: list
    probes: np.ndarray
    active: np.ndarray


def diagnose(scan, base, params):
    """A generic -100 alone says nothing about the cause. Require a thin closed footprint."""
    placement = json.loads((base/'placement.json').read_text(encoding='utf8'))
    with zipfile.ZipFile(base/'project.3mf') as z:
        cfg = json.loads(z.read(bbs.CONFIG))
    if (cfg.get('wall_generator') != 'classic' or str(cfg.get('detect_thin_wall')) != '0'
            or str(cfg.get('raft_layers', '0')) != '0'):
        return None
    try:
        height = float(cfg['initial_layer_print_height'])
        width = float(cfg['initial_layer_line_width'])
    except (TypeError, KeyError, ValueError):
        return None
    if not (0 < height < width <= .60):
        return None
    plane = scan.bounds[0, 2] + .5*height
    xyz = scan.v[scan.f, 2]
    crossing = (xyz.min(1) <= plane) & (xyz.max(1) > plane)
    triangles = scan.v[scan.f[crossing]]
    if not len(triangles):
        return None
    try:
        probes, _, _ = _probes(triangles, [plane], .10)
        if not (probes[:, 6] == 0).any():
            return None
        solid = shapely.build_area(shapely.multilinestrings(_section(triangles, plane)))
        if solid.is_empty or not solid.is_valid or not solid.buffer(-.5*width).is_empty:
            return None
    except (ValueError, shapely.errors.GEOSException):
        return None
    # Allow 0.04 mm for the spread of the local displacement field. Keep the
    # ordinary +0.15 / 0.60 mm escalation bounds and the user's displacement cap.
    target = params['target']
    goal = max(target, min(width + .04, target + .15, .60))
    active = _connected_pairs(scan, plane, goal)
    if not active.any():
        return None
    return Contact(height, width, goal, placement['translation_mm'], probes, active)


def verify(contact, candidate, scan, params, opts):
    """Only publish a real, same-process slice with measured first-layer extrusion."""
    if not candidate.stats['moved']:
        raise RuntimeError('经典墙原件首层过薄。受保护区域或位移限制影响，底部未能增厚。')
    options = dict(opts, translation_mm=contact.translation)
    try:
        code = bbs.slice_stl(candidate.stl, candidate.stl.parent/'output',
                             mode='classic', layer_height=params['layer_height'], **options)
    except bbs.SliceError as exc:
        raise RuntimeError(f'底部增厚后经典墙仍无法切片（{exc.code}）。请检查保护区、位移上限或尝试 Arachne。') from exc
    tool = Toolpath.from_gcode(code)
    offset = tool.offset_for(scan.bounds)
    if not np.allclose(offset, contact.translation, atol=1e-4, rtol=0):
        raise RuntimeError('首层复切位置改变，无法校验。')
    if (abs(tool.z[0] - contact.height) > 1e-4 or abs(tool.heights[0]-contact.height) > 1e-4
            or np.any(tool.z[1:] - tool.heights[1:] - tool.z[:-1] > 1e-4)):
        raise RuntimeError('经典墙复切后首层或后续层仍无模型走线，请检查摆放和支撑。')
    probes = contact.probes
    covered = _status(tool, offset, probes, .04)
    wall = probes[:, 6] == 0
    if not covered[wall].all() or covered[~wall].any():
        raise RuntimeError('经典墙复切后首层仍有薄壁缺失或窄缝被覆盖，未采纳修复件。')
    candidate.gcode, candidate.tool = code, tool
    candidate.reached = tool.covered(scan.mid, offset)
    scope = scan.width < params['target']
    candidate.stats.update(baseline_unavailable=True, samples=int(scope.sum()),
                           remaining=int((scope & ~candidate.reached).sum()),
                           first_layer_coverage=float(100*covered[wall].mean()))
    candidate.report['first_layer_rescue'] = dict(
        baseline_code=-100, target_mm=contact.goal, first_layer_height_mm=contact.height,
        first_layer_line_width_mm=contact.width, wall_probes=int(wall.sum()),
        wall_hits=int(covered[wall].sum()), gap_probes=int((~wall).sum()),
        gap_hits=int(covered[~wall].sum()), active_pairs=int(contact.active.sum()))
