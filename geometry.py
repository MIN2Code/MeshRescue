"""Thin walls in model coordinates (mm). Keep the input face order for the painter."""
from dataclasses import dataclass
from pathlib import Path
import struct

import numpy as np
from scipy import sparse

STL = np.dtype([('n', '<3f4'), ('p', '<9f4'), ('tag', '<u2')])
EPS = 0.0003


def length(x):
    return np.sqrt(np.einsum("ij,ij->i", x, x))


def unit(x):
    return x / np.maximum(length(x)[:, None], 1e-15)


def save_stl(path, v, f):
    # Keep exactly the float32 points checked for foldovers and collision.
    with open(path, 'wb') as file:
        file.write(struct.pack('<80sI', b'Mesh Rescue / mm', len(f)))
        for j in range(0, len(f), 65536):
            p = v[f[j:j+65536]]
            r = np.zeros(len(p), STL)
            r['p'] = p.reshape(-1, 9)
            r['n'] = unit(np.cross(p[:, 1]-p[:, 0], p[:, 2]-p[:, 0]))
            r.tofile(file)


def load_stl(path):
    path = Path(path)
    with path.open('rb') as src:
        head = src.read(84)
        if len(head) == 84 and struct.unpack('<I', head[80:])[0]*50 + 84 == path.stat().st_size:
            t = np.fromfile(src, STL)['p'].reshape(-1, 3, 3).copy()
        elif head.lstrip().lower().startswith(b'solid'):
            from trimesh.exchange.stl import load_stl_ascii
            src.seek(0)
            ascii_mesh = load_stl_ascii(src)
            if 'vertices' not in ascii_mesh:
                raise ValueError('请用单个实体文件，或另存为二进制 STL。')
            t = np.array(ascii_mesh['vertices'][ascii_mesh['faces']], np.float32)
        else:
            raise ValueError('无法识别 STL，请检查文件是否完整。')
    if not 1 <= len(t) <= 2000000 or not np.isfinite(t).all() or np.abs(t).max() > 1e5:
        raise ValueError('坐标或面数超出范围，支持 1 至 200 万面。')
    return t


def edges(f, n):
    e = np.vstack([f[:, [0,1]], f[:, [1,2]], f[:, [2,0]]]).astype(np.int64)
    code = np.min(e, axis=1)*n + np.max(e, axis=1)
    unique, first, counts = np.unique(code, return_index=True, return_counts=True)
    return e[first], counts, unique


@dataclass
class Scan:
    v: np.ndarray
    f: np.ndarray
    area: np.ndarray
    src: np.ndarray
    dst: np.ndarray
    axis: np.ndarray
    width: np.ndarray
    mid: np.ndarray
    clearance: np.ndarray
    bounds: np.ndarray
    inverted: bool

    def save(self, path):
        np.savez(path, **vars(self))

    @classmethod
    def read(cls, path):
        with np.load(path, allow_pickle=False) as db:
            return cls(**dict(db))

    def flags(self, limit=.4):
        out = np.zeros(len(self.f), np.uint8)
        out[self.src[self.width < limit]] = 1
        return out


def scan(tri, ceiling=.74):
    """Cast inwards from each triangle. Reject tangencies and same-side hits."""
    import open3d as o3d
    flat = np.ascontiguousarray(tri.reshape(-1, 3), np.float32)
    # Comparisons by bytes are exact, so small designed gaps are not welded.
    flat[flat == 0] = 0
    _, order, mapping = np.unique(flat.view('V12').ravel(), return_index=True, return_inverse=True)
    v = flat[order].astype(float)
    f = mapping.astype(np.int32).reshape(-1, 3)
    p = v[f]
    center = p.mean(axis=1)
    normal = np.cross(p[:, 1]-p[:, 0], p[:, 2]-p[:, 0])
    area = length(normal)*.5
    if not area.sum() > 1.e-8:
        raise ValueError("模型中没有有效的三角面。")
    inverted = np.sum((center-center.mean(axis=0))*normal) < 0
    normal = unit(normal) * (-1 if inverted else 1)
    del p
    scene = o3d.t.geometry.RaycastingScene(nthreads=4)
    scene.add_triangles(v.astype(np.float32), f.astype(np.uint32))

    def shoot(origin, direction):
        rays = np.ascontiguousarray(np.c_[origin + direction*EPS, direction], np.float32)
        r = scene.cast_rays(rays, nthreads=4)
        return r['primitive_ids'].numpy().astype(np.int32), r['t_hit'].numpy().astype(float)+EPS

    a = np.flatnonzero(area > 1.e-12)
    b, d = shoot(center[a], -normal[a])
    ok = (b >= 0) & (a != b) & (d < ceiling*1.3) & (d > EPS*1.2)
    a, b, d = a[ok], b[ok], d[ok]
    ok = ((normal[a]*normal[b]).sum(axis=1) < -.42)
    axis = unit(normal[a]-normal[b])
    width = d * (axis*normal[a]).sum(axis=1)
    ok &= width < ceiling
    a, b, d, width, axis = (x[ok] for x in (a,b,d,width,axis))
    mid = center[a]-.5*d[:, None]*normal[a]
    clear = np.full(len(f), np.inf)
    near = np.unique(np.r_[a, b])
    if len(near):
        _, clear[near] = shoot(center[near], normal[near])
    return Scan(v,f,area,a,b,axis,width,mid,clear,np.array([v.min(0),v.max(0)]),bool(inverted))


