"""Generate a fully synthetic two-plate wall-loss benchmark.

Geometry is in millimetres with local z=0 at the center of each base.
No slicer, network access or printer is required to rebuild the geometry.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import uuid
from xml.etree import ElementTree as ET
from xml.sax.saxutils import quoteattr
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

import numpy as np


HERE = Path(__file__).resolve().parent
PITCH = 307.2
STEP = (.12, .18, .24, .30, .36, .42, .50, .70)
STATIONS = (2.32, 4.16, 6.08, 8.16, 9.68)
PLATES = {1:"阶梯、薄楔与对照", 2:"双片间隙与锥形尖端"}
ITEMS = [(2,1,"Step",128,88), (4,1,"Wedge",128,128), (6,1,"Control",128,168),
         (8,2,"Pair",128,110), (10,2,"Tip",128,146)]
IDENTITY = "1 0 0 0 1 0 0 0 1"
XML = '<?xml version="1.0" encoding="UTF-8"?>\n'
MODEL = (XML + '<model unit="millimeter" xml:lang="en-US" '
         'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
         'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" '
         'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" '
         'requiredextensions="p">\n<metadata name="BambuStudio:3mfVersion">1</metadata>\n')


class Mesh:
    def __init__(self):
        self.vertex = {}
        self.faces = []

    def triangle(self, a, b, c):
        ids = []
        for p in (a,b,c):
            key = tuple(round(float(val),8) for val in p)
            ids.append(self.vertex.setdefault(key,len(self.vertex)))
        self.faces.append(ids)

    def cap(self, loop, z, up=True):
        points = [(*xy,z) for xy in loop]
        center = tuple(np.mean(points, axis=0))
        for a,b in zip(points,points[1:]+points[:1]):
            self.triangle(center,a,b) if up else self.triangle(center,b,a)

    def strip(self, a, b, z0=1., z1=11., divisions=40):
        levels = np.linspace(z0,z1,divisions+1)
        for lo,hi in zip(levels,levels[1:]):
            self.triangle((*a,lo),(*b,lo),(*b,hi))
            self.triangle((*a,lo),(*b,hi),(*a,hi))

    def platform(self, outline):
        self.cap(outline,0,False)
        for a,b in zip(outline,outline[1:]+outline[:1]):
            self.strip(a,b,0.,1.,4)

    def validate(self, volume):
        vertices = np.asarray(list(self.vertex))
        faces = np.array(self.faces,dtype=np.int32)
        oriented = np.vstack([faces[:,[0,1]],faces[:,[1,2]],faces[:,[2,0]]])
        edges,rev,count = np.unique(np.sort(oriented,axis=1),axis=0,return_inverse=True,return_counts=True)
        assert (count==2).all() and len(vertices)-len(edges)+len(faces)==2
        assert not np.bincount(rev.ravel(),np.sign(oriented[:,1]-oriented[:,0])).any()
        p = vertices[faces]
        normals = np.cross(p[:,1]-p[:,0],p[:,2]-p[:,0])
        assert np.linalg.norm(normals,axis=1).min()>1.e-10
        measured = np.einsum("ij,ij->",p[:,0],normals)/6
        assert np.isclose(measured,volume,rtol=1.e-7), (measured,volume)
        return dict(vertices=len(vertices),faces=len(faces),closed=True,
                    volume_mm3=round(float(measured),6),bounds=[vertices.min(0).tolist(),vertices.max(0).tolist()])


def bands(name,x,segment):
    if name=="Pair":
        return [(-.40,-.16),(.16,.40)]
    t = (STEP[min(7, int((segment+16)//4))] if name=="Step"
         else .40-.02*x if name=="Wedge" else 1.20)
    return [(-t/2,t/2)]


def wall(name):
    """Triangulate the boundary of the union, including vertical step transitions."""
    m = Mesh()
    L = 16 if name in ("Step","Wedge") else 12
    xs = [-L-2] + list(np.linspace(-L,L,8*L+1)) + [L+2]
    m.platform([(x,-3) for x in xs]+[(x,3) for x in reversed(xs)])
    intervals = []
    cuts = [set((-3.,3.)) for _ in xs]
    for i,(a,b) in enumerate(zip(xs,xs[1:])):
        mid = .5*(a+b)
        left,right = [bands(name,x,mid) if abs(mid)<L else [] for x in (a,b)]
        intervals.append((left,right))
        for k,rows in ((i,left),(i+1,right)):
            for lo,hi in rows:
                cuts[k].update((lo,hi))
        for (l1,l2),(r1,r2) in zip(left,right):
            m.strip((a,l1),(b,r1))
            m.strip((b,r2),(a,l2))
    cuts = [sorted(row) for row in cuts]
    for i,(left,right) in enumerate(intervals):
        x,y = xs[i:i+2]
        a,b = [[-3]+[p for row in rows for p in row]+[3] for rows in (left,right)]
        for j in range(len(a)-1):
            loop = ([(y,t) for t in cuts[i+1] if b[j]<=t<=b[j+1]] +
                    [(x,t) for t in reversed(cuts[i]) if a[j]<=t<=a[j+1]])
            m.cap(loop,11 if j%2 else 1)
    for i in range(1,len(xs)-1):
        for lo,hi in zip(cuts[i],cuts[i][1:]):
            def inside(rows):
                return any(a<(lo+hi)/2<b for a,b in rows)
            left = inside(intervals[i-1][1])
            right = inside(intervals[i][0])
            if left != right:
                a,b = (xs[i],lo),(xs[i],hi)
                m.strip(a,b) if left else m.strip(b,a)
    solid_area = dict(Step=4*sum(STEP),Wedge=32*.40,Pair=24*.48,Control=24*1.2)[name]
    return m,m.validate(6*(2*L+4)+solid_area*10)


def tip():
    m = Mesh()
    n = 32
    phi = (np.arange(n)+.5)*2*np.pi/n
    unit = np.column_stack((np.cos(phi),np.sin(phi)))
    m.platform((unit*4).tolist())
    rings = [(4.,1.)] + [(1.45-(z-1)*.142,z) for z in np.linspace(1.,11.,51)]
    for (r,z),(q,h) in zip(rings,rings[1:]):
        for i in range(n):
            a,b = (*unit[i-1]*r,z),(*unit[i]*r,z)
            c,d = (*unit[i]*q,h),(*unit[i-1]*q,h)
            m.triangle(a,b,c)
            m.triangle(a,c,d)
    m.cap((unit*.03).tolist(),11.)
    k = .5*n*math.sin(2*math.pi/n)
    return m,m.validate(k*(16+10/3*(1.45**2+.03*1.45+.03**2)))


def probes(name, cx, cy):
    def point(x,y,z,width,kind="wall"):
        return dict(kind=kind,xyz=[round(cx+x,6),round(cy+y,6),round(z,6)],
                    direction=[0,1,0],width=round(width,9))
    if name=="Tip":
        return [point(0,0,z,2*(1.45-.142*(z-1))*math.cos(math.pi/32))
                for z in (8.4+.08*i for i in range(33))]
    result = []
    for z in STATIONS:
        if name=="Step":
            for i,width in enumerate(STEP):
                result.extend(point(-14+4*i+dx,0,z,width) for dx in (-1.2,-.4,.4,1.2))
        elif name=="Wedge":
            for i in range(80):
                x = -15.8+.4*i
                result.append(point(x,0,z,.40-.02*x))
        else:
            for i in range(60):
                x = -11.8+.4*i
                if name=="Control":
                    result.append(point(x,0,z,1.2,"control"))
                else:
                    result.extend((point(x,-.28,z,.24),point(x,.28,z,.24),point(x,0,z,.32,"gap")))
    return result


def uid(value):
    return str(uuid.uuid5(uuid.NAMESPACE_URL,"MeshRescue/ThinWalls/"+str(value)))


def metadata(**values):
    return "".join(f'<metadata key="{k}" value={quoteattr(str(v))}/>\n' for k,v in values.items())


def rels(paths):
    return (XML+'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'+
            "".join(f'<Relationship Target="/{p}" Id="rel-{i}" '
                    'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
                    for i,p in enumerate(paths,1))+'</Relationships>')


def profile():
    p = json.loads((HERE.parents[1]/"P2S.json").read_text(encoding="utf-8-sig"))
    changes = dict(wall_generator="classic",detect_thin_wall="0",enable_support="0",raft_layers="0",
                   enable_prime_tower="0",brim_type="no_brim",skirt_loops="0",post_process=[],
                   layer_height="0.08",initial_layer_print_height="0.2",print_sequence="by layer")
    p.update(changes)
    track = p["different_settings_to_system"]
    track[0] = ";".join(sorted(set(track[0].split(";"))-{""}|set(changes)))
    for k in ("wipe_tower_x","wipe_tower_y"):
        p[k] = p[k][:1]*len(PLATES)
    assert p["printer_model"]=="Bambu Lab P2S" and p["nozzle_diameter"]==["0.4"]
    return p


def build(folder):
    folder = Path(folder)
    folder.mkdir(exist_ok=True,parents=True)
    path = folder/"ThinWalls.3mf"
    cfg = profile()
    report = dict(unit="mm",nozzle=.4,first_layer=.20,layer_height=.08,wall_generator="classic",
                  plate_origins={"1":[0,0,0],"2":[PITCH,0,0]},base_z=[0,1],feature_z=[1,11],
                  probe_frame="plate-local, width along direction",objects=[])
    resources,items,configs,assembly,meshes = [],[],[],[],{}
    for oid,plate,name,x,y in ITEMS:
        shape,data = tip() if name=="Tip" else wall(name)
        report["objects"].append(dict(id=str(oid),object_id=str(oid),plate=plate,name=name,
            center=[x,y,0],probes=probes(name,x,y),**data))
        part = oid-1
        entry = f"3D/Objects/object_{part}.model"
        vertices = "".join(f'    <vertex x="{a:.10g}" y="{b:.10g}" z="{c:.10g}"/>\n'
                           for a,b,c in shape.vertex)
        faces = "".join(f'    <triangle v1="{a}" v2="{b}" v3="{c}"/>\n' for a,b,c in shape.faces)
        meshes[entry] = (MODEL+f'<resources><object id="{part}" type="model" p:UUID="{uid(part)}">'
                         '<mesh><vertices>\n'+vertices+'</vertices><triangles>\n'+faces+
                         '</triangles></mesh></object></resources></model>')
        transform = IDENTITY+f" {x+(plate-1)*PITCH:g} {y} 0"
        resources.append(f'<object id="{oid}" type="model" p:UUID="{uid(oid)}"><components>'
                         f'<component p:path="/{entry}" objectid="{part}" p:UUID="{uid(name)}" '
                         f'transform="{IDENTITY} 0 0 0"/></components></object>\n')
        items.append(f'<item objectid="{oid}" p:UUID="{uid("item"+name)}" transform="{transform}" printable="1"/>\n')
        assembly.append(f'<assemble_item object_id="{oid}" instance_id="0" transform="{transform}" offset="0 0 0"/>\n')
        configs.append(f'<object id="{oid}">\n'+metadata(name=name,extruder=1)+
                       f'<metadata face_count="{len(shape.faces)}"/>\n<part id="{part}" subtype="normal_part">\n'+
                       metadata(name=name,matrix="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1")+
                       f'<mesh_stat face_count="{len(shape.faces)}"/></part></object>\n')
    for plate,name in PLATES.items():
        configs.append("<plate>\n"+metadata(plater_id=plate,plater_name=name,locked="false",
            filament_map_mode="Auto For Flush",filament_maps=1,filament_volume_maps=0))
        for oid,p,*_ in ITEMS:
            if p==plate:
                configs.append("<model_instance>"+metadata(object_id=oid,instance_id=0,
                                identify_id=100+oid)+"</model_instance>\n")
        configs.append("</plate>\n")
    master = (MODEL+'<metadata name="Application">BambuStudio-02.09.02.65</metadata><resources>'+
              "".join(resources)+f'</resources><build p:UUID="{uid("build")}">'+
              "".join(items)+"</build></model>")
    settings = XML+"<config>"+"".join(configs)+"<assemble>"+"".join(assembly)+"</assemble></config>"
    types = (XML+'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
             '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
             '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
             '<Default Extension="config" ContentType="application/octet-stream"/></Types>')
    entries = {"[Content_Types].xml":types,"_rels/.rels":rels(["3D/3dmodel.model"]),
               "3D/3dmodel.model":master,"3D/_rels/3dmodel.model.rels":rels(meshes),
               "Metadata/project_settings.config":json.dumps(cfg,ensure_ascii=False,indent=2),
               "Metadata/model_settings.config":settings, **meshes}
    with ZipFile(path,"x") as z:
        for filename,text in entries.items():
            if filename!="Metadata/project_settings.config":
                ET.fromstring(text)
            z.writestr(ZipInfo(filename,(2026,12,27,0,0,0)),text.encode(),compress_type=ZIP_DEFLATED,compresslevel=6)
    with ZipFile(path) as z:
        assert z.testzip() is None
    report["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    with (folder/"manifest.json").open("x",encoding="utf-8") as f:
        json.dump(report,f,ensure_ascii=False,indent=2)
    return path


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output",type=Path,default=HERE)
    print(build(cli.parse_args().output))
