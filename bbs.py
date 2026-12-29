"""One plate, one unscaled STL. Build an editable 3MF and slice locally in Bambu Studio."""
from __future__ import annotations

import argparse
import copy
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import uuid
from xml.sax.saxutils import quoteattr
import zipfile

import numpy as np
import trimesh


DEFAULT_PROFILE = Path(__file__).with_name('P2S.json')
XML = '<?xml version="1.0" encoding="UTF-8"?>\n'
MODEL = (XML + '<model unit="millimeter" xml:lang="en-US" '
         'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
         'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" '
         'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" '
         'requiredextensions="p"><metadata name="BambuStudio:3mfVersion">1</metadata>')
REL = XML + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
MESH = '3D/Objects/object_1.model'
CONFIG = 'Metadata/project_settings.config'
TYPES = (XML + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
         '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
         '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
         '<Default Extension="config" ContentType="application/octet-stream"/></Types>')


def _rels(target):
    return (REL + f'<Relationship Target="/{target}" Id="rel-1" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')


def _meta(**fields):
    return ''.join(f'<metadata key="{k}" value={quoteattr(str(v))}/>\n' for k, v in fields.items())


@dataclass(frozen=True)
class ProjectProfile:
    """Validated, isolated single-object diagnostic. Never passed over HTTP."""
    settings: dict
    extruder: int = 1
    placement: tuple = None


def _settings(profile, mode, layer_height, nozzle):
    if mode not in ('classic', 'arachne'):
        raise ValueError('mode must be classic or arachne')
    if isinstance(profile, ProjectProfile):
        cfg = copy.deepcopy(profile.settings)
        if cfg.get('post_process') or len(cfg['nozzle_diameter']) != 1 or not math.isclose(
                float(cfg['nozzle_diameter'][0]), nozzle):
            raise ValueError('工程喷嘴或后处理设置不适用。')
        if not 0 < layer_height < nozzle:
            raise ValueError('工程层高超出范围。')
        cfg.update(wall_generator=mode, layer_height=f'{layer_height:g}', post_process=[],
                   enable_prime_tower='0', print_sequence='by layer')
        override = cfg.setdefault('different_settings_to_system',
                                  [''] * (len(cfg['filament_settings_id']) + 2))
        if override:
            override[0] = ';'.join(sorted(set(override[0].split(';')) - {''} |
                                      {'wall_generator','layer_height','enable_prime_tower','print_sequence'}))
        return cfg
    profile = Path(profile) if profile is not None else DEFAULT_PROFILE
    if profile.suffix.lower() == '.3mf':
        with zipfile.ZipFile(profile) as z:
            if z.getinfo(CONFIG).file_size > 4_000_000:
                raise ValueError('Oversized project settings')
            data = z.read(CONFIG)
    else:
        data = profile.read_bytes()
    cfg = json.loads(data)
    if (len(cfg.get('filament_settings_id', [])) != 1 or len(cfg.get('nozzle_diameter', [])) != 1
            or not cfg.get('print_settings_id') or not cfg.get('printer_settings_id')):
        raise ValueError('A complete single-filament, single-nozzle project profile is required')
    if not (0 < nozzle <= 2 and math.isclose(float(cfg['nozzle_diameter'][0]), nozzle)):
        raise ValueError('Nozzle diameter does not match the printer profile')
    if not (0 < layer_height < nozzle):
        raise ValueError('Invalid layer height')
    overrides = dict(wall_generator=mode, layer_height=f'{layer_height:g}', enable_support='0',
                     raft_layers='0', print_sequence='by layer', post_process=[])
    cfg.update(overrides)
    diff = cfg.setdefault('different_settings_to_system', ['', '', ''])
    diff[0] = ';'.join(sorted(set(diff[0].split(';')) - {''} | set(overrides)))
    return cfg


def _place(bounds, cfg, translation_mm):
    lo, hi = bounds
    corners = np.array([p.split('x') for p in cfg['printable_area']], dtype=float)
    min_xy, max_xy = corners.min(axis=0), corners.max(axis=0)
    if translation_mm is None:
        translation_mm = [*((min_xy + max_xy - lo[:2] - hi[:2]) / 2), -lo[2]]
    offset = np.asarray(translation_mm, dtype=float)
    if offset.shape != (3,) or not np.isfinite(offset).all():
        raise ValueError('Invalid translation_mm')
    if abs(lo[2] + offset[2]) > 1e-4:
        raise ValueError('translation_mm must place the lowest vertex on the build plate')
    if ((lo[:2] + offset[:2] < min_xy - 1e-5).any() or (hi[:2] + offset[:2] > max_xy + 1e-5).any()
            or hi[2] + offset[2] > float(cfg['printable_height']) + 1e-5):
        raise ValueError('Model outside build volume')
    return offset


