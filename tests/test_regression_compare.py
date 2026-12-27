import copy
import json
import unittest

from regression.compare import compare


def sample():
    """Small in-memory fixture with the same fields as ThinWalls/verify.py."""
    settings = dict(nozzle_diameter='0.4',first_layer_print_height='0.2',layer_height='0.08',
                    initial_layer_print_height='0.2',line_width='0.42',enable_support='0',
                    print_sequence='by layer',wall_generator='classic')
    objects = {}
    probes = []
    for oid,name,plate in [('2','Step',1),('6','Control',1),('8','Pair',2),('10','Tip',2)]:
        objects[oid] = dict(name=name,plate=plate,faces=20,probes={},
                            geometry_unchanged=name=='Control',xml_unchanged=name=='Control')
    objects['2']['step_widths_mm'] = {'0.12':{},'0.42':{}}
    objects['10']['after_highest_covered_probe_mm'] = 10.32

    def add(oid, kind, x, width, before, after, z=6.):
        q = dict(id=oid,kind=kind,xyz=[x,0,z],direction=[0,1,0],width=width,original_width_mm=width,
                 before=dict(covered=before,layer=5),after=dict(covered=after,layer=5),
                 repaired_solid=kind!='gap',repaired_width_mm=.2 if kind=='gap' else width)
        if kind=='gap':
            q['before']['three_hits'] = False
            q['after']['three_hits'] = False
        probes.append(q)
        objects[oid]['probes'].setdefault(kind,{'count':0})['count'] += 1

    add('2','wall',1,.12,False,True)
    add('2','wall',2,.12,False,False)
    add('2','wall',3,.42,True,True)
    add('6','control',1,1.2,True,True)
    add('8','gap',1,.32,False,False)
    add('8','gap',2,.32,False,False)
    add('8','wall',3,.24,False,True)
    add('10','wall',1,.3,True,True,9.52)
    add('10','wall',1,.2,False,True,10.32)
    return dict(original_sha256='a'*64,manifest_sha256='b'*64,repaired_sha256='c'*64,objects=objects,
                method='fixed design points',measurements=probes,
                gcode={f'{p}_{phase}':dict(settings=settings.copy(),layers=10,sha256='d'*64)
                       for p in (1,2) for phase in ('before','after')})


def metric(report, name, key):
    return next(m for row in report['rows'] if row['name']==name for m in row['metrics'] if m['key']==key)


