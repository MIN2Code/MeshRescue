"""Read-only coverage probes for a single object sliced by Bambu Studio.

Coordinates, line widths, layer heights and distances are in millimetres.
All geometry comes from G-code text. Printer instructions are never executed.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re

import numpy as np


_MODEL = frozenset({
    "inner wall", "outer wall", "overhang wall", "sparse infill",
    "internal solid infill", "top surface", "bottom surface", "bridge",
    "internal bridge", "gap infill", "gap fill", "floating vertical shell",
    "floating vertical wall", "solid infill", "bridge infill", "internal bridge infill",
})
_NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)"
_NUM = re.compile(_NUMBER)
_PARAM = re.compile(r"([XYEIJRP])(" + _NUMBER + r")")
_AREA = re.compile(r"(" + _NUMBER + r")x(" + _NUMBER + r")")
_MOVE = re.compile(r"G0?([0123])(?=[\sXYZEIJRF]|$)")


def _arc(x, y, end_x, end_y, p, cw, width):
    """G17 arcs. Approximate by chords, with at most 0.004 mm sagitta."""
    sign = -1 if cw else 1
    if "R" in p:
        dx, dy = end_x - x, end_y - y
        chord = math.hypot(dx, dy)
        radius = abs(p["R"])
        if chord == 0 or radius < chord / 2 - 0.002:
            raise ValueError("Invalid G2/G3 radius")
        k = sign * math.sqrt(max(0.0, radius**2 - chord**2 / 4)) / chord
        if p["R"] < 0:
            k = -k
        cx, cy = x + dx / 2 - k * dy, y + dy / 2 + k * dx
    else:
        cx, cy = x + p.get("I", 0), y + p.get("J", 0)
    radius = math.hypot(x - cx, y - cy)
    if not radius or abs(math.hypot(end_x - cx, end_y - cy) - radius) > 0.01:
        raise ValueError("Inconsistent G2/G3 endpoints")
    start = math.atan2(y - cy, x - cx)
    stop = math.atan2(end_y - cy, end_x - cx)
    angle = ((stop - start) * sign) % math.tau
    if not angle:
        angle = math.tau
    turns = max(1, int(p.get("P", 1)))
    angle += math.tau * (turns - 1)
    step = 2 * math.acos(max(0.0, 1.0 - 0.004 / radius))
    if step <= 0 or angle / step > 100_000:
        raise ValueError("Excessively long G2/G3 arc")
    count = max(1, math.ceil(angle / step))
    for i in range(1, count):
        a = start + sign * angle * i / count
        xx, yy = cx + radius * math.cos(a), cy + radius * math.sin(a)
        yield x, y, xx, yy, width
        x, y = xx, yy
    yield x, y, end_x, end_y, width


def _parse(lines, *, object_id=None, wall_layers=None):
    z, height, layers = [], [], []
    wall, exterior, current = [], False, None
    layer, top, h = [], None, None
    x = y = None
    e = 0.0
    relative_xy = relative_e = wipe = skip = model = False
    center = None
    width, default_h = 0.42, None
    objects = set()

    def flush():
        if not layer:
            return
        if top is None or (z and top <= z[-1]):
            raise ValueError("Expected increasing Z_HEIGHT per layer")
        actual_h = h if h is not None else (top - z[-1] if z else top)
        if not np.isfinite([top, actual_h]).all() or actual_h <= 0:
            raise ValueError("Invalid Z_HEIGHT or LAYER_HEIGHT")
        z.append(top)
        height.append(actual_h)
        layers.append(np.asarray(layer, dtype=np.float32))
        if wall_layers is not None:
            wall_layers.append(np.asarray(wall,dtype=np.float32).reshape(-1,5))
            wall.clear()
        layer.clear()

    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if line.startswith(";"):
            tag = line[1:].strip()
            if tag == "SKIPPABLE_START":
                skip = True
            elif tag == "SKIPPABLE_END":
                skip = False
            elif skip:
                continue
            elif tag == "MACHINE_END_GCODE_START":
                break
            elif tag == "CHANGE_LAYER":
                flush()
                top, h = None, default_h
            elif tag.startswith("Z_HEIGHT:"):
                top = float(tag.split(":", 1)[1])
            elif tag.startswith("LAYER_HEIGHT:") and not layer:
                h = float(tag.split(":", 1)[1])
            elif tag.startswith("FEATURE:"):
                feature = tag.split(":", 1)[1].strip().lower()
                model = feature in _MODEL
                exterior = feature in ("outer wall","overhang wall")
            elif tag.startswith("LINE_WIDTH:"):
                width = float(tag.split(":", 1)[1])
            elif tag.startswith("OBJECT_ID:"):
                current = tag.split(":", 1)[1].strip()
                objects.add(current)
            elif tag == "WIPE_START":
                wipe = True
            elif tag == "WIPE_END":
                wipe = False
            elif tag.startswith("printable_area ="):
                points = np.asarray(_AREA.findall(tag), dtype=float)
                if len(points) >= 3:
                    center = (points.max(axis=0) + points.min(axis=0)) * 0.5
            elif tag.startswith("line_width ="):
                value = tag.split("=", 1)[1].strip()
                if _NUM.fullmatch(value) and float(value) > 0:
                    width = float(value)
            elif tag.startswith("layer_height ="):
                default_h = float(tag.split("=", 1)[1])
            continue
        if skip or line[0] not in "GM":
            continue
        code = line.split(";", 1)[0].rstrip()
        if code in ("M82", "M83"):
            relative_e = code == "M83"
            continue
        if code in ("G90", "G91"):
            relative_xy = code == "G91"
            continue
        if code.startswith("G92"):
            p = {k: float(v) for k, v in _PARAM.findall(code)}
            x, y, e = p.get("X", x), p.get("Y", y), p.get("E", e)
            continue
        move = _MOVE.match(code)
        if not move:
            continue
        p = {k: float(v) for k, v in _PARAM.findall(code)}
        if relative_xy:
            xx = None if x is None else x + p.get("X", 0)
            yy = None if y is None else y + p.get("Y", 0)
        else:
            xx, yy = p.get("X", x), p.get("Y", y)
        de = p.get("E", 0) if relative_e else p.get("E", e) - e
        e += de
        if (top is not None and model and not wipe and de > 1e-9 and None not in (x, y, xx, yy)
                and (object_id is None or current==str(object_id))):
            start=len(layer)
            if not math.isfinite(width) or width <= 0:
                raise ValueError("Invalid LINE_WIDTH")
            if move[1] in "23":
                layer.extend(_arc(x, y, xx, yy, p, move[1] == "2", width))
            elif (x, y) != (xx, yy):
                layer.append((x, y, xx, yy, width))
            if exterior and wall_layers is not None:
                wall.extend(layer[start:])
        x, y = xx, yy
    flush()
    if not z:
        raise ValueError("No Bambu Studio model extrusion found")
    if len(objects) > 1 and object_id is None:
        raise ValueError("Slice a single model to measure its extrusion coverage")
    return np.asarray(z), np.asarray(height), layers, center


def _distance(points, segments, limit):
    """Minimum signed capsule margin. Reject far XY boxes before exact projection."""
    a = segments[:, :2].astype(float)
    b = segments[:, 2:4].astype(float)
    r = segments[:, 4].astype(float) / 2
    pad = (r + limit)[:, None]
    lo, hi = np.minimum(a, b) - pad, np.maximum(a, b) + pad
    result = np.full(len(points), np.inf)
    # Bound temporary point/segment pairs for dense layers.
    size = max(1, 500_000 // len(segments))
    for i in range(0, len(points), size):
        q = points[i:i + size]
        x, y = q[:, 0, None], q[:, 1, None]
        pi, si = np.nonzero((x >= lo[:, 0]) & (x <= hi[:, 0]) &
                            (y >= lo[:, 1]) & (y <= hi[:, 1]))
        if not len(si):
            continue
        u, v = q[pi] - a[si], b[si] - a[si]
        t = np.einsum("ij,ij->i", u, v) / np.maximum(np.einsum("ij,ij->i", v, v), 1e-20)
        delta = u - v * np.clip(t, 0, 1)[:, None]
        distances = np.hypot(delta[:, 0], delta[:, 1]) - r[si]
        np.minimum.at(result[i:i + size], pi, distances)
    result[result > limit + 1e-7] = np.inf
    return result


def _offset(value):
    v = np.asarray(value, dtype=float)
    if v.shape != (3,) or not np.isfinite(v).all():
        raise ValueError("Expected a finite XYZ translation")
    return v


class Toolpath:
    """Positive model extrusion in layers with top Z values and actual heights."""

    def __init__(self, z, heights, layers, center, translation=None):
        self.z, self.heights = z, heights
        self._layers = layers
        self._center, self._translation = center, translation
        self.segment_count = sum(map(len, layers))
        self.walls = layers
        self.raft_lift = 0.

    @classmethod
    def from_gcode(cls, gcode_path, *, object_id=None, raft_layers=None):
        path = Path(gcode_path)
        walls=[]
        with path.open(encoding="utf-8-sig", errors="replace") as stream:
            data = _parse(stream,object_id=object_id,wall_layers=walls)
        sidecar = path.with_name("placement.json")
        translation = None
        if sidecar.exists():
            meta = json.loads(sidecar.read_text(encoding="utf-8-sig"))
            translation = _offset(meta["translation_mm"])
            if raft_layers is None:
                raft_layers=meta.get("raft_layers",0)
        tool=cls(*data, translation=translation)
        tool.walls=walls
        if int(raft_layers or 0)>0:
            # Raft and contact height come from the actual first model slab.
            tool.raft_lift=round(float(tool.z[0]-tool.heights[0]),6)
            if tool.raft_lift<=0:
                raise ValueError('工艺要求底筏，但走线中未测得底筏高度。')
        return tool

    def offset_for(self, bounds):
        return self.placement_for(bounds)+[0.,0.,self.raft_lift]

    def placement_for(self, bounds):
        """XYZ translation from STL to print coordinates for centered, unrotated input."""
        if self._translation is not None:
            return self._translation.copy()
        bounds = np.asarray(bounds, dtype=float)
        if bounds.shape != (2, 3) or not np.isfinite(bounds).all():
            raise ValueError("Expected finite mesh bounds [[min XYZ], [max XYZ]]")
        if self._center is None:
            raise ValueError("Missing placement.json and printable_area, pass explicit offset")
        return np.r_[self._center - bounds[:, :2].mean(axis=0), -bounds[0, 2]]

    def layer(self, i, offset=(0, 0, 0)):
        """Return a copy of [x0, y0, x1, y1, width] rows, translated to STL coordinates."""
        x, y, _ = _offset(offset)
        result = self._layers[i].copy()
        result -= np.asarray([x, y, x, y, 0], dtype=np.float32)
        return result

    def clearance(self, xyz, offset=(0, 0, 0), max_distance=1.0):
        """Distance to centerline minus half width. Far or absent extrusion gives +inf."""
        points = np.asarray(xyz, dtype=float)
        if points.shape == (0,):
            return np.empty(0)
        if points.ndim != 2 or points.shape[1] != 3 or not np.isfinite(points).all():
            raise ValueError("Expected finite Nx3 probe coordinates")
        if not math.isfinite(max_distance) or max_distance < 0:
            raise ValueError("max_distance must be finite and nonnegative")
        points = points + _offset(offset)
        order = np.argsort(points[:, 2])
        z = points[order, 2]
        # A point on a layer boundary can be reached from either adjacent slab.
        # Bambu writes e.g. 0.079998 for nominal 0.08 mm layers.
        start = z.searchsorted(self.z - self.heights - 1e-5)
        stop = z.searchsorted(self.z + 1e-5, side="right")
        result = np.full(len(points), np.inf)
        for k in np.flatnonzero(start < stop):
            ids = order[start[k]:stop[k]]
            d = _distance(points[ids, :2], self._layers[k], max_distance)
            result[ids] = np.minimum(result[ids], d)
        return result

    def covered(self, xyz, offset=(0, 0, 0), tolerance=0.04):
        """True for points reached by a model path, allowing XY tolerance in mm."""
        return self.clearance(xyz, offset, tolerance) <= tolerance + 1e-7
