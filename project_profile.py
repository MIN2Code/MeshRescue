"""Read Bambu engineering settings without interpreting arbitrary commands."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

import numpy as np

from bbs import ProjectProfile
from project_mesh import checked_zip, control, xml

# Only geometry/print options are taken from object overrides. Assembly metadata,
# brush labels and the complete original config stay in the source package.
LOCAL = set("""wall_generator layer_height line_width outer_wall_line_width
inner_wall_line_width initial_layer_line_width sparse_infill_density sparse_infill_pattern
wall_loops detect_thin_wall min_bead_width min_feature_size enable_support support_type
support_style support_threshold_angle support_on_build_plate_only support_top_z_distance
support_bottom_z_distance brim_type brim_width brim_object_gap elephant_foot_compensation
elefant_foot_compensation top_shell_layers bottom_shell_layers top_shell_thickness
bottom_shell_thickness xy_contour_compensation xy_hole_compensation seam_position
top_one_wall_type only_one_wall_first_layer wall_filament""".split())
SCRIPTS = re.compile(r"post[_ -]?process|output[_ -]?script", re.I)
EXECUTABLE = re.compile(r"\.(?:bat|cmd|exe|ps1|vbs|com|scr|dll|msi|lnk|reg|hta|sh|py|js)$",re.I)


def _guard(settings):
    if not isinstance(settings,dict):
        raise ValueError("3MF 工艺参数必须为 JSON 对象。")
    for k,v in settings.items():
        if SCRIPTS.search(k) and v not in ([], None, "", [""]):
            raise ValueError("工程含外部后处理命令。请在切片器中清空后处理并另存。")
        if k=="filename_format" and (not isinstance(v,str) or re.search(r"[\\/:]|\.\.",v)):
            raise ValueError("输出文件名模板带路径，请先恢复切片器默认模板。")
        if isinstance(v,dict):
            _guard(v)
        elif isinstance(v,list):
            for item in v:
                if isinstance(item,dict):
                    _guard(item)


def _num(value,default=None):
    try:
        f=float(value)
    except (TypeError,ValueError):
        return default
    return f if math.isfinite(f) else default


def _bool(value):
    return str(value).casefold() in ('true','1','yes')


def _bed(cfg):
    try:
        coords=[list(map(float,p.split('x'))) for p in cfg['printable_area']]
        if not 3<=len(coords)<=256 or any(len(p)!=2 or not all(map(math.isfinite,p)) for p in coords):
            return None
        lo=np.min(coords,axis=0)
        wh=np.ptp(coords,axis=0)
        if (wh<10).any() or (wh>3000).any():
            return None
        return dict(width=float(wh[0]),depth=float(wh[1]),height=_num(cfg.get('printable_height'),0.),
                    origin=lo.tolist())
    except (ValueError,KeyError,TypeError,AttributeError):
        return None


def parse(path,doc):
    cfg={}
    attrs={}
    with checked_zip(path) as z:
        # Do not run or offer a one-click launch of packages carrying programs.
        for name in z.namelist():
            if EXECUTABLE.search(name):
                raise ValueError("工程含可执行附件，请仅导入模型及切片设置。")
            if name.lower().endswith(('.ini','.config','.json','.xml')) and name!=doc.get('process_path'):
                if z.getinfo(name).file_size>16*1024**2:
                    continue
                raw=control(z,name)
                if re.search(rb'(?im)^\s*post[_ -]?process(?:_script)?\s*=\s*\S',raw):
                    raise ValueError('工程附带外部后处理命令，已停止。')
        if doc.get('process_path'):
            cfg=json.loads(control(z,doc['process_path']).decode('utf-8-sig'))
            if cfg.pop('post_process',[]):
                doc['warnings'].append('原工程含外部后处理命令。复切与导出的副本会清空这些命令，原文件不变。')
            _guard(cfg)
        if doc.get('settings_path'):
            meta=xml(control(z,doc['settings_path']))
            for m in meta.iter('metadata'):
                if SCRIPTS.search(m.get('key','')) and m.get('value','').strip():
                    raise ValueError('不支持带后处理命令的对象。')
            for obj in meta.findall('object'):
                data={node.get('key'):node.get('value') for node in obj.findall('metadata') if node.get('key')}
                for part in obj.findall('part'):
                    data.update({node.get('key'):node.get('value') for node in part.findall('metadata')
                                 if node.get('key') in LOCAL or node.get('key')=='extruder'})
                attrs[obj.get('id')]=data

    bed=_bed(cfg)
    nozzles=cfg.get('nozzle_diameter',[])
    filaments=cfg.get('filament_settings_id',[])
    nozzle=_num(nozzles[0]) if isinstance(nozzles,list) and len(nozzles)==1 else None
    layer=_num(cfg.get('layer_height'))
    first=_num(cfg.get('initial_layer_print_height'))
    mode=cfg.get('wall_generator','classic')
    usable=bool(doc.get('is_bambu') and bed and bed['height']>0 and nozzle and .1<=nozzle<=1.5
                and layer and .02<=layer<nozzle and first and .02<=first<=nozzle
                and mode in ('classic','arachne') and cfg.get('printer_settings_id')
                and cfg.get('print_settings_id') and cfg.get('curr_bed_type')
                and isinstance(filaments,list) and 1<=len(filaments)<=32 and all(isinstance(v,str) for v in filaments))
    note=("按工程工艺对单件复切。诊断时居中落床并关闭擦料塔，不模拟其他零件、涂色、手绘支撑或自适应层高。"
          if usable else "未识别到完整的单喷嘴 Bambu 工艺，仅做几何修复。缺少喷嘴时以 0.4 mm 筛查。")
    profile=dict(printer=str(cfg.get('printer_settings_id') or '无完整打印配置')[:160],
                 nozzle=nozzle or .4,layer_height=layer or .08,mode=mode if mode in ('classic','arachne') else 'classic',
                 support=_bool(cfg.get('enable_support')),verify=usable,note=note,
                 first_layer=first or .2,filaments=len(filaments) if isinstance(filaments,list) else 0)
    grid=math.ceil(math.sqrt(max(len(doc['plates']),1)))
    for ix,pl in enumerate(doc['plates']):
        p=int(pl['id'])-1 if pl['id'].isdigit() else ix
        p=p if 0<=p<len(doc['plates']) else ix
        if bed:
            x,y=bed['origin']
            pl['bed']={**bed,'origin':[x+bed['width']*1.2*(p%grid),y-bed['depth']*1.2*(p//grid)]}
        else:
            pl['bed']={}
        pl['plate_index']=p

    for item in doc['objects']:
        local=attrs.get(item['build_id'],{})
        # Per-object value shown and used for the diagnostic. Unrecognized
        # overrides are kept in the exported original archive without guessing.
        settings={k:v for k,v in local.items() if k in LOCAL and v is not None}
        item['overrides']=settings
        item['mode']=local.get('wall_generator') or profile['mode']
        item['support']=_bool(settings.get('enable_support',cfg.get('enable_support')))
        item['layer_height']=_num(settings.get('layer_height'),profile['layer_height'])
        width=settings.get('outer_wall_line_width',cfg.get('outer_wall_line_width'))
        width=_num(width) or _num(settings.get('line_width',cfg.get('line_width'))) or profile['nozzle']
        item['line_width']=width if .05<=width<=3 else profile['nozzle']
        slot=str(local.get('extruder','1'))
        item['extruder']=int(slot) if re.fullmatch('[0-9]{1,2}',slot) else -1
        if item['extruder']==0:
            item['extruder']=1
        item['verify']=bool(usable and .02<=item['layer_height']<nozzle and
                            item['mode'] in ('classic','arachne') and 1<=item['extruder']<=len(filaments))
        if item['mode'] not in ('classic','arachne'):
            item['mode']=profile['mode']
        item['plate_index']=next((p['plate_index'] for p in doc['plates'] if p['id']==item['plate']),0)
    return profile


def single(path,manifest,item):
    """Build a profile object only from an inspected local 3MF, never request JSON."""
    if not item['verify']:
        raise ValueError('该件没有可用工艺，请关闭复切。')
    with checked_zip(path) as z:
        cfg=json.loads(control(z,manifest['process_path']).decode('utf-8-sig'))
    cfg['post_process']=[]
    _guard(cfg)
    cfg.update(item['overrides'])
    cfg['layer_height']=str(item['layer_height'])
    cfg['filename_format']='MeshRescue.gcode'
    for key in ['wipe_tower_x','wipe_tower_y']:
        a=cfg.get(key)
        if isinstance(a,list) and a:
            cfg[key]=[a[min(item['plate_index'],len(a)-1)]]
    return ProjectProfile(cfg,item['extruder'])
