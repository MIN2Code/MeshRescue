"""Bounded ZIP/3MF readers. Nothing is extracted to the filesystem."""
from __future__ import annotations

from pathlib import Path
import posixpath
import re
import stat
import unicodedata
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED
import zipfile

import numpy as np


MAX_FACES = 2_500_000
MAX_VERTICES = 3 * MAX_FACES
CONTROL = 16 * 1024 * 1024
BLOCK = 2 * 1024 * 1024
BAD_XML = re.compile(br"<!DOCTYPE|<!ENTITY|<\?xml-stylesheet|\x00", re.I)
NS = rb"(?:[\w.-]+:)?"
ARRAY = re.compile(rb'<('+NS+rb')(vertices|triangles)\s*>')
OBJECT = re.compile(rb'<'+NS+rb'object\b[^>]*?\sid\s*=\s*["\']([0-9]+)["\'][^>]*>')
TAG = re.compile(rb'<('+NS+rb')(vertex|triangle)\s+([^<>]*)/?>')
ATTR = re.compile(rb'([\w:.-]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')')
VERTEX = re.compile(rb'<vertex x="([^"]+)" y="([^"]+)" z="([^"]+)"/>')
TRIANGLE = re.compile(rb'<triangle v1="(\d+)" v2="(\d+)" v3="(\d+)"([^<>]*)/>')
DIRECT = {b"v":(b'<vertex x="', b'" y="', b'" z="', b'"/>'),
          b"f":(b'<triangle v1="', b'" v2="', b'" v3="', b'"/>')}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def safe_name(value, absolute=False):
    require(isinstance(value, str) and value, "3MF 内含空路径。")
    text = unicodedata.normalize("NFKC", value)
    for _ in range(3):
        decoded = unquote(text, errors="strict")
        if decoded == text:
            break
        text = decoded
    if absolute and text.startswith("/"):
        text = text[1:]
    require(len(text) <= 1024 and not re.search(r"[\x00-\x1f\\:]|%[0-9a-fA-F]{2}", text),
            "3MF 内部路径不能指向外部文件。")
    require(all(q and q not in (".", "..") and not q.endswith((" ", "."))
                for q in text.rstrip("/").split("/")), "3MF 内含不安全的路径。")
    return text


def xml(raw):
    require(len(raw) <= CONTROL and not BAD_XML.search(raw), "3MF 控制数据过大或 XML 包含不安全标记。")
    try:
        return ET.fromstring(raw)
    except ET.ParseError as e:
        raise ValueError("3MF 中的 XML 不完整。") from e


def control(z, name):
    require(z.getinfo(name).file_size <= CONTROL, "3MF 控制文件过大。")
    return z.read(name)


def _relation_path(name, target):
    require(not target.startswith("//"), "不支持外部 3MF 引用。")
    base = "" if target.startswith("/") else posixpath.dirname(posixpath.dirname(name))
    resolved = safe_name(target, absolute=True)
    return posixpath.join(base, resolved)


def checked_zip(path):
    """Open after size checks. Close on all errors, including invalid relationships."""
    require(Path(path).stat().st_size <= 2 * 1024**3, "3MF 文件超过 2 GiB。")
    # ZipFile normally reads the complete central directory before returning.
    # Bound that allocation as well as the eventual decompressed model.
    with Path(path).open("rb") as stream:
        end = zipfile._EndRecData(stream)
        require(end and end[zipfile._ECD_ENTRIES_TOTAL] <= 16384 and
                end[zipfile._ECD_SIZE] <= 32*1024**2, "3MF 压缩目录缺失或过大。")
    z = ZipFile(path)
    try:
        info = z.infolist()
        require(0 < len(info) <= 16384, "3MF 内部文件数量超出范围。")
        require(sum(i.file_size for i in info) <= 12 * 1024**3, "3MF 解压后超过 12 GiB。")
        names = set()
        for i in info:
            name = safe_name(i.orig_filename).casefold()
            require(name not in names, "3MF 存在重名或路径冲突。")
            names.add(name)
            require(not i.flag_bits & 1 and i.compress_type in (ZIP_DEFLATED, ZIP_STORED)
                    and not stat.S_ISLNK(i.external_attr >> 16), "不支持加密、链接或特殊压缩的 3MF。")
            require(i.file_size <= max(8 * 1024**2, i.compress_size * 800), "3MF 异常压缩比。")
        for i in info:
            if i.filename.lower().endswith(".rels"):
                for rel in xml(control(z, i.filename)):
                    require(rel.get("TargetMode", "Internal") == "Internal", "3MF 不能包含外部关系。")
                    _relation_path(i.filename, rel.get("Target", ""))
        return z
    except Exception:
        z.close()
        raise


