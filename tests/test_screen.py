from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from screen import SKIP, choose, kind, pool, shortlist


class ScreenTest(unittest.TestCase):
    def test_prefers_unmodified_geometry(self):
        for name in ('Si_presupp_stl', 'PreSupported', 'presupp', 'Supported', 'Remielle', 'hollow'):
            self.assertTrue(SKIP.search(name), name)
        for name in ('Tachyon_Unsupported_Saltsculpt', 'Si_no_supp', '178mm_split'):
            self.assertFalse(SKIP.search(name), name)

    def test_categories(self):
        for name, cat in [('Blade.stl', 'weapon'), ('_Bangs.stl', 'hair'),
                          ('Wing_L4.stl', 'wing'), ('DressFront.stl', 'skirt'),
                          ('Chest_Bowtie.stl', None), ('base.stl', None)]:
            self.assertEqual(kind(name), cat)

    def test_geometry_ranking_balances_works_and_categories(self):
        rows = [dict(work=w, category=c, risk_score=s) for w, c, s in
                [('a', 'wing', 2), ('b', 'wing', 5), ('b', 'hair', 4),
                 ('c', 'hair', 3), ('d', 'weapon', 1), ('z', 'skirt', 0)]]
        self.assertEqual([r['work'] for r in choose(rows, 4)], ['b', 'c', 'd'])
        self.assertEqual(len(choose(rows, 2)), 2)
        self.assertEqual(choose([{'skip': 'invalid'}]), [])

    def test_pool_applies_filters_before_loading_mesh(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for sub in ('work/Si_presupp_stl', 'work/Si_no_supp', 'Remielle/STL'):
                path = root/sub/'Hair.stl'
                path.parent.mkdir(parents=True)
                with path.open('wb') as fp:
                    fp.truncate(84 + 5000*50)
            rows, count = pool(root)
            self.assertEqual(count, 1)
            self.assertIn('Si_no_supp', rows[0]['source'])

    def test_secondary_path_review(self):
        rows = [dict(id=str(i), source=path, verification=dict(missing=count))
                for i, (path, count) in enumerate([('Si_presupp_stl/dress.stl', 100),
                                                   ('Wing.stl', 10), ('Hair.stl', 0)])]
        data = shortlist(rows)
        self.assertEqual(data['included'], ['1'])
        self.assertEqual(set(data['excluded']), {'0', '2'})
