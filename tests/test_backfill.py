import contextlib
import io
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backfill import _checkpoint, compare_windows, run_backfill, main
from chain import ChainError
from store import Store, sample_events

A='0x'+'1'*40
B='0x'+'2'*40
URL='https://ethereum.publicnode.com'

class FakeCrawler:
    def __init__(self): self.calls=[]; self.fail_at=None; self.remaining_failures=0
    def __call__(self,address,**kw):
        self.calls.append((address,kw['start'],kw['end']))
        if kw['start']==self.fail_at and self.remaining_failures:
            self.remaining_failures-=1
            raise ChainError('https://provider.invalid/secret-key')
        blocks=[dict(number=n,hash='0x'+format(n,'064x'),parent_hash='0x'+format(max(n-1,0),'064x'),timestamp='2026-01-01T00:00:00Z') for n in range(kw['start'],kw['end']+1)]
        return dict(chain_id=1,address=address,from_block=kw['start'],to_block=kw['end'],blocks=blocks,events=[],coverage='Fixture bounded window')

class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.store=Store(Path(self.tmp.name)/'vision.db'); self.crawler=FakeCrawler()
    def run_fill(self,**kwargs):
        args=dict(start=10,end=27,rpc_url=URL,crawler=self.crawler,sleep=lambda _:None)
        args.update(kwargs)
        return run_backfill(self.store,A,**args)
    def test_compare_coverage_uses_distinct_valid_spans_and_clips_overlap(self):
        for bounds in [(8, 11), (11, 13), (11, 13), (15, 17), (19, 20)]:
            self.run_fill(start=bounds[0], end=bounds[1])
        run_backfill(self.store, B, start=14, end=14, rpc_url=URL, crawler=self.crawler)
        with self.store.db() as db:
            db.execute("UPDATE scans SET record='{}' WHERE from_block=15")
        previous = self.store.path.read_bytes()
        report = compare_windows(self.store.path, A, start=10, end=19)
        self.assertEqual(report['coverage'], dict(covered_blocks=5, covered=[[10, 13], [19, 19]],
                                                  overlap=[[11, 11]], gaps=[[14, 18]]))
        self.assertEqual(self.store.path.read_bytes(), previous)

    def test_compare_picks_distinct_window_sizes_and_preserves_exact_resume(self):
        self.run_fill(start=10, end=18, window=3)
        report = compare_windows(self.store.path, A, start=10, end=25)
        self.assertEqual(report['fewest_blocks'], 3)
        self.assertEqual(report['fewest_windows'], 8)
        self.assertEqual(report['options'][2], dict(window=3, pending_windows=3, pending_blocks=7))
        self.assertEqual(report['options'][7], dict(window=8, pending_windows=2, pending_blocks=16))
        fresh = self.store.path.with_name('fresh.db')
        empty = compare_windows(fresh, A, start=0, end=0)
        self.assertEqual(empty['coverage']['gaps'], [[0, 0]])
        self.assertEqual(empty['fewest_windows'], 8)
        self.assertFalse(fresh.exists())

    def test_adaptive_avoids_a_greedy_overlap_and_rechecks_evidence(self):
        # Taking 10-15 first would lose the 14-20 checkpoint.
        for first, last in [(10, 15), (10, 13), (14, 20)]:
            self.run_fill(start=first, end=last)
        self.crawler.calls.clear()
        self.assertEqual(self.run_fill(end=20, adaptive=True)['completed_windows'], [])
        with self.store.db() as db:
            db.execute("UPDATE scans SET record='{}' WHERE from_block=14")
        self.run_fill(end=20, adaptive=True)
        self.assertEqual(self.crawler.calls, [(A, 16, 20)])

    def test_newest_first_resumes_partition_and_obeys_width(self):
        paused = self.run_fill(newest_first=True, window=7, max_new_windows=1)
        self.assertEqual(paused['status'], 'paused')
        self.assertEqual(paused['next_window'], {'from_block': 17, 'to_block': 23})
        self.run_fill(newest_first=True, window=7, adaptive=True)
        self.assertEqual(self.crawler.calls, [(A, 24, 27), (A, 17, 23), (A, 10, 16)])
        self.run_fill(window=7)
        self.assertEqual(len(self.crawler.calls), 3)

    def test_windows_inclusive(self):
        r=self.run_fill()
        self.assertEqual(r['status'],'complete')
        self.assertEqual(self.crawler.calls,[(A,10,17),(A,18,25),(A,26,27)])
        self.assertEqual(len(self.store.scans()),3)
    def test_restart_skips_exact_durable_windows(self):
        self.run_fill(); self.crawler.calls=[]
        self.store=Store(Path(self.tmp.name)/'vision.db')
        r=self.run_fill()
        self.assertEqual(self.crawler.calls,[])
        self.assertEqual(len(r['resumed_windows']),3)
    def test_failure_and_resume_no_false_coverage(self):
        self.crawler.fail_at=18; self.crawler.remaining_failures=5
        r=self.run_fill(retries=1)
        self.assertEqual(r['status'],'failed'); self.assertEqual(r['failed_window'],{'from_block':18,'to_block':25})
        self.assertEqual(len(self.store.scans()),1)
        self.assertEqual(len(self.crawler.calls),3)
        self.assertNotIn('secret',str(r))
        self.crawler.fail_at=None; self.crawler.calls=[]
        r=self.run_fill()
        self.assertEqual(r['status'],'complete')
        self.assertEqual(self.crawler.calls,[(A,18,25),(A,26,27)])
    def test_other_address_does_not_count(self):
        run_backfill(self.store,B,start=10,end=17,rpc_url=URL,crawler=self.crawler)
        self.crawler.calls=[]; self.run_fill(end=17)
        self.assertEqual(self.crawler.calls,[(A,10,17)])
    def test_overlapping_window_does_not_count(self):
        self.run_fill(start=9,end=16); self.crawler.calls=[]
        self.run_fill(end=17)
        self.assertEqual(self.crawler.calls,[(A,10,17)])
    def test_incomplete_checkpoint_not_reused(self):
        self.run_fill(end=17)
        with self.store.db() as db: db.execute('DELETE FROM blocks WHERE height=12')
        self.crawler.calls=[]; self.run_fill(end=17)
        self.assertEqual(self.crawler.calls,[(A,10,17)])
    def test_malformed_checkpoint_not_reused(self):
        self.run_fill(end=17)
        with self.store.db() as db: db.execute("UPDATE scans SET record='[]'")
        self.crawler.calls=[]; self.run_fill(end=17)
        self.assertEqual(self.crawler.calls,[(A,10,17)])
    def test_max_range_accepted(self):
        r=self.run_fill(start=0,end=127)
        self.assertEqual(r['status'],'complete')
        self.assertEqual(len(self.crawler.calls),16)
    def test_transient_retry_succeeds(self):
        self.crawler.fail_at=10; self.crawler.remaining_failures=1
        self.assertEqual(self.run_fill(end=17)['status'],'complete')
        self.assertEqual(len(self.crawler.calls),2)
    def test_no_retry_option(self):
        self.crawler.fail_at=10; self.crawler.remaining_failures=5
        self.assertEqual(self.run_fill(retries=0)['status'],'failed')
        self.assertEqual(len(self.crawler.calls),1)
    def test_validation_before_crawl(self):
        for args in (dict(start=-1),dict(start=28),dict(end=138),dict(window=9),dict(window=True),dict(retries=3),dict(end=2**54),dict(rpc_url='http://localhost')):
            with self.subTest(args=args),self.assertRaises(ValueError): self.run_fill(**args)
        self.assertEqual(self.crawler.calls,[])
    def test_scope_mismatch_not_persisted(self):
        def bad(address,**kwargs):
            r=self.crawler(address,**kwargs); r['address']=B; return r
        r=self.run_fill(crawler=bad)
        self.assertEqual(r['status'],'failed'); self.assertEqual(self.store.scans(),[])
    def test_incomplete_result_not_persisted(self):
        def bad(address,**kwargs):
            r=self.crawler(address,**kwargs); r['blocks'].pop(); return r
        self.assertEqual(self.run_fill(crawler=bad)['status'],'failed')
        self.assertEqual(self.store.scans(),[])
    def test_conflict_stops_no_checkpoint(self):
        with self.store.db() as db: db.execute('INSERT INTO blocks(height,hash) VALUES(?,?)',(10,'wrong-hash'))
        self.assertEqual(self.run_fill()['status'],'failed')
        self.assertEqual(self.store.scans(),[])
    def test_both_window_edges_and_atomic_failure(self):
        self.assertEqual(self.run_fill(start=15, end=17)['status'], 'complete')
        self.assertEqual(self.run_fill(start=12, end=14)['status'], 'complete')
        self.assertEqual(self.run_fill(start=18, end=20)['status'], 'complete')
        before = self.store.status()
        left = self.crawler(A, start=11, end=11)
        left['blocks'][0]['hash'] = '0x' + 'a'*64
        right = self.crawler(A, start=21, end=22)
        right['blocks'][0]['parent_hash'] = '0x' + 'b'*64
        for window in (left, right):
            with self.assertRaises(ValueError):
                self.store.record_scan(window)
            self.assertEqual(self.store.status(), before)
        with self.store.db() as db:
            self.assertEqual([r[0] for r in db.execute('SELECT height FROM blocks ORDER BY height')], list(range(12,21)))

    def test_concurrent_writers_have_one_consistent_header(self):
        windows = [self.crawler(A, start=10, end=10) for _ in range(2)]
        windows[1]['blocks'][0]['hash'] = '0x' + 'a'*64
        ready = Barrier(2)
        def save(window):
            ready.wait(timeout=5)
            try:
                self.store.record_scan(window)
            except ValueError:
                return False
            return True
        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertEqual(sum(workers.map(save, windows)), 1)
        scan, = self.store.scans()
        with self.store.db() as db:
            self.assertEqual(scan['blocks'][0]['hash'], db.execute('SELECT hash FROM blocks WHERE height=10').fetchone()[0])

    def test_legacy_successor_header_and_migration(self):
        path = Path(self.tmp.name)/'old.sqlite'
        with contextlib.closing(sqlite3.connect(path)) as connection, connection:
            connection.execute('CREATE TABLE blocks(height INTEGER PRIMARY KEY, hash TEXT NOT NULL)')
        legacy = Store(path)
        right = self.crawler(A, start=11, end=11)
        block = right['blocks'][0]
        with legacy.db() as db:
            db.execute('INSERT INTO blocks(height,hash) VALUES(?,?)', (11, block['hash']))
            db.execute('INSERT INTO scans(address,from_block,to_block,scan_time,record) VALUES(?,?,?,?,?)',
                       (A, 11, 11, 'fixture', json.dumps({**right, 'dataset':'live', 'events':0})))
        self.assertTrue(_checkpoint(legacy, A, 11, 11))
        left = self.crawler(A, start=10, end=10)
        legacy.record_scan(left)
        self.assertEqual(legacy.status()['crawls'], 2)

    def test_resume_requires_exact_persisted_event_witness(self):
        window = self.crawler(A, start=10, end=10)
        event = next(sample_events())
        event.update(from_address=A, block_number=10, block_hash=window['blocks'][0]['hash'])
        window['events'] = [event]
        self.store.record_scan(window)
        self.assertTrue(_checkpoint(self.store, A, 10, 10))
        with self.store.db() as db:
            db.execute("UPDATE events SET raw_amount='7' WHERE dataset='live' AND id=?", (event['id'],))
        self.assertFalse(_checkpoint(self.store, A, 10, 10))
        with self.store.db() as db:
            db.execute("UPDATE events SET raw_amount=? WHERE dataset='live' AND id=?", (event['raw_amount'], event['id']))
            db.execute('DELETE FROM scan_events WHERE event_id=?', (event['id'],))
        self.assertFalse(_checkpoint(self.store, A, 10, 10))
        self.assertIsNone(self.store.search_export(A)['event_witnesses'][event['id']])

    def test_plan_matches_resume_without_initializing_a_store(self):
        with patch.dict('os.environ', {'VISION_RPC_URL': ''}):
            path = Path(self.tmp.name) / 'planning #1.db'
            args = [A, '--start', '10', '--end', '27', '--db', str(path), '--plan']
            first = io.StringIO()
            with contextlib.redirect_stdout(first):
                self.assertEqual(main(args), 0)
            self.assertEqual(len(json.loads(first.getvalue())['pending_windows']), 3)
            self.assertFalse(path.exists())
            db = Store(path)
            db.record_scan(self.crawler(A, start=10, end=17))
            db.record_scan(self.crawler(B, start=18, end=25))
            original = path.read_bytes()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(args), 0)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(json.loads(out.getvalue())['pending_windows'],
                             [{'from_block': 18, 'to_block': 25}, {'from_block': 26, 'to_block': 27}])

    def test_cap_skips_existing_windows_and_never_hides_a_failure(self):
        self.run_fill(start=18, end=25)
        self.crawler.calls.clear()
        first = self.run_fill(max_new_windows=1)
        self.assertEqual(first['status'], 'paused')
        self.assertEqual(first['next_window'], {'from_block': 26, 'to_block': 27})
        self.assertEqual(self.crawler.calls, [(A, 10, 17)])
        self.crawler.fail_at, self.crawler.remaining_failures = 26, 1
        self.assertEqual(self.run_fill(max_new_windows=1, retries=0)['status'], 'failed')
        self.assertEqual(self.run_fill(max_new_windows=1)['status'], 'complete')
        self.crawler.calls.clear()
        self.assertEqual(self.run_fill(max_new_windows=1)['status'], 'complete')
        self.assertEqual(self.crawler.calls, [])
        with self.assertRaises(ValueError):
            self.run_fill(max_new_windows=0)

    def offline(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch('backfill.crawl', side_effect=AssertionError):
            self.assertEqual(main([A, '--db', str(self.store.path), '--start', '10', *args]), 0)
        return json.loads(out.getvalue())

    def test_capped_plan_matches_ingestion_order_and_skips_checkpoints(self):
        self.run_fill(start=24, end=27)
        before = self.store.path.read_bytes()
        args = ['--end', '27', '--plan', '--window', '7', '--newest-first', '--max-new-windows', '1']
        plan = self.offline(*args)
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(plan['next_run'], [dict(from_block=17, to_block=23)])
        self.assertEqual(plan['deferred_windows'], [dict(from_block=10, to_block=16)])
        result = self.run_fill(window=7, newest_first=True, max_new_windows=1)
        self.assertEqual(plan['next_window'], result['next_window'])
        self.assertIsNone(self.offline(*args)['next_window'])
        self.run_fill(start=10, end=16)
        self.assertEqual(self.offline(*args)['next_run'], [])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.offline(*args[:-1], '0')

    def test_compare_adaptive_widths_matches_exact_mixed_checkpoints(self):
        for first, last in [(10, 13), (14, 20)]:
            self.run_fill(start=first, end=last)
        before = self.store.path.read_bytes()
        args = ['--end', '20', '--compare-windows']
        fixed = self.offline(*args)
        mixed = self.offline(*args, '--adaptive')
        self.assertEqual(min(opt['pending_blocks'] for opt in fixed['options']), 7)
        self.assertEqual([opt['pending_blocks'] for opt in mixed['options']], [11, 11, 11, 7, 7, 7, 0, 0])
        self.assertEqual(mixed['fewest_windows'], 8)
        self.assertEqual(mixed['coverage'], fixed['coverage'])
        self.assertEqual(self.store.path.read_bytes(), before)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.offline(*args, '--max-new-windows', '1')

    def test_cli_requires_operator_rpc(self):
        with patch.dict('os.environ',{'VISION_RPC_URL':''}), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            main([A,'--start','10','--end','17'])
        self.assertEqual(exc.exception.code,2)

if __name__=='__main__': unittest.main()
