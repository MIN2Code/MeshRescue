"""Write verified STL edits back to their original local coordinate systems."""
from __future__ import annotations

from copy import copy
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP64_LIMIT

import numpy as np

from geometry import STL
from project_mesh import (ATTR, MAX_FACES, NS, TAG, blocks, checked_zip, control, iter_mesh,
                          load_mesh, require, xml)
from project3mf import SETTINGS, inspect_project, meta


def _triangles(path):
    with Path(path).open("rb") as file:
        file.seek(80)
        count = int.from_bytes(file.read(4), "little")
        require(0 < count <= MAX_FACES + 25000 and 84+count*50 == os.fstat(file.fileno()).st_size,
                "回填需要工作台输出的二进制 STL。")
        tri = np.fromfile(file, STL, count)["p"].reshape(-1,3,3).copy()
    require(np.isfinite(tri).all(), "修复件含有无效坐标。")
    return tri


def _inverse(t):
    x,y,z = t[:3]
    rows = np.array([np.cross(y,z), np.cross(z,x), np.cross(x,y)])
    det = np.dot(x,rows[0])
    require(abs(det)>1.e-14, "网格变换不可逆。")
    return rows.T/det


def _plan(source, item, replacement):
    """Check every retained facet and its winding before transferring any marks."""
    v, f = load_mesh(source, item)
    raw = _triangles(replacement)
    report_file = Path(replacement).with_name("report.json")
    report = {}
    if report_file.is_file():
        require(report_file.stat().st_size <= 32*1024**2, "修复报告过大。")
        report = json.loads(report_file.read_text(encoding="utf-8-sig"))
    require(report.get("output_faces",len(raw)) == len(raw), "单件修复报告与 STL 面数不符。")
    topology = report.get("topology",{})
    count = int(topology.get("added_faces",0))
    removed = np.asarray(topology.get("removed_indices",[]), dtype=np.int64)
    valid = np.ones(len(f), bool)
    if count or len(removed) or len(raw)!=len(f) or report.get("removed_degenerate_faces"):
        for start in range(0,len(f),65536):
            p = v[f[start:start+65536]].astype(float)
            normal = np.cross(p[:,1]-p[:,0],p[:,2]-p[:,0])
            valid[start:start+len(p)] = np.linalg.norm(normal,axis=1)>2.e-14
    require((removed>=0).all() and (removed<valid.sum()).all(), "修复报告删除面索引无效。")
    valid[np.flatnonzero(valid)[removed]] = False
    keep = f[valid]
    require(len(keep)>0 and count>=0 and len(keep)+count==len(raw),
            "修复件面序不匹配，请保留同一任务的 report.json。")
    limit = float(report.get("params",{}).get("max_move", .35))
    require(0 <= limit <= .35, "修复件位移限制不匹配。")
    # Geometry may have flipped an inward mesh. The import mirror correction
    # already lives in f, and must be reversed again for the local XML.
    for flip in (False,True):
        indices = keep[:,::-1] if flip else keep
        updated = v.copy()
        updated[indices] = raw[:len(indices)]
        consistent = all(np.array_equal(updated[indices[i:i+65536]],raw[i:min(len(keep),i+65536)])
                         for i in range(0,len(keep),65536))
        if consistent:
            move = np.linalg.norm(updated.astype(float)-v, axis=1)
            if move.max()<=limit+2.e-5:
                break
    else:
        raise ValueError(f"{item['name']} 的原姿态、顶点或三角面序与修复件不一致。")
    used = np.ones(len(v), bool)
    if not valid.all():
        used[:] = False
        used[indices] = True
    old_to_new = np.cumsum(used, dtype=np.int32)-1
    added = np.empty((0,3),np.int32)
    if count:
        # The built-in local repair uses only vertices of retained facets.
        keys = np.ascontiguousarray(updated[used]).view("V12").ravel()
        idx = np.argsort(keys)
        keys = keys[idx]
        query = np.ascontiguousarray(raw[len(indices):]).view("V12").ravel()
        slots = np.searchsorted(keys,query).clip(max=len(keys)-1)
        require(np.array_equal(keys[slots],query) and
                not np.isin(query,keys[1:][keys[1:]==keys[:-1]]).any(),
                "补面存在未知或重复顶点，无法安全回填。")
        added = idx[slots].reshape(-1,3)
        if item["mirrored"]:
            added = added[:,::-1]
    t = np.asarray(item["transform"], float)
    local = np.einsum("ij,jk->ik", updated-t[3], _inverse(t))
    require(np.isfinite(local).all(), "逆变换坐标非有限值。")
    return dict(valid=valid,used=used,mapping=old_to_new,added=added,flip=flip,local=local,
                changed=move>0, old_faces=len(f),new_faces=len(raw),max_shift_mm=float(move.max()),
                moved=int((move>0).sum()))


