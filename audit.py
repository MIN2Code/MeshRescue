"""Independent fixed-STL transverse wall and gap checks on two Bambu slices.

Run: python audit.py original.stl before.gcode after.gcode [--csv probes.csv]
Uses neither the repair candidates nor the repaired mesh. G-code parsing and
the line-width envelope are shared with paths.py. See PATHS.md for scope.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import numpy as np
import shapely

from paths import Toolpath


def _read_stl(path):
    path = Path(path)
    with path.open("rb") as f:
        f.seek(80)
        count = int.from_bytes(f.read(4), "little")
        if path.stat().st_size == 84 + 50 * count:
            dtype = np.dtype([("normal", "<f4", (3,)), ("xyz", "<f4", (3, 3)), ("attr", "<u2")])
            triangles = np.fromfile(f, dtype, count)["xyz"].astype(float)
        else:
            f.seek(0)
            vertices = [s.split()[1:] for s in f if s.lstrip().lower().startswith(b"vertex")]
            triangles = np.array(vertices, dtype=float).reshape(-1, 3, 3)
    if not len(triangles) or not np.isfinite(triangles).all():
        raise ValueError("Expected nonempty STL with finite coordinates")
    return triangles


def _section(triangles, z):
    """Intersect triangles spanning z, interpolating shared edges in canonical order."""
    below = triangles[:, :, 2] <= z
    rows, left = np.nonzero(below != np.roll(below, -1, axis=1))
    right = (left + 1) % 3
    ascending = below[rows, left]
    a = triangles[rows, np.where(ascending, left, right)]
    b = triangles[rows, np.where(ascending, right, left)]
    d = b - a
    points = a[:, :2] + d[:, :2] * ((z - a[:, 2]) / d[:, 2])[:, None]
    segments = points.reshape(-1, 2, 2)
    return segments[np.any(segments[:, 0] != segments[:, 1], axis=1)]


def _closed(segments):
    lines = shapely.linestrings(segments)
    polygons, cuts, dangles, invalid = shapely.polygonize_full(lines)
    if polygons.is_empty or not (cuts.is_empty and dangles.is_empty and invalid.is_empty):
        return False
    # Crossings between different contours would invalidate odd/even pairs.
    return shapely.is_simple(shapely.multilinestrings(lines))


def _sweep(segments, step, angle):
    """Return probe XY, estimated normal width, normal quarter-chord XY, gap flag."""
    c, s = np.cos(angle), np.sin(angle)
    basis = np.array([[c, -s], [s, c]])
    rotated = np.einsum("nij,jk->nik", segments, basis)
    a, b = rotated[:, 0], rotated[:, 1]
    # Half-open Y ranges count a vertex crossing once, tangency zero or twice.
    rows = np.ceil(rotated[:, :, 1] / step - .5).astype(np.int64)
    first = np.minimum(rows[:, 0], rows[:, 1])
    counts = np.abs(rows[:, 0] - rows[:, 1])
    idx = np.repeat(np.arange(len(counts)), counts)
    if not len(idx):
        return np.empty((0, 6))
    row = np.arange(len(idx)) + np.repeat(first - counts.cumsum() + counts, counts)
    y = (row + .5) * step
    d = b[idx] - a[idx]
    slope = d[:, 0] / d[:, 1]
    x = a[idx, 0] + (y - a[idx, 1]) * slope
    order = np.lexsort((x, row))
    x, y, slope = x[order], y[order], slope[order]
    if len(y) % 2 or not np.array_equal(y[::2], y[1::2]):
        raise ValueError("odd crossing count")
    # Select just the nearest sweep orientation to the average section normal.
    # Avoid short chords across tangent corners or convergent edges.
    theta = np.arctan(slope)
    normal = .5 * (theta[:-1] + theta[1:])
    aligned = ((normal >= -np.pi / 8) & (normal < np.pi / 8)
               & (np.abs(np.diff(theta)) <= np.pi / 6)
               & (np.abs(theta[:-1]) <= np.pi / 6)
               & (np.abs(theta[1:]) <= np.pi / 6))
    chord = np.diff(x)
    thickness = chord * np.cos(normal)
    gap = np.arange(len(chord)) % 2 == 1
    relevant = np.where(gap, (.2 <= thickness) & (thickness <= .6),
                        (.1 <= thickness) & (thickness <= .4))
    keep = np.flatnonzero((y[:-1] == y[1:]) & aligned & relevant)
    mid = np.einsum("ij,kj->ik", np.column_stack((x[keep] + chord[keep] / 2, y[keep])), basis)
    return np.column_stack((mid, thickness[keep], chord[keep, None] * basis[:, 0] / 4, gap[keep]))


def _probes(triangles, z_values, step):
    lo, hi = triangles[:, :, 2].min(axis=1), triangles[:, :, 2].max(axis=1)
    excluded, empty, probes = [], [], []
    for layer, z in enumerate(z_values, 1):
        active = (lo <= z) & (hi > z)
        lines = _section(triangles[active], z)
        if not len(lines):
            empty.append(layer)
        elif not _closed(lines):
            excluded.append(layer)
        else:
            try:
                rows = np.vstack([_sweep(lines, step, k * np.pi / 4) for k in range(4)])
            except ValueError as exc:
                if str(exc) != "odd crossing count":
                    raise
                excluded.append(layer)
                continue
            if len(rows):
                probes.append(np.column_stack((rows[:, :2], np.full(len(rows), z),
                                               rows[:, 2:], np.full(len(rows), layer))))
    if not probes:
        raise ValueError("No valid wall/gap probes on these sections")
    return np.vstack(probes), excluded, empty


def _status(tool, offset, probes, tolerance):
    gap = probes[:, 6] == 1
    hit = tool.covered(probes[:, :3], offset, tolerance)
    # Three simultaneous hits only flag possible closure. Use no padding for gaps.
    mid = probes[gap, :3]
    delta = np.column_stack((probes[gap, 4:6], np.zeros(len(mid))))
    hit[gap] = tool.covered(np.vstack((mid - delta, mid, mid + delta)),
                            offset, 0.0).reshape(3, -1).all(axis=0)
    return hit


def _summary(before, after):
    return dict(count=len(before), before_hits=int(before.sum()), after_hits=int(after.sum()),
                gained=int((after & ~before).sum()), lost=int((before & ~after).sum()))


def audit(stl, before_path, after_path, *, step=.1, tolerance=.04, csv_path=None):
    if not .01 <= step <= 1:
        raise ValueError("Expected step from 0.01 to 1 mm")
    triangles = _read_stl(stl)
    bounds = np.array([triangles.min(axis=(0, 1)), triangles.max(axis=(0, 1))])
    before, after = [Toolpath.from_gcode(p) for p in (before_path, after_path)]
    result = audit_slices(triangles, bounds, before, after, step=step,
                          tolerance=tolerance, csv_path=csv_path)
    return dict(source=str(stl), before=str(before_path), after=str(after_path), **result)


def audit_slices(triangles, bounds, before, after, *, step=.1, tolerance=.04, csv_path=None):
    """Reuse parsed slices when called by the app. The probes only use original facets."""
    old = before.offset_for(bounds)
    new = after.offset_for(bounds)
    if not np.allclose(old, new, atol=1e-4, rtol=0):
        raise ValueError("Keep the original translation fixed for paired comparison")
    z = (before.z - before.heights / 2) - old[2]
    probes, excluded, empty = _probes(triangles, z, step)
    a = _status(before, old, probes, tolerance)
    b = _status(after, new, probes, tolerance)
    gap = probes[:, 6] == 1
    if csv_path:
        with Path(csv_path).open("x", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["x_mm", "y_mm", "z_mm", "width_mm", "quarter_dx_mm", "quarter_dy_mm",
                             "kind", "before_layer", "before_hit", "after_hit"])
            for row, first, last in zip(probes, a, b):
                writer.writerow([*row[:6], "gap" if row[6] else "wall", int(row[7]), int(first), int(last)])
    return summarize(probes,a,b,before,after,step,tolerance,excluded,empty)


def summarize(probes,a,b,before,after,step,tolerance,excluded,empty):
    gap=probes[:,6]==1
    results = dict(pitch_mm=step, wall_tolerance_mm=tolerance, gap_tolerance_mm=0.0,
                   before_layers=len(before.z), after_layers=len(after.z),
                   excluded_before_layers=excluded, empty_before_layers=empty,
                   wall_010_040=_summary(a[~gap], b[~gap]),
                   gap_020_060=_summary(a[gap], b[gap]))
    for label, mask in (("new_gap_hits", gap & ~a & b), ("lost_wall_hits", ~gap & a & ~b)):
        values, counts = np.unique(probes[mask, 7].astype(int), return_counts=True)
        results[label + "_by_before_layer"] = dict(zip(values.astype(str), counts.tolist()))
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stl")
    parser.add_argument("before_path")
    parser.add_argument("after_path")
    parser.add_argument("--csv", dest="csv_path")
    parser.add_argument("--step", type=float, default=.10)
    parser.add_argument("--tolerance", type=float, default=.04)
    print(json.dumps(audit(**vars(parser.parse_args())), ensure_ascii=False, indent=2))
