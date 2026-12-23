"""Workflow and boundary tests against an actual ephemeral loopback HTTP server."""
import copy
import http.client
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from app import Problem, VisionServer, workbench_url
from chain import crawl
from store import DEMO_ADDRESS, Store, digest
from test_chain import Fixture, A, T, URL, H


class Workbench(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = Store(Path(cls.tmp.name) / "index.sqlite")
        cls.server = VisionServer(0, cls.store, URL, crawler=lambda a, **k: crawl(a,http_send=Fixture(),**k))
        cls.thread = threading.Thread(target=cls.server.serve_forever,daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join()
        cls.server.server_close()
        cls.tmp.cleanup()

    def req(self, path, body=None, *, headers=None, raw=False):
        conn = http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=4)
        try:
            h = dict(headers or {})
            if body is not None:
                h.setdefault('Content-Type','application/json')
            conn.request("GET" if body is None else "POST",path,
                         body=json.dumps(body) if body is not None else None,headers=h)
            res=conn.getresponse()
            data=res.read()
            return res.status, data if raw else json.loads(data)
        finally:
            conn.close()

    def test_ledger_shift_is_half_open_and_survives_export(self):
        path = "?dataset=synthetic&q=" + DEMO_ADDRESS + "&since=2025-03-12T09:30:00Z&until=2025-03-15T09:30:00Z"
        for suffix, expected in [("", [4,3,2]), ("&direction=in", [3])]:
            result = self.req("/api/search"+path+suffix)[1]
            self.assertEqual([e["block_number"] - 1100000 for e in result["events"]], expected)
            self.assertEqual(self.req("/api/search-export"+path+suffix)[1]["snapshot"], result)
        for bad in ("?since=2025-02-29T00:00:00Z", "?since=2025-03-12T09:30:00Z&until=2025-03-12T09:30:00Z",
                    "?order=largest", "?asset=native&order=unknown"):
            self.assertEqual(self.req("/api/search"+bad)[0], 400)

    def test_oldest_first_spans_ties_and_assets_and_exports_only_the_requested_page(self):
        from store import sample_events
        account = "0x" + "bc"*20
        first, second = list(sample_events())[:2]
        def cleanup():
            with self.store.db() as db:
                db.execute("DELETE FROM events WHERE dataset='live' AND to_address=? AND id LIKE 'early:%'", (account,))
        self.addCleanup(cleanup)
        with self.store.db() as db:
            for i in range(102):
                row = dict(first if i < 101 else second, id=f"early:{i:03d}", to_address=account)
                Store.insert_event(db, "live", row)
        path = "?q=" + account + "&dataset=live&order=oldest"
        page = self.req("/api/search" + path)[1]
        self.assertEqual(page["order"], "oldest")
        self.assertEqual([e["id"] for e in page["events"]], [f"early:{i:03d}" for i in range(100)])
        tail = path + "&after=" + quote(page["next_after"])
        last = self.req("/api/search" + tail)[1]
        self.assertEqual([e["id"] for e in last["events"]], ["early:100", "early:101"])
        self.assertFalse(last["truncated"])
        self.assertEqual(self.req("/api/search-export" + tail)[1]["snapshot"], last)
        data = self.req("/api/search?dataset=synthetic&order=oldest&start=1100002&end=1100004")[1]
        self.assertEqual([e["block_number"] for e in data["events"]], [1100002, 1100003, 1100004])

    def test_largest_amount_uses_decimal_digits_and_stable_ties(self):
        from store import sample_events
        account = "0x" + "fa"*20
        sample = dict(next(sample_events()), to_address=account)
        def cleanup():
            with self.store.db() as db:
                db.execute("DELETE FROM events WHERE dataset='live' AND to_address=? AND id LIKE 'amount:%'", (account,))
        self.addCleanup(cleanup)
        with self.store.db() as db:
            for i in range(103):
                amount = 2**100 + (1 if i > 0 else 0)
                Store.insert_event(db, "live", dict(sample, id=f"amount:{i:03d}", raw_amount=str(amount)))
        query = "?q=" + account + "&dataset=live&asset=native&order=largest"
        first = self.req("/api/search" + query)[1]
        self.assertEqual(first["events"][0]["id"], "amount:001")
        suffix = "&after=" + quote(first["next_after"])
        page = self.req("/api/search" + query + suffix)[1]
        self.assertEqual([e["id"] for e in page["events"]], ["amount:101", "amount:102", "amount:000"])
        self.assertEqual(self.req("/api/search-export" + query + suffix)[1]["snapshot"], page)

    def test_ledger_address_pair_scopes_both_endpoints(self):
        from store import VAULT
        query = "?dataset=synthetic&q=eip155:1:" + DEMO_ADDRESS + "&peer=" + VAULT
        for suffix, expected in [("", [6, 3, 2]), ("&direction=in", [3]), ("&direction=out", [6, 2])]:
            code, page = self.req("/api/search" + query + suffix)
            self.assertEqual(code, 200)
            self.assertEqual([e["block_number"] - 1100000 for e in page["events"]], expected)
            self.assertEqual(self.req("/api/search-export" + query + suffix)[1]["snapshot"], page)
        for invalid in ("&peer=" + VAULT, "&direction=self", "&after=synthetic:fixture:eth:4"):
            self.assertEqual(self.req("/api/search" + query + invalid)[0], 400)

    def test_ledger_amount_range_preserves_decimal_edges_and_rejects_ambiguous_units(self):
        from store import TOKEN
        query = "?dataset=synthetic&asset="
        for suffix, expected in [("native&min_raw=750000000000000001", [1]),
                                 ("native&max_raw=749999999999999999", [5]),
                                 (TOKEN + "&min_raw=7250000&max_raw=12000000", [6, 4])]:
            code, page = self.req("/api/search" + query + suffix)
            self.assertEqual(code, 200)
            self.assertEqual([e["block_number"] - 1100000 for e in page["events"]], expected)
            self.assertEqual(self.req("/api/search-export" + query + suffix)[1]["snapshot"], page)
        for invalid in ("?min_raw=1", "?asset=UNIT", "?asset=native&max_raw=01",
                        "?asset=native&min_raw=1&max_raw=0", "?asset=native&min_raw=" + str(2**256)):
            self.assertEqual(self.req("/api/search-export" + invalid)[0], 400)

    def test_window_and_direction_apply_before_paging_and_export(self):
        params = "?dataset=synthetic&q=" + DEMO_ADDRESS + "&start=1100002&end=1100004"
        for suffix, expected in [("", [4, 3, 2]), ("&direction=in", [3]),
                                 ("&direction=out", [4, 2]), ("&direction=self", [])]:
            status, result = self.req("/api/search" + params + suffix)
            self.assertEqual(status, 200)
            self.assertEqual([e["block_number"]-1100000 for e in result["events"]], expected)
            self.assertEqual(self.req("/api/search-export" + params + suffix)[1]["snapshot"], result)
        for bad in ("?direction=in&q=ETH", "?start=4&end=3", "?start=-1",
                    params + "&after=synthetic:fixture:eth:6"):
            self.assertEqual(self.req("/api/search" + bad)[0], 400)

    def test_01_static_is_served_not_workspace_files(self):
        for path,token in [('/','Vision'),('/static/app.js','/api/search'),('/static/style.css','body')]:
            code,data=self.req(path,raw=True)
            self.assertEqual(code,200)
            self.assertIn(token.encode(),data)
        for path in ('/app.py','/data/vision.sqlite3','/static/../app.py','/.env'):
            # Evaluate the published route policy on these historical labels.
            # They never become HTTP requests or filesystem operations.
            with self.subTest(path=path):
                with self.assertRaises(Problem) as refusal:
                    workbench_url(path, path)
                self.assertEqual(refusal.exception.status, 404)
                with self.assertRaises(Problem) as changed:
                    workbench_url("/index.html", path)
                self.assertEqual(changed.exception.status, 404)

        # Exercise the same parser, decision and response over the wire using
        # only unregistered sample names and aliases of public assets.
        with patch("app.read_public_asset", side_effect=AssertionError("unexpected asset lookup")) as reader:
            for route in ("/sample-brochure.txt", "/examples/teal.json", "/.sample-brochure", "/static/./style.css"):
                with self.subTest(route=route):
                    self.assertEqual(self.req(route), (404, {"error":"Route not found."}))
            reader.assert_not_called()

    def test_changed_target_cannot_become_a_published_page_or_api_call(self):
        original_parser = BaseHTTPRequestHandler.parse_request
        for destination in ("/index.html", "/api/status"):
            with self.subTest(destination=destination):
                def altered_parser(handler):
                    accepted = original_parser(handler)
                    if accepted:
                        handler.path = destination
                    return accepted

                # Model a parser upgrade using only ordinary public URLs.
                with patch.object(BaseHTTPRequestHandler, "parse_request", altered_parser), \
                     patch("app.read_public_asset", side_effect=AssertionError("unexpected asset lookup")) as reader:
                    self.assertEqual(self.req("/static/style.css"), (404, {"error":"Route not found."}))
                    reader.assert_not_called()

    def test_02_search_types_and_dataset_labels(self):
        status=self.req('/api/status')[1]
        self.assertEqual(status['version'],'2.9.0')
        self.assertEqual(status['demo_address'],DEMO_ADDRESS)
        for q in ('Atlas',DEMO_ADDRESS,'eip155:1:'+DEMO_ADDRESS):
            data=self.req('/api/search?q='+quote(q))[1]
            self.assertEqual(len([e for e in data['events'] if e['dataset']=='synthetic']),6)
        self.assertEqual(self.req('/api/search?q=USDC')[1]['labels'][0]['dataset'],'reference')
        self.assertEqual(self.req('/api/search?q=1999-no-such-label')[1]['events'],[])
        self.assertEqual(self.req('/api/search?q='+'z'*181)[0],400)
        # Punctuation is treated literally, never as a SQL pattern.
        self.assertEqual(self.req('/api/search?q=%25')[1]['labels'],[])

    def test_search_requires_unambiguous_scope_for_view_and_export(self):
        for route in ('/api/search', '/api/search-export'):
            for query in ('q=ETH&q=UNIT', 'q=&q=ETH', 'query=ETH', 'q=UNIT&extra='):
                with self.subTest(route=route, query=query):
                    code, data = self.req(route + '?' + query)
                    self.assertEqual(code, 400)
                    self.assertIn('error', data)
            for query in ('', '?q=', '?q=UNIT'):
                with self.subTest(route=route, query=query):
                    code, data = self.req(route + query)
                    self.assertEqual(code, 200)
                    events = data.get('snapshot', data)['events']
                    samples = [row for row in events if row['dataset'] == 'synthetic']
                    self.assertEqual(len(samples), 3 if query == '?q=UNIT' else 6)

    def test_03_crawl_end_to_end_with_recorded_rpc_shape(self):
        for _ in range(2):
            code,summary=self.req('/api/crawl',dict(address=A,blocks=1,end=10))
            self.assertEqual(code,201,summary)
            self.assertEqual((summary['events'],summary['from_block'],summary['to_block']),(2,10,10))
        found=self.req('/api/search?q='+T)[1]['events']
        self.assertEqual(len(found),2)
        self.assertTrue(all(row['dataset']=='live' for row in found))
        self.assertEqual(len(self.req('/api/scans')[1]['scans']),2)
        # Same address in both datasets must not donate a synthetic label to a live event.
        self.assertFalse(any(e['dataset']=='live' for e in self.req('/api/search?q=Atlas')[1]['events']))
        e=self.req('/api/search-export?q='+T)[1]
        checksum=e.pop('sha256')
        self.assertEqual(checksum,digest(e))
        self.assertEqual(e['crawl_windows'][0]['blocks'][0]['hash'],H)
        self.assertEqual(len(e['snapshot']['events']),2)
        window_id = e['crawl_windows'][0]['scan_id']
        self.assertEqual(e['event_witnesses'], {event['id']:window_id for event in found})
        self.assertEqual(len(e['crawl_windows'][0]['events_sha256']), 64)

    def test_04_unconfigured_validation_and_origin(self):
        self.assertEqual(self.req('/api/crawl',dict(address='bad',blocks=1))[0],400)
        self.assertEqual(self.req('/api/crawl',dict(address=A,blocks=True))[0],400)
        self.assertEqual(self.req('/api/crawl',dict(address=A,blocks=999))[0],400)
        self.assertEqual(self.req('/api/crawl',dict(address=A,url='https://example.com'))[0],400)
        self.assertEqual(self.req('/api/crawl',dict(address=A,end=-1))[0],400)
        self.assertEqual(self.req('/api/status',headers={'Host':'malicious.invalid'})[0],403)
        self.assertEqual(self.req('/api/review',{},headers={'Origin':'https://not-local.example'})[0],403)
        self.assertEqual(self.req('/api/review',{},headers={'Content-Type':'text/plain'})[0],415)
        saved=self.server.rpc_url
        try:
            self.server.rpc_url=None
            self.assertEqual(self.req('/api/crawl',dict(address=A,blocks=1))[0],503)
        finally: self.server.rpc_url=saved

    def test_05_case_review_and_nonpersistent_simulation(self):
        baseline=self.req('/api/case')[1]
        self.assertEqual(baseline['result']['totals']['realized_gains'],'2250')
        self.assertEqual(baseline['result']['pack']['jurisdiction'],None)
        code,scenario=self.req('/api/simulate',{'realized_gains':'3000','income':'180'})
        self.assertEqual(code,200)
        self.assertFalse(scenario['persisted'])
        self.assertEqual(scenario['result']['differences'],{'realized_gains':'-750','income':'0'})
        self.assertEqual(self.req('/api/simulate',{'realized_gains':'NaN','income':'1'})[0],400)
        self.assertEqual(self.req('/api/case')[1]['result'],baseline['result'])
        self.assertEqual(self.req('/api/review',{'decision':'assess_tax','note':'test'})[0],400)
        self.assertEqual(self.req('/api/review',{'decision':'reviewed','note':''})[0],400)
        self.assertEqual(self.req('/api/review',{'decision':'needs_data','note':'Check fictional records.'})[0],201)
        manifest=self.req('/api/evidence')[1]
        self.assertEqual(manifest['review']['decision'],'needs_data')
        self.assertEqual(manifest['dataset'],'synthetic')
        claimed=manifest.pop('sha256')
        self.assertEqual(digest(manifest),claimed)
        self.assertNotIn(T,json.dumps(manifest))

    def test_06_atomic_conflict_and_mainnet_enforcement(self):
        result=crawl(A,rpc_url=URL,start=10,end=10,http_send=Fixture())
        self.store.record_scan(result)
        before=self.store.status()
        changed=copy.deepcopy(result)
        changed['events'][1]['raw_amount']='3'
        with self.assertRaises(ValueError): self.store.record_scan(changed)
        self.assertEqual(self.store.status(),before)
        changed=copy.deepcopy(result)
        changed['blocks'][0]['hash']='0x'+'0'*64
        with self.assertRaises(ValueError): self.store.record_scan(changed)
        changed=copy.deepcopy(result)
        changed['chain_id']=10
        with self.assertRaises(ValueError): self.store.record_scan(changed)
        self.assertEqual(self.store.status(),before)

    def test_07_index_and_case_reopen(self):
        again=Store(self.store.path)
        self.assertEqual(again.status(),self.store.status())
        self.assertEqual(again.search('Atlas')['events'],self.store.search('Atlas')['events'])

    def test_08_fixed_transfer_review_is_read_only(self):
        before = self.store.status(), self.store.scans()
        code, packet = self.req('/api/transfer-review')
        self.assertEqual(code, 200, packet)
        self.assertEqual(packet['source_mode'], 'constructed_rpc_fixture')
        self.assertEqual([(block['block_number'], block['status'], block['expected']['count'],
                           block['observed']['count']) for block in packet['blocks']], [
            (22431084, 'matched', 2, 2), (17034870, 'matched', 2, 2),
            (17034869, 'verified_zero', 0, 0)])
        claimed = packet.pop('sha256')
        self.assertEqual(claimed, digest(packet))
        self.assertEqual(self.req('/api/transfer-review', {})[0], 404)
        self.assertEqual(self.req('/api/transfer-review?end=1')[0], 400)
        self.assertEqual((self.store.status(), self.store.scans()), before)

    def test_09_replay_dashboard_serves_same_packet_and_preserves_v12(self):
        from replay_compare import packet_bytes
        before = self.store.status(), self.store.scans()
        release_packet = packet_bytes()
        for path in ('/api/replay-compare', '/replay/packet.json'):
            self.assertEqual(self.req(path, raw=True), (200, release_packet))
            self.assertEqual(self.req(path, {})[0], 404)
            self.assertEqual(self.req(path + '?end=1')[0], 400)
        self.assertIn(b'Balancer Vault replay comparison', self.req('/replay/', raw=True)[1])
        v12 = self.req('/api/transfer-review')[1]
        self.assertEqual(v12['schema'], 'vision/transfer-review@1')
        self.assertEqual(json.loads(release_packet)['fixture_packet_sha256'], v12['sha256'])
        self.assertEqual((self.store.status(), self.store.scans()), before)

    def test_10_startup_freezes_supplied_capture(self):
        import app
        from replay_compare import CAPTURE_PATH, packet_bytes
        from unittest.mock import patch

        capture = json.loads(CAPTURE_PATH.read_bytes())
        capture['captured_at'] = '2026-10-01T00:00:00Z'
        expected = packet_bytes(capture)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'capture.json'
            path.write_text(json.dumps(capture))
            def inspect_server(server):
                path.unlink()
                self.assertEqual(server.replay_packet, expected)
            argv = ['app.py', '--replay-capture', str(path), '--port', '0', '--db', str(Path(temp) / 'db')]
            with patch('sys.argv', argv), patch('app.os.umask'), patch.object(VisionServer, 'serve_forever', inspect_server):
                app.main()

    def test_11_unusable_database_path_stops_with_a_message(self):
        import app
        import contextlib
        import io
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as temp:
            corrupt = Path(temp) / 'not-a-database.sqlite3'
            corrupt.write_bytes(b'This file is not an SQLite database.\n' * 8)
            for target in (temp, str(corrupt)):
                argv = ['app.py', '--port', '0', '--db', target]
                stderr = io.StringIO()
                with patch('sys.argv', argv), patch('app.os.umask'), contextlib.redirect_stderr(stderr), \
                        patch.object(VisionServer, 'serve_forever', lambda server: self.fail('server started')):
                    with self.assertRaises(SystemExit) as stopped:
                        app.main()
                self.assertEqual(stopped.exception.code, 1)
                self.assertTrue(stderr.getvalue().startswith('Cannot start Vision: '))
                self.assertNotIn('Traceback', stderr.getvalue())

    def test_search_source_and_cursor_apply_to_the_same_export(self):
        from store import sample_events
        sample = next(sample_events())
        account = "0x" + "ef" * 20
        source = dict(sample, to_address=account, timestamp="2026-06-12T00:00:00Z")
        with self.store.db() as db:
            for i in range(103):
                Store.insert_event(db, "live", dict(source, id=f"local:{i:03d}"))
            Store.insert_event(db, "synthetic", dict(source, id="same-time"))
        query = "q=" + account
        live = query + "&dataset=live"
        first = self.req("/api/search?" + live)[1]
        self.assertEqual(len(first["events"]), 100)
        self.assertTrue(first["truncated"])
        with self.store.db() as db:
            Store.insert_event(db, "live", dict(source, id="new", timestamp="2026-06-13T00:00:00Z"))
        suffix = "&after=" + quote(first["next_after"])
        tail = self.req("/api/search?" + live + suffix)[1]
        self.assertEqual([row["id"] for row in tail["events"]], ["local:100", "local:101", "local:102"])
        self.assertFalse(tail["truncated"])
        self.assertEqual(self.req("/api/search-export?" + live + suffix)[1]["snapshot"], tail)
        mixed = self.req("/api/search?" + query + suffix)[1]
        self.assertEqual(mixed["events"][-1]["dataset"], "synthetic")
        fictional = query + "&dataset=synthetic"
        download = self.req("/api/search-export?" + fictional)[1]
        self.assertEqual([row["id"] for row in download["snapshot"]["events"]], ["same-time"])
        self.assertEqual(download["event_witnesses"], {})
        self.assertEqual(download["crawl_windows"], [])
        for route in ("/api/search?", "/api/search-export?"):
            for invalid in (fictional + suffix, live + "&dataset=synthetic", "after=", "after=live:missing",
                            "dataset=reference", "q=UNIT" + suffix):
                self.assertEqual(self.req(route + invalid)[0], 400)