def model_path(z):
    if "_rels/.rels" in z.namelist():
        for r in xml(control(z, "_rels/.rels")):
            if r.get("Type", "").lower().endswith("/3dmodel"):
                target = _relation_path("_rels/.rels", r.get("Target", ""))
                if target in z.namelist():
                    return target
    models = [name for name in z.namelist() if name.lower() == "3d/3dmodel.model"]
    require(len(models)==1, "未找到 3MF 主模型。")
    return models[0]


def blocks(stream):
    """Yield (kind, local ID, bytes) for headers and whole vertex/face records.

    Header fragments retain all XML outside the array interiors. A component
    with a multi-GB mesh thus needs only one working block in memory.
    """
    buf = b""
    tail = b""
    eof = False
    kind, owner, closing = b"xml", None, b""
    headers = 0
    while True:
        if not eof and len(buf) < BLOCK:
            chunk = stream.read(BLOCK)
            require(not BAD_XML.search(tail + chunk), "拒绝包含 XML 实体或外部声明的模型。")
            tail = chunk[-24:]
            buf += chunk
            eof = not chunk
        if kind == b"xml":
            match = ARRAY.search(buf)
            if not match and not eof:
                require(len(buf) < CONTROL, "3MF 模型头部过大或没有常规网格。")
                chunk = stream.read(BLOCK)
                require(not BAD_XML.search(tail+chunk), "拒绝不安全的模型标记。")
                tail = chunk[-24:]
                buf += chunk
                eof = not chunk
                continue
            end = match.end() if match else len(buf)
            prefix = buf[:end]
            headers += len(prefix)
            require(headers <= CONTROL, "3MF 网格外的 XML 数据过大。")
            for obj in OBJECT.finditer(prefix):
                owner = obj[1].decode("ascii")
            yield kind, owner, prefix
            if not match:
                return
            require(owner is not None, "3MF 找不到网格所属对象。")
            kind = b"v" if match[2]==b"vertices" else b"f"
            closing = b"</"+match[1]+match[2]+b">"
            buf = buf[end:]
        else:
            end = buf.find(closing)
            if end >= 0:
                if end:
                    yield kind, owner, buf[:end]
                buf, kind = buf[end:], b"xml"
                continue
            require(not eof, "3MF 网格记录缺少结束标记。")
            last = buf.rfind(b">") + 1
            if not last:
                require(len(buf) < BLOCK, "3MF 单个网格记录过大。")
                continue
            yield kind, owner, buf[:last]
            buf = buf[last:]


def skeleton(z, path):
    headers = bytearray()
    counts = {}
    with z.open(path) as stream:
        for kind, oid, data in blocks(stream):
            if kind == b"xml":
                headers.extend(data)
            elif kind == b"f":
                n = data.count(b"<triangle ")
                if n != data.count(b"<"):
                    n = sum(1 for _ in re.finditer(rb"<"+NS+rb"triangle\s", data))
                counts[oid] = counts.get(oid, 0) + n
    return xml(headers), counts


