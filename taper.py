"""Local taper protection for thin pointed ends, in original STL coordinates."""
from dataclasses import dataclass
import numpy as np
from scipy.spatial import cKDTree


def _dots(x, y):
    return np.einsum("...i,...i->...", x, y)


def _tips(s):
    # The inward axis is estimated independently at each possible end from
    # the first moment of a one-millimetre ball. Weight by triangle area to
    # avoid giving a dense terminal cap disproportionate influence.
    v, f = s.v, s.f
    area = np.bincount(f.ravel(), np.repeat(s.area, 3), minlength=len(v))
    narrow = np.flatnonzero(s.width < .4)
    # Only decimate the search seeds, not the actual STL or the vertices
    # used to measure a tip's cross-sections.
    if len(narrow)>60000:
        cells=np.floor(s.mid[narrow]/.055).astype(np.int32)
        _,first=np.unique(cells,axis=0,return_index=True)
        narrow=narrow[first]
    ids = np.unique(f[np.r_[s.src[narrow], s.dst[narrow]]])
    tree = cKDTree(v)
    found = []
    for start in range(0, len(ids), 512):
        batch = ids[start:start + 512]
        groups = tree.query_ball_point(v[batch], 1.)
        counts = np.array([len(g) for g in groups])
        rows = np.repeat(np.arange(len(batch)), counts)
        ix = np.concatenate(groups).astype(int)
        offsets = v[ix] - v[batch[rows]]
        total = np.maximum(np.bincount(rows, area[ix]), 1e-14)
        center = np.column_stack([np.bincount(rows, area[ix]*val)/total for val in offsets.T])
        norm = np.linalg.norm(center, axis=1)
        for k in np.flatnonzero((norm > .42) & (counts >= 10)):
            i = batch[k]
            axis = center[k] / norm[k]
            delta = v[groups[k]] - v[i]
            along = _dots(delta, axis)
            if along.min() < -.055:
                continue
            radial = delta - along[:,None]*axis
            if _dots(radial, radial).max() > .43**2:
                continue
            transverse = np.linalg.eigvalsh(np.einsum("ni,nj,n->ij", radial, radial,
                                                       area[groups[k]])/total[k])
            if transverse[1] < max(.018**2, .095*transverse[2]):
                continue
            found.append((float(-along.min()), i, axis))
    return sorted(found, key=lambda row: row[0])


_STATIONS = np.arange(.12, 2.53, .10)


@dataclass
class _End:
    center: np.ndarray
    axis: np.ndarray
    vertices: np.ndarray
    faces: np.ndarray
    distance: np.ndarray
    before: np.ndarray = None

    def profile(self, vertices):
        # Interpolate oriented section edges. A closed loop's projected area
        # is half the signed cross-product sum, independently of its center.
        triangles = (vertices[self.vertices] - self.center)[self.faces]
        h = _dots(triangles, self.axis)
        lo, hi = h.min(axis=1), h.max(axis=1)
        rows, face = np.nonzero((_STATIONS[:, None] >= lo) & (_STATIONS[:, None] < hi))
        z = _STATIONS[rows]
        below = h[face] <= z[:, None]

        def points(start):
            j, corner = np.nonzero(start & ~np.roll(start, -1, axis=1))
            a, b = (face[j], corner), (face[j], (corner+1)%3)
            t = (z[j]-h[a])/(h[b]-h[a])
            return triangles[a] + (triangles[b]-triangles[a])*t[:,None]

        a, b = points(below), points(~below)
        area = np.bincount(rows, _dots(np.cross(a,b),self.axis), minlength=len(_STATIONS))
        remainder = np.column_stack([np.bincount(rows, val, minlength=len(_STATIONS))
                                     for val in (a-b).T])
        radius = np.sqrt(abs(area) / (2*np.pi))
        radius[np.linalg.norm(remainder, axis=1) > .0001] = 0.
        return radius


@dataclass
class Taper:
    cap: np.ndarray
    stats: dict
    _v: np.ndarray
    _ends: list

    def adjust(self, v):
        """Reduce only existing displacements where the local profile turns back."""
        if not self._ends:
            return v
        offsets = v - self._v
        factors = np.ones(len(v))
        reductions = 0
        for end in self._ends:
            ids = end.vertices
            if not np.any(offsets[ids]):
                continue
            original = end.before
            valid = (original[:-1] > .01) & (original[1:] > .01) & (np.diff(original) > .002)
            current = v
            local = np.ones(len(ids))
            for _ in range(6):
                after = end.profile(current)
                # Allow small STL interpolation noise. Retain some of the
                # original local growth instead of a constant-width tip.
                bad = valid & (np.diff(after) < .16*np.diff(original)-.0005)
                if not bad.any():
                    break
                reductions += 1
                center = _STATIONS[:-1][bad] - .17
                separation = abs(end.distance[:,None] - center[None,:]).min(1)
                local *= 1 - .32*np.exp(-.5*(separation/.53)**2)
                if current is v:
                    current = v.copy()
                current[ids] = self._v[ids] + local[:,None]*offsets[ids]
            factors[ids] = np.minimum(factors[ids],local)
        self.stats["profile_reductions"] = reductions
        return self._v + factors[:,None]*offsets


def analyze(s):
    cap = np.full(len(s.v), np.inf)
    tree = cKDTree(s.v)
    ends = []
    tested = []
    for _, i, axis in _tips(s):
        center = s.v[i]
        if any(np.linalg.norm(p-center) < .30 for p in tested):
            continue
        tested.append(center)
        indices = np.asarray(tree.query_ball_point(center, 3.65))
        delta = s.v[indices] - center
        distance = _dots(delta, axis)
        radial = np.linalg.norm(delta-distance[:,None]*axis, axis=1)
        keep = (distance >= -.12) & (radial < .45+.31*distance)
        ids, z = indices[keep], distance[keep]
        lookup = np.full(len(s.v), -1, dtype=np.int32)
        lookup[ids] = np.arange(len(ids))
        faces = lookup[s.f]
        end = _End(center, axis, ids, faces[(faces >= 0).all(1)], z)
        r = end.profile(s.v)
        if (r[:12] < .005).any() or r[10] < r[1]+.055 or r[1] > .15:
            continue
        if (np.diff(r[:12]) < -.005).any():
            continue
        end.before = r
        ends.append(end)
        # Allow a small correction near the apex, expand slowly, and make
        # the downstream displacement track the diminishing thickness deficit.
        base = r[1]
        slope = (r[10]-base)/(.9)
        ceiling = np.minimum(.12, .018+.125*np.maximum(z,0.))
        blend = np.clip((z-.8)/1.30,0.,1.)
        limit = ceiling * (1-.8*blend*blend*(3-2*blend))
        # A root outside the thin region is left to the ordinary safeguards.
        limit += .3*np.clip((z-2.1)/.6,0.,1.)**2
        np.minimum.at(cap, ids, np.where(z < 2.7, limit, np.inf))
    return Taper(cap, dict(tips=len(ends), limited_vertices=int(np.isfinite(cap).sum())), s.v, ends)
