import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from store import DEMO_ADDRESS, Store, sample_events
from watch_collection import Collection, FIXTURE_START

F = FIXTURE_START
URL = "https://ethereum.publicnode.com/credential-for-test"


def empty_rpc(address, *, start, end, **_):
    blocks = [dict(number=h, hash=f"0x{h:064x}", parent_hash=f"0x{max(0,h-1):064x}")
              for h in range(start, end+1)]
    return dict(address=address, chain_id=1, from_block=start, to_block=end, blocks=blocks, events=[],
                provider="never expose /credential-for-test", coverage="fixture", provider_finalized_block=50)


class WatchCollectionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "vision.sqlite3"
        self.store = Store(self.path)
        self.t = 10_000
        self.c = Collection(self.store, clock=lambda: self.t)

    def fixture(self, start=F, end=F+7):
        return self.c.create_watch("Fixture", "synthetic", DEMO_ADDRESS, start, end)["id"]

    def test_watch_checkpoint_seek_restart_and_boundaries(self):
        w = self.fixture()
        self.assertEqual(self.c.overview(w)["coverage"]["unobserved_ranges"], [[F, F+7]])
        partial = self.c.run(w)
        self.assertEqual(partial["coverage"]["empty_ranges"], [[F,F]])
        self.assertEqual(partial["coverage"]["event_count"], 3)
        self.assertEqual(self.c.replay(w, F+2, F+5)["coverage"]["unobserved_ranges"], [[F+4,F+5]])
        c = Collection(Store(self.path))
        self.assertEqual(c.watches(), [partial])
        watch = c.run(w)
        self.assertEqual(watch["state"], "complete")
        self.assertEqual(watch["next_block"], F+8)
        self.assertEqual(watch["coverage"]["empty_ranges"], [[F,F],[F+7,F+7]])
        self.assertEqual(watch["coverage"]["unobserved_ranges"], [])
        self.assertEqual(c.run(w), watch)
        replay = c.replay(w, F+4, F+5)
        self.assertEqual([e["id"] for e in replay["events"]], ["fixture:eth:4", "fixture:eth:5"])
        for event in replay["events"]:
            self.assertEqual(event["witness"]["block_hash"], event["block_hash"])
            self.assertIsNone(event["witness"]["finalized_tip"])
            self.assertIsNone(event["witness"]["scan_id"])
            self.assertEqual(event["witness"]["window_start"], F+4)
        self.assertEqual(self.store.status()["crawls"], 0)
        self.assertEqual(self.store.status()["events"], 6)

    def test_schedule_resume_pause_due_boundary_and_terminal_stop(self):
        w = self.fixture()
        self.assertEqual(self.c.tick(), [])
        self.assertEqual(self.c.schedule(w, 60)["next_due"], self.t)
        first, = self.c.tick()
        self.assertEqual(first["coverage"]["observed_blocks"], 4)
        self.assertEqual(self.c.tick(), [])
        self.c.schedule(w, 0)
        self.t += 300
        self.assertEqual(self.c.tick(), [])
        self.c.schedule(w, 61)
        c = Collection(Store(self.path), clock=lambda: self.t)
        last, = c.tick()
        self.assertEqual((last["state"],last["interval_seconds"],last["next_due"]),
                         ("complete",0,None))
        with self.assertRaises(ValueError):
            c.schedule(w, 60)
        self.assertEqual(c.tick(), [])

    def test_rpc_failure_with_no_partial_evidence_then_retry_and_restart(self):
        calls = []
        def crawler(address, **kwargs):
            calls.append(kwargs["start"])
            if calls == [1,5]:
                raise RuntimeError(URL)
            return empty_rpc(address, **kwargs)
        c = Collection(self.store, URL, crawler)
        w = c.create_watch("Contract", "rpc", DEMO_ADDRESS, 1, 8)["id"]
        self.assertEqual(c.run(w)["coverage"]["observed_ranges"], [[1,4]])
        failed = c.run(w)
        self.assertEqual(failed["state"], "failed")
        self.assertEqual(failed["next_block"], 5)
        self.assertNotIn("credential", str(failed))
        self.assertEqual(len(self.store.scans()), 1)
        c = Collection(Store(self.path), URL, crawler)
        self.assertEqual(c.run(w)["state"], "complete")
        self.assertEqual(calls, [1,5,5])
        self.assertEqual(c.replay(w)["coverage"]["empty_ranges"], [[1,8]])
        self.assertNotIn("credential", str(self.store.scans()))

    def test_live_event_witness_and_scope_specific_evidence(self):
        def crawler(address, **kwargs):
            result = empty_rpc(address, **kwargs)
            header = result["blocks"][0]
            event = next(sample_events())
            event.update(block_number=header["number"], block_hash=header["hash"])
            result["events"] = [event]
            return result
        c = Collection(self.store, URL, crawler)
        w, other = [c.create_watch(n, "rpc", DEMO_ADDRESS, 1, 1)["id"] for n in ("a", "b")]
        c.run(w)
        evidence, = c.replay(w)["events"]
        self.assertEqual(evidence["witness"]["provider"], "ethereum.publicnode.com")
        self.assertEqual(evidence["witness"]["finalized_tip"], 50)
        self.assertIsNotNone(evidence["witness"]["scan_id"])
        self.assertEqual(c.replay(other)["coverage"]["unobserved_ranges"], [[1,1]])
        offline = Collection(Store(self.path))
        self.assertEqual(offline.replay(w)["events"], [evidence])

    def test_callback_error_rolls_back_evidence_scan_and_cursor(self):
        c = Collection(self.store, URL, empty_rpc)
        w = c.create_watch("RPC", "rpc", DEMO_ADDRESS, 1, 8)["id"]
        def broken_rule(db, ident):
            self.assertEqual(c.overview_in(db, ident)["coverage"]["observed_ranges"], [[1,4]])
            raise RuntimeError("simulate failure before cursor commit")
        c.after_window = broken_rule
        self.assertEqual(c.run(w)["state"], "failed")
        self.assertEqual(self.store.scans(), [])
        self.assertEqual(c.replay(w)["coverage"]["unobserved_ranges"], [[1,8]])
        c.after_window = None
        self.assertEqual(c.run(w)["state"], "active")
        self.assertEqual(len(self.store.scans()), 1)

    def test_concurrent_processes_accept_one_checkpoint_and_rule_evaluation(self):
        ready = Barrier(2)
        def crawler(address, **kwargs):
            ready.wait(timeout=5)
            return empty_rpc(address, **kwargs)
        clients = [Collection(Store(self.path), URL, crawler) for _ in range(2)]
        evaluated = []
        for client in clients:
            client.after_window = lambda db, ident: evaluated.append(ident)
        w = clients[0].create_watch("RPC", "rpc", DEMO_ADDRESS, 1, 8)["id"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            snapshots = list(pool.map(lambda client: client.run(w), clients))
        self.assertEqual([s["next_block"] for s in snapshots], [5,5])
        self.assertEqual(evaluated, [w])
        self.assertEqual(len(self.store.scans()), 1)

    def test_opaque_provider_scope_or_finality_mismatch_fails_closed(self):
        for bad in (dict(chain_id=2),dict(address="0x"+"22"*20),dict(to_block=2),
                    dict(provider_finalized_block=0),dict(blocks=[])):
            with self.subTest(bad=bad):
                def crawler(address, **kwargs):
                    return {**empty_rpc(address, **kwargs), **bad}
                c = Collection(self.store, URL, crawler)
                w = c.create_watch("Scope", "rpc", DEMO_ADDRESS, 1, 1)["id"]
                self.assertEqual(c.run(w)["coverage"]["observed_blocks"], 0)
        self.assertEqual(self.store.scans(), [])

    def test_invalid_inputs_never_read_and_unknown_is_distinct_from_empty(self):
        for args in (("", "synthetic", DEMO_ADDRESS,F,F), ("x","remote",DEMO_ADDRESS,1,1),
                     ("x","rpc",DEMO_ADDRESS,0,128), ("x","rpc",DEMO_ADDRESS,False,0),
                     ("x","synthetic",DEMO_ADDRESS,0,1), ("x","synthetic","0x"+"ff"*20,F,F)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.c.create_watch(*args)
        w = self.fixture()
        for cadence in (1,True,86401,-1):
            with self.assertRaises(ValueError):
                self.c.schedule(w, cadence)
        for bounds in ((F-1,F),(F,F+8),(F+1,F),(F,True)):
            with self.assertRaises(ValueError):
                self.c.replay(w,*bounds)
        self.assertEqual(self.c.replay(w)["coverage"]["empty_ranges"], [])
        with self.assertRaises(ValueError):
            self.c.run(True)

    def test_archiving_preserves_evidence_and_restores_cursor_without_schedule(self):
        w = self.fixture()
        self.c.run(w)
        packet = self.c.replay(w)
        self.c.schedule(w, 60)
        self.assertEqual(self.c.rename(w, "  Reviewed sample ")["name"], "Reviewed sample")
        with self.assertRaises(ValueError):
            self.c.rename(w, "")
        archived = self.c.set_archived(w, True)
        self.assertIs(archived["archived"], True)
        c = Collection(Store(self.path))
        self.assertEqual(c.watches(), [archived])
        self.assertEqual(c.tick(), [])
        with self.assertRaises(ValueError):
            c.run(w)
        with self.assertRaises(ValueError):
            c.schedule(w, 120)
        self.assertEqual(c.replay(w), packet)
        restored = c.set_archived(w, False)
        self.assertIs(restored["archived"], False)
        self.assertIsNone(restored["next_due"])
        self.assertEqual(c.run(w)["state"], "complete")

    def test_cursor_in_json_safe_integer_range(self):
        with self.assertRaises(ValueError):
            self.c.create_watch("Too high", "rpc", DEMO_ADDRESS, 2**53-1, 2**53-1)

    def test_mismatched_stored_block_breaks_replay(self):
        w = self.fixture(F+1,F+1)
        self.c.run(w)
        with self.store.db() as db:
            db.execute("UPDATE events SET block_hash='other' WHERE dataset='synthetic' AND id='fixture:eth:1'")
        with self.assertRaisesRegex(ValueError, "block witness"):
            self.c.replay(w)

    def test_block_commitment_rejects_deleted_links_and_edited_payloads(self):
        w = self.fixture(F+1,F+1)
        self.c.run(w)
        with self.store.db() as db:
            db.execute("UPDATE events SET raw_amount='0' WHERE id='fixture:eth:1'")
        with self.assertRaisesRegex(ValueError, "event digest"):
            self.c.replay(w)
        with self.store.db() as db:
            db.execute("DELETE FROM watch_events WHERE watch_id=?", (w,))
        self.assertEqual(self.c.overview(w)["coverage"]["empty_ranges"], [])
        with self.assertRaisesRegex(ValueError, "event digest"):
            self.c.replay(w)

    def test_busy_shared_rpc_lock_skips_tick_and_rejects_manual_without_change(self):
        c = Collection(self.store, URL, empty_rpc, clock=lambda: self.t)
        w = c.create_watch("Contract", "rpc", DEMO_ADDRESS, 1, 4)["id"]
        expected = c.schedule(w, 60)
        with c.crawl_lock:
            self.assertEqual(c.tick(), [])
            with self.assertRaisesRegex(ValueError, "already running"):
                c.run(w)
            self.assertEqual(c.overview(w), expected)
        self.assertEqual(c.tick()[0]["state"], "complete")
