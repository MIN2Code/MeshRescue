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
raft_layers raft_contact_distance raft_expansion raft_first_layer_density raft_first_layer_expansion
support_remove_small_overhang support_object_xy_distance support_filament support_interface_filament
support_base_pattern support_interface_pattern support_base_pattern_spacing support_interface_spacing
support_interface_top_layers support_interface_bottom_layers support_bottom_interface_spacing
tree_support_branch_diameter tree_support_branch_angle tree_support_branch_distance
seam_gap seam_slope_type seam_slope_steps seam_slope_start_height seam_slope_gap
initial_layer_print_height bridge_flow bridge_speed support_expansion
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


def _object_fields(obj, cfg):
    fields={}
    for node in [obj,*obj.findall('part')]:
        for m in node.findall('metadata'):
            key=m.get('key','')
            # Inherit process values only, never printer macros, scripts, paths
            # or identifiers from imported assembly metadata.
            if (key in LOCAL or key=='extruder' or
                (key in cfg and key.startswith(('support_','tree_support_','raft_','seam_',
                 'wall_','outer_wall_','inner_wall_','bridge_','overhang_','sparse_infill_',
                 'top_shell_','bottom_shell_','top_surface_','bottom_surface_','brim_',
                 'internal_solid_infill_','gap_infill_','ironing_','fuzzy_skin_'))
                 and not re.search('gcode|script|file|path|command',key,re.I)
                 and isinstance(cfg[key],str))):
                if m.get('value') is not None:
                    fields[key]=m.get('value')
    return fields


def parse(path,doc):
    cfg={}
    attrs={}
    labels={}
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
            for plate in meta.findall('plate'):
                for instance in plate.findall('model_instance'):
                    data={m.get('key'):m.get('value') for m in instance.findall('metadata')}
                    labels[data.get('object_id'),data.get('instance_id','0')]=data.get('identify_id')
            for m in meta.iter('metadata'):
                if SCRIPTS.search(m.get('key','')) and m.get('value','').strip():
                    raise ValueError('不支持带后处理命令的对象。')
            for obj in meta.findall('object'):
                attrs[obj.get('id')]=_object_fields(obj,cfg)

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
    note=("继承对象工艺和底筏，单件优先使用盘内原位置，无法落床时居中。关闭擦料塔，不模拟其他零件、涂色、手绘支撑或自适应层高。"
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
        item['identify_id']=labels.get((item['build_id'],str(item.get('instance_id','0'))))
        # Per-object value shown and used for the diagnostic. Unrecognized
        # overrides are kept in the exported original archive without guessing.
        settings={k:v for k,v in local.items() if k!='extruder' and v is not None}
        item['overrides']=settings
        item['raft_layers']=int(_num(settings.get('raft_layers',cfg.get('raft_layers')),0))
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
        # Refresh saved projects whose manifest predates raft inheritance.
        fields=dict(item['overrides'])
        if manifest.get('settings_path'):
            for obj in xml(control(z,manifest['settings_path'])).findall('object'):
                if obj.get('id')==item.get('build_id'):
                    fields.update(_object_fields(obj,cfg))
                    break
        fields.pop('extruder',None)
    cfg['post_process']=[]
    _guard(cfg)
    cfg.update(fields)
    _guard(cfg)
    different=cfg.get('different_settings_to_system')
    if different:
        different[0]=';'.join(sorted(set(different[0].split(';'))-{''}|set(fields)))
    cfg['layer_height']=str(item['layer_height'])
    cfg['filename_format']='MeshRescue.gcode'
    for key in ['wipe_tower_x','wipe_tower_y']:
        a=cfg.get(key)
        if isinstance(a,list) and a:
            cfg[key]=[a[min(item['plate_index'],len(a)-1)]]
    placement=None
    plate=next((p for p in manifest['plates'] if p['id']==item['plate']),{})
    if plate.get('bed') and 'build_translation_mm' in item:
        t=item['build_translation_mm']
        ox,oy=plate['bed']['origin']
        placement=(t[0]-ox,t[1]-oy,t[2])
    return ProjectProfile(cfg,item['extruder'],placement)