def _fields(tag, keys, values):
    replacements = dict(zip(keys,values))
    def repl(m):
        if m[1] not in replacements:
            return m[0]
        q = 2 if m[2] is not None else 3
        return (m[0][:m.start(q)-m.start()] + str(replacements[m[1]]).encode("ascii")
                + m[0][m.end(q)-m.start():])
    return ATTR.sub(repl,tag)


def _edit_records(data,kind,plan,at):
    vertex = kind==b"v"
    keep = plan["used"] if vertex else plan["valid"]
    remap = not plan["used"].all() or plan["flip"]
    n = data.count(b"<vertex ") if vertex else data.count(b"<triangle ")
    if n!=data.count(b"<"):
        n = sum(1 for _ in TAG.finditer(data))
    stop = at+n
    require(stop<=len(keep), "回填时网格数量与工程不一致。")
    if vertex and keep[at:stop].all() and not plan["changed"][at:stop].any():
        return data,stop
    if not vertex and keep[at:stop].all() and not remap and not len(plan["added"]):
        return data,stop
    i = at
    prefix = b""

    def record(m):
        nonlocal i,prefix
        pos = i
        i += 1
        prefix = m[1]
        if vertex:
            if not keep[pos]:
                require(m[0].rstrip().endswith(b"/>"), "无法安全删除带子元素的顶点。")
                return b""
            if not plan["changed"][pos]:
                return m[0]
            values = [f"{coord:.16g}" for coord in plan["local"][pos]]
            return _fields(m[0],(b"x",b"y",b"z"),values)
        if keep[pos] and not remap:
            return m[0]
        keys = (b"v1",b"v2",b"v3")
        attributes = {q[1]:q[2] if q[2] is not None else q[3] for q in ATTR.finditer(m[3])}
        tagged = bool(attributes.keys()-set(keys))
        require(not (tagged and (not keep[pos] or plan["flip"])),
                "补面或翻面涉及已标记的三角面，无法无损保留笔刷。")
        if not keep[pos]:
            require(m[0].endswith(b"/>"), "无法安全删除带子元素的面。")
            return b""
        indices = [int(plan["mapping"][int(attributes[k])]) for k in keys]
        return _fields(m[0],keys,indices[::-1] if plan["flip"] else indices)

    result = TAG.sub(record,data)
    require(i==stop, "3MF 标记与网格行数不一致。")
    if not vertex and stop==len(keep) and n and len(plan["added"]):
        result += b"".join(b'\n     <'+prefix+f'triangle v1="{a}" v2="{b}" v3="{c}"/>'.encode()
                           for a,b,c in plan["added"])
    return result,stop


def _rewrite(src,dst,plans,removed):
    offsets = {(oid,k):0 for oid in plans for k in (b"v",b"f")}
    for kind, oid, data in blocks(src):
        if kind==b"xml":
            data = _drop_refs(data,removed)
        elif oid in plans:
            data,offsets[oid,kind] = _edit_records(data,kind,plans[oid],offsets[oid,kind])
        dst.write(data)
    for oid,plan in plans.items():
        require(offsets[oid,b"v"]==len(plan["used"]) and offsets[oid,b"f"]==len(plan["valid"]),
                "没有找到完整的目标网格。")


def _copy_record(src,dst,entry):
    """Copy only the validated compressed payload. Rebuild local ZIP headers."""
    entry2 = copy(entry)
    entry2.flag_bits &= ~8
    entry2.header_offset = dst.start_dir
    with src.open(entry):
        # ZipFile.open consumes the local header and any filename/extra data.
        dst.fp.seek(dst.start_dir)
        zip64 = max(entry.file_size,entry.compress_size)>ZIP64_LIMIT
        dst.fp.write(entry2.FileHeader(zip64))
        left = entry.compress_size
        while left:
            data = src.fp.read(min(left,2*1024**2))
            require(data,"原工程的压缩记录不完整。")
            dst.fp.write(data)
            left -= len(data)
    dst.start_dir = dst.fp.tell()
    dst.filelist.append(entry2)
    dst.NameToInfo[entry2.filename] = entry2


