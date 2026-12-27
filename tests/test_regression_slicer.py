"""Mock the CLI boundary. The real CLI is exercised by the regression runner."""
import copy
from io import BytesIO
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZIP_DEFLATED

from regression import slicer


class SlicerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payload = slicer.FIXTURE.read_bytes()
        cls.expected = slicer._inspect(cls.payload)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.exe = self.base/"bambu-studio.exe"
        self.exe.touch()
        self.out = self.base/"out"
        self.calls = []

    def alter(self, edit):
        out = BytesIO()
        with ZipFile(BytesIO(self.payload)) as a,ZipFile(out,"w",ZIP_DEFLATED) as b:
            for name in a.namelist():
                b.writestr(name, edit(name,a.read(name)))
        return out.getvalue()

    def sample(self,n):
        records = [dict(name=name,triangle_count=self.expected[key]["faces"],
                        bbox=dict(zip(("x","y","z","width","depth","height"),self.expected[key]["bounds"])))
                   for key,name in slicer.PLATES[n].items()]
        result = dict(return_code=0,plate_index=n,layer_height=.08,wall_loops=2,
                      sliced_plates=[dict(id=n, objects=records, filaments=[dict(total_used_g=2.)],
                                          triangle_count=sum(r["triangle_count"] for r in records),
                                          total_predication=6.,warning_message="test warning" if n==2 else "")])
        lines = ["; BambuStudio test", "; total layer number: 1"]
        lines += [f"; {k} = {v}" for k,v in slicer.SETTINGS.items()]
        lines += ["; post_process = ", "; FEATURE: Custom", "; CHANGE_LAYER", "; Z_HEIGHT: 0.2"]
        lines += [f"; OBJECT_ID: {100+i}" for i in slicer.PLATES[n]]
        lines += ["; FEATURE: Outer wall","G1 X0 Y1 E.02","; EXECUTABLE_BLOCK_END"]
        return result,"\n".join(lines).encode()

    def cli(self,cmd,**opts):
        value = lambda flag: cmd[cmd.index(flag)+1]
        n = int(value("--slice"))
        self.assertEqual(value("--arrange"),"0")
        self.assertEqual(value("--orient"),"0")
        self.assertEqual(Path(cmd[0]),self.exe.resolve())
        self.assertFalse(opts.get("shell"))
        datadir = Path(value("--datadir"))
        dest = Path(value("--outputdir"))
        self.assertEqual(str(datadir),opts["env"]["TMP"])
        self.assertEqual(datadir.parent,opts["cwd"])
        self.assertEqual(dest.parent,opts["cwd"])
        self.assertEqual(Path(cmd[-1]).read_bytes(),self.payload)
        self.assertNotIn(datadir,self.calls)
        self.assertFalse(list(dest.iterdir()))
        self.calls.append(datadir)
        result,gcode = self.sample(n)
        (dest/"result.json").write_text(json.dumps(result),encoding="utf-8")
        with ZipFile(dest/"preview.3mf","w") as z:
            z.writestr(f"Metadata/plate_{n}.gcode",gcode)
        return SimpleNamespace(returncode=0)

    def test_isolated_and_warning_preserved(self):
        with patch.object(slicer.subprocess,"run",side_effect=self.cli):
            result = slicer.slice_plates(slicer.FIXTURE,self.out,self.exe)
        self.assertEqual(len(self.calls),2)
        self.assertFalse(any(p.exists() for p in self.calls))
        self.assertEqual({p.name for p in self.out.iterdir()},{"plate_1.gcode","plate_2.gcode","cli.json"})
        self.assertEqual(json.loads((self.out/"cli.json").read_text(encoding="utf-8")),result)
        self.assertEqual(result["plates"]["2"]["warnings"],["test warning"])
        self.assertIn("test warning",result["warnings"][0])
        self.assertEqual(slicer.FIXTURE.read_bytes(),self.payload)
        with self.assertRaises(FileExistsError):
            slicer.slice_plates(slicer.FIXTURE,self.out,self.exe)

    def test_second_failure_leaves_no_mixed_pair(self):
        def fail_second(cmd,**opts):
            if self.calls:
                return SimpleNamespace(returncode=5)
            return self.cli(cmd,**opts)
        with patch.object(slicer.subprocess,"run",side_effect=fail_second), self.assertRaises(RuntimeError):
            slicer.slice_plates(slicer.FIXTURE,self.out,self.exe)
        self.assertEqual(list(self.out.iterdir()),[])

    def test_wrong_placement_object_inventory_or_material_rejected(self):
        source,gcode = self.sample(1)
        for edit in ("plate","count","bounds","filament","time","objects"):
            audit = copy.deepcopy(source)
            plate = audit["sliced_plates"][0]
            if edit=="plate":
                plate["id"]=2
            elif edit=="count":
                plate["objects"][0]["triangle_count"]-=1
            elif edit=="bounds":
                plate["objects"][0]["bbox"]["x"]+=.1
            elif edit=="filament":
                plate["filaments"]=[]
            elif edit=="time":
                plate["total_predication"]=0
            elif edit=="objects":
                plate["objects"].pop()
            with self.subTest(edit=edit),self.assertRaises(ValueError):
                slicer._evidence(1,0,audit,self.expected,gcode)

    def test_gcode_mode_labels_and_truncation(self):
        result,gcode = self.sample(1)
        for bad in (gcode.replace(b"classic",b"arachne"),gcode.replace(b"102",b"108"),
                    gcode.replace(b"END",b""),gcode.replace(b"enable_support = 0",b"enable_support = 1")):
            with self.assertRaises(ValueError):
                slicer._evidence(1,0,result,self.expected,bad)

    def test_different_mesh_size_is_allowed_with_matching_stats(self):
        name = "3D/Objects/object_1.model"
        count = self.expected[2]["faces"]
        def adjust(key,raw):
            if key==name:
                return raw.replace(b"</triangles>",b'<triangle v1="0" v2="1" v3="2"/></triangles>')
            if key==slicer.OBJECTS:
                return raw.replace(f'face_count="{count}"'.encode(), f'face_count="{count+1}"'.encode())
            return raw
        edited = slicer._inspect(self.alter(adjust))
        self.assertEqual(edited[2]["faces"],count+1)

    def test_no_external_postprocess_or_alternate_controls(self):
        case = self.base/"case.3mf"
        for entry in (slicer.PROFILE, slicer.OBJECTS, "3D/3dmodel.model","3D/Objects/object_1.model"):
            def change(name,raw):
                if name!=entry:
                    return raw
                if name==slicer.PROFILE:
                    cfg=json.loads(raw)
                    cfg["post_process"]=["not-to-be-run"]
                    return json.dumps(cfg).encode()
                return raw.replace(b"</model>",b'<metadata name="post_process">invalid</metadata></model>').replace(
                    b"</config>",b'<metadata key="post_process" value="invalid"/></config>')
            case.write_bytes(self.alter(change))
            with patch.object(slicer.subprocess,"run") as cli,self.assertRaises(ValueError):
                slicer.slice_plates(case,self.out,self.exe)
            cli.assert_not_called()


if __name__=="__main__":
    unittest.main()
