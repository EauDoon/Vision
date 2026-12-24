"""Durable rule, alert, investigation, and verifier acceptance tests."""
import concurrent.futures
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from store import DEMO_ADDRESS, TOKEN, VAULT, Store, digest, encode, now, sample_events
from watch_cases import MAX_HISTORY, MAX_LINKS, MAX_PACKET_BYTES, MAX_TRIAGE, Casework, verify
from watch_collection import Collection, FIXTURE_END, FIXTURE_START


class WatchCaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_path = Path(tmp.name) / "vision.sqlite"
        self.connect()
        self.watch = self.collection.create_watch("Sample", "synthetic", DEMO_ADDRESS, FIXTURE_START, FIXTURE_END)["id"]

    def connect(self):
        self.store = Store(self.db_path)
        self.collection = Collection(self.store)
        self.work = Casework(self.store, self.collection)
        self.collection.after_window = self.work.evaluate_in

    def rule(self, direction="any", asset="native", minimum="0", name="ETH", watch=None):
        return self.work.create_rule(watch or self.watch, name, direction, asset, minimum)

    def observe(self):
        self.collection.run(self.watch)
        self.collection.run(self.watch)

    def open(self):
        self.rule()
        self.collection.run(self.watch)
        alerts = self.work.inbox(self.watch)
        return self.work.open_case(alerts[0]["id"], "First review")["id"], alerts

    def test_observed_ranges_only_and_restart_without_duplicate_matches(self):
        self.rule("in", minimum="125000000000000000")
        self.assertEqual(self.work.evaluate(self.watch)["created"], 0)
        self.collection.run(self.watch)
        self.assertEqual([r["raw_amount"] for r in self.work.inbox(self.watch)], ["2500000000000000000"])
        self.connect()
        self.collection.run(self.watch)
        inbox = self.work.inbox(self.watch)
        self.assertEqual(len(inbox), 2)
        self.assertEqual(self.work.evaluate(self.watch)["created"], 0)
        self.assertEqual({r["direction"] for r in inbox}, {"in"})

    def test_dashboard_and_event_reads_are_bounded_and_scoped(self):
        ids = [self.watch] + [self.collection.create_watch(str(n), "synthetic", DEMO_ADDRESS,
                              FIXTURE_START, FIXTURE_END)["id"] for n in range(12)]
        for i in range(12):
            self.rule(name=str(i))
        self.observe()
        self.work.set_rule(1, False)
        self.rule(name="Late")
        self.rule(watch=ids[-2])
        self.collection.run(ids[-2])
        self.collection.set_archived(ids[-2], True)
        expected = [self.collection.overview(w) for w in ids]

        def measured(fn, *args):
            with self.store.db() as db, patch.object(self.store, "db", return_value=db):
                queries = []
                db.set_trace_callback(queries.append)
                result = fn(*args)
                return result, sum(sql.strip().startswith("SELECT") for sql in queries)

        watches, reads = measured(self.collection.watches)
        self.assertEqual(watches, expected)
        self.assertLessEqual(reads, 2)
        coverage, reads = measured(self.work.rule_coverage, self.watch)
        self.assertEqual([r["pending_blocks"] for r in coverage["rules"]], [0] * 12 + [8])
        self.assertLessEqual(reads, 4)
        detail, reads = measured(self.work.explain_event, self.watch, "fixture:eth:1")
        self.assertLessEqual(reads, 6)
        self.assertFalse(detail["rules"][0]["enabled"])
        self.assertEqual(detail["rules"][0]["alert"]["status"], "new")
        self.assertFalse(detail["rules"][-1]["evaluated"])
        self.assertIsNone(detail["rules"][-1]["alert"])
        self.assertEqual(len(self.work.explain_event(ids[-2], "fixture:eth:1")["rules"]), 1)

    def test_backfill_reads_pending_runs_and_skips_seen_gaps(self):
        self.observe()
        rule = self.rule()
        with patch.object(self.collection, "replay_in", wraps=self.collection.replay_in) as replay:
            self.assertEqual(self.work.evaluate(self.watch)["created"], 3)
            self.assertEqual([call.args[-2:] for call in replay.call_args_list],
                             [(FIXTURE_START, FIXTURE_START + 3), (FIXTURE_START + 4, FIXTURE_END)])
            with self.store.db() as db:
                db.executemany("DELETE FROM case_rule_blocks WHERE rule_id=? AND block_number=?",
                               ((rule["id"], FIXTURE_START + i) for i in (0, 1, 6)))
            replay.reset_mock()
            self.assertEqual(self.work.evaluate(self.watch)["created"], 0)
            self.assertEqual([call.args[-2:] for call in replay.call_args_list],
                             [(FIXTURE_START, FIXTURE_START + 1), (FIXTURE_END - 1, FIXTURE_END - 1)])
            self.assertEqual(self.work.pending_evaluations(), [])

    def test_case_history_reads_are_scoped_and_bounded_per_alert(self):
        self.observe()
        for i in range(6):
            self.rule(name=str(i))
        self.work.evaluate(self.watch)
        ids = [a["id"] for a in self.work.inbox(self.watch)]
        case = self.work.open_many(self.watch, ids[1:], "Scope")["id"]
        self.work.open_case(ids[0], "Other")
        self.work.triage_many(self.watch, ids[::2], "reviewed")
        with self.store.db() as db, patch.object(self.store, "db", return_value=db):
            statements = []
            db.set_trace_callback(statements.append)
            alerts = self.work.export(case)["case"]["alerts"]
            self.assertLess(len([q for q in statements if q.strip().startswith("SELECT")]), 30)
        self.assertEqual([a["id"] for a in alerts], sorted(ids[1:]))
        for alert in alerts:
            expected = ["new", "reviewed"] if alert["id"] in ids[::2] else ["new"]
            self.assertEqual([t["status"] for t in alert["triage"]], expected)
            self.assertEqual(alert["rule_id"], alert["rule"]["id"])
            self.assertNotIn("event_digest", alert)

    def test_recorded_events_can_be_evaluated_after_creating_or_reenabling_rule(self):
        self.observe()
        rule = self.rule("out", TOKEN.upper().replace("0X", "0x"), "7250001")
        self.work.set_rule(rule["id"], False)
        self.assertEqual(self.work.evaluate(self.watch)["created"], 0)
        self.work.set_rule(rule["id"], True)
        self.assertEqual(self.work.evaluate(self.watch)["created"], 1)
        alert = self.work.inbox(self.watch)[0]
        self.assertEqual((alert["asset"], alert["raw_amount"]), (TOKEN, "12000000"))
        self.assertEqual(self.work.evaluate(self.watch)["matched"], 0)

    def test_rule_matches_exact_uint256_and_self_is_distinct_under_rpc(self):
        base = next(sample_events())
        maximum = str(2**256 - 1)
        event = dict(base, id="test-observation", from_address=DEMO_ADDRESS, to_address=DEMO_ADDRESS,
                     contract=TOKEN, asset=f"eip155:1/erc20:{TOKEN}", kind="erc20_transfer", log_index=0,
                     raw_amount=maximum, status="confirmed", decimals=None)
        def crawler(address, *, start, end, **kwargs):
            return dict(chain_id=1,address=address,from_block=start,to_block=end,events=[event],
                        coverage="Fixture RPC", provider="fixture", provider_finalized_block=end,
                        blocks=[dict(number=start,hash=event["block_hash"],parent_hash="0x"+"ab"*32)])
        rpc = Collection(self.store, "https://ethereum-rpc.publicnode.com", crawler=crawler)
        cw = Casework(self.store, rpc)
        rpc.after_window = cw.evaluate_in
        height = event["block_number"]
        wid = rpc.create_watch("Observed", "rpc", DEMO_ADDRESS, height, height)["id"]
        for direction in ("in","out","self","any"):
            cw.create_rule(wid, direction, direction, TOKEN, maximum)
        cw.create_rule(wid, "other asset", "self", VAULT, "0")
        self.assertEqual(rpc.run(wid)["state"], "complete")
        hits = cw.inbox(wid)
        self.assertEqual({a["rule_name"] for a in hits}, {"self", "any"})
        self.assertEqual({a["direction"] for a in hits}, {"self"})
        self.assertEqual(self.work.inbox(self.watch), [])
        packet = cw.export(cw.open_case(hits[0]["id"], "Fixture RPC review")["id"])
        self.assertTrue(verify(packet))
        self.assertEqual(packet["case"]["alerts"][0]["evidence"]["witness"]["source"], "rpc")

    def test_rule_input_bounds(self):
        invalid = [dict(minimum=x) for x in (True, 1, "-1", "1e9", "", "01", str(2**256))]
        invalid.extend([dict(asset="ETH"), dict(asset="https://provider"), dict(direction="both"), dict(name="\0")])
        for params in invalid:
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.rule(**params)
        rule = self.rule()
        with self.assertRaises(ValueError):
            self.rule()
        with self.assertRaises(ValueError):
            self.work.set_rule(rule["id"], 1)
        self.assertEqual(len(self.work.rules(self.watch)), 1)

    def test_atomic_rollback_on_evaluation_error(self):
        self.rule()
        def interrupted(db, watch):
            self.work.evaluate_in(db, watch)
            raise RuntimeError("simulated interruption")
        self.collection.after_window = interrupted
        self.assertEqual(self.collection.run(self.watch)["state"], "failed")
        self.assertEqual(self.work.inbox(self.watch), [])
        self.assertEqual(self.collection.overview(self.watch)["coverage"]["observed_blocks"], 0)
        self.connect()
        self.assertEqual(self.collection.run(self.watch)["state"], "active")
        self.assertEqual(len(self.work.inbox(self.watch)), 2)

    def test_concurrent_evaluation_closing_and_duplicate_attachment(self):
        self.observe()
        self.rule()
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            totals = list(pool.map(lambda _: self.work.evaluate(self.watch)["created"], range(3)))
        self.assertEqual(sum(totals), 3)
        first, second, _ = self.work.inbox(self.watch)
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            ids = list(pool.map(lambda _: self.work.open_case(first["id"], "Shared review")["id"], range(3)))
        self.assertEqual(len(set(ids)), 1)
        self.work.attach(ids[0], second["id"])
        self.work.attach(ids[0], second["id"])
        self.work.set_case(ids[0], "closed")
        self.work.set_case(ids[0], "closed")
        history = self.work.detail(ids[0])["history"]
        self.assertEqual([r["action"] for r in history], ["opened", "attached", "attached", "closed"])

    def test_case_scope_and_transitions(self):
        cid, alerts = self.open()
        other = self.collection.create_watch("Second", "synthetic", DEMO_ADDRESS, FIXTURE_START, FIXTURE_END)["id"]
        self.rule(watch=other)
        self.collection.run(other)
        with self.assertRaises(ValueError):
            self.work.attach(cid, self.work.inbox(other)[0]["id"])
        with self.assertRaises(ValueError):
            self.work.open_case(alerts[0]["id"], "Different")
        self.work.note(cid, "Observed top-level ETH transfer.")
        self.work.set_case(cid, "closed")
        for fn, args in [(self.work.attach, (cid, alerts[1]["id"])), (self.work.note, (cid, "No edits"))]:
            with self.assertRaises(ValueError):
                fn(*args)
        self.work.set_case(cid, "open")
        self.work.attach(cid, alerts[1]["id"])
        self.work.triage(alerts[0]["id"], "reviewed")
        self.connect()
        detail = self.work.detail(cid)
        self.assertEqual(detail["status"], "open")
        self.assertEqual([h["action"] for h in detail["history"]],
                         ["opened","attached","note","closed","reopened","attached"])
        self.assertEqual([h["status"] for h in next(
            a for a in detail["alerts"] if a["id"] == alerts[0]["id"])["triage"]], ["new","reviewed"])
        self.assertEqual(self.work.cases(self.watch)[0]["id"], cid)

    def test_inbox_filter_and_cursor(self):
        self.rule()
        self.observe()
        all_ids = [r["id"] for r in self.work.inbox(self.watch)]
        first = self.work.inbox(self.watch, limit=1)[0]
        self.work.triage(first["id"], "dismissed")
        self.assertEqual([r["id"] for r in self.work.inbox(self.watch, "new", before_id=first["id"])], all_ids[1:])
        self.assertEqual([r["id"] for r in self.work.inbox(self.watch, "dismissed")], all_ids[:1])
        for call in [lambda:self.work.inbox(self.watch, "bad"), lambda:self.work.inbox(self.watch, limit=0),
                     lambda:self.work.cases(self.watch, before_id=True), lambda:self.work.triage(first["id"], "open")]:
            with self.assertRaises(ValueError):
                call()

    def test_offline_export_after_restart_carries_observed_empty_and_missing(self):
        cid, _ = self.open()
        self.connect()
        packet = self.work.export(cid)
        case = packet["case"]
        self.assertEqual(case["coverage"]["observed_ranges"], [[FIXTURE_START,FIXTURE_START+3]])
        self.assertEqual(case["coverage"]["empty_ranges"], [[FIXTURE_START,FIXTURE_START]])
        self.assertEqual(case["coverage"]["unobserved_ranges"], [[FIXTURE_START+4,FIXTURE_END]])
        path = self.db_path.with_suffix(".json")
        path.write_text(encode(packet))
        script = Path(__file__).resolve().parents[1] / "watch_cases.py"
        ok = subprocess.run([sys.executable, str(script), "--verify", str(path)], capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn(packet["sha256"], ok.stdout)
        case["title"] = "Changed"
        path.write_text(json.dumps(packet))
        bad = subprocess.run([sys.executable, str(script), "--verify", str(path)], capture_output=True)
        self.assertNotEqual(bad.returncode, 0)

    def test_verifier_rejects_inconsistent_provenance_even_with_new_checksum(self):
        cid, _ = self.open()
        packet = self.work.export(cid)
        for change in (
                lambda c:c["alerts"][0]["rule"].update(min_raw=str(2**256-1)),
                lambda c:c["coverage"].update(unobserved_ranges=[]),
                lambda c:c.update(status="closed"),
                lambda c:c["alerts"][0]["evidence"]["witness"].update(source="rpc"),
                lambda c:c["alerts"][0].update(case_id=cid+1),
                lambda c:c["alerts"][0].update(triage=[])):
            forged = copy.deepcopy(packet)
            change(forged["case"])
            del forged["sha256"]
            forged["sha256"] = digest(forged)
            with self.assertRaises(ValueError):
                verify(forged)

    def test_synthetic_verification_compares_observations_with_bundled_source(self):
        cid, _ = self.open()
        packet = self.work.export(cid)
        alert = packet["case"]["alerts"][0]
        alert["raw_amount"] = alert["evidence"]["raw_amount"] = "42"
        alert["evidence_sha256"] = digest(alert["evidence"])
        del packet["sha256"]
        packet["sha256"] = digest(packet)
        with self.assertRaisesRegex(ValueError, "bundled synthetic source"):
            verify(packet)

    def test_cli_rejects_duplicate_keys_and_oversized_input(self):
        path = self.db_path.with_suffix(".json")
        script = Path(__file__).resolve().parents[1] / "watch_cases.py"
        for payload in (b'{"sha256":"first","sha256":"second"}', b" "*(16*1024*1024)+b"\n{}"):
            path.write_bytes(payload)
            result = subprocess.run([sys.executable, str(script), "--verify", str(path)], capture_output=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn(b"verification failed", result.stderr)

    def test_export_refuses_changed_stored_evidence(self):
        cid, alerts = self.open()
        with self.store.db() as db:
            db.execute("UPDATE events SET raw_amount='0' WHERE dataset='synthetic' AND id=?", (alerts[0]["event_id"],))
        with self.assertRaisesRegex(ValueError,"observation or witness changed"):
            self.work.export(cid)

    def test_last_note_slot_is_atomic_and_reserves_attachments_and_closure(self):
        cid, alerts = self.open()
        # Two entries already exist. Leave one note, 31 attachments and one closure available.
        with self.store.db() as db:
            db.executemany("INSERT INTO case_history(case_id,action,text,at) VALUES(?,'note','Earlier',?)",
                           [(cid, now())] * (MAX_HISTORY - 2 - MAX_LINKS - 1))
        def add(_):
            try:
                self.work.note(cid, "Last ordinary note")
                return True
            except ValueError:
                return False
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(add, range(2))), 1)
        self.work.attach(cid, alerts[1]["id"])
        self.work.set_case(cid, "closed")
        self.assertTrue(verify(self.work.export(cid)))

    def test_last_triage_slot_is_atomic_and_preserves_state_on_rejection(self):
        cid, alerts = self.open()
        aid = alerts[0]["id"]
        with self.store.db() as db:
            db.executemany("INSERT INTO case_triage(alert_id,status,at) VALUES(?,?,?)",
                           ((aid, "new" if i % 2 == 0 else "reviewed", now()) for i in range(1, MAX_TRIAGE - 1)))
        self.work.triage(aid, "dismissed")
        self.assertEqual(self.work.triage(aid, "dismissed")["status"], "dismissed")
        with self.assertRaisesRegex(ValueError, "triage history limit"):
            self.work.triage(aid, "new")
        exported = self.work.export(cid)["case"]["alerts"][0]
        self.assertEqual(exported["triage_total"], MAX_TRIAGE)
        self.assertEqual(exported["status"], "dismissed")

    def test_full_case_with_maximum_unicode_notes_and_all_triage_rows_exports(self):
        # Reach the maximum links with two native observations for each of sixteen rules.
        for i in range(MAX_LINKS // 2):
            self.rule(name="🪙" * 98 + str(i))
        self.collection.run(self.watch)
        alerts = self.work.inbox(self.watch)
        self.assertEqual(len(alerts), MAX_LINKS)
        cid = self.work.open_case(alerts[0]["id"], "🪙" * 120)["id"]
        for alert in alerts[1:]:
            self.work.attach(cid, alert["id"])
        at = now()
        with self.store.db() as db:
            for alert in alerts:
                aid = alert["id"]
                db.executemany("INSERT INTO case_triage(alert_id,status,at) VALUES(?,?,?)",
                               ((aid, "dismissed" if i % 2 else "reviewed", at) for i in range(1, MAX_TRIAGE)))
                db.execute("UPDATE case_alerts SET status='dismissed' WHERE id=?", (aid,))
            available = MAX_HISTORY - (MAX_LINKS + 1) - 1
            db.executemany("INSERT INTO case_history(case_id,action,text,at) VALUES(?,'note',?,?)",
                           [(cid, "🪙" * 1000, at)] * available)
        with self.assertRaisesRegex(ValueError, "Case history limit"):
            self.work.note(cid, "Over budget")
        self.work.set_case(cid, "closed")
        with self.assertRaisesRegex(ValueError, "Case history limit"):
            self.work.set_case(cid, "open")
        packet = self.work.export(cid)
        self.assertEqual((packet["case"]["history_total"], packet["case"]["status"]), (MAX_HISTORY, "closed"))
        self.assertEqual(sum(a["triage_total"] for a in packet["case"]["alerts"]), MAX_LINKS * MAX_TRIAGE)
        size = len(encode(packet).encode())
        self.assertLess(size, MAX_PACKET_BYTES // 2)
        self.assertTrue(verify(packet))

    def test_export_never_silently_omits_history(self):
        cid, _ = self.open()
        with self.store.db() as db:
            db.executemany("INSERT INTO case_history(case_id,action,text,at) VALUES(?,'note','Repeated','fixture')",
                           [(cid,)]*1024)
        self.assertEqual(len(self.work.detail(cid)["history"]), 1024)
        with self.assertRaisesRegex(ValueError,"1,024"):
            self.work.export(cid)

    def test_fixture_context_limits_unlinked_events_to_the_observed_windows(self):
        from watch_cases import _case_report
        self.rule("in")
        self.rule("in", name="Second rule")
        self.collection.run(self.watch)
        ids = [a["id"] for a in self.work.inbox(self.watch)]
        cid = self.work.open_many(self.watch, ids, "Check")["id"]
        self.work.triage(ids[0], "dismissed")
        packet = self.work.export(cid)
        report = _case_report([packet], "fixture-context")
        self.assertEqual(len(report["linked"]), 1)
        self.assertEqual(len(report["linked"][0]["links"]), 2)
        self.assertEqual([r["block_number"] for r in report["unlinked"]], [1100002, 1100003])
        self.collection.run(self.watch)
        full = _case_report([self.work.export(cid)], "fixture-context")
        self.assertEqual(len(full["unlinked"]), 5)
        with self.assertRaises(ValueError):
            _case_report([packet, packet], "fixture-context")

    def test_fixture_funding_uses_the_worst_prefix_and_separates_assets(self):
        from watch_cases import _case_report
        self.watch = self.collection.create_watch("Late", "synthetic", DEMO_ADDRESS, 1100002, 1100006)["id"]
        self.rule()
        self.observe()
        cid = self.work.open_case(self.work.inbox(self.watch)[0]["id"], "Start")["id"]
        report = _case_report([self.work.export(cid)], "fixture-funding")
        assets = {g["asset"]:g for g in report["assets"]}
        self.assertEqual(assets[TOKEN]["minimum_opening"], "0")
        self.assertEqual(assets["native"]["minimum_opening"], "750000000000000000")
        self.assertEqual(assets["native"]["net_raw"], "-625000000000000000")
        self.assertEqual(assets["native"]["funded_end"], "125000000000000000")
        self.assertEqual(assets["native"]["first_deficit"], "fixture:eth:2")

    def test_counterparties_keep_overlapping_alert_links_and_split_assets(self):
        from watch_cases import _case_report
        self.rule()
        self.rule(name="Native again")
        self.rule(name="Token", asset=TOKEN)
        self.observe()
        ids = [a["id"] for a in self.work.inbox(self.watch)]
        cid = self.work.open_many(self.watch, ids, "Amounts")["id"]
        packet = self.work.export(cid)
        report = _case_report([packet], "counterparties")
        self.assertEqual((report["event_count"], report["alert_count"]), (6, 9))
        rows = {(g["peer"], g["asset"]): g for g in report["counterparties"]}
        self.assertEqual(rows[VAULT, TOKEN]["net_raw"], "40750000")
        self.assertEqual(rows[VAULT, "native"]["net_raw"], "-750000000000000000")
        self.assertEqual(len(rows[VAULT, "native"]["events"][0]["links"]), 2)
        with self.assertRaises(ValueError):
            _case_report([packet, packet], "counterparties")

    def test_rework_keeps_reversals_after_a_review_settles(self):
        from watch_cases import _case_report
        self.rule()
        self.collection.run(self.watch)
        aid = self.work.inbox(self.watch)[0]["id"]
        cid = self.work.open_case(aid, "Checks")["id"]
        self.work.triage(aid, "reviewed")
        self.assertEqual(_case_report([self.work.export(cid)], "rework")["changes"], [])
        for state in ("new", "dismissed", "reviewed"):
            self.work.triage(aid, state)
        report = _case_report([self.work.export(cid)], "rework")
        self.assertEqual([r["kind"] for r in report["changes"]], ["reopened", "reversed"])
        self.assertTrue(all(r["current"] == "reviewed" for r in report["changes"]))

    def test_transaction_and_case_impact_exports_preserve_evidence(self):
        self.rule()
        self.rule(name="Incoming only", direction="in")
        self.collection.run(self.watch)
        rows = self.work.inbox(self.watch)
        paths = []
        for rule in ("ETH", "Incoming only"):
            ids = [row["id"] for row in rows if row["rule_name"] == rule]
            case = self.work.open_many(self.watch, ids, rule)
            path = self.db_path.with_name(str(case["id"]) + ".json")
            path.write_text(json.dumps(self.work.export(case["id"])))
            paths.append(path)
        before = [p.read_bytes() for p in paths]

        def run(mode, first, second):
            return subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / "watch_cases.py"),
                                   "--verify", first, "--with-case", second, "--report", mode],
                                  capture_output=True, text=True)

        tx = json.loads(run("transactions", *paths).stdout)
        self.assertEqual((tx["alert_count"], tx["event_count"], tx["transaction_count"]), (3, 2, 2))
        inbound, outbound = tx["transactions"]
        self.assertEqual(inbound["case_ids"], [1, 2])
        self.assertEqual(inbound["assets"][0]["in_raw"], "2500000000000000000")
        self.assertEqual(len(inbound["events"][0]["alert_ids"]), 2)
        self.assertEqual(outbound["case_ids"], [1])
        self.assertEqual(outbound["assets"][0]["net_raw"], "-750000000000000000")
        report = json.loads(run("case-impact", *paths).stdout)
        first, second = report["impacts"]
        self.assertEqual(first["remaining_event_count"], 1)
        self.assertEqual(first["lost_assets"], outbound["assets"])
        self.assertEqual(first["retained_shared_events"], [dict(event_id="fixture:eth:1", retained_by=[2])])
        self.assertEqual(second["remaining_event_count"], 2)
        self.assertEqual(second["lost_events"], [])
        self.assertEqual(second["lost_assets"], [])
        for mode, value in (("transactions", tx), ("case-impact", report)):
            self.assertEqual(json.loads(run(mode, *reversed(paths)).stdout), value)
            duplicate = run(mode, paths[0], paths[0])
            self.assertEqual((duplicate.returncode, duplicate.stdout), (1, ""))
        self.assertEqual([p.read_bytes() for p in paths], before)
        self.collection.run(self.watch)
        paths[0].write_text(json.dumps(self.work.export(1)))
        for mode in ("transactions", "case-impact"):
            self.assertIn("matching coverage", run(mode, *paths).stderr)

    def test_one_transaction_with_multiple_assets_keeps_separate_raw_totals(self):
        from watch_cases import _transactions
        rows = [dict(case_id=1, id=i, event_id=str(i), block_number=2, direction=direction, asset=asset,
                     raw_amount=amount, evidence=dict(tx_hash="tx", block_hash="block"))
                for i, (asset, direction, amount) in enumerate([("a", "in", "21"), ("a", "out", "8"),
                                                                ("b", "self", "4")], 1)]
        group, = _transactions(rows)["transactions"]
        self.assertEqual([r["net_raw"] for r in group["assets"]], ["13", "0"])
        self.assertEqual(group["assets"][1]["self_raw"], "4")

    def test_combined_reports_reconcile_flows_and_attribute_decisions(self):
        self.rule()
        self.rule(name="Second view")
        self.collection.run(self.watch)
        rows = self.work.inbox(self.watch)
        paths, ids, case_ids = [], [], []
        for rule in ("ETH", "Second view"):
            linked = [r for r in rows if r["rule_name"] == rule]
            case = self.work.open_many(self.watch, [r["id"] for r in linked], rule)
            case_ids.append(case["id"])
            ident = next(r["id"] for r in linked if r["direction"] == "in")
            ids.append(ident)
            self.work.triage(ident, "reviewed" if rule == "ETH" else "dismissed")
            path = self.db_path.with_name(str(case["id"]) + ".json")
            path.write_text(json.dumps(self.work.export(case["id"])))
            paths.append(str(path))

        def run(mode, other, *extra):
            return subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / "watch_cases.py"),
                                   "--verify", paths[0], "--with-case", other, "--report", mode, *extra],
                                  capture_output=True, text=True)

        result = json.loads(run("flows", paths[1]).stdout)
        self.assertEqual((result["alert_count"], result["event_count"]), (4, 2))
        overlap = json.loads(run("rule-overlap", paths[1]).stdout)
        self.assertEqual([r["exclusive"] for r in overlap["rules"]], [[], []])
        self.assertEqual(overlap["pairs"][0]["shared"], sorted(e["event_id"] for e in result["events"]))
        self.assertEqual(run("backlog", paths[1]).returncode, 2)
        self.assertEqual(run("backlog", paths[1], "--as-of", "2026-02-29T00:00:00Z").returncode, 1)
        backlog = json.loads(run("backlog", paths[1], "--as-of", "9999-12-31T23:59:59Z").stdout)
        self.assertEqual(backlog["counts"], {"new": 2, "reviewed": 1, "dismissed": 1})
        self.assertEqual(result["assets"][0]["net_raw"], "1750000000000000000")
        tasks = json.loads(run("triage", paths[1]).stdout)["follow_up"]
        self.assertEqual([t["reasons"] for t in tasks], [["mixed decisions"], ["unreviewed"]])
        self.assertEqual([r["alert_id"] for r in tasks[0]["decisions"]], ids)
        history = json.loads(run("timeline", paths[1]).stdout)
        self.assertEqual(history["schema"], "vision/watch-set-timeline@1")
        self.assertEqual([s["case_id"] for s in history["sources"]], case_ids)
        entries = history["entries"]
        self.assertEqual(len(entries), 12)
        self.assertEqual([r["case_id"] for r in entries if r.get("action") == "opened"], case_ids)
        self.assertEqual(entries, sorted(entries, key=lambda r: (r["at"], r["stream"], r["id"])))
        response = json.loads(run("response", paths[1]).stdout)
        self.assertEqual(response["pending_first_decision"], 2)
        self.assertEqual({r["alert_id"] for r in response["alerts"] if r["seconds"] is not None}, set(ids))
        for mode, other in [("flows", paths[0]), ("timeline", paths[0]), ("response", paths[0])]:
            refused = run(mode, other)
            self.assertNotEqual(refused.returncode, 0)
            self.assertEqual(refused.stdout, "")
        self.collection.run(self.watch)
        Path(paths[0]).write_text(json.dumps(self.work.export(case_ids[0])))
        stale = run("flows", paths[1])
        self.assertEqual(stale.returncode, 1)
        self.assertEqual(stale.stdout, "")
        self.assertIn("matching coverage", stale.stderr)
        for mode in ("timeline", "response"):
            result = run(mode, paths[1])
            self.assertEqual((result.returncode, result.stdout), (1, ""))
            self.assertIn("matching coverage", result.stderr)

    def test_review_shift_and_cumulative_waits_offline(self):
        def instant(second):
            return f"2026-01-01T00:00:{second:02d}Z"

        with patch("watch_cases.now", return_value=instant(0)):
            cid, alerts = self.open()
        aid = alerts[0]["id"]
        for second, status in [(3, "reviewed"), (4, "dismissed"), (5, "new"), (12, "reviewed")]:
            with patch("watch_cases.now", return_value=instant(second)):
                self.work.triage(aid, status)
        packet = self.work.export(cid)
        path = self.db_path.with_name("shift.json")
        path.write_text(json.dumps(packet))

        def run(mode, *extra):
            return subprocess.run([sys.executable, "watch_cases.py", "--verify", str(path),
                                   "--report", mode, "--as-of", instant(10), *extra],
                                  cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)

        shift = run("shift", "--since", instant(0))
        waits = run("waits")
        self.assertEqual((shift.returncode, waits.returncode), (0, 0), shift.stderr + waits.stderr)
        report = json.loads(shift.stdout)
        self.assertEqual([report[k] for k in ("opening", "created", "reopened", "decided", "reversed", "closing")],
                         [1, 0, 1, 1, 1, 1])
        self.assertEqual([row["kind"] for row in report["changes"]], ["decided", "reversed", "reopened"])
        self.assertEqual(run("shift", "--since", instant(10)).returncode, 1)
        self.assertEqual(run("waits", "--since", instant(0)).returncode, 2)
        row = json.loads(waits.stdout)["alerts"][0]
        self.assertEqual((row["waiting_seconds"], row["pending_seconds"], row["episodes"]), (8, 5, 2))
        self.assertEqual(json.loads(path.read_text()), packet)

    def test_backlog_tracks_latest_pending_spell_inclusive_ties_and_clock_errors(self):
        from watch_cases import _backlog
        t0, t1 = "2025-01-01T23:59:59Z", "2025-01-02T00:00:00+00:00"
        changes = [dict(id=i, status=status, at=t) for i, (status, t) in
                   enumerate([("new", t0), ("dismissed", t1), ("new", t1)], 1)]
        alerts = [dict(id=1, case_id=1, rule_name="A", event_id="X", triage=changes)]
        self.assertEqual(_backlog(alerts, "2025-01-01T00:00:00Z")["not_yet_created"], 1)
        self.assertFalse(_backlog(alerts, t0)["pending"][0]["reopened"])
        pending = _backlog(alerts, "2025-01-02T00:00:03Z")["pending"][0]
        self.assertEqual((pending["seconds"], pending["reopened"]), (3, True))
        self.assertEqual(_backlog(alerts, t1)["pending"][0]["seconds"], 0)
        changes[-1]["at"] = t0
        with self.assertRaisesRegex(ValueError, "backwards"):
            _backlog(alerts, t0)

    def test_three_rules_share_one_event_without_losing_exclusive_hits(self):
        from watch_cases import _rule_overlap
        hits = [dict(rule_id=r, rule_name=str(r), event_id=e) for r, e in
                [(3, "a"), (2, "a"), (1, "a"), (2, "b"), (4, "c")]]
        report = _rule_overlap(hits)
        self.assertEqual([p["rule_ids"] for p in report["pairs"]], [[1, 2], [1, 3], [2, 3]])
        self.assertEqual([r["exclusive"] for r in report["rules"]], [[], ["b"], [], ["c"]])
        self.assertEqual(report["event_count"], 3)

    def test_first_response_preserves_reopen_and_refuses_reversed_clock(self):
        from watch_cases import _response_times
        def row(ident, times):
            triage = [dict(status=status, at=stamp) for status, stamp in zip(("new", "dismissed", "new"), times)]
            return dict(id=ident, case_id=1, rule_name="Test", triage=triage, status=triage[-1]["status"])
        start, end = "2026-12-15T23:59:50Z", "2026-12-16T00:00:10+00:00"
        pending = row(3, [start])
        self.assertIsNone(_response_times([pending])["longest_seconds"])
        report = _response_times([pending, row(2, [start, start]), row(1, [start, end, end])])
        self.assertEqual([r["seconds"] for r in report["alerts"]], [20, 0, None])
        self.assertEqual(report["alerts"][0]["current"], "new")
        self.assertEqual(report["pending_first_decision"], 1)
        self.assertEqual(report["longest_seconds"], 20)
        with self.assertRaisesRegex(ValueError, "precedes"):
            _response_times([pending, row(4, [end, start])])

    def test_offline_reports_count_each_event_once_and_keep_each_decision(self):
        self.rule()
        self.rule(name="Same predicate")
        self.rule(asset=TOKEN, name="Other asset")
        self.collection.run(self.watch)
        alerts = self.work.inbox(self.watch)
        first = alerts[0]["id"]
        cid = self.work.open_case(first, "Amounts")["id"]
        for row in alerts[1:]:
            self.work.attach(cid, row["id"])
        self.work.note(cid, "Check timestamps")
        self.work.triage(first, "reviewed")
        self.work.triage(first, "new")
        packet = self.work.export(cid)
        path = self.db_path.with_suffix(".json")
        path.write_text(json.dumps(packet))

        def run(report):
            command = [sys.executable, str(Path(__file__).resolve().parents[1] / "watch_cases.py"),
                       "--verify", str(path), "--report", report]
            return subprocess.run(command, capture_output=True, text=True)

        flows = json.loads(run("flows").stdout)
        self.assertEqual((flows["alert_count"], flows["event_count"]), (5, 3))
        self.assertEqual({r["asset"]: r["net_raw"] for r in flows["assets"]},
                         {"native": "1750000000000000000", TOKEN: "48000000"})
        self.assertEqual(sorted(i for e in flows["events"] for i in e["alert_ids"]), sorted(a["id"] for a in alerts))
        self.assertEqual(flows["coverage"]["unobserved_ranges"], [[1100004, 1100007]])
        report = json.loads(run("timeline").stdout)
        self.assertEqual(report["packet_sha256"], packet["sha256"])
        rows = report["entries"]
        self.assertEqual(len(rows), 14)
        self.assertEqual([r["status"] for r in rows if r["stream"] == "triage" and r["alert_id"] == first],
                         ["new", "reviewed", "new"])
        self.assertIn("Check timestamps", [r.get("text") for r in rows])
        packet["case"]["title"] = "Changed"
        path.write_text(json.dumps(packet))
        for kind in ("flows", "timeline"):
            result = run(kind)
            self.assertEqual((result.returncode, result.stdout), (1, ""))
