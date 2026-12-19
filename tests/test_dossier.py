import csv
import io
import http.client
from contextlib import closing
import json
import threading
from unittest.mock import patch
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
    def test_filter_before_limit_and_keep_original_coverage_scope(self):
        with patch("dossier.LIMIT", 3):
            with self.assertRaisesRegex(ValueError, "Narrow"):
                self.packet()
            p = self.packet(peer=TREASURY)
            self.assertEqual(p["peers"], {TREASURY: 3})
            self.assertEqual([r["direction"] for r in p["events"]], ["in", "out", "in"])
        self.assertEqual(self.packet(peer=""), self.packet())
        self.assertNotIn("peer", self.packet())
        live = self.packet(peer=TREASURY, dataset="live", start="1", end="3")
        self.assertEqual(live["events"], [])
        self.assertEqual(live["peer"], TREASURY)
        self.assertEqual(live["unscanned_blocks"], [[1, 3]])
        self.assertEqual(live.pop("sha256"), digest(live))

    def test_counterparty_links_preserve_range_and_download_scope(self):
        with VisionServer(0, self.store) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def get(path, expected=200):
                    with closing(http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as conn:
                        conn.request("GET", path)
                        response = conn.getresponse()
                        self.assertEqual(response.status, expected)
                        return response.read().decode()

                scope = f"?address={A}&dataset=synthetic&start=1100001&end=1100004"
                pair = scope + "&peer=" + TREASURY
                self.assertIn('/dossier' + pair.replace('&', '&amp;'), get('/dossier' + scope))
                page = get('/dossier' + pair)
                self.assertIn('/dossier' + scope.replace('&', '&amp;') + '">All counterparties', page)
                for ext in (".json", ".csv"):
                    self.assertIn('/dossier' + ext + pair.replace('&', '&amp;'), page)
                packet = json.loads(get('/dossier.json' + pair))
                rows = list(csv.DictReader(io.StringIO(get('/dossier.csv' + pair))))
                for events in (packet["events"], rows):
                    self.assertEqual([r["id"] for r in events], ["fixture:eth:1", "fixture:eth:4"])
                self.assertEqual({a["asset"]: a["raw_net"] for a in packet["assets"]},
                                 {TOKEN: "-12000000", "native:ETH": "2500000000000000000"})
                for bad in (A, "invalid", TREASURY + "&peer=" + TREASURY):
                    get("/dossier.json?peer=" + bad, 400)
            finally:
                server.shutdown()
                thread.join()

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
