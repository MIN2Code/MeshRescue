"""Read Bambu and standard 3MF projects in their print orientation."""
from __future__ import annotations

from collections import Counter
from pathlib import PurePosixPath
from zipfile import BadZipFile

import numpy as np

from project_mesh import (MAX_FACES, checked_zip, control, iter_mesh, load_mesh,
                          model_path, require, safe_name, skeleton, xml)


SETTINGS = "Metadata/model_settings.config"
PROCESS = "Metadata/project_settings.config"
CUT = "Metadata/cut_information.xml"
UNITS = dict(micron=.001, millimeter=1., centimeter=10., inch=25.4, foot=304.8, meter=1000.)


def meta(node):
    return {} if node is None else {m.get("key"):m.get("value", "")
        for m in node.findall("{*}metadata") if m.get("key")}


def matrix(node):
    m = np.eye(4)
    if node is not None and node.get("transform"):
        m[:,:3] = np.asarray(node.get("transform").split(),dtype=float).reshape(4,3)
    require(np.isfinite(m).all(), "3MF 变换包含无效坐标。")
    return m


def _path(parent, component, names):
    target = next((v for k,v in component.attrib.items() if k.endswith("}path") or k=="path"), "")
    if not target:
        return parent
    path = safe_name(target, absolute=True)
    options = [path]
    if not target.startswith("/"):
        options.append(str(PurePosixPath(parent).parent / path))
    matches = {n for n in options if n in names}
    require(len(matches)==1, "组件指向不存在或有歧义的 3MF 内部文件。")
    return matches.pop()


def _face_count(part):
    if part is None:
        return None
    row = part.find("{*}mesh_stat")
    if row is None or not row.get("face_count"):
        return None
    return int(row.get("face_count")) or None


def _resources(root):
    objects = root.findall("{*}resources/{*}object")
    result = {o.get("id"):o for o in objects}
    require(len(result)==len(objects) and all(i and i.isdecimal() for i in result),
            "模型资源编号缺失或重复。")
    return result


