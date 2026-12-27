"""Read-only, print-orientation-aware screening for a multi-plate 3MF.

Face values are double-sided candidate areas. Large meshes use a distinct
cross-section estimator, so their area and percentage are deliberately null.
No printer, project modification or slicer invocation is involved.
"""
from collections import defaultdict
import math
from zipfile import BadZipFile

import numpy as np
from scipy.spatial import ConvexHull, QhullError
import shapely as sh
from shapely.errors import GEOSException

from geometry import EPS, length, unit


RAY_LIMIT = 2_500_000
FACE_LIMIT = 30_000_000
VERTEX_LIMIT = 15_000_000
BLOCK = 50_000
MAX_LEVELS = 180


def _hull(xy):
    """Keep just the projected hull vertices between input chunks."""
    if len(xy) < 3:
        return xy.copy()
    try:
        return xy[ConvexHull(xy).vertices]
    except QhullError:
        # Collinear vertices (e.g. a vertical face) still have valid bounds.
        lo, hi = xy.min(0), xy.max(0)
        return np.array([lo, [lo[0], hi[1]], hi, [hi[0], lo[1]]])


def _bounds(row, v, translation):
    if not len(v) or not np.isfinite(v).all():
        raise ValueError('无有效顶点')
    lo, hi = v.min(0), v.max(0)
    row['size'] = np.round(hi-lo, 5).tolist()
    if translation is None:
        row['warnings'].append('缺少实例平移，无法核查摆放位置。')
        return lo, hi
    row['bounds'] = (np.vstack((lo, hi))+translation).tolist()
    hull = np.empty((0, 2))
    for start in range(0, len(v), BLOCK):
        hull = _hull(np.vstack((hull, v[start:start+BLOCK, :2])))
        if len(hull) > 1024:
            # Never undershoot a curved silhouette by subsampling its hull.
            hull = np.array([lo[:2], [lo[0], hi[1]], hi[:2], [hi[0], lo[1]]])
            row['projection'] = 'bounds'
            break
    row['hull'] = (hull+translation[:2]).tolist()
    return lo, hi


def _level(area, percent, severe):
    # Review priorities, independent of the density of triangle tessellation.
    if area >= 50 or severe >= 8 or (area >= 4 and percent >= 3):
        return 'high'
    if area >= 1 or percent >= .25:
        return 'medium'
    return 'low'


def _measure(row, v, f, translation, threshold):
    import open3d as o3d
    v = np.asarray(v, dtype=float)
    f = np.asarray(f)
    lo, hi = _bounds(row, v, translation)
    if not 0 < len(f) <= RAY_LIMIT or f.min() < 0 or f.max() >= len(v):
        raise ValueError('三角面索引无效或超过测量上限')
    # Remove world-coordinate cancellation at distant plate locations.
    v = np.ascontiguousarray(v-(lo+hi)*.5, dtype=np.float32)
    scene = o3d.t.geometry.RaycastingScene(nthreads=2)
    scene.add_triangles(v, np.ascontiguousarray(f, dtype=np.uint32))
    area = np.empty(len(f))
    normals = np.empty((len(f), 3), dtype=np.float32)
    volume = 0.
    for start in range(0, len(f), BLOCK):
        batch = slice(start, start+BLOCK)
        t = v[f[batch]].astype(float)
        cross = np.cross(t[:,1]-t[:,0], t[:,2]-t[:,0])
        volume += np.einsum('ij,ij->', cross, t[:,0])
        area[batch] = length(cross)*.5
        normals[batch] = unit(cross)
    total = float(area.sum())
    if total <= 1.e-10 or abs(volume) < total*1.e-8:
        raise ValueError('体积或面积过小，无法推断内侧')
    sign = -1 if volume < 0 else 1
    count = severe_count = 0
    risk_area = severe = normal_area = 0.
    minimum = np.inf
    for start in range(0, len(f), BLOCK):
        ids = np.arange(start, min(len(f), start+BLOCK))
        ids = ids[area[ids] > 1.e-12]
        if not len(ids):
            continue
        xyz = v[f[ids]].mean(axis=1, dtype=float)
        n = normals[ids] * sign
        hit = scene.cast_rays(np.c_[xyz-EPS*n, -n].astype('f4'), nthreads=2)
        other = hit['primitive_ids'].numpy().astype(np.int32)
        depth = hit['t_hit'].numpy().astype(float)+EPS
        ok = (other >= 0) & (ids != other) & (depth > EPS*1.2) & (depth < 1.3*threshold)
        a, b = ids[ok], other[ok]
        good = np.einsum('ij,ij->i', normals[a], normals[b]) < -.42
        a, b = a[good], b[good]
        axis = unit(normals[a]-normals[b])
        width = depth[ok][good]*np.einsum('ij,ij->i', normals[a], axis)
        normal_area += area[a[width < threshold]].sum()
        horizontal = width/np.maximum(length(axis[:, :2]), 1.e-9)
        thin = horizontal < threshold
        tiny = horizontal < threshold*.5
        risk_area += area[a[thin]].sum()
        severe += area[a[tiny]].sum()
        count += int(thin.sum())
        severe_count += int(tiny.sum())
        if thin.any():
            minimum = min(minimum, float(horizontal[thin].min()))
    pct = 100*risk_area/total
    row.update(method='三角面中心测厚 · 按打印方向估算', samples=len(f), thin_count=count,
               severe_count=severe_count, area=round(total, 5), thin_area=round(float(risk_area), 5),
               thin_percent=round(float(pct), 5), severe_area=round(float(severe), 5),
               normal_area=round(float(normal_area), 5), min_width=round(minimum, 5) if count else None,
               risk=_level(risk_area, pct, severe))


