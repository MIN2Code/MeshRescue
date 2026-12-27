"""Synthetic in-process 3MF fixtures, no slicer or user project required."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np

import geometry
import project3mf as projects


MODEL = "3D/3dmodel.model"
EXTERNAL = "3D/Objects/part.model"
NS = 'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:p="urn:3mf-p"'
MESH = """<mesh><vertices>
  <vertex x="0" y="0" z="0"/>
  <vertex x="1" y="0" z="0"/>
  <vertex x="0" y="1" z="0"/>
  <vertex x="0" y="0" z="1"/>
</vertices><triangles>
  <triangle v1="0" v2="2" v3="1" paint_supports="AB" face_property="3"/>
  <triangle v1="0" v2="1" v3="3"/>
  <triangle v1="0" v2="3" v3="2"/>
  <triangle v1="1" v2="2" v3="3"/>
</triangles></mesh>"""
FACES = np.array([[0,2,1],[0,1,3],[0,3,2],[1,2,3]],dtype=np.int32)
BUILD = '<item objectid="9" transform="0 1 0 -1 0 0 0 0 1 40 60 7"/>'
COMPONENT = ('<component p:path="/3D/Objects/part.model" objectid="6" '
             'transform="2 0 0 0 3 0 0 0 1 2 -5 8"/>')
REL = ('<Relationships><Relationship Target="/3D/3dmodel.model" Type="urn:test/3dmodel" Id="r1"/>'
       '<Relationship Target="/Metadata/plate_1.png" Type="urn:test/thumbnail" Id="r2"/></Relationships>')


def standard(resources, items=BUILD, unit="millimeter"):
    return (f'<model unit="{unit}" {NS}><resources>{resources}</resources>'
            f'<build>{items}</build></model>')


def obj(oid=9, mesh=MESH):
    return f'<object id="{oid}" name="part_{oid}">{mesh}</object>'


def external(c=COMPONENT, count=4):
    main = standard(obj(9,"<components>"+c+"</components>")+obj(20),
                    BUILD+'<item objectid="20"/>')
    main = main.replace("<resources>",'<metadata name="Thumbnail_Middle">/Metadata/plate_1.png</metadata><resources>')
    settings = f"""<config>
      <object id="9">
        <metadata key="name" value="零件"/>
        <metadata key="extruder" value="2"/>
        <metadata face_count="{count}"/>
        <part id="6" subtype="normal_part">
          <metadata key="source_file" value="original.stl"/>
          <mesh_stat face_count="{count}" edges_fixed="0"/>
        </part>
      </object>
      <object id="20"><metadata key="name" value="第二件"/></object>
      <plate><metadata key="plater_id" value="1"/>
        <metadata key="thumbnail_file" value="Metadata/plate_1.png"/>
        <model_instance><metadata key="object_id" value="9"/></model_instance>
      </plate>
      <plate><metadata key="plater_id" value="2"/>
        <model_instance><metadata key="object_id" value="20"/></model_instance>
      </plate>
      <assemble><assemble_item object_id="9" transform="original"/></assemble>
    </config>"""
    return {MODEL:main,EXTERNAL:standard(obj(6),""),
            projects.SETTINGS:settings,projects.PROCESS:'{"wall_generator":"classic","enable_support":"1"}',
            "_rels/.rels":REL,"Metadata/plate_1.png":"preview1","Metadata/plate_2.png":"preview2",
            "Metadata/plate_1.gcode":"old","Metadata/plate_1.gcode.md5":"old",
            "Metadata/plate_2.gcode":"preserve","Metadata/plate_1.json":"old",
            "Metadata/pick_1.png":"pick","Metadata/other.txt":"opaque"}


class Test3MF(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.src,self.dst,self.stl = (self.base/n for n in ("原始.3mf","输出.3mf","Rescued.stl"))

    def make(self,data):
        with ZipFile(self.src,"w",ZIP_DEFLATED) as z:
            for name,raw in data.items():
                z.writestr(name,raw)

    def item(self):
        return projects.inspect_project(self.src)["objects"][0]

    def save(self,v,f,report=None):
        geometry.save_stl(self.stl,v.astype(float),f)
        if report is not None:
            self.stl.with_name("report.json").write_text(json.dumps(report),encoding="utf-8")

    def test_multi_plate_rotate_scale_preserve_paint_and_assembly(self):
        data = external()
        self.make(data)
        original = self.src.read_bytes()
        document = projects.inspect_project(self.src)
        json.dumps(document,allow_nan=False)
        self.assertEqual(len(document["plates"]),2)
        item = document["objects"][0]
        self.assertTrue(item["editable"])
        self.assertEqual(item["name"],"零件")
        self.assertEqual(item["plate"],"1")
        self.assertEqual(item["build_translation_mm"],[40,60,7])
        v,f = projects.load_mesh(self.src,item)
        np.testing.assert_array_equal(f,FACES)
        np.testing.assert_allclose(v,[[5,2,8],[5,4,8],[2,2,8],[5,2,9]])
        v[3,2] += .125
        self.save(v,f)
        report = projects.export_project(self.src,{"9":self.stl},self.dst,wall_modes={"9":"arachne"})
        self.assertEqual(report["objects"]["9"]["moved"],1)
        self.assertEqual(self.src.read_bytes(),original)
        with ZipFile(self.dst) as z:
            self.assertIsNone(z.testzip())
            for name in ("Metadata/plate_1.png","Metadata/plate_1.gcode","Metadata/pick_1.png",
                         "Metadata/plate_1.gcode.md5","Metadata/plate_1.json"):
                self.assertNotIn(name,z.namelist())
            for name in ("Metadata/plate_2.png","Metadata/plate_2.gcode",projects.PROCESS,"Metadata/other.txt"):
                self.assertEqual(z.read(name), data[name].encode())
            self.assertIn(b'paint_supports="AB" face_property="3"',z.read(EXTERNAL))
            self.assertIn(b'transform="original"',z.read(projects.SETTINGS))
            self.assertIn(b'key="extruder" value="2"',z.read(projects.SETTINGS))
            self.assertNotIn(b"plate_1.png",z.read(projects.SETTINGS)+z.read(MODEL)+z.read("_rels/.rels"))
        reread = projects.inspect_project(self.dst)["objects"][0]
        self.assertEqual(reread["wall_generator"],"arachne")
        np.testing.assert_allclose(projects.load_mesh(self.dst,reread)[0],v)
        with self.assertRaises(FileExistsError):
            projects.export_project(self.src,{"9":self.stl},self.dst)

    def test_mirrored_inline_units_and_shared_member(self):
        resources = obj(9,'<components><component objectid="8" transform="-2 0 0 0 3 0 0 0 1 2 -5 8"/></components>')
        self.make({MODEL:standard(resources+obj(8)+obj(14),BUILD+'<item objectid="14"/>',"inch")})
        item = self.item()
        self.assertTrue(item["mirrored"])
        v,f = projects.load_mesh(self.src,item)
        np.testing.assert_allclose(v,np.array([[5,2,8],[5,0,8],[2,2,8],[5,2,9]])*25.4,atol=.00002)
        np.testing.assert_array_equal(f,FACES[:,::-1])
        v[2,1] += .1
        self.save(v,f)
        projects.export_project(self.src,{"9":self.stl},self.dst)
        doc = projects.inspect_project(self.dst)
        vv,ff = projects.load_mesh(self.dst,doc["objects"][0])
        np.testing.assert_allclose(vv,v,atol=.00002)
        np.testing.assert_array_equal(ff,f)
        with ZipFile(self.dst) as z:
            self.assertIn(obj(14).encode(), z.read(MODEL))

    def test_reordered_single_quoted_attributes_and_stream_chunks(self):
        mesh = MESH.replace('x="1" y="0" z="0"', "y='0' z='0' x='1'")
        mesh = mesh.replace('v1="0" v2="1" v3="3"', "v3='3' v1='0' v2='1'")
        self.make({MODEL:standard(obj(mesh=mesh))})
        with patch("project_mesh.BLOCK", 180):
            item = self.item()
            data = list(projects.iter_mesh(self.src,item,chunk_size=2))
            self.assertTrue(all(len(x)<=2 for k,x in data))
            v,f = projects.load_mesh(self.src,item)
            np.testing.assert_array_equal(f,FACES)
            v[1,1] += .12
            self.save(v,f)
            projects.export_project(self.src,{"9":self.stl},self.dst)
            vv,ff = projects.load_mesh(self.dst,projects.inspect_project(self.dst)["objects"][0])
            np.testing.assert_array_equal(v,vv)
            np.testing.assert_array_equal(f,ff)

    def test_shared_instances_and_shared_child(self):
        self.make({MODEL:standard(obj(),BUILD+BUILD)})
        items = projects.inspect_project(self.src)["objects"]
        self.assertEqual(len({i["id"] for i in items}),2)
        self.assertFalse(any(i["editable"] for i in items))
        inner = '<components><component objectid="5"/></components>'
        self.make({MODEL:standard(obj(9,inner)+obj(10,inner)+obj(5),BUILD+'<item objectid="10"/>')})
        self.assertFalse(any(i["editable"] for i in projects.inspect_project(self.src)["objects"]))

    def test_read_only_composite_and_cut_and_oversize(self):
        for data in [external(COMPONENT*2), external(count=2_500_001),
                     {**external(),projects.CUT:'<objects><object id="1"><cut_id id="17"/></object></objects>'}]:
            self.make(data)
            item=self.item()
            self.assertFalse(item["editable"])
            self.assertTrue(item["reason"])
            with self.assertRaises(ValueError):
                projects.export_project(self.src,{"9":self.stl},self.dst)

    def test_topology_transfer_and_tag_rejection(self):
        self.make(external())
        v,f = projects.load_mesh(self.src,self.item())
        self.save(v,f[1:],{"topology":{"removed_indices":[0]}})
        with self.assertRaisesRegex(ValueError,"笔刷"):
            projects.export_project(self.src,{"9":self.stl},self.dst)
        self.assertFalse(self.dst.exists())
        self.save(v,f[[0,2,3,1]],{"topology":{"removed_indices":[1],"added_faces":1}})
        projects.export_project(self.src,{"9":self.stl},self.dst)
        loaded=projects.inspect_project(self.dst)["objects"][0]
        np.testing.assert_array_equal(projects.load_mesh(self.dst,loaded)[1],f[[0,2,3,1]])

    def test_rejects_wrong_object_or_pose(self):
        self.make(external())
        v,f = projects.load_mesh(self.src,self.item())
        self.save(v+[40.,60.,7.],f)
        with self.assertRaisesRegex(ValueError,"原姿态"):
            projects.export_project(self.src,{"9":self.stl},self.dst)
        self.assertFalse(self.dst.exists())

    def test_mode_only_preserves_unrelated_cached_plate_and_existing_mode_slot(self):
        data = external()
        data[projects.SETTINGS] = data[projects.SETTINGS].replace(
            '<metadata key="extruder" value="2"/>',
            '<metadata key="extruder" value="2"/><metadata key="wall_generator" value="classic"/>')
        data["Metadata/slice_info.config"] = (
            '<config><header/><plate><metadata key="index" value="1"/></plate>'
            '<plate><metadata key="index" value="2"/></plate></config>')
        self.make(data)
        projects.export_project(self.src,{},self.dst,wall_modes={"9":"arachne"})
        with ZipFile(self.dst) as z:
            self.assertEqual(z.read(projects.SETTINGS).count(b'key="wall_generator"'),1)
            self.assertIn(b'key="wall_generator" value="arachne"',z.read(projects.SETTINGS))
            self.assertEqual(z.read(EXTERNAL),data[EXTERNAL].encode())
            self.assertEqual(z.read("Metadata/slice_info.config"),
                             b'<config><header/><plate><metadata key="index" value="2"/></plate></config>')

    def test_namespace_prefix_and_compact_inline_body(self):
        import re
        mesh = re.sub(r'<(/?)(\w+)',r'<\1m:\2',MESH).replace('\n','')
        doc = standard(obj(mesh=mesh)).replace('<model ', '<model xmlns:m="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" ')
        self.make({MODEL:doc})
        v,f = projects.load_mesh(self.src,self.item())
        v[2,1] -= .03
        self.save(v,f)
        projects.export_project(self.src,{"9":self.stl},self.dst)
        item = projects.inspect_project(self.dst)["objects"][0]
        vv,ff = projects.load_mesh(self.dst,item)
        np.testing.assert_array_equal(vv,v)
        np.testing.assert_array_equal(ff,f)

    def test_unsafe_external_xml_is_rejected_even_with_mesh_stat(self):
        data = external()
        data[EXTERNAL] = '<!DOCTYPE x [<!ENTITY e "test">]>'+data[EXTERNAL]
        self.make(data)
        with self.assertRaises(ValueError):
            projects.inspect_project(self.src)

    def test_pathed_relation_to_second_model_and_topology_cleanup(self):
        data = external()
        data[EXTERNAL] = data[EXTERNAL].replace(
            '<triangle v1="0" v2="1" v3="3"/>',
            '<triangle v1="0" v2="0" v3="0"/><triangle v1="0" v2="1" v3="3"/>')
        data[projects.SETTINGS] = data[projects.SETTINGS].replace('face_count="4"','face_count="5"')
        self.make(data)
        v,f = projects.load_mesh(self.src,self.item())
        self.save(v,np.delete(f,[1],axis=0),{"removed_degenerate_faces":1,"output_faces":4})
        projects.export_project(self.src,{"9":self.stl},self.dst)
        item = projects.inspect_project(self.dst)["objects"][0]
        self.assertEqual(item["faces"],4)
        with ZipFile(self.dst) as z:
            self.assertEqual(z.read(projects.SETTINGS).count(b'face_count="4"'),2)
            self.assertEqual(z.read(EXTERNAL).count(b'paint_supports="AB"'),1)
        np.testing.assert_array_equal(projects.load_mesh(self.dst,item)[1],FACES)

    def test_rejects_traversal_external_entities_and_cycles(self):
        for data in ({"../a":"bad"}, {"a/%2e%2e/b":"bad"}, {"3D/3DMODEL.MODEL":"bad"},
                     {"_rels/.rels":REL.replace("/Metadata/plate_1.png","https://example.org/a")},
                     {MODEL:'<!DOCTYPE x [<!ENTITY e "x">]>'+standard(obj())},
                     {MODEL:standard(obj(mesh='<components><component objectid="9"/></components>'))}):
            self.make({MODEL:standard(obj()),**data})
            with self.assertRaises(ValueError):
                projects.inspect_project(self.src)


if __name__=="__main__":
    unittest.main()