def make_project(stl, out_dir, *, mode='classic', layer_height=0.08, nozzle=0.4,
                 profile=None, translation_mm=None) -> Path:
    """Export project.3mf and placement.json. Never modify the input file or an old project."""
    cfg = _settings(profile, mode, layer_height, nozzle)
    extruder = profile.extruder if isinstance(profile, ProjectProfile) else 1
    slots = len(cfg['filament_settings_id'])
    stl, out = Path(stl), Path(out_dir).resolve()
    if stl.suffix.lower() != '.stl':
        raise ValueError('Expected STL')
    # Loading a scene and calling to_mesh() runs an unnecessary SVD on Windows.
    mesh = trimesh.load(stl, process=False)
    if not len(mesh.faces) or not np.isfinite(mesh.vertices).all():
        raise ValueError('STL requires finite triangle coordinates')
    verts, idx = np.unique(mesh.vertices, axis=0, return_inverse=True)
    faces = idx.reshape(-1)[mesh.faces]
    bounds = np.array([verts.min(axis=0), verts.max(axis=0)])
    if translation_mm is None and isinstance(profile,ProjectProfile) and profile.placement is not None:
        # Keep the original XY when valid; an unsupported/floating placement
        # must still have a diagnostic on the bed, never an unsolicited export move.
        try:
            offset=_place(bounds,cfg,profile.placement)
        except ValueError:
            offset=_place(bounds,cfg,None)
    else:
        offset = _place(bounds, cfg, translation_mm)
    center = bounds.mean(axis=0)
    pos = ' '.join(f'{x:.10g}' for x in center + offset)
    out.mkdir(parents=True, exist_ok=True)
    project = out / 'project.3mf'
    placement = out / 'placement.json'
    if project.exists() or placement.exists():
        raise FileExistsError(f'Choose a new output folder: {out}')

    def uid(tag):
        return str(uuid.uuid5(uuid.NAMESPACE_URL, 'MeshRescue/' + stl.name + '/' + tag))

    master = (MODEL + '<metadata name="Application">BambuStudio-02.09.02.65</metadata>'
              f'<resources><object id="2" type="model" p:UUID="{uid("obj")}"><components>'
              f'<component p:path="/{MESH}" objectid="1" p:UUID="{uid("comp")}" '
              'transform="1 0 0 0 1 0 0 0 1 0 0 0"/></components></object></resources>'
              f'<build p:UUID="{uid("build")}"><item objectid="2" p:UUID="{uid("item")}" '
              f'transform="1 0 0 0 1 0 0 0 1 {pos}" printable="1"/></build></model>')
    conf = (XML + '<config><object id="2">' + _meta(name=stl.name, extruder=extruder)
            + f'<metadata face_count="{len(faces)}"/><part id="1" subtype="normal_part" uuid="{uid("part")}">'
            + _meta(name=stl.name, matrix='1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1', source_file=stl.name,
                    source_object_id=0, source_volume_id=0, source_offset_x=center[0],
                    source_offset_y=center[1], source_offset_z=center[2])
            + f'<mesh_stat face_count="{len(faces)}"/></part></object><plate>'
            + _meta(plater_id=1, plater_name='MeshRescue', locked='false', filament_map_mode='Auto For Flush',
                    filament_maps=' '.join(['1']*slots), filament_volume_maps=' '.join(['0']*slots))
            + '<model_instance>' + _meta(object_id=2, instance_id=0, identify_id=100)
            + '</model_instance></plate><assemble/></config>')
    with zipfile.ZipFile(project, 'x', zipfile.ZIP_DEFLATED, compresslevel=2) as z:
        z.writestr('[Content_Types].xml', TYPES)
        z.writestr('_rels/.rels', _rels('3D/3dmodel.model'))
        z.writestr('3D/3dmodel.model', master)
        z.writestr('3D/_rels/3dmodel.model.rels', _rels(MESH))
        z.writestr('Metadata/model_settings.config', conf)
        z.writestr(CONFIG, json.dumps(cfg, ensure_ascii=False, indent=2))
        with z.open(MESH, 'w') as f:
            f.write((MODEL + f'<resources><object id="1" p:UUID="{uid("mesh")}" type="model">'
                     '<mesh><vertices>').encode())
            for i in range(0, len(verts), 16384):
                # Recentring float32 STL vertices yields float64 coordinates.
                # Keep those exact on XML read-back, even on tiny folded tips.
                f.write(''.join(f'<vertex x="{x:.17g}" y="{y:.17g}" z="{v:.17g}"/>\n'
                                for x, y, v in verts[i:i+16384] - center).encode())
            f.write(b'</vertices><triangles>')
            for i in range(0, len(faces), 16384):
                f.write(''.join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>\n'
                                for a, b, c in faces[i:i+16384]).encode())
            f.write(b'</triangles></mesh></object></resources></model>')
    meta = dict(translation_mm=offset.tolist(), bounds_mm=bounds.tolist(), mode=mode,
                raft_layers=int(cfg.get('raft_layers',0)),
                layer_height_mm=layer_height, first_layer_mm=float(cfg['initial_layer_print_height']),
                nozzle_mm=nozzle, source_name=stl.name, printer=cfg['printer_settings_id'],
                filament=cfg['filament_settings_id'][extruder-1], plate=cfg['curr_bed_type'])
    placement.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
    return project


