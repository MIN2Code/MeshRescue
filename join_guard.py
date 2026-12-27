"""Protect mating faces and sliver fans using only the original mesh, in mm."""
from dataclasses import dataclass

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components

from geometry import Scan, length, unit
from sides import _neighbors


@dataclass
class JoinGuard:
    cap: np.ndarray
    stats: dict


def _rings(faces):
    edges = np.vstack([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])
    _, at, counts = np.unique(np.sort(edges, axis=1), axis=0, return_index=True, return_counts=True)
    ids, links = np.unique(edges[at[counts == 1]], return_inverse=True)
    if not len(ids):
        return []
    links = links.reshape(-1, 2)
    graph = csr_matrix((np.ones(len(links)), links.T), shape=(len(ids), len(ids)))
    count, labels = connected_components(graph, directed=False)
    if count < 2:
        return []
    degree = np.bincount(links.ravel())
    return [ids[labels == j] for j in range(count) if (degree[labels == j] == 2).all()]


def _keys(v, faces, all_faces, normal):
    """An inner rim must lead to a distinct four-corner elevated or recessed end."""
    rings = sorted(_rings(faces), key=lambda x: np.linalg.norm(np.ptp(v[x], axis=0)), reverse=True)
    for rim in rings[1:]:
        if not 4 <= len(rim) <= 96:
            continue
        # A side triangle may touch only one rim vertex. Include those triangles
        # too, otherwise a corner of a diagonally split side can be missed.
        neighbours = all_faces[np.isin(all_faces, rim).any(axis=1)]
        tip = np.setdiff1d(neighbours, faces)
        if len(tip) != 4:
            continue
        delta = v[tip] - v[rim].mean(0)
        z = np.einsum('ij,j->i', delta, normal)
        if abs(z.mean()) < .65 or np.ptp(z) > .35 * abs(z.mean()):
            continue
        # Two pairs of opposite sides and a pair of matching diagonals.
        a, b = np.triu_indices(4, 1)
        d = np.sort(length(v[tip[a]] - v[tip[b]]))
        if d[0] < .55 or d[5] > 22. or np.any(d[1::2] > 1.12*d[::2]):
            continue
        if abs(d[0]**2 + d[2]**2 - d[4]**2) > .18*d[4]**2:
            continue
        # A through-opening with a rectangular far rim is not a peg end.
        if np.isin(all_faces, tip).all(axis=1).sum() != 2:
            continue
        yield tip


def analyze(s: Scan) -> JoinGuard:
    v, f = s.v, s.f
    cap = np.full(len(v), np.inf)
    stats = dict(keyed_patches=0, rectangular_keys=0, locked_patch_area_mm2=0.,
                 fan_patches=0, sliver_faces=0, fixed_vertices=0, limited_vertices=0)
    if not len(f):
        return JoinGuard(cap, stats)
    p = v[f]
    n = unit(np.cross(p[:, 1]-p[:, 0], p[:, 2]-p[:, 0]))
    longest = np.maximum.reduce([length(p[:, j]-p[:, j-1]) for j in range(3)])
    altitude = 2*s.area/np.maximum(longest, 1.e-12)
    del p

    i, j = _neighbors(f, len(v))
    smooth = np.einsum('ij,ij->i', n[i], n[j]) > np.cos(np.radians(7))
    graph = csr_matrix((np.ones(smooth.sum(), bool), (i[smooth], j[smooth])), shape=(len(f), len(f)))
    count, labels = connected_components(graph, directed=False)
    area = np.bincount(labels, weights=s.area, minlength=count)
    candidates = np.flatnonzero(area >= 18.)
    order = np.argsort(labels)
    stop = np.bincount(labels, minlength=count).cumsum()
    start = np.r_[0, stop[:-1]]
    fixed = np.zeros(len(v), bool)
    transition = np.zeros(len(f), bool)
    for k in candidates:
        ids = order[start[k]:stop[k]]
        if not 4 <= len(ids) <= 12000:
            continue
        normal = (s.area[ids, None]*n[ids]).sum(axis=0)
        if np.einsum('i,i->', normal, normal) < (.97*area[k])**2:
            continue
        normal /= np.sqrt(np.einsum('i,i->', normal, normal))
        points = np.unique(f[ids])
        xy = v[points]
        if np.ptp(np.einsum('ij,j->i', xy, normal)) > .035*np.linalg.norm(np.ptp(xy, axis=0)) + .12:
            continue
        crossing = (labels[i] == k) ^ (labels[j] == k)
        adjacent = np.where(labels[i[crossing]] == k, j[crossing], i[crossing])
        keys = list(_keys(v, f[ids], f, normal))
        if keys:
            fixed[points] = True
            fixed[np.concatenate(keys)] = True
            stats['keyed_patches'] += 1
            stats['rectangular_keys'] += len(keys)
            stats['locked_patch_area_mm2'] += float(area[k])
            # A transition may continue along a smooth shoulder, never across
            # the narrow rim to the opposite side of a printable sheet.
            transition[adjacent[np.einsum('ij,j->i', n[adjacent], normal) > .60]] = True
            continue
        # Unkeyed slivers get a soft cap only when they form an extended fan.
        # A single thin wall or two triangles spanning a plate do not qualify.
        fans = ids[(longest[ids] >= 6.) & (longest[ids] > 30*altitude[ids]) &
                   (altitude[ids] > 1.e-8)]
        if len(fans) < 10 or s.area[fans].sum() < area[k]*.15:
            continue
        if np.unique(f[fans], return_counts=True)[1].max() < 5:
            continue
        values = np.clip(.24*altitude[fans], .008, .085)
        np.minimum.at(cap, f[fans].ravel(), np.repeat(values, 3))
        stats['fan_patches'] += 1
        stats['sliver_faces'] += len(fans)
    cap[fixed] = 0.
    for tri in f[transition]:
        origin = v[tri[fixed[tri]]]
        if len(origin):
            dist = np.linalg.norm(v[tri, None] - origin[None, :], axis=2).min(axis=1)
            near = dist < .55
            np.minimum.at(cap, tri[near], .02 + .23*dist[near])
    stats.update(fixed_vertices=int(fixed.sum()), limited_vertices=int(np.isfinite(cap).sum()),
                 locked_patch_area_mm2=round(stats['locked_patch_area_mm2'], 4))
    return JoinGuard(cap, stats)