class _Index:
    def __init__(self, z):
        self.z = z
        self.model = model_path(z)
        self.names = set(z.namelist())
        self.root, counts = skeleton(z,self.model)
        self.unit = UNITS.get(self.root.get("unit","millimeter").lower())
        require(self.unit, "3MF 长度单位不受支持。")
        self.objects = _resources(self.root)
        self.resources = {self.model:(self.objects, counts)}
        self.config = xml(control(z,SETTINGS)) if SETTINGS in self.names else None
        self.config_objects = {} if self.config is None else {
            node.get("id"):node for node in self.config.findall("{*}object")}
        self.plates, self.owners, self.warnings = [], {}, []
        self._read_plates()
        self.cut = set()
        if CUT in self.names:
            order = list(self.objects)
            for c in xml(control(z,CUT)).findall("{*}object"):
                tag = c.find("{*}cut_id")
                if c.find("{*}connectors") is not None or (tag is not None and
                        (tag.get("id","0")!="0" or tag.get("connectors_cnt","0")!="0")):
                    ordinal = int(c.get("id","0"))-1
                    if 0<=ordinal<len(order):
                        self.cut.add(order[ordinal])
                    else:
                        self.cut.update(order)

    def _read_plates(self):
        plates = [] if self.config is None else self.config.findall("{*}plate")
        ids = set()
        for n,plate in enumerate(plates,1):
            values = meta(plate)
            pid = values.get("plater_id") or str(n)
            require(pid.isdecimal() and pid not in ids, "打印盘编号缺失或重复。")
            ids.add(pid)
            self.plates.append(dict(id=pid, name=values.get("plater_name") or f"第 {pid} 盘",
                                    locked=values.get("locked") in ("true","1"), objects=[]))
            for ref in plate.findall("{*}model_instance"):
                d = meta(ref)
                key = d.get("object_id"), d.get("instance_id","0")
                require(key not in self.owners, "同一实例出现在多个打印盘上。")
                self.owners[key] = pid
        if not self.plates:
            self.plates.append(dict(id="1",name="第 1 盘",locked=False,objects=[]))
        require(len(self.plates)<=512, "超过 512 个打印盘。")

    def _parts(self, path, oid, parent, build, part_cfg, seen, result):
        key = path, oid
        require(key not in seen and len(seen)<24 and len(result)<2048, "3MF 组件存在循环或嵌套过深。")
        declared = _face_count(part_cfg)
        # Large externally stored Bambu meshes already have per-part counts.
        # Listing a plate should not inflate a multi-GB XML just for that count.
        external = path != self.model
        if external and declared and path not in self.resources:
            # Catch a wrong target, a nested object reference and a forged
            # XML prologue before honoring a large external mesh declaration.
            with self.z.open(path) as stream:
                head = stream.read(8192)
            from project_mesh import BAD_XML, OBJECT
            require(not BAD_XML.search(head), "不安全的外部模型声明。")
            owner = OBJECT.search(head)
            if (owner is None or b"<components" in head or
                    (owner[1].decode() != oid and self.z.getinfo(path).file_size < 16*1024**2)):
                root, counts = skeleton(self.z,path)
                self.resources[path] = (_resources(root),counts)
        if external and declared and path not in self.resources:
            resource, faces = None, declared
        else:
            if path not in self.resources:
                root, counts = skeleton(self.z,path)
                self.resources[path] = (_resources(root),counts)
            objects, counts = self.resources[path]
            resource = objects.get(oid)
            require(resource is not None, "3MF 组件引用的对象编号不存在。")
            faces = counts.get(oid,0)
        children = [] if resource is None else resource.findall("{*}components/{*}component")
        if children:
            for node in children:
                cid = node.get("objectid")
                component = np.einsum("ij,jk->ik",matrix(node),parent)
                child = _path(path,node,self.names)
                child_cfg = None
                if not seen and self.config is not None:
                    cfg = self.config_objects.get(oid)
                    if cfg is not None:
                        child_cfg = next((q for q in cfg.findall("{*}part") if q.get("id")==cid),None)
                self._parts(child,cid,component,build,child_cfg,seen|{key},result)
            return
        t = np.einsum("ij,jk->ik",parent,build)[:,:3]*self.unit
        det = float(np.dot(t[0],np.cross(t[1],t[2])))
        require(np.isfinite(t).all() and np.isfinite(det), "模型尺寸超出可解析范围。")
        result.append(dict(mesh_id=oid,mesh_path=path,part_id=part_cfg.get("id") if part_cfg is not None else oid,
                   name=meta(part_cfg).get("name") or (resource.get("name") if resource is not None else "") or "",
                   subtype=part_cfg.get("subtype","normal_part") if part_cfg is not None else "normal_part",
                   component_transform=parent[:,:3].tolist(),transform=t.tolist(),
                   faces=faces,primary_faces=faces, mirrored=det<0, singular=abs(det)<1.e-14,
                   mesh_bytes=self.z.getinfo(path).file_size,
                   model_type=resource.get("type","model") if resource is not None else "model"))

    def inspect(self):
        items = self.root.findall("{*}build/{*}item")
        require(1<=len(items)<=2000, "3MF 未包含可放置的对象，或超过 2000 个实例。")
        used = Counter(i.get("objectid") for i in items)
        index, shared, objects = Counter(),Counter(),[]
        byplate = {p["id"]:p for p in self.plates}
        for number,item in enumerate(items):
            oid = item.get("objectid")
            require(oid in self.objects, "3MF 摆放数据引用未知模型。")
            obj, cfg = self.objects[oid], self.config_objects.get(oid)
            instance = str(index[oid])
            index[oid] += 1
            uid = oid if used[oid]==1 else f"{oid}-{instance}"
            pid = self.owners.get((oid,instance))
            if pid is None:
                if len(self.plates)==1 and not self.owners:
                    pid = self.plates[0]["id"]
                else:
                    pid = "unassigned"
                    if pid not in byplate:
                        extra = dict(id=pid,name="未分配打印盘",objects=[],locked=True)
                        self.plates.append(extra)
                        byplate[pid] = extra
                        self.warnings.append("有实例未关联到打印盘，按只读保留。")
            build = matrix(item)
            xyz = (build[3,:3]*self.unit).tolist()
            build[3,:3] = 0.
            parts = []
            direct = None if cfg is None else cfg.findall("{*}part")
            self._parts(self.model,oid,np.eye(4),build,
                        direct[0] if direct and len(direct)==1 else None,set(),parts)
            shared.update((p["mesh_path"],p["mesh_id"]) for p in parts)
            main = max(parts,key=lambda p:(p["subtype"]=="normal_part",p["faces"] or 0))
            count = sum(p["faces"] for p in parts if p["faces"] is not None)
            why = []
            if used[oid]>1:
                why.append("同一对象有多个实例")
            if len(parts)>1 or (direct and len(direct)>1) or (cfg is not None and len(cfg.findall("volume"))>1):
                why.append("多组件对象，仅分析主部件")
            if oid in self.cut:
                why.append("含切割连接件")
            if count>MAX_FACES:
                why.append("超大网格，仅分块分析")
            if main["singular"] or not count:
                why.append("没有有效网格或变换退化")
            if main["subtype"]!="normal_part" or main["model_type"]!="model":
                why.append("非普通模型部件")
            if byplate[pid]["locked"] or item.get("printable","1") in ("0","false"):
                why.append("打印盘锁定或对象不可打印")
            fields = meta(cfg)
            name = fields.get("name") or obj.get("name") or main["name"] or f"对象 {oid}"
            entry = dict(main)
            entry.update(id=uid,build_id=oid,build_index=number,instance_id=instance,name=name[:512],
                         plate=pid,faces=count,parts=parts,unit_mm=self.unit,
                         build_transform=matrix(item)[:,:3].tolist(),build_translation_mm=xyz,
                         wall_generator=fields.get("wall_generator"),
                         editable=not why,reason="；".join(why))
            objects.append(entry)
            byplate[pid]["objects"].append(uid)
        for item in objects:
            if item["editable"] and shared[(item["mesh_path"],item["mesh_id"])]>1:
                item.update(editable=False,reason="网格由多个组件共享")
        for plate in self.plates:
            plate["count"]=len(plate["objects"])
        require(len(self.plates)<=512, "超过 512 个打印盘。")
        return dict(model_path=self.model,settings_path=SETTINGS if self.config is not None else None,
                    process_path=PROCESS if PROCESS in self.names else None,
                    is_bambu=self.config is not None and PROCESS in self.names,
                    unit_mm=self.unit,plates=self.plates,objects=objects,warnings=self.warnings)


def inspect_project(path):
    try:
        with checked_zip(path) as z:
            return _Index(z).inspect()
    except (BadZipFile, KeyError, TypeError, OverflowError) as e:
        raise ValueError("无法读取 3MF，文件损坏或对象信息不完整。") from e


def export_project(path, replacements, output, wall_modes=None):
    from project_export import export
    return export(path, inspect_project(path), replacements, output, wall_modes or {})