def _sample_sections(row, chunks, translation, threshold, layer_height, first_layer):
    """Hold one vertex array and bounded 2-D segments, never all triangles."""
    import audit
    blocks, lines = [], defaultdict(list)
    vertices = None
    vertex_count = face_count = total_edges = 0
    for tag, block in chunks:
        if tag == 'v':
            vertex_count += len(block)
            if vertex_count > VERTEX_LIMIT or vertices is not None:
                raise ValueError('顶点过多或网格顺序不受支持')
            blocks.append(np.asarray(block, dtype=float))
            continue
        if tag != 'f':
            raise ValueError('不支持的几何数据块')
        if vertices is None:
            if not blocks:
                raise ValueError('无顶点')
            vertices = np.concatenate(blocks)
            blocks.clear()
            lo, hi = _bounds(row, vertices, translation)
            dz = float(translation[2]) if translation is not None else -lo[2]
            z0 = first_layer+layer_height/2
            first = max(0, math.ceil((lo[2]+dz-z0)/layer_height))
            last = math.floor((hi[2]+dz-z0)/layer_height)
            # About one nozzle diameter vertically. Use an integral stride
            # starting on layer 2, so thin bands remain reproducible.
            stride = max(1, round(1.2*threshold/layer_height),
                         math.ceil((last-first+1)/(MAX_LEVELS-1)))
            levels = z0 + np.arange(first, last+1, stride)*layer_height
            row['sample_stride_layers'] = stride
            if lo[2]+dz <= first_layer/2 <= hi[2]+dz:
                levels = np.r_[first_layer/2, levels]
            if not len(levels):
                raise ValueError('所选层高的层中心未落在模型范围内')
            levels = levels-dz
        face_count += len(block)
        if face_count > FACE_LIMIT or block.min() < 0 or block.max() >= len(vertices):
            raise ValueError('面数超限或索引无效')
        t = vertices[block]
        low = levels.searchsorted(t[:,:,2].min(1))
        high = levels.searchsorted(t[:,:,2].max(1))
        if total_edges + int((high-low).sum()) > 1_600_000:
            raise ValueError('截面过于复杂，超出抽查内存预算')
        for k in np.arange(low.min(), high.max()):
            active = (low <= k) & (high > k)
            if not active.any():
                continue
            seg = audit._section(t[active], levels[k])
            total_edges += len(seg)
            lines[k].append(seg)
    if not face_count:
        raise ValueError('没有可抽查的三角面')
    # Audit scans 0.10–0.40 mm. Rescale two adjacent width bands to cover
    # threshold/16 through threshold, keeping the same spatial sampling pitch.
    row['faces_read'] = face_count
    del vertices
    counts = []
    minimum = np.inf
    severe = 0
    step = max(.05, threshold*.25)
    for k in sorted(lines):
        pieces = lines.pop(k)
        if sum(map(len,pieces)) > 100_000:
            continue
        seg = np.concatenate(pieces)
        if not len(seg) or length(seg[:,1]-seg[:,0]).sum()/step > 500_000:
            continue
        try:
            if not audit._closed(seg):
                continue
            widths = []
            for band in (1, 4):
                scale = .4*band/threshold
                for a in range(4):
                    p = audit._sweep(seg*scale, step*scale, a*np.pi/4)
                    keep = (p[:,5] == 0) & ((p[:,2] < .4) if band == 4 else True)
                    widths.append(p[keep,2]/scale)
        except (ValueError, GEOSException):
            continue
        w = np.concatenate(widths)
        if len(w):
            minimum = min(minimum, float(w.min()))
            severe += int((w < .5*threshold).sum())
        counts.append((len(w), float(levels[k]+dz)))
    row.update(method='大件水平截面抽查 · 未计算面积', sampled_layers=len(levels),
               valid_layers=len(counts), pitch_mm=step)
    if not counts:
        raise ValueError('没有可用闭合截面')
    n = sum(pair[0] for pair in counts)
    peak, z = max(counts)
    risk = 'high' if peak*step >= 8 or n*step/len(counts) >= 2 else 'medium' if n else 'low'
    if len(counts) < len(levels)/2 and risk == 'low':
        risk = 'unknown'
    row.update(thin_count=n, severe_count=severe, peak_layer_z=round(z,5) if n else None,
               peak_count=peak, min_width=round(minimum,5) if n else None, risk=risk)
    row['warnings'].append(f'仅抽查 {len(counts)}/{len(levels)} 个有效截面，点数不代表实际缺损。')