def records(kind, data, annotations=False):
    """Fast Bambu path, and an attribute-order-independent standard XML path."""
    dtype = float if kind == b"v" else np.int64
    meta = {}
    tokens = DIRECT[kind]
    total = data.count(b"<")
    if total == 0:
        require(not data.strip(), "无效 3MF 网格内容。")
        return np.empty((0,3), dtype), meta
    if data.count(tokens[0]) == total and data.count(b'="') == total*3:
        text = data
        for token in tokens:
            text = text.replace(token, b" ")
        if b"<" not in text and b'"' not in text and b">" not in text:
            values = np.fromstring(text, dtype=dtype, sep=" ")
            require(len(values)==total*3, "无效的 3MF 顶点或面号。")
            return values.reshape(-1, 3), meta
    if kind==b"f" and data.count(tokens[0])==total:
        text = re.sub(rb'(v3="\d+")\s+[^>]*?/>', rb'\1/>', data)
        if b'="' in text and text.count(b'="')==total*3 and text.count(b'"/>')==total:
            if annotations:
                for i, m in enumerate(TRIANGLE.finditer(data)):
                    if m[4].strip():
                        meta[i] = m[4]
            for token in tokens:
                text = text.replace(token,b" ")
            if b'<' not in text:
                values = np.fromstring(text, dtype=dtype, sep=" ")
                require(len(values)==total*3, "无效的 3MF 三角面序号。")
                return values.reshape(-1, 3), meta
    expected = b"vertex" if kind==b"v" else b"triangle"
    keys = (b"x", b"y", b"z") if kind==b"v" else (b"v1", b"v2", b"v3")
    result = []
    for tag in TAG.finditer(data):
        require(tag[2] == expected, "3MF 数据类型不匹配。")
        attrs = list(ATTR.finditer(tag[3]))
        fields = {m[1]:m[2] if m[2] is not None else m[3] for m in attrs}
        require(all(k in fields for k in keys), "3MF 顶点或面序号不完整。")
        if annotations:
            extra = b"".join(b" "+m[0] for m in attrs if m[1] not in keys)
            if extra:
                meta[len(result)] = extra
        result.append(tuple(fields[k] for k in keys))
    require(len(result) and data.count(b"<") in (len(result), 2*len(result)),
            "暂不支持该 3MF 网格编码。")
    return np.asarray(result, dtype=dtype), meta


def xyz(v, transform):
    return np.einsum("ij,jk->ik", v, transform[:3])+transform[3]


def iter_mesh(path, item, chunk_size=50000):
    """Yield ('v', xyz_mm) or ('f', zero_based_indices) for the main component."""
    require(type(chunk_size) is int and chunk_size > 0, "分块大小必须为正整数。")
    node = item.get("mesh_path")
    require(node and item.get("mesh_id"), item.get("reason") or "没有可读取的主网格。")
    transform = np.asarray(item["transform"],dtype=float).reshape(4,3)
    nv = nf = 0
    with checked_zip(path) as z, z.open(node) as stream:
        for kind, oid, raw in blocks(stream):
            if kind == b"xml" or oid != item["mesh_id"]:
                continue
            values, _ = records(kind, raw)
            if kind == b"v":
                require(not nf, "3MF 顶点和面排列次序有误。")
                values = xyz(values, transform)
                require(np.isfinite(values).all() and (np.abs(values) <= 1.e5).all(),
                        "模型坐标无效或超出范围。")
                nv += len(values)
            else:
                require((values >= 0).all() and (values < nv).all(), "三角面引用了不存在的顶点。")
                if item["mirrored"]:
                    values = values[:, ::-1].copy()
                values = values.astype(np.int32)
                nf += len(values)
            for start in range(0, len(values), chunk_size):
                yield kind.decode(), values[start:start+chunk_size]
    require(nv and nf, "3MF 内找不到指定网格。")
    require(not item.get("primary_faces") or nf == item["primary_faces"], "3MF 面数与项目记录不一致。")


def load_mesh(path, item):
    require((item.get("primary_faces") or 0) <= MAX_FACES, "超过 250 万面，请使用分块分析。")
    vertices, faces = [], []
    nv = nf = 0
    for kind, data in iter_mesh(path, item):
        if kind == "v":
            nv += len(data)
            require(nv <= MAX_VERTICES, "顶点过多，请使用分块分析。")
            vertices.append(data.astype(np.float32))
        else:
            nf += len(data)
            require(nf <= MAX_FACES, "超过 250 万面，请使用分块分析。")
            faces.append(data)
    return np.concatenate(vertices), np.concatenate(faces)
