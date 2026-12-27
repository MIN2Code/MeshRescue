"""Independent design checkpoints for ThinWalls. Read local files only.

Use --before DIR for the original two plates. Add --after DIR --repaired FILE
to check the edited 3MF and its actual multi-plate reslice. No MeshRescue
geometry, G-code parser, adaptive probes or job statistics are imported.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET
from zipfile import ZipFile

import numpy as np
import shapely as sh


HERE = Path(__file__).resolve().parent
PARAM = re.compile(r'([XYZEFIJR])([-+]?(?:\d+(?:\.\d*)?|\.\d+))')
MATERIAL = {'outer wall', 'inner wall', 'overhang wall', 'bridge', 'internal bridge',
            'gap infill', 'sparse infill', 'internal solid infill', 'top surface', 'bottom surface',
            'solid infill', 'floating vertical shell', 'floating vertical wall'}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def transform(pts, element):
    values = element.get('transform', '1 0 0 0 1 0 0 0 1 0 0 0')
    m = np.asarray(values.split(), float).reshape(4, 3)
    return np.einsum('ij,jk->ik', pts, m[:3]) + m[3]


def read_project(path, design):
    """Read only the two-plate fixture format. Preserve triangle order for controls."""
    result = {}
    with ZipFile(path) as z:
        master = ET.fromstring(z.read('3D/3dmodel.model'))
        require(master.get('unit') == 'millimeter', 'Expected mm design geometry')
        cfg = ET.fromstring(z.read('Metadata/model_settings.config'))
        plates = {}
        for pl in cfg.findall('plate'):
            plate = int(pl.find("metadata[@key='plater_id']").get('value'))
            for instance in pl.findall('model_instance'):
                oid = instance.find("metadata[@key='object_id']").get('value')
                require(oid not in plates, 'Duplicate object instance')
                plates[oid] = plate
        require(len(plates) == len(design), 'Plate inventory differs from design')
        for obj in design:
            oid = str(obj['id'])
            plate = int(obj['plate'])
            require(plates.get(oid) == plate, f'Object {oid} changed plate')
            item, = master.findall(f".//{{*}}item[@objectid='{oid}']")
            obj_node = master.find(f".//{{*}}object[@id='{oid}']")
            comp, = obj_node.findall('.//{*}component')
            member = next(v for k,v in comp.attrib.items() if k.endswith('}path')).lstrip('/')
            raw = z.read(member)
            node = ET.fromstring(raw).find(".//{*}object[@id='%s']" % comp.get('objectid'))
            verts = np.array([[float(t.get(k)) for k in 'xyz'] for t in node.findall('.//{*}vertex')])
            faces = np.array([[int(t.get(k)) for k in ('v1','v2','v3')] for t in node.findall('.//{*}triangle')])
            require(len(faces) and faces.min() >= 0 and faces.max() < len(verts), 'Invalid triangle indices')
            xyz = transform(transform(verts, comp), item)
            # Known construction of this fixture. Independent of the app's bed logic.
            xyz -= np.array([307.2 * (plate-1), 0., 0.])
            require(np.isfinite(xyz).all(), 'Invalid mesh coordinate')
            result[oid] = dict(triangles=xyz[faces], xml_sha256=hashlib.sha256(raw).hexdigest(),
                               transforms=[comp.get('transform'),item.get('transform')])
    return result


def probe_mesh(tri, q, bounds=None):
    """Ray/triangle intersections on an infinite line through a design point.

    An odd number of intersections behind the origin indicates solid material.
    Coincident hits on the diagonal edge of a triangle pair are counted once.
    """
    origin = np.asarray(q['xyz'], float)
    direction = np.asarray(q['direction'], float)
    require(direction.shape == (3,) and np.linalg.norm(direction) > 0, 'Missing probe direction')
    direction /= np.linalg.norm(direction)
    if bounds is not None:
        low, high = bounds
        mask = np.ones(len(tri),bool)
        for k in np.flatnonzero(direction==0.):
            mask &= (low[:,k]-1.e-8 <= origin[k]) & (high[:,k]+1.e-8 >= origin[k])
        tri = tri[mask]
    a = tri[:,0]
    ab, ac = tri[:,1]-a, tri[:,2]-a
    h = np.cross(direction, ac)
    dot = lambda u,v: np.einsum('...i,...i->...',u,v)
    det = dot(ab,h)
    mask = abs(det) > 1.e-12
    delta = origin-a[mask]
    s = np.cross(delta, ab[mask])
    u = dot(delta,h[mask]) / det[mask]
    v = dot(direction,s) / det[mask]
    hits = dot(ac[mask],s) / det[mask]
    hits = np.sort(hits[(u>=-1.e-8) & (v>=-1.e-8) & (u+v<=1.+1.e-8)])
    if len(hits) == 0:
        return False, None
    hits = hits[np.r_[True, np.diff(hits)>1.e-6]]
    position = int(np.searchsorted(hits, 0.))
    require(len(hits)%2 == 0, 'Unpaired surface crossings at '+str(q['xyz']))
    width = float(hits[position]-hits[position-1]) if 0<position<len(hits) else None
    return position%2 == 1, width


def parse_gcode(path):
    """Decode positive-E model segments for this linear, by-layer Bambu profile."""
    x = y = None
    e = 0.
    rel_e = rel_xyz = wiping = skip = False
    feature = ''
    layer = None
    width = None
    cfg = {}
    result = []
    with path.open(encoding='utf-8-sig', errors='replace') as fp:
        for line in fp:
            raw, _, comment = line.partition(';')
            code, tag = raw.strip(), comment.strip()
            if not code:
                if tag == 'SKIPPABLE_START':
                    skip = True
                elif tag == 'SKIPPABLE_END':
                    skip = False
                elif skip:
                    continue
                elif tag == 'MACHINE_END_GCODE_START':
                    break
                elif tag == 'CHANGE_LAYER':
                    layer = dict(z=None, h=None, lines=[])
                    result.append(layer)
                elif tag.startswith('Z_HEIGHT:') and layer is not None:
                    layer['z'] = float(tag.split(':')[1])
                elif tag.startswith('LAYER_HEIGHT:') and layer is not None and layer['h'] is None:
                    layer['h'] = float(tag.split(':')[1])
                elif tag.startswith('FEATURE:'):
                    feature = tag.split(':',1)[1].strip().lower()
                elif tag.startswith('LINE_WIDTH:'):
                    width = float(tag.split(':')[1])
                elif tag in ('WIPE_START','WIPE_END'):
                    wiping = tag == 'WIPE_START'
                elif ' = ' in tag and layer is None:
                    key, value = tag.split(' = ',1)
                    if key in ('layer_height','initial_layer_print_height','line_width',
                               'nozzle_diameter','wall_generator','print_sequence','enable_support'):
                        cfg[key] = value
                continue
            if skip:
                continue
            cmd = code.split()[0]
            if cmd in ('M82','M83'):
                rel_e = cmd == 'M83'
            elif cmd in ('G90','G91'):
                rel_xyz = cmd == 'G91'
            elif cmd in ('G0','G00','G1','G01','G2','G3','G92'):
                args = {letter:float(val) for letter,val in PARAM.findall(code)}
                if cmd == 'G92':
                    e, x, y = args.get('E',e), args.get('X',x), args.get('Y',y)
                    continue
                def coord(axis, prev):
                    if axis not in args:
                        return prev
                    return (prev+args[axis]) if rel_xyz and prev is not None else args[axis]
                nx, ny = coord('X',x),coord('Y',y)
                extrusion = args.get('E',0.) if rel_e else args.get('E',e)-e
                e += extrusion
                if (layer is not None and not wiping and feature in MATERIAL and extrusion>1.e-9
                        and None not in (x,y,nx,ny) and (x,y)!=(nx,ny)):
                    require(cmd not in ('G2','G3'), 'Disable arc fitting for this sample')
                    w = width if width is not None else float(cfg['line_width'])
                    require(.02 <= w <= 2., 'Nonphysical line width')
                    layer['lines'].append((x,y,nx,ny,w))
                x,y = nx,ny
    require(result and all(row['z'] is not None for row in result), 'No Bambu layer coordinates')
    require(all(a['z']<b['z'] for a,b in zip(result,result[1:])), 'Require sequential increasing layers')
    for i,row in enumerate(result):
        if row['h'] is None:
            row['h'] = float(cfg['layer_height']) if i else float(cfg['initial_layer_print_height'])
        row['mid'] = row['z']-row['h']*.5
        a = np.asarray(row.pop('lines'), float).reshape(-1, 5)
        row['segments'] = sh.linestrings(a[:,:4].reshape(-1,2,2)) if len(a) else []
        row['radii'] = a[:,4]*.5
    require(any(len(r['segments']) for r in result), 'No positive model extrusion')
    return result, cfg


def hit_test(layers, q):
    """No added margin. Compare distance to a printed centerline with nominal half width."""
    x,y,z = q['xyz']
    i = min(range(len(layers)), key=lambda k:abs(layers[k]['mid']-z))
    row = layers[i]
    if abs(row['mid']-z) > row['h']/2 + 1.e-5 or not len(row['segments']):
        return dict(covered=False, layer=None, clearance_mm=None)
    def clearance(x,y):
        return float((sh.distance(sh.Point(x,y),row['segments']) - row['radii']).min())
    margin = clearance(x,y)
    data = dict(covered=margin<=1.e-8, layer=i+1, print_z_mm=row['z'], clearance_mm=round(margin,6))
    if q['kind']=='gap':
        axis = np.asarray(q['direction'],float)
        dx,dy,_ = axis / np.linalg.norm(axis)*q['width']*.25
        data['three_hits'] = max(margin,clearance(x-dx,y-dy),clearance(x+dx,y+dy)) <= 1.e-8
    return data


def find_gcode(folder, plate):
    name = f'plate_{plate}.gcode'
    for p in (folder/name, folder/f'plate{plate}'/name, folder/f'plate{plate}'/'plate_1.gcode',
              folder/f'plate{plate}'/'slice'/name):
        if p.is_file():
            return p
    raise FileNotFoundError(f'No G-code for plate {plate} under {folder}')


def summarize(rows):
    out = dict(count=len(rows),before_hits=sum(r['before']['covered'] for r in rows))
    out['before_misses'] = len(rows)-out['before_hits']
    if all('after' in r for r in rows):
        out.update(after_hits=sum(r['after']['covered'] for r in rows),
                   gained=sum(not r['before']['covered'] and r['after']['covered'] for r in rows),
                   lost=sum(r['before']['covered'] and not r['after']['covered'] for r in rows))
        out['after_misses'] = len(rows)-out['after_hits']
    if all(r['kind']=='gap' for r in rows):
        for key in ('before','after'):
            if key in rows[0]:
                out[key+'_three_hits'] = sum(r[key].get('three_hits',False) for r in rows)
    return out


def verify(original, manifest, before, repaired=None, after=None):
    metadata = json.loads(manifest.read_text(encoding='utf-8-sig'))
    require(metadata['sha256']==sha(original), 'Manifest does not belong to the supplied 3MF')
    design = metadata['objects']
    src = read_project(original,design)
    dst = read_project(repaired,design) if repaired else None
    paths = {}
    records = []
    report = dict(original_sha256=sha(original), manifest_sha256=sha(manifest),
                  repaired_sha256=sha(repaired) if repaired else None,objects={},gcode={},
                  method='Fixed fixture probes. Mesh ray intersections, then Shapely point-to-positive-model-extrusion distance <= commanded half width. No added slack. Gap three_hits means center and both quarter points covered.',
                  limits='Known two-plate model with linear, by-layer extrusion. Nominal geometric coverage only, not a physical print.')
    plates = sorted({int(obj['plate']) for obj in design})
    for plate in plates:
        for version,folder in [('before',before),('after',after)]:
            if folder is None:
                continue
            file = find_gcode(folder,plate)
            layers,cfg = parse_gcode(file)
            require(cfg.get('print_sequence')=='by layer' and cfg.get('enable_support')=='0',
                    'The benchmark requires by-layer printing without support')
            require(abs(float(cfg['nozzle_diameter'])-metadata['nozzle'])<.0001 and
                    abs(float(cfg['layer_height'])-metadata['layer_height'])<.0001 and
                    abs(float(cfg['initial_layer_print_height'])-metadata['first_layer'])<.0001,
                    'The benchmark nozzle or layer heights differ from the manifest')
            paths[plate,version] = layers
            report['gcode'][f'{plate}_{version}'] = dict(layers=len(layers),sha256=sha(file),
                    settings=cfg, model_segments=sum(len(q['radii']) for q in layers))
    for obj in design:
        plate, oid = int(obj['plate']),str(obj['id'])
        a = src[oid]
        item = report['objects'][oid] = dict(name=obj['name'],plate=plate,faces=len(a['triangles']))
        if dst:
            b = dst[oid]
            require(a['transforms']==b['transforms'],f'Moved object {oid}')
            item.update(geometry_unchanged=np.array_equal(a['triangles'],b['triangles']),
                        xml_unchanged=a['xml_sha256']==b['xml_sha256'])
            b_box = b['triangles'].min(1), b['triangles'].max(1)
        a_box = a['triangles'].min(1), a['triangles'].max(1)
        probes=[]
        for q in obj['probes']:
            solid, width = probe_mesh(a['triangles'],q,a_box)
            require(solid == (q['kind']!='gap'), f"Wrong design occupancy {oid}: {q}")
            require(width is not None and abs(width-float(q['width']))<=.003, f'Width mismatch {oid}: {q}, got {width}')
            row = dict(q, id=oid, original_width_mm=round(width,6),before=hit_test(paths[plate,'before'],q))
            if dst:
                filled, updated_width = probe_mesh(b['triangles'],q,b_box)
                row.update(repaired_solid=filled,repaired_width_mm=updated_width)
            if after:
                row['after'] = hit_test(paths[plate,'after'],q)
            probes.append(row)
        records.extend(probes)
        item['probes'] = {kind:summarize([r for r in probes if r['kind']==kind]) for kind in sorted({r['kind'] for r in probes})}
        if obj['name']=='Step':
            item['step_widths_mm'] = {str(w):summarize([q for q in probes if q['width']==w])
                                      for w in sorted({q['width'] for q in probes})}
        if obj['name']=='Tip':
            for phase in ('before','after'):
                if phase in probes[0]:
                    item[phase+'_highest_covered_probe_mm'] = max(
                        (q['xyz'][2] for q in probes if q[phase]['covered']), default=None)
        if dst and 'gap' in item['probes']:
            gaps = [q for q in probes if q['kind']=='gap']
            item['gaps_with_material_after_mesh_edit'] = sum(q['repaired_solid'] for q in gaps)
            item['minimum_remaining_geometric_gap_mm'] = min(
                (q['repaired_width_mm'] for q in gaps if not q['repaired_solid'] and
                 q['repaired_width_mm'] is not None), default=None)
        if 'control' in item['probes'] and dst:
            require(item['geometry_unchanged'], f'Control geometry changed for {oid}')
    report['totals'] = {kind:summarize([r for r in records if r['kind']==kind]) for kind in sorted({r['kind'] for r in records})}
    control = report['totals'].get('control')
    if control:
        require(control['before_hits'] and (not after or control['after_hits']), 'Control not found, check plate coordinates')
        report['all_control_points_printed'] = control['before_misses']==0 and control.get('after_misses',0)==0
    for plate in plates:
        probes = [q for obj in design if int(obj['plate'])==plate for q in records
                  if q['id']==str(obj['id']) and q['kind']!='gap']
        for version in (['before','after'] if after else ['before']):
            require(any(q[version]['covered'] for q in probes),
                    f'No model line reaches the design on plate {plate}, check G-code paths')
    wall = report['totals']['wall']
    if after:
        wall['net_gain'] = wall['gained']-wall['lost']
        wall['fraction_of_original_misses_restored'] = (wall['gained']/wall['before_misses']
                                                        if wall['before_misses'] else None)
    report['proves_original_slice_loss'] = bool(report['totals'].get('wall',{}).get('before_misses',0))
    report['measurements'] = records
    return report


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--original',type=Path,default=HERE/'ThinWalls.3mf')
    p.add_argument('--manifest',type=Path,default=HERE/'manifest.json')
    p.add_argument('--before',type=Path,default=HERE/'baseline')
    p.add_argument('--repaired',type=Path)
    p.add_argument('--after',type=Path)
    p.add_argument('--out',type=Path)
    args = p.parse_args()
    if bool(args.repaired) != bool(args.after):
        p.error('Supply --repaired and --after together')
    result = verify(args.original,args.manifest,args.before,args.repaired,args.after)
    if args.out:
        with args.out.open('x', encoding='utf8') as file:
            json.dump(result,file,ensure_ascii=False,allow_nan=False,indent=2)
    print(json.dumps({k:v for k,v in result.items() if k!='measurements'},ensure_ascii=False,indent=2))
