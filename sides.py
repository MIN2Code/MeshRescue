"""Infer which side can accept material. All surface quantities are in mm."""
from dataclasses import dataclass

import numpy as np

from geometry import EPS, Scan, unit


def _dot(x, y):
    return np.einsum("...i,...i->...", x, y)


def _split(score, a, b, inner):
    a, b = np.broadcast_arrays(np.asarray(a, dtype=int), np.asarray(b, dtype=int))
    valid = (a >= 0) & (b >= 0) & (a < len(score)) & (b < len(score))
    difference = np.zeros(a.shape)
    difference[valid] = score[a[valid]] - score[b[valid]]
    # Treat an unobserved pair as neutral. Swapping endpoints reverses the split.
    difference = np.where(np.isfinite(difference), difference, 0.)
    scale, gain = (.38, 1.65) if inner else (.32, 1.15)
    return np.clip(.5 + scale * np.tanh(gain * difference), .12, .88)


@dataclass
class Sides:
    share: np.ndarray
    inner_share: np.ndarray
    cap: np.ndarray
    stats: dict
    _score: np.ndarray

    def for_pairs(self, a, b, inner=False):
        return _split(self._score, a, b, inner)


def _neighbors(f, v_count):
    """Only smooth across an actual edge, never between nearby sheets."""
    i = f.ravel().astype(np.int64)
    j = f[:, [1, 2, 0]].ravel()
    edge = np.minimum(i, j) * v_count + np.maximum(i, j)
    order = edge.argsort()
    same = np.diff(edge[order]) == 0
    pair = np.flatnonzero(same & ~np.r_[False, same[:-1]] & ~np.r_[same[1:], False])
    return order[pair] // 3, order[pair + 1] // 3


def _local_geometry(s, ids, normal):
    i, j = _neighbors(s.f[ids], len(s.v))
    cosine = np.clip(_dot(normal[i], normal[j]), -1., 1.)
    # Ignore sheet rims and sharp turns. Otherwise a featureless rectangular
    # plate would be classified as relief simply because it has an end cap.
    keep = cosine > .60
    a, b = np.r_[i[keep], j[keep]], np.r_[j[keep], i[keep]]
    n = len(ids)
    count = np.maximum(1, np.bincount(a, minlength=n))

    def smooth(values):
        avg = np.bincount(a, values[b], minlength=n) / count
        return np.where(count > 1, .6 * values + .4 * avg, values)

    # Dihedral variation over a short distance is evidence of fine detail.
    # Use the stronger local change so a single crease is not averaged away.
    length = np.sqrt(s.area[ids])
    turn = np.sqrt(np.maximum(0., 2 - 2 * cosine[keep]))
    size = np.clip(length[i[keep]] + length[j[keep]], .15, 1.)
    wrinkle = np.clip((turn - .02) / (.16 + size * .6), 0., 1.)
    detail = np.zeros(n)
    np.maximum.at(detail, i[keep], wrinkle)
    np.maximum.at(detail, j[keep], wrinkle)
    flat = cosine > .99998
    planar_area = s.area[ids].copy()
    np.add.at(planar_area, i[flat], s.area[ids[j[flat]]])
    np.add.at(planar_area, j[flat], s.area[ids[i[flat]]])
    # An adjacent gently tilted facet supplies a circumferential tangent for
    # a short bore whose ends let most of the regular ray fan escape.
    tangent = np.zeros_like(normal)
    curved = (cosine > .82) & (cosine < .999995)
    for source, target in ((i[curved], j[curved]), (j[curved], i[curved])):
        tangent[source] = normal[target] - cosine[curved, None] * normal[source]
    return smooth(detail), planar_area, smooth, unit(tangent)


def _fan(normals):
    """One normal, twelve near-normal and six oblique rays in a local frame."""
    axis = np.eye(3)[np.argmin(abs(normals), axis=1)]
    u = unit(np.cross(normals, axis))
    v = np.cross(normals, u)
    groups = [normals[:, None, :]]
    for count, tilt in ((12, np.pi/6), (6, np.pi/3)):
        phi = np.arange(count) * (2 * np.pi / count)
        tangent = u[:, None, :] * np.cos(phi)[None, :, None] + v[:, None, :] * np.sin(phi)[None, :, None]
        groups.append(normals[:, None, :] * np.cos(tilt) + tangent * np.sin(tilt))
    return np.concatenate(groups, axis=1), u, v


def _bore(d, hit_n, dirs, n, u, v):
    """Test whether a fan hits both arcs of a common inward circular wall."""
    # R is half the first normal ray length. For a cylinder, projecting the
    # vector between contacts perpendicular to its axis gives R*(n-hit_n).
    diameter = d[:, 0]
    ids = np.flatnonzero((diameter > .60) & (diameter < 20.) &
                         (_dot(hit_n[:, 0], n) < -.94))
    hole = np.zeros(len(d), dtype=bool)
    if not len(ids):
        return hole
    radius = diameter[ids, None] * .5
    side = hit_n[ids, 1:13]
    cos = _dot(side, n[ids, None])
    dx, dy = _dot(side, u[ids, None]), _dot(side, v[ids, None])
    sin = np.maximum(np.hypot(dx, dy), 1e-10)
    dx, dy = dx / sin, dy / sin
    # Components in the source normal and inferred circumferential direction.
    vec = dirs[ids, 1:13]
    rel = np.minimum(d[ids, 1:13] / radius, 10.)
    axial = rel * _dot(vec, n[ids, None])
    transverse = rel * (_dot(vec, u[ids, None]) * dx + _dot(vec, v[ids, None]) * dy)
    match = ((sin > .36) & (cos < -.25) & (abs(axial - (1 - cos)) < .18)
             & (abs(transverse + sin) < .20))
    # The transverse normals on a cylinder share one unoriented axis. This
    # rejects boxes, spherical cups, and unrelated opposing curved surfaces.
    count = match.sum(axis=1)
    alignment = np.hypot(((dx*dx-dy*dy)*match).sum(1), (2*dx*dy*match).sum(1))
    bias = np.hypot((dx*match).sum(1), (dy*match).sum(1))
    hole[ids] = (count >= 4) & (alignment > .94 * count) & (bias < .40 * count)
    return hole