class CompareTests(unittest.TestCase):
    def setUp(self):
        self.old = sample()
        self.new = copy.deepcopy(self.old)
        self.points = self.new['measurements']

    def result(self, expected):
        result = compare(self.old,self.new)
        self.assertEqual(result['status'],expected,result['reasons'])
        self.assertEqual(bool(result['reasons']), expected!='pass')
        json.dumps(result, allow_nan=False)
        return result

    def test_order_independent_and_no_mutation(self):
        self.points.reverse()
        self.new['gcode']['1_before']['sha256'] = 'e'*64
        self.new['gcode']['2_after']['layers'] += 1
        prior = copy.deepcopy(self.new)
        result = self.result('pass')
        self.assertEqual(result['details'],[])
        self.assertEqual(result['totals']['wall'],dict(count=6,before=2,previous=5,current=5,delta=0,gained=0,lost=0))
        self.assertEqual(self.new,prior)

    def test_recovered_point_is_improvement(self):
        self.points[1]['after']['covered'] = True
        result = self.result('pass')
        self.assertEqual(result['totals']['wall']['gained'],1)
        self.assertEqual(metric(result,'Step','step_0.12')['delta'],1)

    def test_reappearing_walls_do_not_lose_to_an_empty_gap(self):
        self.old['measurements'][6]['after']['covered']=False
        for q in self.old['measurements'][4:6]:
            q['repaired_width_mm']=.32
        result=self.result('pass')
        self.assertAlmostEqual(metric(result,'Pair','gap_min_width')['delta'],-.12)
        # A real closure is still an error even when both walls were missing.
        self.new['measurements'][4]['after']['covered']=True
        self.result('regression')

    def test_equal_count_swap_within_one_step_is_regression(self):
        self.points[0]['after']['covered'] = False
        self.points[1]['after']['covered'] = True
        result = self.result('regression')
        self.assertEqual(result['totals']['wall']['delta'],0)
        self.assertEqual(result['totals']['wall']['lost'],1)
        self.assertEqual(metric(result,'Step','step_0.12')['status'],'regression')
        self.assertEqual([d['xyz'] for d in result['details'] if d['status']=='regression'], [[1,0,6.]])

    def test_new_control_hole_and_control_changes(self):
        self.points[3]['after']['covered'] = False
        result = self.result('regression')
        self.assertEqual(result['totals']['control']['lost'],1)
        self.points[3]['after']['covered'] = True
        for flag in ('xml_unchanged','geometry_unchanged'):
            self.new['objects']['6'][flag] = False
            self.assertEqual(metric(self.result('regression'),'Control',flag)['current'],0)
            self.new['objects']['6'][flag] = True
        self.points[3]['repaired_solid'] = False
        self.result('regression')

    def test_gap_centerline_and_three_point_closure(self):
        self.points[4]['after']['covered'] = True
        self.assertEqual(self.result('regression')['totals']['gap']['gained'],1)
        self.old['measurements'][4]['after']['covered'] = True
        self.points[4]['after']['three_hits'] = True
        self.assertEqual(metric(self.result('regression'),'Pair','gap_three_hits')['current'],1)

    def test_solid_fill_is_distinct_from_extrusion(self):
        self.points[4]['repaired_solid'] = True
        result = self.result('regression')
        self.assertEqual(result['totals']['gap']['current'],0)
        self.assertEqual(metric(result,'Pair','gap_solid')['delta'],1)
        self.old['measurements'][5]['repaired_solid'] = True
        self.assertEqual(metric(self.result('regression'),'Pair','gap_solid')['delta'],0)

    def test_gap_shrink_threshold(self):
        self.points[4]['repaired_width_mm'] = .199
        self.result('pass')
        self.points[4]['repaired_width_mm'] = .19899
        row = metric(self.result('regression'),'Pair','gap_min_width')
        self.assertEqual(row['delta'],-.00101)
        self.assertEqual(row['unit'],'mm')

    def test_tip_height_regression_uses_design_z(self):
        self.points[8]['after']['covered'] = False
        row = metric(self.result('regression'),'Tip','tip_height')
        self.assertEqual((row['baseline'],row['current'],row['delta']),(10.32,9.52,-.8))
        self.points[7]['after']['covered'] = False
        self.assertIsNone(metric(self.result('regression'),'Tip','tip_height')['current'])

    def test_changed_original_coverage_even_with_equal_count(self):
        self.points[0]['before']['covered'] = True
        self.points[2]['before']['covered'] = False
        result = self.result('incompatible')
        self.assertEqual(len(result['details']),2)
        self.assertEqual(result['totals'],{})

    def test_parameter_drift(self):
        for phase in ('before','after'):
            cfg = self.new['gcode']['2_'+phase]['settings']
            for field in ('wall_generator','nozzle_diameter','line_width','layer_height','enable_support'):
                old = cfg[field]
                cfg[field] = 'different'
                self.result('incompatible')
                cfg[field] = old
        self.new['gcode']['1_before']['layers'] += 1
        self.result('incompatible')

    def test_incompatible_manifest_source_or_probes(self):
        for key in ('manifest_sha256','original_sha256','method'):
            self.new[key] = 'changed'
            self.result('incompatible')
            self.new[key] = self.old[key]
        for key, value in [('direction',[1,0,0]),('xyz',[3.1,2.,6.]),('width',.25),('width',float('nan'))]:
            self.points[0][key] = value
            self.result('incompatible')
            self.points[0][key] = self.old['measurements'][0][key]
        self.points[0] = self.points[1]
        self.result('incompatible')
        self.points.pop()
        self.result('incompatible')

    def test_incomplete_or_corrupted_measurements(self):
        del self.points[-1]['after']
        self.result('incompatible')
        self.new = {}
        self.result('incompatible')


if __name__ == '__main__':
    unittest.main()