def analyze(path, item, nozzle=.4, layer_height=.08, *, line_width=None,
            first_layer_height=.20, sample_large=True):
    """Return JSON-safe per-instance metrics in millimetres and percent."""
    import project3mf
    row = dict(risk='unknown', thin_area=None, thin_percent=None, thin_count=None,
               min_width=None, size=None, method='未测量', warnings=[])
    try:
        threshold = float(nozzle if line_width is None else line_width)
        layer_height, first_layer_height = float(layer_height), float(first_layer_height)
        if not (.05 <= threshold <= 3 and .005 <= layer_height <= 2 and .005 <= first_layer_height <= 2):
            raise ValueError('线宽或层高不受支持')
        row['threshold_mm'] = threshold
        translation = item.get('build_translation_mm')
        if translation is not None:
            translation = np.asarray(translation, dtype=float)
            if translation.shape != (3,) or not np.isfinite(translation).all():
                raise ValueError('摆放坐标无效')
        if len(item.get('parts') or []) > 1:
            row['primary_only'] = True
            row['warnings'].append('复合对象只测主部件，未处理其他组件和布尔运算。')
        total = int(item.get('primary_faces') or item.get('faces') or 0)
        if total > FACE_LIMIT:
            raise ValueError('超过大件抽查面数上限')
        if 0 < total <= RAY_LIMIT:
            vertices, faces = project3mf.load_mesh(path, item)
            _measure(row, vertices, faces, translation, threshold)
        elif sample_large:
            chunks = project3mf.iter_mesh(path, item, chunk_size=BLOCK)
            _sample_sections(row, chunks, translation, threshold, layer_height, first_layer_height)
        else:
            raise ValueError('已关闭超大件抽查')
    except (ValueError, RuntimeError, OSError, KeyError, IndexError, TypeError,
            MemoryError, OverflowError, BadZipFile) as exc:
        row['risk'] = 'unknown'
        row['method'] = '跳过'
        row['warnings'].append('未能完成几何筛查：'+(str(exc)[:150] or '内存不足'))
    return row


def layout(items, bed):
    """Broad-phase checks only. An intersecting projection is not a collision."""
    warnings, projections = [], []
    origin = np.asarray(bed.get('origin', [0.,0.]), dtype=float)
    width, depth = float(bed.get('width') or 0.), float(bed.get('depth') or 0.)
    height = float(bed.get('height') or 0.)
    if not (width > 0 and depth > 0 and origin.shape == (2,) and np.isfinite(origin).all()):
        warnings.append('缺少有效热床范围，未检查 XY 越界。')
        origin = None
    missing = 0
    for item in items:
        r = item.get('analysis') or {}
        box = np.asarray(r.get('bounds'), dtype=float)
        if box.shape != (2,3) or not np.isfinite(box).all():
            missing += 1
            continue
        a, b = box
        name = f"{item.get('name','未命名')}（{item.get('id','?')}）"
        if origin is not None and ((a[:2] < origin-.01).any() or (b[:2] > origin+[width,depth]+.01).any()):
            warnings.append(name+' 可能超出热床 XY 范围。')
        if height > 0 and b[2] > height+.01:
            warnings.append(name+' 可能超过最大打印高度。')
        if a[2] < -.01:
            warnings.append(name+' 部分位于热床下方。')
        elif a[2] > .05:
            warnings.append(name+' 未接触热床，请确认支撑。')
        hull = sh.MultiPoint(r['hull']).convex_hull if r.get('hull') else sh.box(*a[:2],*b[:2])
        projections.append((a,b,hull,name))
    if missing:
        warnings.append(f'{missing} 个对象缺少尺寸或坐标，未参与布局检查。')
    ordered = sorted(projections, key=lambda p:p[0][0])
    overlaps = 0
    for i,(a,b,hull,name) in enumerate(ordered):
        for j in range(i+1,len(ordered)):
            c,d,other,other_name = ordered[j]
            if c[0] > b[0]:
                break
            if c[1] > b[1] or a[1] > d[1] or c[2] > b[2] or a[2] > d[2]:
                continue
            if hull.intersects(other):
                warnings.append(f'{name} 与 {other_name} 的 XY 投影可能相交，请检查排布。')
                overlaps += 1
                if overlaps == 30:
                    return warnings+['重叠提示已达 30 对，请在切片器复核整盘。']
    return warnings