def _drop_refs(data,removed):
    if not removed:
        return data
    def drop(m):
        val = m[0]
        if b"Thumbnail" not in val and b"Target=" not in val and b"PartName=" not in val:
            return val
        refs = re.findall(rb'''(?:Target|PartName)=["']/?([^"']+)["']|>(?:/)?([^<]+)</''',val)
        return b"" if any((a or b).decode("utf-8") in removed for a,b in refs) else val
    return re.sub(rb'<'+NS+rb'(?:(?:Relationship|Override)\b[^>]*/>|metadata\b[^>]*>[^<]*</'+NS+rb'metadata>)',
                  drop,data)


def _cache_names(z, plates):
    names = set()
    for name in z.namelist():
        match = re.fullmatch(r"Metadata/(?:plate|plate_no_light|top|pick)_(\d+)(?:_small)?"
                             r"\.(?:png|jpg|jpeg|json|gcode|gcode\.md5)",name,re.I)
        if match and match[1] in plates:
            names.add(name)
        if name.lower() in ("metadata/thumbnail.png","metadata/thumbnail.jpg","thumbnail.png"):
            names.add(name)
    if "_rels/.rels" in z.namelist():
        for r in xml(control(z,"_rels/.rels")):
            if "thumbnail" in r.get("Type","").lower():
                ref = r.get("Target","").lstrip("/")
                if ref in z.namelist() and not ref.startswith("Metadata/plate_"):
                    names.add(ref)
    return names


def _model_settings(data, edits, modes, plates):
    def object_settings(m):
        text = m[0]
        oid = xml(text).get("id")
        if oid in edits:
            n = str(edits[oid]["new_faces"]).encode()
            text = re.sub(rb'\bface_count=["\']\d+["\']',b'face_count="'+n+b'"',text)
            text = re.sub(rb'(edges_fixed|degenerate_facets|facets_removed|facets_reversed|backwards_edges)="\d+"',
                          rb'\1="0"',text)
            text = re.sub(rb'(<volume\b[^>]*\blastid=)"\d+"',
                          lambda q:q[1]+b'"'+str(int(n)-1).encode()+b'"',text)
        if oid in modes:
            nested = [meta(p).get("wall_generator") for p in xml(text) if p.tag in ("part", "volume")]
            require(all(m in (None, modes[oid]) for m in nested),
                    "部件已有不同的墙生成器覆盖，请在 Bambu Studio 中检查部件级设置。")
            first = re.search(rb"<(?:part|volume)\b",text)
            pos = first.start() if first else len(text)
            head,body = text[:pos],text[pos:]
            tag = b'<metadata key="wall_generator" value="'+modes[oid].encode()+b'"/>'
            head,n = re.subn(rb'<metadata\b(?=[^>]*\bkey=["\']wall_generator["\'])[^>]*/>',tag,head)
            if not n:
                at = head.find(b"<metadata face_count=")
                if at<0:
                    at = head.index(b">")+1
                head = head[:at]+tag+b"\n    "+head[at:]
            text = head+body
        return text

    def plate_settings(m):
        text = m[0]
        if meta(xml(text)).get("plater_id") not in plates:
            return text
        return re.sub(rb'<metadata\b(?=[^>]*\bkey=["\'](?:thumbnail_file|thumbnail_no_light_file|'
                      rb'top_file|pick_file|gcode_file|gcode_file_md5)["\'])[^>]*/>',b"",text)

    data = re.sub(rb'<object\b.*?</object>',object_settings,data,flags=re.S)
    data = re.sub(rb'<plate\b.*?</plate>',plate_settings,data,flags=re.S)
    tree = xml(data)
    for oid,mode in modes.items():
        require(meta(tree.find(f"object[@id='{oid}']")).get("wall_generator")==mode,
                "无法写入对象级墙生成器。")
    return data


def _slice_cache(data, plates):
    def retain(match):
        values = meta(xml(match[0]))
        pid = values.get("index",values.get("plater_id"))
        return match[0] if pid and pid not in plates else b""
    result = re.sub(rb'<plate\b.*?</plate>',retain,data,flags=re.S)
    xml(result)
    return result