def _exe_path(exe):
    candidates = [exe] if exe else [
        os.environ.get('BAMBU_STUDIO_EXE'), r'E:\Bambu Studio\bambu-studio.exe',
        Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'Bambu Studio' / 'bambu-studio.exe',
        shutil.which('bambu-studio')]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate).resolve()
    raise FileNotFoundError('Set BAMBU_STUDIO_EXE to the Bambu Studio executable')


class SliceError(RuntimeError):
    """Use the slicer's signed JSON code, never infer the cause from a process crash."""
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def slice_stl(stl, out_dir, *, mode='classic', layer_height=0.08, nozzle=0.4,
              profile=None, translation_mm=None, exe=None, timeout=300) -> Path:
    """Slice under an isolated datadir. No printer or network operations."""
    binary = _exe_path(exe)
    project = make_project(stl, out_dir, mode=mode, layer_height=layer_height,
                           nozzle=nozzle, profile=profile, translation_mm=translation_mm)
    out = project.parent
    data, dest = out / 'data', out / 'slice'
    data.mkdir()
    dest.mkdir()
    cmd = [str(binary), '--datadir', str(data), '--debug', '3', '--outputdir', str(dest),
           '--arrange', '0', '--orient', '0', '--export-3mf', 'preview.3mf', '--slice', '1', str(project)]
    log = out / 'slice.log'
    with log.open('xb') as f:
        cp = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, timeout=timeout,
                            cwd=out, env=dict(os.environ, LANG='C', LC_ALL='C'),
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    result = dest / 'result.json'
    summary = json.loads(result.read_text(encoding='utf-8-sig')) if result.is_file() else {}
    if cp.returncode != 0 or summary.get('return_code') != 0 or not (dest / 'preview.3mf').exists():
        details = ' '.join(v.get('warning_message','') for v in summary.get('sliced_plates',[]))
        detail = details.strip() or summary.get('error_string','')
        code = summary.get('return_code')
        message = f"Bambu Studio 切片失败（{code or cp.returncode}）。{detail}"
        with log.open('a', encoding='utf8') as f:
            f.write(f'\n{message}\nprocess={cp.returncode}, mode={mode}, result={result}\n')
        raise SliceError(code, f'{message} 日志见 {log}')
    objects = summary['sliced_plates'][0]['objects']
    if len(objects) != 1:
        raise RuntimeError('Expected exactly one sliced object')
    bbox = objects[0]['bbox']
    measured = [bbox[k] for k in ('x', 'y', 'z', 'width', 'depth', 'height')]
    place = json.loads((out / 'placement.json').read_text(encoding='utf-8'))
    lo, hi = np.asarray(place['bounds_mm'])
    expected = np.r_[lo + place['translation_mm'], hi - lo]
    if not np.allclose(measured, expected, rtol=0, atol=0.001):
        raise RuntimeError('Bambu Studio changed the object placement, cannot compare toolpaths')
    gcode = out / 'plate_1.gcode'
    # BBS 2.9 also emits a standalone copy. Avoid a second full-size file on NTFS.
    if (dest / 'plate_1.gcode').is_file():
        try:
            os.link(dest / 'plate_1.gcode', gcode)
            return gcode
        except OSError:
            pass
    with zipfile.ZipFile(dest / 'preview.3mf') as z, z.open('Metadata/plate_1.gcode') as src, gcode.open('xb') as f:
        shutil.copyfileobj(src, f)
    return gcode


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stl')
    parser.add_argument('out_dir')
    parser.add_argument('--mode', choices=['classic', 'arachne'], default='classic')
    parser.add_argument('--layer-height', type=float, default=0.08)
    parser.add_argument('--nozzle', type=float, default=0.4)
    parser.add_argument('--translation-mm', type=float, nargs=3)
    parser.add_argument('--profile')
    parser.add_argument('--exe')
    args = parser.parse_args()
    print(slice_stl(**vars(args)))