def _observe(s, ids, normals, planar_area, tangent):
    import open3d as o3d
    scene = o3d.t.geometry.RaycastingScene(nthreads=4)
    scene.add_triangles(s.v.astype(np.float32), s.f.astype(np.uint32))
    count = len(ids)
    hidden, gap = np.zeros(count), np.full(count, np.inf)
    bore = np.zeros(count, bool)
    contact = np.zeros(count, bool)
    for start in range(0, count, 8192):
        part = slice(start, start + 8192)
        n = normals[part]
        center = s.v[s.f[ids[part]]].mean(axis=1)
        dirs, u, v = _fan(n)
        rays = np.empty((*dirs.shape[:2], 6), np.float32)
        rays[:, :, :3] = center[:, None, :] + EPS * dirs
        rays[:, :, 3:] = dirs
        hits = scene.cast_rays(rays, nthreads=4)
        d = hits["t_hit"].numpy().astype(float) + EPS
        hit_n = hits["primitive_normals"].numpy()
        if s.inverted:
            hit_n = -hit_n
        cosine = _dot(hit_n, n[:, None])
        # Distances have a soft falloff. A remote enclosure matters much less
        # than an adjacent wall. Do not reward obstructions inside a tight gap.
        attenuation = 1 / (1 + d / 7.)
        hidden[part] = (.2 * attenuation[:, 0] + .4 * attenuation[:, 1:13].mean(1)
                        + .4 * attenuation[:, 13:].mean(1))
        gap[part] = np.where(cosine[:, 0] < -.70, d[:, 0], np.inf)
        bore[part] = _bore(d, hit_n, dirs, n, u, v)
        # Shallow holes: test four secants in the transverse plane only when
        # most of the original cone has escaped. A closed cup remains rejected.
        hint = tangent[part]
        short = np.flatnonzero((d[:, 0] > .6) & (d[:, 0] < 20) & (cosine[:, 0] < -.94)
                               & (np.isfinite(d[:, 1:13]).sum(1) < 6)
                               & (_dot(hint, hint) > .99) & ~bore[part])
        if len(short):
            angles = np.radians([0, -30, 30, -19, 19])[None, :, None]
            extra = np.cos(angles)*n[short, None] + np.sin(angles)*hint[short, None]
            extra_rays = np.concatenate((center[short, None] + extra*EPS, extra), axis=2)
            r = scene.cast_rays(extra_rays.astype(np.float32), nthreads=4)
            dist = r["t_hit"].numpy().astype(float) + EPS
            target = r["primitive_normals"].numpy() * (-1 if s.inverted else 1)
            bore[start + short] = _bore(dist, target, extra, n[short], u[short], v[short])
        # A broad patch alone is insufficient evidence of a joint. Require a
        # nearby parallel counterpart across most of the local cone as well.
        aligned = (cosine[:, 1:13] < -.9995) & (d[:, 1:13] < .31)
        contact[part] = ((planar_area[part] > .8) & (d[:, 0] < .25)
                         & (cosine[:, 0] < -.9995) & (aligned.sum(1) >= 9))
    return hidden, gap, bore, contact


def analyze(s: Scan, extra_faces=()) -> Sides:
    """Estimate a source-side fraction and absolute vertex motion limits once."""
    score = np.full(len(s.f), np.nan)
    cap = np.full(len(s.v), np.inf)
    ids = np.unique(np.concatenate((s.src, s.dst, np.asarray(extra_faces, int).ravel())))
    ids = ids[(ids >= 0) & (ids < len(s.f))]
    ids = ids[s.area[ids] > 1e-12]
    hole_count = contacts = narrow = 0
    if len(ids):
        p = s.v[s.f[ids]]
        normals = unit(np.cross(p[:, 1]-p[:, 0], p[:, 2]-p[:, 0]))
        if s.inverted:
            normals *= -1
        del p
        detail, planar_area, smooth, tangent = _local_geometry(s, ids, normals)
        hidden, gap, bore, contact = _observe(s, ids, normals, planar_area, tangent)
        # Preserve small air gaps even where the opposite sheet hides this face.
        tight = np.clip(1. - gap / .85, 0., 1.)
        tendency = smooth(1.35 * smooth(hidden) - .72 * detail - 2.15 * tight)
        score[ids] = tendency - .75 * tight - 2. * (bore | contact)
        limits = np.where(gap < .60, gap * .20, np.inf)
        limits[contact | bore] = 0.
        np.minimum.at(cap, s.f[ids].ravel(), np.repeat(limits, 3))
        hole_count, contacts, narrow = int(bore.sum()), int(contact.sum()), int((gap < .60).sum())
    share = _split(score, s.src, s.dst, False)
    inner = _split(score, s.src, s.dst, True)
    stats = dict(observed_faces=len(ids), bore_faces=hole_count, contact_faces=contacts,
                 narrow_gap_faces=narrow, limited_vertices=int(np.isfinite(cap).sum()),
                 fixed_vertices=int((cap == 0).sum()),
                 biased_pairs=int((abs(share-.5) >= .10).sum()))
    return Sides(share, inner, cap, stats, score)