def diffusion(v, e):
    w = np.exp(-np.minimum(60., (length(v[e[:, 0]]-v[e[:, 1]])/.56)**2))
    a = sparse.csr_matrix((w,e.T),shape=(len(v),len(v)))
    a = a+a.T
    return sparse.diags(1 / np.maximum(np.asarray(a.sum(axis=1)).ravel(), .25)) @ a


class Selection:
    """Only vertices incident exclusively to painted faces may move."""
    def __init__(self,s,painted):
        self.faces=np.zeros(len(s.f),bool)
        self.faces[painted]=True
        self.pairs=self.faces[s.src] | self.faces[s.dst]
        self.free=np.zeros(len(s.v),bool)
        self.free[s.f[self.faces]]=True
        self.free[s.f[~self.faces]]=False
        if not self.free.any():
            raise ValueError('选区没有可移动的内部顶点。请扩大紫色选区，覆盖薄壁周围的一圈面。')


def propose(s, *, target=.45, max_move=.18, missing=None, protect=(), force=(),
            share=None, limit=None, boost=None, cross=None, joint=None, region=None):
    """Area-weighted constraints on opposing faces, with short geodesic falloff."""
    v,f = s.v,s.f
    hard = np.zeros(len(v),bool)
    hard[f[np.asarray(protect, int)]] = True
    if limit is not None:
        hard |= limit<=0.
    manual = np.zeros(len(f),bool)
    manual[np.asarray(force, int)] = True
    forced = manual[s.src] | manual[s.dst]
    use = (s.width < target)
    if missing is not None:
        use &= missing | forced
    if region is not None:
        use &= region.pairs
        # Like a joint, a selection edge pins shared corners but still lets
        # the interior corners of a boundary triangle accept displacement.
        joint=np.where(region.free, np.inf if joint is None else joint, 0.)
    a,b = s.src[use],s.dst[use]
    move=s.axis[use]
    ratio=share[use] if share is not None else np.full(len(a),.5)
    extra=target - s.width[use]
    if boost is not None:
        extra += boost[use]
    weight=np.sqrt(np.clip(s.area[a],1e-5,.12))
    if cross is not None:
        a,b=np.r_[a,cross.a],np.r_[b,cross.b]
        move=np.vstack((move,cross.axis))
        ratio=np.r_[ratio,cross.share]
        extra=np.r_[extra,cross.extra]
        weight=np.r_[weight,cross.weight]
    if not len(a):
        if joint is not None:
            hard |= joint==0.
        return v.copy(), hard
    e,_,_ = edges(f[s.area>0],len(v))
    cap = np.full(len(v),max_move,dtype=float)
    if limit is not None:
        np.minimum(cap,limit,out=cap)
    if cross is not None:
        np.minimum(cap,cross.cap,out=cap)
    # Stop well before another sheet across an air gap, even if both move.
    np.minimum.at(cap, f.ravel(), np.repeat(s.clearance*.32,3))
    cap[hard] = 0
    cap_a,cap_b = cap[f[a]].min(1),cap[f[b]].min(1)
    if joint is not None:
        # A corner shared with a mating patch is fixed, even when another
        # corner of the very same wall can accept material.
        hard |= joint==0.
        np.minimum(cap,joint,out=cap)
        cap_a=np.minimum(cap_a,cap[f[a]].max(1))
        cap_b=np.minimum(cap_b,cap[f[b]].max(1))
    left = np.minimum(cap_a, np.maximum(extra*ratio, extra-cap_b))
    right = np.minimum(cap_b, np.maximum(extra*(1-ratio), extra-cap_a))
    delta = np.r_[move*left[:,None], -move*right[:,None]]
    # Balance sampling density on both sides, especially on large facets.
    w = np.tile(weight,2)
    ix = f[np.r_[a,b]].ravel()
    weights = np.bincount(ix,np.repeat(w,3),minlength=len(v))
    raw = np.zeros_like(v)
    np.add.at(raw, ix, np.repeat(delta*w[:,None],3,axis=0))
    raw /= np.maximum(weights[:,None],1e-10)
    raw[hard] = 0
    # A narrow cap can connect the two faces of a sheet with a *short*
    # mesh edge. Averaging through that edge cancels the thickness correction.
    # Ignore such edges, and keep the full requested displacement on broad,
    # well-supported planar faces even when triangulated as just two facets.
    u,w2=e.T
    opposing=np.einsum('ij,ij->i',raw[u],raw[w2])<0
    if hard.any():
        # A fixed opposite face has a zero displacement. Identify its
        # through-thickness links by edge direction, not vector sign.
        k=np.flatnonzero(hard[u] != hard[w2])
        direction=unit(v[u[k]]-v[w2[k]])
        target_dir=unit(raw[u[k]]+raw[w2[k]])
        opposing[k] |= np.abs(np.einsum('ij,ij->i',direction,target_dir))>.90
    smooth=diffusion(v,e[~opposing])
    # Spread only a displacement field, never smooth or resample the original surface.
    anchor = np.where(weights>0,.76,0.)[:,None]
    anchor[np.asarray(smooth.sum(axis=1)).ravel()<.5] = 1.
    disp = raw.copy()
    for _ in range(6):
        disp = anchor*raw + (1-anchor)*.88*(smooth@disp)
        disp[hard] = 0
    disp *= np.minimum(1.,cap / np.maximum(length(disp),1e-10))[:,None]
    disp[length(disp)<.0002] = 0
    # Preserve the print plane, global scale and slice heights.
    result = v+disp
    result[:,2] = np.clip(result[:,2],*s.bounds[:,2])
    for bound in s.bounds[:,2]:
        ix = v[:,2] == bound
        result[ix,2] = bound
    return result.astype('f4').astype(float), hard
