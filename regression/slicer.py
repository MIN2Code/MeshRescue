"""Offline Bambu Studio CLI check for the bundled ThinWalls regression fixture."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

import numpy as np


FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "thin_walls" / "ThinWalls.3mf"
PROFILE = "Metadata/project_settings.config"
OBJECTS = "Metadata/model_settings.config"
PLATES = {1: {2:"Step", 4:"Wedge", 6:"Control"}, 2: {8:"Pair", 10:"Tip"}}
SETTINGS = dict(printer_model="Bambu Lab P2S", nozzle_diameter="0.4", layer_height="0.08",
                initial_layer_print_height="0.2", enable_support="0", enable_prime_tower="0",
                wall_generator="classic", detect_thin_wall="0", line_width="0.42",
                wall_loops="2", print_sequence="by layer", brim_type="no_brim")
MESHES = {f"3D/Objects/object_{i-1}.model": i for plate in PLATES.values() for i in plate}


def _require(ok, text):
    if not ok:
        raise ValueError(text)


def _mesh(data, original, offset):
    """Allow mesh edits and changed face counts, but no added or modified commands."""
    def sections(raw):
        prefix, vertices = raw.split(b"<vertices>")
        vertices, faces = vertices.split(b"</vertices><triangles>")
        faces, suffix = faces.split(b"</triangles>")
        return prefix, vertices, faces, suffix
    head, points, indices, tail = sections(data)
    ref_head, _, _, ref_tail = sections(original)
    _require(head==ref_head and tail==ref_tail, "Unexpected object metadata")
    # Accept only numeric XML records in the two sections allowed to differ.
    def array(raw, tags, dtype, pattern):
        count = raw.count(tags[0])
        for token in tags:
            raw = raw.replace(token,b" ")
        _require(count and re.search(pattern,raw) is None, "Unexpected mesh content")
        a = np.fromstring(raw,dtype=dtype,sep=" ")
        _require(len(a)==3*count, "Invalid mesh record")
        return a.reshape(-1,3)
    v = array(points,(b'<vertex x="',b'" y="',b'" z="',b'"/>'),float,rb"[^0-9+\-eE.\s]")
    f = array(indices,(b'<triangle v1="',b'" v2="',b'" v3="',b'"/>'),np.int64,rb"[^0-9\s]")
    _require(np.isfinite(v).all() and abs(v).max()<50 and f.min()>=0 and f.max()<len(v),
             "Invalid fixture coordinates or indices")
    return dict(faces=len(f), bounds=np.r_[v.min(0)+offset,np.ptp(v,axis=0)].tolist())


def _inspect(payload):
    """The ZIP and process metadata must be from the trusted built-in fixture."""
    with ZipFile(BytesIO(payload)) as z, ZipFile(FIXTURE) as known:
        names = set(known.namelist())
        _require(names==set(z.namelist()) and len(names)==len(z.infolist()) and
                 sum(i.file_size for i in z.infolist())<=64*1024**2, "Not the ThinWalls fixture")
        cfg = json.loads(z.read(PROFILE))
        _require(cfg.get("post_process")==[], "External post-processing is not allowed")
        _require(cfg.get("nozzle_diameter")==["0.4"] and all(
            cfg.get(k)==v for k,v in SETTINGS.items() if k!="nozzle_diameter"), "Unexpected fixture settings")
        for name in names-MESHES.keys():
            raw, reference = z.read(name),known.read(name)
            if name==OBJECTS:
                raw,reference = [re.sub(rb'face_count="\d+"',b'face_count=""',s) for s in (raw,reference)]
            _require(raw==reference, f"Fixture control data changed: {name}")
        root = ET.fromstring(z.read("3D/3dmodel.model"))
        config = ET.fromstring(z.read(OBJECTS))
        offsets = {int(o.get("objectid")):np.array(o.get("transform").split()[9:],float)
                   for o in root.findall("{*}build/{*}item")}
        expected = {}
        for name,oid in MESHES.items():
            mesh = _mesh(z.read(name),known.read(name),offsets[oid])
            obj = config.find(f"object[@id='{oid}']")
            counts = [int(tag.get("face_count")) for tag in obj.iter() if "face_count" in tag.attrib]
            _require(counts==[mesh["faces"]]*2, f"Wrong face count for build ID {oid}")
            expected[oid]=mesh
        return expected


def _evidence(number, code, result, expected, gcode):
    if code or result.get("return_code")!=0:
        messages=[str(result.get("error_string",""))] + [
            str(p.get("warning_message","")) for p in result.get("sliced_plates",[])]
        raise RuntimeError(f"Bambu Studio 第 {number} 盘失败（{result.get('return_code',code)}）"
                           + " ".join(messages)[:600])
    plates = result.get("sliced_plates",[])
    _require(result.get("plate_index")==number and len(plates)==1 and plates[0].get("id")==number,
             "Bambu Studio returned a different plate")
    plate = plates[0]
    _require(math.isclose(result.get("layer_height",-1),.08,abs_tol=1.e-6)
             and result.get("wall_loops")==2, "CLI process settings mismatch")
    names = PLATES[number]
    objects = plate.get("objects",[])
    _require(len(objects)==len(names) and {o["name"] for o in objects}==set(names.values()),
             "CLI object inventory mismatch")
    checked = []
    for oid,name in names.items():
        obj = next(o for o in objects if o["name"]==name)
        box = [obj["bbox"][k] for k in ("x","y","z","width","depth","height")]
        error = float(np.abs(np.subtract(box,expected[oid]["bounds"])).max())
        _require(error<.001 and obj["triangle_count"]==expected[oid]["faces"],
                 f"CLI placement or topology mismatch for {name}")
        checked.append(dict(id=str(oid),name=name,faces=obj["triangle_count"],bbox_error_mm=error))
    _require(plate.get("triangle_count")==sum(o["faces"] for o in checked),"CLI triangle count mismatch")
    raw = gcode.decode("utf-8-sig",errors="replace")
    header = raw.partition("; FEATURE:")[0]
    params = dict(re.findall(r"^; (\w+) = ([^\r\n]*)",header,flags=re.M))
    _require(all(params.get(k)==v for k,v in SETTINGS.items()) and not params.get("post_process","").strip(),
             "Unexpected generated G-code settings")
    labels = {int(n) for n in re.findall(r"^; OBJECT_ID: (\d+)",raw,flags=re.M)}
    _require(labels=={100+k for k in names}, "Wrong model labels in G-code")
    marker = re.search(r"^; total layer number: (\d+)",header,re.M)
    layers = raw.count("; CHANGE_LAYER")
    _require(marker and int(marker[1])==layers==raw.count("; Z_HEIGHT:") and layers>0 and
             "; EXECUTABLE_BLOCK_END" in raw and "; FEATURE: Outer wall" in raw, "Incomplete G-code")
    version = re.search(r"^; BambuStudio ([^\r\n]+)",header,re.M)
    _require(version,"G-code is missing Bambu Studio version")
    grams = sum(float(s["total_used_g"]) for s in plate.get("filaments",[]))
    seconds = float(plate["total_predication"])
    _require(math.isfinite(grams) and grams>0 and math.isfinite(seconds) and seconds>0,
             "Missing time or material estimate")
    warnings = [msg for msg in (plate.get("warning_message"),result.get("warning_message")) if msg]
    return dict(plate=number,return_code=code,objects=checked,layers=layers,
                estimated_seconds=seconds,grams=grams,warnings=warnings,bambu_version=version[1],
                settings={k:params[k] for k in SETTINGS},gcode=f"plate_{number}.gcode",
                gcode_bytes=len(gcode),gcode_sha256=sha256(gcode).hexdigest())


def _one(exe, payload, folder, number, expected):
    work = folder/f"p{number}"
    data, dest = work/"data",work/"sliced"
    data.mkdir(parents=True)
    dest.mkdir()
    project = work/"case.3mf"
    project.write_bytes(payload)
    command = [str(exe),"--datadir",str(data),"--debug","3","--outputdir",str(dest),
               "--arrange","0","--orient","0","--export-3mf","preview.3mf",
               "--slice",str(number),str(project)]
    process = subprocess.run(command,cwd=work,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,timeout=300,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),
        env=dict(os.environ,TMP=str(data),TEMP=str(data),LANG="C",LC_ALL="C"))
    report = dest/"result.json"
    result = json.loads(report.read_text(encoding="utf-8-sig")) if report.is_file() else {}
    gcode = b""
    if process.returncode==0 and result.get("return_code")==0:
        preview = dest/"preview.3mf"
        _require(preview.is_file(), "Missing CLI preview.3mf")
        with ZipFile(preview) as z:
            member = f"Metadata/plate_{number}.gcode"
            _require(member in z.namelist() and 0<z.getinfo(member).file_size<=32*1024**2,
                     "Missing or oversize G-code for requested plate")
            gcode = z.read(member)
        separate = dest/f"plate_{number}.gcode"
        if separate.exists():
            _require(separate.read_bytes()==gcode,"CLI preview and standalone G-code differ")
    return _evidence(number,process.returncode,result,expected,gcode),gcode


def slice_plates(project: Path, out: Path, exe: Path) -> dict:
    """Run both CLI requests serially and publish results only after both succeed."""
    project, out, exe = Path(project).resolve(),Path(out).resolve(),Path(exe).resolve()
    _require(exe.is_file() and exe.name.lower() in ("bambu-studio.exe","bambu-studio","bambustudio"),
             "Expected the local Bambu Studio executable")
    _require(project.is_file() and project.suffix.lower()==".3mf" and project.stat().st_size<=16*1024**2,
             "Only the small two-plate regression project is supported")
    names = ["plate_1.gcode","plate_2.gcode","cli.json"]
    for name in names:
        if (out/name).exists():
            raise FileExistsError(out/name)
    payload = project.read_bytes()
    try:
        expected = _inspect(payload)
        out.mkdir(parents=True,exist_ok=True)
        summary = dict(return_code=0,project_sha256=sha256(payload).hexdigest(),plates={},warnings=[])
        files = {}
        with TemporaryDirectory(prefix="cli-",dir=out) as tmp:
            for number in PLATES:
                record, blob = _one(exe,payload,Path(tmp),number,expected)
                summary["plates"][str(number)] = record
                summary["warnings"].extend(f"第 {number} 盘 · {msg}" for msg in record["warnings"])
                files[record["gcode"]] = blob
    except BadZipFile as exc:
        raise ValueError("3MF 文件损坏。") from exc
    files["cli.json"] = json.dumps(summary,ensure_ascii=False,allow_nan=False,indent=2).encode()
    for name, data in files.items():
        with (out/name).open("xb") as stream:
            stream.write(data)
    return summary