def _verify(path, jobs, info, modes):
    project = inspect_project(path)
    items = {i["id"]:i for i in project["objects"]}
    for uid, mode in modes.items():
        require(items[uid].get("wall_generator")==mode, "墙生成器回读不一致。")
    for uid, file in jobs.items():
        item = items[uid]
        tri = _triangles(file)
        seen = 0
        error = 0.
        vertices = []
        v = None
        for kind,data in iter_mesh(path,item):
            if kind=="v":
                vertices.append(data)
            else:
                if v is None:
                    v = np.concatenate(vertices)
                    vertices.clear()
                diff = np.abs(v[data] - tri[seen:seen+len(data)])
                error = max(error,float(diff.max()))
                seen += len(data)
        require(seen==len(tri) and error<=3.e-5, "回填件坐标或三角面回读不一致。")
        info[uid]["error_mm"]=error


def export(path, project, replacements, output, wall_modes):
    source, out = Path(path).resolve(strict=True),Path(output).resolve()
    if out.exists():
        raise FileExistsError(out)
    require(replacements or wall_modes, "未指定需要回填的零件。")
    jobs = {str(k):Path(v) for k,v in replacements.items()}
    modes = {str(k):v for k,v in wall_modes.items()}
    items = {item["id"]:item for item in project["objects"]}
    warnings = []
    if modes and not project["is_bambu"]:
        modes.clear()
        warnings.append("标准 3MF 未写入 Bambu Studio 专用的墙生成器设置。")
    require(all(m in ("classic","arachne") for m in modes.values()), "墙生成器配置无效。")
    selected = set(jobs) | set(modes)
    grouped = {}
    for uid in selected:
        require(uid in items,"找不到回填对象。")
        node = items[uid]
        require(node["editable"],f"{node['name']} 只读：{node['reason']}")
        if uid in jobs:
            grouped.setdefault(node["mesh_path"],{})[node["mesh_id"]] = uid
    affected = {items[i]["plate"] for i in selected}
    results = {}
    with TemporaryDirectory(dir=out.parent,prefix="project-") as tmp:
        stage = Path(tmp)/"verified.3mf"
        with checked_zip(source) as src, ZipFile(stage,"x") as dst:
            removed = _cache_names(src, affected)
            dst.comment = src.comment
            deferred = None
            for info in src.infolist():
                name = info.filename
                if name in removed:
                    continue
                if name == SETTINGS:
                    deferred = info
                    continue
                if name == project.get("process_path"):
                    cfg = json.loads(control(src,name).decode("utf-8-sig"))
                    if cfg.get('post_process'):
                        cfg['post_process']=[]
                        dst.writestr(copy(info),json.dumps(cfg,ensure_ascii=False,indent=2).encode())
                        warnings.append("已从副本清空外部后处理命令，未运行任何后处理。")
                    else:
                        _copy_record(src,dst,info)
                    continue
                if name in grouped or name==project["model_path"] and removed:
                    plans = {}
                    for mid,uid in grouped.get(name,{}).items():
                        p = _plan(source,items[uid],jobs[uid])
                        plans[mid] = p
                        results[uid] = {k:p[k] for k in
                                        ("old_faces","new_faces","max_shift_mm","moved")}
                    with src.open(info) as stream, dst.open(copy(info),"w",force_zip64=info.file_size>ZIP64_LIMIT) as changed:
                        _rewrite(stream,changed,plans,removed)
                    plans.clear()
                elif name.lower().endswith(".rels") or name=="[Content_Types].xml":
                    raw = control(src,name)
                    clean = _drop_refs(raw,removed)
                    if clean!=raw:
                        xml(clean)
                        dst.writestr(copy(info),clean)
                    else:
                        _copy_record(src,dst,info)
                elif name=="Metadata/slice_info.config" and affected:
                    raw = control(src,name)
                    dst.writestr(copy(info),_slice_cache(raw, affected))
                else:
                    _copy_record(src,dst,info)
            if deferred:
                cfg = _model_settings(control(src,SETTINGS),results,modes,affected)
                dst.writestr(copy(deferred),cfg)
        _verify(stage,jobs,results,modes)
        if os.name=="nt":
            stage.rename(out)
        else:
            os.link(stage,out)
    return dict(objects=results,changed_plates=sorted(affected,key=int),wall_modes=modes,
                removed_cache=sorted(removed),warnings=warnings)
