"""Case export comparison through actual local watches and independently verified packet variants."""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from store import DEMO_ADDRESS, Store, digest, sample_events
from watch_cases import Casework, verify
from watch_collection import Collection, FIXTURE_START as START, FIXTURE_END as END, _fixture_hash
from watch_compare import compare, compare_impact


def seal(packet):
    packet["sha256"] = digest({k:v for k,v in packet.items() if k != "sha256"})
    return packet


def changed(packet, edit):
    new = copy.deepcopy(packet)
    edit(new["case"])
    return seal(new)


class CaseComparison(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        for name in ("watch_cases.now", "watch_collection.now"):
            clock = patch(name, return_value="2026-11-30T12:00:00+00:00")
            clock.start()
            self.addCleanup(clock.stop)
        self.collection, self.work, self.wid, self.rid, self.cid = self.setup_case("one")
        self.first = self.work.export(self.cid)

    def setup_case(self, db_name):
        store = Store(Path(self.temp.name) / (db_name+".sqlite"))
        collection = Collection(store)
        work = Casework(store, collection)
        collection.after_window = work.evaluate_in
        wid = collection.create_watch("Watch", "synthetic", DEMO_ADDRESS, START, END)["id"]
        rid = work.create_rule(wid, "ETH credit", "in", "native", "10")["id"]
        collection.run(wid)
        founder = work.inbox(wid)[0]["id"]
        cid = work.open_case(founder, "Review")["id"]
        return collection, work, wid, rid, cid

    def progressed(self):
        self.collection.run(self.wid)
        a, b = self.work.inbox(self.wid)
        self.work.attach(self.cid,a["id"])
        self.work.triage(b["id"],"reviewed")
        self.work.note(self.cid,"Review the second window.")
        self.work.set_case(self.cid,"closed")
        return self.work.export(self.cid)

    def test_impact_tracks_net_changes_and_queue_turnover_in_both_orders(self):
        from compare_cases import render_html, render_text
        after = self.progressed()
        report = compare_impact(self.first, after)
        right = report["impact"]
        self.assertEqual(right["flows"][0]["delta"], "125000000000000000")
        self.assertEqual([(r["event_id"], r["change"]) for r in right["follow_up"]],
                         [("fixture:eth:1", "left queue"), ("fixture:eth:5", "entered queue")])
        reverse = compare_impact(after, self.first)["impact"]
        self.assertEqual(reverse["flows"][0]["delta"], "-125000000000000000")
        self.assertEqual(reverse["follow_up"][0]["change"], "entered queue")
        self.assertIn("Linked net changes", render_text(report))
        self.assertIn("Review queue changes", render_html(report))
        self.assertIsNone(compare_impact(self.first, changed(after, lambda c: c.update(title="Other")))["impact"])

    def test_impact_counts_one_receipt_and_keeps_new_reasons(self):
        rule = self.work.create_rule(self.wid, "Again", "in", "native", "0")["id"]
        self.work.evaluate(self.wid)
        for alert in self.work.inbox(self.wid):
            if alert["rule_id"] == rule:
                self.work.attach(self.cid, alert["id"])
            self.work.triage(alert["id"], "reviewed" if alert["rule_id"] == rule else "dismissed")
        impact = compare_impact(self.first, self.work.export(self.cid))["impact"]
        self.assertEqual(impact["flows"][0]["delta"], "0")
        self.assertEqual(impact["follow_up"][0]["change"], "reason changed")
        self.assertEqual(impact["follow_up"][0]["after"], ["mixed decisions"])

    def test_recipient_reports_for_a_series_and_two_copies(self):
        import subprocess
        import sys
        folder = Path(self.temp.name)
        program = Path(__file__).resolve().parents[1] / "compare_cases.py"

        def save(name, packet):
            path = folder / name
            path.write_text(json.dumps(packet), encoding="utf-8")
            return path

        def run(*args):
            # A redirected Windows console uses a code page without arrows.
            return subprocess.run([sys.executable, str(program), *args], cwd=folder, encoding="utf-8",
                                  env={**os.environ, "PYTHONIOENCODING": "cp1252"}, capture_output=True, timeout=10)

        first = save("first.json", self.first)
        alert = self.first["case"]["alerts"][0]["id"]
        self.work.triage(alert, "reviewed")
        left = save("left.json", self.work.export(self.cid))
        self.work.triage(alert, "dismissed")
        right = save("right.json", self.work.export(self.cid))
        for mode in ("text", "html"):
            series = run(first, left, "--then", first, "--format", mode)
            branches = run(left, right, "--base", first, "--format", mode)
            self.assertEqual((series.returncode, branches.returncode), (0, 0), series.stderr + branches.stderr)
            for phrase in ("Step 2", "reverse-consistent", "left queue", "entered queue", "fixture:eth:1"):
                self.assertIn(phrase, series.stdout)
            for phrase in ("Disagreements", "reviewed", "dismissed", "ETH credit", "fixture:eth:1"):
                self.assertIn(phrase, branches.stdout)
            self.assertNotIn("<script", branches.stdout)
            self.assertIn("Reverses step", series.stdout)
            one = run(left, first, "--base", first, "--format", mode)
            self.assertIn("No new decision", one.stdout)
            self.assertIn("Disagreements on 0", one.stdout)
            if mode == "text":
                self.assertIn("entered queue | none | unreviewed | 1", series.stdout)
                self.assertIn(" | 1", next(s for s in series.stdout.splitlines() if "entered queue" in s))
        target = folder / "review.html"
        args = [left, right, "--base", first, "--format", "html", "-o", target]
        self.assertEqual(run(*args).returncode, 0)
        original = target.read_bytes()
        self.assertEqual(run(*args).returncode, 1)
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(run(first, left, "--base", right, "--format", "html").returncode, 1)
        self.assertEqual(run(first, first, "--then", left, "--then", first, "--format", "html").returncode, 0)

    def test_series_withholds_incompatible_impact_in_reader_reports(self):
        from compare_cases import render_html, render_text
        from watch_compare import compare_series
        later = self.progressed()
        other = changed(later, lambda c: c.update(title="Unrelated"))
        report = compare_series([self.first, later, other])
        for render in (render_text, render_html):
            self.assertIn("Step 2 · Impact withheld", render(report))
            self.assertIn("125000000000000000", render(report))

    def test_decision_disputes_require_changes_on_both_copies(self):
        from watch_compare import compare_branches
        alert = self.first["case"]["alerts"][0]["id"]
        self.work.triage(alert, "reviewed")
        left = self.work.export(self.cid)
        self.work.triage(alert, "dismissed")
        right = self.work.export(self.cid)
        report = compare_branches(self.first, left, right)
        self.assertEqual(report["disagreements"], [alert])
        self.assertEqual([r["status"] for r in report["decisions"][0]["right"]], ["reviewed", "dismissed"])
        for a, b, outcome in [(left, left, "same status"), (left, self.first, "left only"),
                              (self.first, right, "right only")]:
            report = compare_branches(self.first, a, b)
            self.assertEqual(report["decisions"][0]["outcome"], outcome)
            self.assertEqual(report["disagreements"], [])

    def test_progressed_and_reversed_real_snapshots(self):
        after = self.progressed()
        prior_copy = copy.deepcopy(self.first)
        delta = compare(self.first, after)
        self.assertEqual(self.first, prior_copy)
        self.assertEqual(json.loads(json.dumps(delta)), delta)
        self.assertEqual(delta["relationship"], "forward-consistent")
        self.assertEqual(delta["before"]["sha256"], self.first["sha256"])
        self.assertEqual(delta["after"]["sha256"], after["sha256"])
        self.assertEqual(delta["coverage"]["observed_gained"], [[START+4, END]])
        self.assertEqual(delta["coverage"]["empty_gained"], [[END, END]])
        self.assertEqual(delta["after"]["counts"]["observed_events"], 6)
        self.assertEqual(delta["after"]["counts"]["attached_unique_events"], 2)
        self.assertEqual(delta["after"]["counts"]["attached_alerts"], 2)
        attachment = delta["alerts"]["added"][0]
        self.assertEqual((attachment["event_id"], attachment["rule_name"], attachment["direction"],
                          attachment["raw_amount"],attachment["min_raw"]),
                         ("fixture:eth:5","ETH credit","in","125000000000000000","10"))
        self.assertEqual(attachment["evidence_sha256"], after["case"]["alerts"][1]["evidence_sha256"])
        self.assertEqual(attachment["triage"][0]["status"], "new")
        self.assertEqual(delta["alerts"]["triage_changes"][0]["after_only"][0]["status"], "reviewed")
        self.assertEqual(delta["history"]["common_prefix"], 2)
        self.assertEqual([h["action"] for h in delta["history"]["after_only"]], ["attached","note","closed"])
        self.assertEqual(delta["history"]["after_only"][1]["text"], "Review the second window.")
        self.assertEqual(delta["history"]["after_only"][1]["sha256"], digest(after["case"]["history"][3]))
        reverse = compare(after,self.first)
        self.assertEqual(reverse["relationship"], "reverse-consistent")
        self.assertEqual(reverse["coverage"]["observed_lost"], delta["coverage"]["observed_gained"])
        self.assertEqual(reverse["history"]["before_only"], delta["history"]["after_only"])

    def test_local_id_and_identical_hashes_do_not_prove_origin(self):
        _, independent, _, _, cid = self.setup_case("independent")
        other = independent.export(cid)
        self.assertEqual(self.first, other)
        self.assertEqual(compare(self.first, other)["relationship"], "identical")
        self.assertEqual(compare(self.first, other)["origin"], "unproven")
        self.assertEqual(compare(self.first, other)["direction_evidence"], "none")

    def test_changed_opening_anchor_or_case_creation_suppresses_cross_scope_deltas(self):
        when = "2026-11-30T13:00:00+00:00"
        variants = [
            ("case_created_at", changed(self.first, lambda c:c.update(created_at=when))),
            ("opening_sha256", changed(self.first, lambda c:c["history"][0].update(at=when))),
        ]
        self.collection.run(self.wid)
        alert = self.work.inbox(self.wid)[0]["id"]
        second = self.work.open_case(alert,"Other case")
        variants.append(("case_id",self.work.export(second["id"])))
        for field, packet in variants:
            with self.subTest(field=field):
                delta=compare(self.first,packet)
                self.assertEqual(delta["relationship"],"different-scope")
                self.assertIn(field,delta["scope_differences"])
                self.assertIsNone(delta["coverage"])
                self.assertIsNone(delta["history"])
                self.assertIsNone(delta["alerts"])
                self.assertEqual(delta["conflicts"],[])

    def test_reversible_metadata_alone_has_no_direction(self):
        self.collection.rename(self.wid,"New watch")
        self.work.set_rule(self.rid, False)
        after = self.work.export(self.cid)
        for left,right in [(self.first,after),(after,self.first)]:
            delta = compare(left,right)
            self.assertEqual(delta["relationship"],"order-indeterminate")
            self.assertEqual(delta["direction_evidence"],"undetermined")
            self.assertEqual(delta["metadata_changes"][0]["field"],"watch_name")
            self.assertEqual(delta["rules"]["enabled_changes"][0]["id"],self.rid)

    def test_immutable_rule_or_case_title_changes_conflict(self):
        for kind, edit in [
            ("immutable-case-title-changed", lambda c:c.update(title="Unrelated investigation")),
            ("rule-definition-changed",lambda c:c["alerts"][0]["rule"].update(min_raw="11"))]:
            other = changed(self.first,edit)
            self.assertTrue(verify(other))
            delta = compare(self.first,other)
            self.assertEqual(delta["relationship"],"divergent")
            self.assertIn(kind,{f["kind"] for f in delta["conflicts"]})

    def test_history_fork_discloses_each_note_without_duplicating_unchanged_notes(self):
        self.work.note(self.cid,"Common note")
        self.work.note(self.cid,"Alpha note")
        left = self.work.export(self.cid)
        right = changed(left,lambda c:c["history"][-1].update(text="Beta note"))
        delta = compare(left,right)
        self.assertEqual(delta["relationship"],"divergent")
        self.assertEqual(delta["history"]["before_only"][0]["text"],"Alpha note")
        self.assertEqual(delta["history"]["after_only"][0]["text"],"Beta note")
        self.assertNotIn("Common note",json.dumps(delta))
        self.assertIn("case-history-rewrite",{f["kind"] for f in delta["conflicts"]})

    def test_triage_fork_and_append_detected_independently_of_case_history(self):
        aid = self.first["case"]["alerts"][0]["id"]
        self.work.triage(aid,"reviewed")
        left=self.work.export(self.cid)
        self.assertEqual(compare(self.first,left)["relationship"],"forward-consistent")
        def edit(c):
            a=c["alerts"][0]
            a.update(status="dismissed")
            a["triage"][-1]["status"]="dismissed"
        right=changed(left,edit)
        delta=compare(left,right)
        self.assertEqual(delta["relationship"],"divergent")
        self.assertEqual(delta["alerts"]["status_changes"],[{"id":aid,"before":"reviewed","after":"dismissed"}])
        self.assertEqual(delta["conflicts"][0]["kind"],"triage-rewrite")

    def test_shared_witness_time_cannot_be_rewritten(self):
        def edit(c):
            a=c["alerts"][0]
            a["evidence"]["witness"]["observed_at"]="2026-11-30T12:00:01+00:00"
            a["evidence_sha256"]=digest(a["evidence"])
        right=changed(self.first,edit)
        delta=compare(self.first,right)
        self.assertEqual(delta["relationship"],"divergent")
        self.assertEqual({f["kind"] for f in delta["conflicts"]},{"event-witness-changed","block-witness-changed"})

    def test_mixed_direction_evidence_is_divergent(self):
        self.collection.run(self.wid)
        left=self.work.export(self.cid)
        self.work.note(self.cid,"Appended after the complete scan.")
        right=changed(self.work.export(self.cid),
                      lambda c:c.update(coverage=copy.deepcopy(self.first["case"]["coverage"])))
        delta=compare(left,right)
        self.assertEqual(delta["relationship"],"divergent")
        self.assertIn({"kind":"mixed-order","directions":["forward","reverse"]},delta["conflicts"])

    def test_multiple_alerts_linking_one_event_preserve_denominators(self):
        second=self.work.create_rule(self.wid,"Another credit","in","native","9")["id"]
        self.work.evaluate(self.wid)
        alert=next(a for a in self.work.inbox(self.wid) if a["rule_id"]==second)
        self.work.attach(self.cid,alert["id"])
        after=self.work.export(self.cid)
        delta=compare(self.first,after)
        self.assertEqual(delta["relationship"],"forward-consistent")
        counts=delta["after"]["counts"]
        self.assertEqual((counts["observed_events"],counts["attached_alerts"],counts["attached_unique_events"]), (3,2,1))

    def test_rpc_aggregate_counts_and_occupancy_must_fit_both_snapshots(self):
        def crawler(address, *, start, end, **unused):
            rows = []
            for event in sample_events():
                if not start <= event["block_number"] <= end:
                    continue
                suffix = "native" if event["log_index"] is None else str(event["log_index"])
                event.update(status="confirmed", id=f"eip155:1:{event['tx_hash']}:{suffix}")
                if event["contract"]:
                    event.update(asset="eip155:1/erc20:"+event["contract"], decimals=None)
                rows.append(event)
            headers = [dict(number=h,hash=_fixture_hash(h),parent_hash=_fixture_hash(h-1)) for h in range(start,end+1)]
            return dict(chain_id=1,address=address,from_block=start,to_block=end,events=rows,blocks=headers,
                        coverage="Controlled RPC fixture",provider="operator-approved RPC",provider_finalized_block=END)
        store=Store(Path(self.temp.name)/"rpc.sqlite")
        rpc=Collection(store,"https://ethereum-rpc.publicnode.com",crawler=crawler)
        cw=Casework(store,rpc)
        rpc.after_window=cw.evaluate_in
        wid=rpc.create_watch("Fixture RPC","rpc",DEMO_ADDRESS,START,END)["id"]
        cw.create_rule(wid,"Credit","in","native","0")
        rpc.run(wid)
        cid=cw.open_case(cw.inbox(wid)[0]["id"],"Locally supplied evidence")["id"]
        early=cw.export(cid)
        rpc.run(wid)
        later=cw.export(cid)
        self.assertEqual(compare(early,later)["relationship"],"forward-consistent")
        # Three newly nonempty blocks cannot account for just one additional event.
        incompatible=changed(early,lambda c:c["coverage"].update(event_count=5))
        for left,right in ((incompatible,later),(later,incompatible)):
            delta=compare(left,right)
            self.assertEqual(delta["relationship"],"divergent")
            self.assertIn("incompatible-observed-event-counts",{f["kind"] for f in delta["conflicts"]})
        # A singly verified RPC claim of emptiness contradicts an earlier observed nonempty block.
        occupancy=changed(later,lambda c:c["coverage"].update(empty_ranges=[[START,START],[START+2,START+2],[END,END]]))
        delta=compare(early,occupancy)
        self.assertIn({"kind":"observed-block-occupancy-changed","ranges":[[START+2,START+2]]},delta["conflicts"])

    def test_appended_triage_cannot_predate_a_previously_seen_global_triage_id(self):
        self.collection.run(self.wid)
        aid=self.work.inbox(self.wid)[0]["id"]
        self.work.attach(self.cid,aid)
        before=changed(self.work.export(self.cid),lambda c:c["alerts"][1]["triage"][0].update(id=100))
        def append(c):
            a=c["alerts"][0]
            a["triage"].append(dict(id=50,status="reviewed",at="2026-11-30T12:00:05+00:00"))
            a.update(triage_total=2,status="reviewed")
        after=changed(before,append)
        for left,right in ((before,after),(after,before)):
            delta=compare(left,right)
            self.assertEqual(delta["relationship"],"divergent")
            self.assertIn("triage-append-before-known-id",{f["kind"] for f in delta["conflicts"]})

    def test_invalid_inputs_name_the_failing_side(self):
        corrupt=copy.deepcopy(self.first)
        corrupt["case"]["title"]="Edited without recomputing checksum"
        for bad in (None,{},[],corrupt):
            with self.subTest(value=type(bad).__name__):
                with self.assertRaisesRegex(ValueError,"Invalid before case packet"):
                    compare(bad,self.first)
                with self.assertRaisesRegex(ValueError,"Invalid after case packet"):
                    compare(self.first,bad)
