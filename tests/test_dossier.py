import csv
import io
from pathlib import Path
import tempfile
import unittest
from app import VisionServer
from dossier import build, coverage, event_csv, parse_scope, render
from store import Store, DEMO_ADDRESS as A, TOKEN, TREASURY, digest, sample_events


class Dossier(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/"test.sqlite")
    def packet(self, **params):
        return build(self.store,*parse_scope({k:[v] for k,v in params.items()}))
    def test_exact_and_scoped(self):
        p=self.packet()
        self.assertEqual(len(p['transactions']),6)
        self.assertEqual(p['peers'][TREASURY],3)
        self.assertEqual(len(p['days']),6)
        self.assertEqual(next(a for a in p['assets'] if a['asset']==TOKEN)['raw_net'],'28750000')
        self.assertEqual(next(a for a in p['assets'] if a['asset']=='native:ETH')['raw_net'],'1875000000000000000')
        self.assertEqual(self.packet(dataset="live")["events"],[])
        self.assertEqual(len(self.packet(start="1100001",end="1100001")["events"]),1)
        self.assertIn('Download evidence JSON',render(p))
    def test_directions_self_and_transaction(self):
        row=next(sample_events())
        with self.store.db() as db:
            self.store.insert_event(db,'synthetic',dict(row,id="test",from_address=A,to_address=A,raw_amount=str(2**255)))
        p=self.packet()
        self.assertEqual(len(p['transactions']),6)
        a=next(a for a in p['assets'] if a['asset']=='native:ETH')
        self.assertEqual(a['raw_self'],str(2**255))
        self.assertEqual(a['raw_net'],'1875000000000000000')
        self.assertNotIn(A,p['peers'])
    def test_coverage(self):
        self.assertEqual(coverage([(1,6),(4,8),(11,12)],3,13),[[9,10],[13,13]])
        self.assertEqual(coverage([],0,0),[[0,0]])
        self.assertIsNone(self.packet()['unscanned_blocks'])
        self.assertEqual(self.packet(dataset="live",start="1",end="10")["unscanned_blocks"],[[1,10]])
    def test_csv_digest_and_bounds(self):
        p=self.packet()
        self.assertEqual(len(list(csv.DictReader(io.StringIO(event_csv(p))))),6)
        self.assertEqual(p.pop('sha256'),digest(p))
        for q in [{'dataset':['all']},{'end':['-1']},{'start':['3'],'end':['2']},{'foo':['x']},{'address':[A,A]}]:
            with self.assertRaises(ValueError): parse_scope(q)
    def test_never_partial(self):
        import unittest.mock
        with unittest.mock.patch('dossier.LIMIT',5), self.assertRaisesRegex(ValueError,"Narrow"):
            self.packet()
