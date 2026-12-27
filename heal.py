"""Conservative, optional hole/SI repair, in mm. No vertex motion or global remesh."""
import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components


def _mesh(v, f):
    import pymeshlab as ml
    ms = ml.MeshSet()
    ms.add_mesh(ml.Mesh(vertex_matrix=np.asarray(v, dtype=float), face_matrix=f))
    return ms


def _si(ms):
    ms.compute_selection_by_self_intersections_per_face()
    return ms.current_mesh().face_selection_array().copy()


def _border(f, n):
    e = np.vstack([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    code = e.min(1).astype(np.int64)*n + e.max(1)
    _, j, i, count = np.unique(code, return_index=True, return_inverse=True, return_counts=True)
    balance = np.bincount(i.ravel(), weights=np.sign(e[:, 0] - e[:, 1]))
    bad = (count > 2) | ((count == 2) & (balance != 0))
    return e[j[count == 1]], e[j[bad]]


def _small(v, border, limit, edge_limit, oriented=True):
    """Every proposed opening must be a simple cycle inside its own small box."""
    if len(border) == 0:
        return True
    ids, ij = np.unique(border, return_inverse=True)
    ij = ij.reshape(-1, 2)
    if len(ids) != len(ij) or (np.bincount(ij.ravel()) != 2).any():
        return False
    if oriented and (len(np.unique(ij[:, 0])) != len(ids) or len(np.unique(ij[:, 1])) != len(ids)):
        return False
    mat = csr_matrix((np.ones(len(ij)), ij.T), shape=(len(ids), len(ids)))
    n, groups = connected_components(mat, directed=False)
    for i in range(n):
        pts = v[ids[groups == i]]
        span = np.ptp(pts, axis=0)
        if len(pts) > edge_limit or span @ span > limit * limit:
            return False
    return True


def _area(v, f):
    a, b, c = v[f].transpose(1, 0, 2)
    cross = np.cross(b - a, c - a)
    return .5*np.sqrt(np.einsum('ij,ij->i', cross, cross))


def clean(v, f, si_mask=None, protect=()):
    """Return vertices, faces and JSON-safe report. The input arrays are not modified.

    si_mask is optional and, if provided, must refer to this exact f. New faces
    follow the retained faces in their original order. Any failed geometric or
    topological check discards the entire proposed patch.
    """
    v, f = np.asarray(v), np.asarray(f)
    report = dict(applied=False, removed_indices=[], added_faces=0, removed_area_mm2=0.)

    def reject(reason):
        report['reason'] = reason
        return v, f, report

    if not len(f):
        return reject('empty')
    a = _area(v, f)
    good = np.flatnonzero(a > 1e-14)
    if not len(good):
        return reject('no_usable_faces')
    faces = f[good]
    border, bad = _border(faces, len(v))
    report.update(open_edges_before=len(border), inconsistent_edges_before=len(bad))
    if len(border) > 3000 or not _small(v, border, .30, 32, oriented=False):
        return reject('large_or_ambiguous_open_boundary')
    if si_mask is None:
        si = _si(_mesh(v, faces))
    else:
        if np.shape(si_mask) != (len(f),):
            raise ValueError('si_mask must be per input face')
        si = np.asarray(si_mask, bool)[good]
    report['self_intersections_before'] = int(si.sum())
    if not si.any() and not len(border) and not len(bad) and len(faces) == len(f):
        return reject('no_repair_needed')
    seed = np.unique(np.concatenate((faces[si].ravel(), border.ravel(), bad.ravel())))
    if len(seed) > 5000:
        return reject('extensive_damage')
    protected = np.zeros(len(f), bool)
    if len(protect):
        protected[np.asarray(protect)] = True

    # Crop with a collar. Faces closing its artificial outer cuts are never used.
    remove = a <= 1e-14
    extra = np.empty((0, 3), dtype=f.dtype)
    if len(seed):
        active = seed
        for _ in range(5):
            crop = np.isin(faces, active).any(axis=1)
            active = np.unique(faces[crop])
        ids, mapping = np.unique(faces[crop], return_inverse=True)
        local = mapping.reshape(-1, 3).astype(np.int32)
        points = v[ids]
        outer, _ = _border(local, len(ids))
        outer = outer[~np.isin(ids[outer], border).any(axis=1)]
        outside = np.unique(outer)
        discard = si[crop] | np.isin(ids[local], bad).any(axis=1)

        def inner(t):
            edges, broken = _border(t, len(ids))
            return edges[~np.isin(edges, outside).any(axis=1)], broken

        for _ in range(4):
            for _ in range(10):
                edges, broken = inner(local[~discard])
                singular = np.flatnonzero(np.bincount(edges.ravel()) > 2)
                if not len(singular) and not len(broken):
                    break
                discard |= np.isin(local, np.union1d(singular, broken)).any(axis=1)
            else:
                return reject('branching_boundary')
            if (not len(edges) or np.isin(local[discard], outside).any() or
                    not _small(points, edges, 2.0, 47)):
                return reject('patch_too_large')
            remove[good[crop]] = discard
            if (remove & protected).any():
                return reject('protected_face')
            keep = local[~discard]
            ms = _mesh(points, keep)
            ms.meshing_close_holes(maxholesize=48, selfintersection=True, refinehole=False)
            m = ms.current_mesh()
            tri = m.face_matrix()
            if not np.array_equal(tri[:len(keep)], keep) or not np.array_equal(m.vertex_matrix(), points):
                return reject('unexpected_remap')
            new = tri[len(keep):]
            new = new[np.isin(new, edges).all(axis=1)]
            trial = np.vstack([keep, new])
            remaining, broken = inner(trial)
            crossed = trial[_si(_mesh(points, trial))]
            todo = np.union1d(remaining, np.union1d(broken, crossed))
            if not len(todo):
                extra = ids[new].astype(f.dtype)
                break
            discard |= np.isin(local, todo).any(axis=1)
        else:
            return reject('no_safe_patch')

    if (remove & protected).any() or (protected.any() and np.isin(extra, f[protected]).any()):
        return reject('protected_face')
    if len(extra) and (_area(v, extra) <= 1e-14).any():
        return reject('degenerate_patch')
    final = np.vstack([f[~remove], extra])
    ids, remap = np.unique(final, return_inverse=True)
    vv, ff = v[ids], remap.reshape(-1, 3).astype(f.dtype)
    if (not len(vv) or not np.array_equal(v.min(0), vv.min(0)) or
            not np.array_equal(v.max(0), vv.max(0))):
        return reject('extrema_changed')
    border, bad = _border(ff, len(vv))
    if len(border) or len(bad):
        return reject('not_closed_or_inconsistent')
    ms = _mesh(vv, ff)
    if _si(ms).any():
        return reject('residual_intersections')
    topo = ms.get_topological_measures()
    if not topo['is_mesh_two_manifold'] or topo['number_holes']:
        return reject('non_manifold')
    report.update(applied=True, reason='verified', removed_indices=np.flatnonzero(remove).tolist(),
                  added_faces=len(extra), removed_area_mm2=float(a[remove].sum()), open_edges_after=0,
                  self_intersections_after=0, watertight=True, components=int(topo['connected_components_number']))
    return vv, ff, report
