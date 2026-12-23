"""End-to-end watch workflows across separate server processes, using only bundled samples."""
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest

from store import DEMO_ADDRESS


ROOT = Path(__file__).resolve().parents[1]


class WatchHTTP(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "index.sqlite3"
        self.start()
        self.addCleanup(self.stop)

    def start(self):
        env = dict(os.environ)
        env.pop("VISION_RPC_URL", None)
        self.proc = subprocess.Popen(
            [sys.executable, "-u", str(ROOT / "app.py"), "--port", "0", "--db", str(self.db)],
            env=env, stdout=subprocess.PIPE, text=True)
        banner = self.proc.stdout.readline()
        match = re.search(r"http://127.0.0.1:(\d+)", banner)
        self.assertIsNotNone(match, banner)
        self.port = int(match.group(1))

    def stop(self):
        self.proc.kill()
        self.proc.wait(timeout=5)
        self.proc.stdout.close()

    def call(self, path, data=None, *, headers=None, method=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            options = {"Content-Type": "application/json", **(headers or {})}
            conn.request(method or ("GET" if data is None else "POST"), "/api/watch/" + path,
                         body=json.dumps(data) if data is not None else None, headers=options)
            response = conn.getresponse()
            payload = response.read()
            return response.status, json.loads(payload) if response.getheader("Content-Type", "").startswith("application/json") else payload
        finally:
            conn.close()

    def ok(self, path, data=None):
        code, result = self.call(path, data)
        self.assertIn(code, (200, 201), result)
        return result

    def watch(self, source="synthetic"):
        return self.ok("create", dict(name="Audit sample", source=source, address=DEMO_ADDRESS,
                       start=1100000, end=1100007))["id"]

    def test_filter_cases_by_attached_rule_and_group_events_before_paging(self):
        wid = self.watch()
        for name in ("Alpha", "Beta"):
            self.ok("rule", dict(watch_id=wid, name=name, asset="native", direction="any", min_raw="0"))
        for _ in range(2):
            self.ok("advance", {"watch_id": wid})
        alerts = self.ok(f"inbox/{wid}")
        path = f"inbox/{wid}?group=event"
        rows = self.ok(path)
        self.assertEqual(len(rows), 3)
        self.assertEqual([row["alerts"] for row in rows], [2, 2, 2])
        self.assertEqual(self.ok(path + "&before=" + str(rows[0]["id"])), rows[1:])
        self.assertEqual(self.call(path.replace("event", "unknown"))[0], 400)
        a, b = alerts[0], next(x for x in alerts if x["rule_id"] != alerts[0]["rule_id"]
                               and x["event_id"] != alerts[0]["event_id"])
        case = self.ok("open-many", dict(watch_id=wid, title="Cross check", alert_ids=[a["id"], b["id"]]))
        self.ok("triage", dict(alert_id=a["id"], status="reviewed"))
        self.assertEqual(self.ok(path)[0]["new_alerts"], 1)
        self.assertEqual(self.ok(path + "&linked=yes")[0]["cases"], 1)
        query = f"cases/{wid}?rule={a['rule_id']}&status=open&q=Cross"
        self.assertEqual(self.ok(query + "&event=" + a["event_id"]), [case])
        self.assertEqual(self.ok(query + "&event=" + b["event_id"]), [])
        self.assertEqual(self.ok(query + "&context=yes&before=99&event=" + a["event_id"])[0]["id"], case["id"])

    def test_attach_selection_is_atomic_and_repeatable(self):
        wid = self.watch()
        for n in range(12):
            self.ok("rule", dict(watch_id=wid, name=str(n), asset="native", direction="any", min_raw="0"))
        for _ in range(2):
            self.ok("advance", {"watch_id": wid})
        ids = [a["id"] for a in self.ok(f"inbox/{wid}")]
        cid = self.ok("open-many", dict(watch_id=wid, title="First", alert_ids=ids[:30]))["id"]
        self.ok("open", dict(alert_id=ids[-1], title="Other"))
        before = self.ok(f"export/{cid}")
        for selected in (ids[30:33], [ids[30], ids[-1]], [ids[30], ids[30]], []):
            code, _ = self.call("attach-many", dict(case_id=cid, alert_ids=selected))
            self.assertEqual(code, 400)
            self.assertEqual(self.ok(f"export/{cid}"), before)
        request = dict(case_id=cid, alert_ids=ids[29:32])
        self.ok("attach-many", request)
        after = self.ok(f"export/{cid}")
        self.assertEqual([r["alert_id"] for r in after["case"]["history"][1:]], ids[:32])
        self.ok("attach-many", request)
        self.assertEqual(self.ok(f"export/{cid}"), after)

    def test_killed_process_resume_rules_case_and_offline_packet(self):
        wid = self.watch()
        self.ok("rule", dict(watch_id=wid, name="Incoming ETH", asset="native", direction="in", min_raw="1"))
        first = self.ok("advance", {"watch_id":wid})
        self.assertEqual(first["next_block"], 1100004)
        self.assertEqual(first["coverage"]["unobserved_ranges"], [[1100004,1100007]])
        initial = self.ok(f"inbox/{wid}")
        self.assertEqual(len(initial), 1)
        cid = self.ok("open", dict(alert_id=initial[0]["id"], title="Incoming receipts"))["id"]
        self.ok("note", dict(case_id=cid, text="Check second window."))
        self.stop()
        self.start()
        saved = self.ok(f"overview/{wid}")
        self.assertEqual(saved, first)
        before = self.ok(f"replay/{wid}?start=1100004&end=1100004")
        self.assertEqual(before["coverage"]["observed_blocks"], 0)
        result = self.ok("advance", {"watch_id":wid})
        self.assertEqual(result["state"], "complete")
        alerts = self.ok(f"inbox/{wid}?status=new")
        self.assertEqual(len(alerts), 2)
        second = alerts[0]["id"]
        self.ok("triage", dict(alert_id=second, status="reviewed"))
        self.ok("attach", dict(case_id=cid, alert_id=second))
        self.ok("case-state", dict(case_id=cid, status="closed"))
        self.assertEqual(self.ok("evaluate", {"watch_id":wid})["created"], 0)
        self.assertEqual(self.ok(f"cases/{wid}")[0]["status"], "closed")
        packet = self.ok(f"export/{cid}")
        self.assertEqual(packet["case"]["coverage"]["empty_ranges"], [[1100000,1100000],[1100007,1100007]])
        self.assertEqual(len(packet["case"]["alerts"]), 2)
        path = self.db.with_suffix(".json")
        path.write_text(json.dumps(packet))
        self.stop()
        check = subprocess.run([sys.executable, str(ROOT/"watch_cases.py"), "--verify", str(path)], capture_output=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.start()
        self.assertEqual(self.ok(f"export/{cid}"), packet)

    def test_schedule_runs_due_window_on_reopen_and_archiving_pauses(self):
        wid = self.watch()
        self.ok("schedule", dict(watch_id=wid, interval_seconds=60))
        self.stop()
        self.start()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            active = self.ok(f"overview/{wid}")
            if active["coverage"]["observed_blocks"]:
                break
            time.sleep(0.1)
        self.assertEqual(active["coverage"]["observed_blocks"], 4)
        self.assertEqual(active["interval_seconds"], 60)
        archived = self.ok("archive", dict(watch_id=wid, archived=True))
        self.assertTrue(archived["archived"])
        self.assertIsNone(archived["next_due"])
        self.assertEqual(self.call("advance", {"watch_id":wid})[0], 400)
        self.ok("archive", dict(watch_id=wid, archived=False))
        self.assertEqual(self.ok("advance", {"watch_id":wid})["state"], "complete")

    def test_api_boundaries_and_explicit_unavailable_provider(self):
        wid = self.watch("rpc")
        for path, body, headers, code in [
            ("advance", {"watch_id":wid}, {"Origin":"https://foreign.example"}, 403),
            ("advance", {"watch_id":wid}, {"Host":"foreign.example"}, 403),
            ("advance", {"watch_id":wid}, {"Sec-Fetch-Site":"cross-site"}, 403),
            ("advance", {"watch_id":wid}, {"Content-Type":"text/plain"}, 415),
            ("advance", {"watch_id":wid,"rpc_url":"https://example.com"}, {}, 400),
            ("advance", {"watch_id":True}, {}, 400),
            ("schedule", {"watch_id":wid,"interval_seconds":1}, {}, 400),
            (f"replay/{wid}?start=0&end=1", None, {}, 400),
            (f"replay/{wid}?start=1100000&start=1100000&end=1100001", None, {}, 400),
            ("list?address=anything", None, {}, 400),
        ]:
            with self.subTest(path=path, headers=headers):
                self.assertEqual(self.call(path, body, headers=headers)[0], code)
        self.assertEqual(self.call("advance", {"watch_id":wid}, method="PUT")[0], 501)
        withheld = self.ok("advance", {"watch_id":wid})
        self.assertEqual(withheld["state"], "failed")
        self.assertEqual(withheld["next_block"], 1100000)
        self.assertEqual(withheld["coverage"]["observed_blocks"], 0)
        self.assertEqual(self.ok(f"inbox/{wid}"), [])

    def test_unassigned_queue_and_cross_rule_case_lookup(self):
        wid = self.watch()
        for name in ("First", "Second"):
            self.ok("rule", dict(watch_id=wid, name=name, asset="native", direction="any", min_raw="1"))
        self.ok("advance", {"watch_id":wid})
        rows = self.ok(f"inbox/{wid}")
        linked = [r for r in rows if r["event_id"] == "fixture:eth:1"]
        self.assertEqual(len(linked), 2)
        cases = [self.ok("open", dict(alert_id=r["id"], title=r["rule_name"]))["id"] for r in linked]
        self.ok("case-state", dict(case_id=cases[0], status="closed"))
        self.assertEqual(len(self.ok(f"inbox/{wid}?linked=no&status=new")), 2)
        self.assertEqual([r["case_id"] for r in self.ok(f"inbox/{wid}?linked=yes")], cases)
        self.assertEqual(self.call(f"inbox/{wid}?linked=wrong")[0], 400)
        query = f"cases/{wid}?event=fixture:eth:1"
        self.assertEqual([r["id"] for r in self.ok(query)], cases[::-1])
        self.assertEqual(self.ok(query + "0"), [])
        self.assertEqual(self.ok(query + "&status=open&q=" + linked[1]["rule_name"])[0]["id"], cases[1])
        self.assertEqual(self.ok(query + "&before=" + str(cases[1]))[0]["id"], cases[0])
        self.assertEqual(self.call(query + "&event=x")[0], 400)

    def test_match_evidence_and_exact_event_alerts(self):
        wid = self.watch()
        for name in ("First", "Second"):
            self.ok("rule", dict(watch_id=wid, name=name, asset="native", direction="any", min_raw="1"))
        self.ok("advance", {"watch_id": wid})
        rows = self.ok(f"inbox/{wid}")
        event = "fixture:eth:1"
        expected = [r["id"] for r in rows if r["event_id"] == event]
        self.assertEqual(len(expected), 2)
        cid = self.ok("open", dict(alert_id=expected[0], title="Archive"))["id"]
        for text in ("Early Straße 20%_A", "Last Straße 20%_A", "Unrelated"):
            self.ok("note", dict(case_id=cid, text=text))
        query = f"cases/{wid}?q=STRASSE+20%25_a"
        self.assertNotIn("matched_note", self.ok(query)[0])
        event_query = f"inbox/{wid}?event={event}"
        context = query + "&context=yes"
        self.assertEqual([r["id"] for r in self.ok(event_query)], expected)
        self.assertEqual([r["id"] for r in self.ok(event_query + "&linked=no")], expected[1:])
        self.assertEqual([r["id"] for r in self.ok(event_query + f"&before={expected[0]}")], expected[1:])
        full = event_query + f"&before={expected[0]}&linked=no&status=new&rule=" + str(
            next(r["rule_id"] for r in rows if r["id"] == expected[1]))
        self.assertEqual([r["id"] for r in self.ok(full)], expected[1:])
        self.assertEqual(self.ok(event_query + "0"), [])
        self.assertEqual(len(self.ok(context + f"&status=open&event={event}&before={cid+1}")), 1)
        self.assertEqual(self.ok(context)[0]["matched_note"], "Last Straße 20%_A")
        self.assertFalse(self.ok(context)[0]["matched_title"])
        title = self.ok(f"cases/{wid}?q=ARCHIVE&context=yes")[0]
        self.assertTrue(title["matched_title"])
        self.assertIsNone(title["matched_note"])
        self.assertEqual(self.ok(context + f"&before={cid}"), [])
        for path in (event_query + "&event=x", f"inbox/{wid}?event=+", f"cases/{wid}?context=yes",
                     query + "&context=x", context + "&context=yes"):
            self.assertEqual(self.call(path)[0], 400)

    def test_rule_queue_and_literal_case_search(self):
        wid = self.watch()
        for name in ("First", "Second"):
            rule = self.ok("rule", dict(watch_id=wid, name=name, asset="native", direction="any", min_raw="1"))
        self.ok("advance", {"watch_id": wid})
        self.ok("rule-state", dict(rule_id=rule["id"], enabled=False))
        alerts = self.ok(f"inbox/{wid}")
        matches = [a["id"] for a in alerts if a["rule_id"] == rule["id"]]
        queue = f"inbox/{wid}?rule={rule['id']}&status=new"
        self.assertEqual(len(matches), 2)
        self.assertEqual([a["id"] for a in self.ok(queue)], matches)
        self.assertEqual([a["id"] for a in self.ok(queue + f"&before={matches[0]}")], matches[1:])
        self.ok("triage", dict(alert_id=matches[0], status="reviewed"))
        self.assertEqual([a["id"] for a in self.ok(queue)], matches[1:])
        case = self.ok("open", dict(alert_id=matches[0], title="Archive"))
        for _ in range(2):
            self.ok("note", dict(case_id=case["id"], text="Straße 20%_A"))
        self.ok("case-state", dict(case_id=case["id"], status="closed"))
        self.ok("open", dict(alert_id=matches[1], title="Straße 20XA"))
        query = f"cases/{wid}?q=STRASSE+20%25_a"
        self.assertEqual([r["id"] for r in self.ok(query)], [case["id"]])
        self.assertEqual(self.ok(query + "&status=open"), [])
        self.assertEqual(self.ok(query + "&status=closed"), self.ok(f"cases/{wid}?q=archive"))
        for bad in (query + "&q=x", queue + "&rule=1", f"cases/{wid}?status=new", f"cases/{wid}?q=+",
                    f"inbox/{wid}?rule=0", f"inbox/{wid}?q=archive", f"cases/{wid}?rule=0"):
            self.assertEqual(self.call(bad)[0], 400)

    def test_pending_blocks_exclude_unobserved_and_include_empty_blocks(self):
        wid = self.watch()
        self.ok("advance", dict(watch_id=wid))
        rule = self.ok("rule", dict(watch_id=wid, name="Incoming", asset="native", direction="in", min_raw="1"))
        report = f"rule-coverage/{wid}"
        self.assertEqual(self.ok(report)["rules"][0]["pending_ranges"], [[1100000, 1100003]])
        self.ok("advance", dict(watch_id=wid))
        self.assertEqual(self.ok(report)["rules"][0]["pending_blocks"], 0)
        self.ok("evaluate-rule", dict(watch_id=wid, rule_id=rule["id"]))
        self.assertEqual(self.ok(report)["rules"][0]["pending_ranges"], [])

    def test_explanations_distinguish_ineligible_and_pending_from_hit(self):
        wid = self.watch()
        self.ok("advance", dict(watch_id=wid))
        for name, side, minimum in [("In", "in", "1"), ("Larger", "out", "2500000000000000001")]:
            self.ok("rule", dict(watch_id=wid, name=name, asset="native", direction=side, min_raw=minimum))
        path = f"explain/{wid}?event=fixture:eth:1"
        rules = self.ok(path)["rules"]
        self.assertFalse(rules[0]["evaluated"])
        self.assertEqual(rules[0]["reasons"], [])
        self.assertEqual(rules[1]["reasons"], ["direction", "below minimum"])
        self.assertEqual(self.ok(f"inbox/{wid}"), [])
        self.ok("evaluate", dict(watch_id=wid))
        self.assertEqual(self.ok(path)["rules"][0]["alert"]["status"], "new")
        self.assertEqual(self.call(path + "&event=fixture:eth:1")[0], 400)
        self.assertEqual(self.call(f"explain/{wid}?event=fixture:eth:5")[0], 400)

    def test_rule_impact_replays_both_predicates_without_requiring_alerts(self):
        wid = self.watch()
        self.ok("advance", dict(watch_id=wid))
        self.ok("advance", dict(watch_id=wid))
        rule = self.ok("rule", dict(watch_id=wid, name="In", direction="in", asset="native", min_raw="1"))
        proposal = dict(watch_id=wid, rule_id=rule["id"], direction="any",
                        asset="native", min_raw="500000000000000000")
        change = self.ok("compare-rule", proposal)
        for key, index in [("retained", 1), ("added", 2), ("removed", 5)]:
            self.assertEqual([e["event_id"] for e in change[key]], [f"fixture:eth:{index}"])
        self.assertEqual(self.ok(f"inbox/{wid}"), [])
        self.assertEqual(self.call("compare-rule", dict(proposal, watch_id=self.watch()))[0], 400)
        self.assertEqual(self.call("compare-rule", dict(proposal, min_raw="1.5"))[0], 400)

    def test_replacement_rechecks_coverage_and_preserves_the_reviewed_alert(self):
        wid = self.watch()
        rule = self.ok("rule", dict(watch_id=wid, name="In", direction="in", asset="native", min_raw="1"))
        draft = dict(watch_id=wid, rule_id=rule["id"], direction="out", asset="native", min_raw="1")
        self.ok("advance", dict(watch_id=wid))
        partial = self.ok("compare-rule", draft)
        self.ok("advance", dict(watch_id=wid))
        old = f"inbox/{wid}?rule={rule['id']}"
        self.ok("triage", dict(alert_id=self.ok(old)[0]["id"], status="reviewed"))
        history = self.ok(old)
        replace = dict(draft, name="Out", revision=partial["revision"])
        self.assertEqual(self.call("replace-rule", replace)[0], 400)
        replace["revision"] = self.ok("compare-rule", draft)["revision"]
        self.assertEqual(self.call("replace-rule", dict(replace, name="In"))[0], 400)
        self.assertEqual(self.ok(f"rules/{wid}"), [rule])
        result = self.ok("replace-rule", replace)
        self.assertEqual(result["created"], 1)
        self.assertEqual(self.ok(old), history)
        self.assertEqual(self.call("replace-rule", replace)[0], 400)
        self.assertEqual([r["enabled"] for r in self.ok(f"rules/{wid}")], [False, True])

    def test_unsaved_rule_preview_and_independent_evaluation(self):
        wid = self.watch()
        self.ok("advance", {"watch_id": wid})
        draft = dict(watch_id=wid, direction="in", asset="native", min_raw="125000000000000000")
        first = self.ok("preview", draft)
        self.assertEqual(first["coverage"]["observed_blocks"], 4)
        self.assertEqual([m["event_id"] for m in first["matches"]], ["fixture:eth:1"])
        self.ok("advance", {"watch_id": wid})
        both = self.ok("preview", draft)
        self.assertEqual([m["event_id"] for m in both["matches"]], ["fixture:eth:1", "fixture:eth:5"])
        self.assertEqual(self.ok(f"rules/{wid}"), [])
        self.assertEqual(self.ok(f"inbox/{wid}"), [])
        self.assertEqual(self.call("preview", dict(draft, min_raw="1.5"))[0], 400)
        receipts = self.ok("rule", dict(draft, name="Receipts"))
        self.ok("rule", dict(draft, direction="out", name="Outgoing"))
        target = dict(watch_id=wid, rule_id=receipts["id"])
        self.assertEqual(self.call("evaluate-rule", dict(target, watch_id=self.watch()))[0], 400)
        self.ok("rule-state", dict(rule_id=receipts["id"], enabled=False))
        self.assertEqual(self.call("evaluate-rule", target)[0], 400)
        self.ok("rule-state", dict(rule_id=receipts["id"], enabled=True))
        self.assertEqual(self.ok("evaluate-rule", target)["created"], 2)
        self.assertEqual(self.ok("evaluate-rule", target)["created"], 0)
        self.assertEqual({a["rule_id"] for a in self.ok(f"inbox/{wid}")}, {receipts["id"]})
        self.assertEqual(self.ok("evaluate", {"watch_id": wid})["created"], 1)

    def test_selected_alerts_keep_history_and_refuse_mixed_groups(self):
        wid = self.watch()
        self.ok("rule", dict(watch_id=wid, name="All", direction="any", asset="native", min_raw="1"))
        for _ in range(2):
            self.ok("advance", {"watch_id": wid})
        a, b, other = [r["id"] for r in self.ok(f"inbox/{wid}")]
        group = dict(watch_id=wid, alert_ids=[a, b])
        review = dict(group, status="reviewed")
        self.assertEqual(self.ok("triage-many", review)["changed"], 2)
        self.assertEqual(self.ok("triage-many", review)["changed"], 0)
        self.assertEqual(self.call("triage-many", dict(review, alert_ids=[other, 999]))[0], 400)
        self.assertEqual([r["id"] for r in self.ok(f"inbox/{wid}?status=new")], [other])
        case = self.ok("open-many", dict(group, title="Both"))
        invalid = dict(group, title="Cannot take an attached alert", alert_ids=[other, b])
        self.assertEqual(self.call("open-many", invalid)[0], 400)
        self.assertEqual(self.ok(f"cases/{wid}"), [case])
        evidence = self.ok(f"export/{case['id']}")["case"]
        self.assertEqual({r["id"] for r in evidence["alerts"]}, {a, b})
        self.assertEqual([r["triage_total"] for r in evidence["alerts"]], [2, 2])

    def test_rule_map_includes_unmatched_and_overlapping_events_without_evaluation(self):
        wid = self.watch()
        for _ in range(2):
            self.ok("advance", dict(watch_id=wid))
        rules = [self.ok("rule", dict(watch_id=wid, name=side, direction=side, asset="native", min_raw="0"))
                 for side in ("any", "in")]
        path = f"rule-map/{wid}"
        report = self.ok(path)
        self.assertEqual([r["event_id"] for r in report["multiple"]], ["fixture:eth:1", "fixture:eth:5"])
        self.assertEqual(report["multiple"][0]["rule_ids"], [r["id"] for r in rules])
        self.assertEqual([r["event_id"] for r in report["single"]], ["fixture:eth:2"])
        self.assertEqual([r["event_id"] for r in report["unmatched"]], [f"fixture:eth:{n}" for n in (3,4,6)])
        self.assertEqual(self.ok(f"inbox/{wid}"), [])
        self.ok("evaluate", dict(watch_id=wid))
        self.ok("rule-state", dict(rule_id=rules[1]["id"], enabled=False))
        self.assertEqual(self.ok(path)["multiple"], [])
        self.assertEqual(len(self.ok(f"inbox/{wid}")), 5)

    def test_pending_evaluations_count_distinct_observed_heights_and_enabled_rules(self):
        source, wid = self.watch(), self.watch()
        self.ok("advance", dict(watch_id=wid))
        for side in ("in", "out"):
            self.ok("rule", dict(watch_id=source, name=side, direction=side, asset="native", min_raw="0"))
        self.ok("copy-rules", dict(watch_id=wid, source_id=source))
        a, b = self.ok(f"rules/{wid}")
        path = "pending-evaluations"
        self.assertEqual(self.ok(path), [dict(watch_id=wid, pending_rules=2, pending_blocks=4)])
        self.ok("evaluate-rule", dict(watch_id=wid, rule_id=a["id"]))
        self.assertEqual(self.ok(path), [dict(watch_id=wid, pending_rules=1, pending_blocks=4)])
        self.ok("rule-state", dict(rule_id=b["id"], enabled=False))
        self.assertEqual(self.ok(path), [])
        self.ok("rule-state", dict(rule_id=b["id"], enabled=True))
        self.assertEqual(self.ok(path), [dict(watch_id=wid, pending_rules=1, pending_blocks=4)])

    def test_workload_and_rule_copy_keep_evidence_separate(self):
        source, dest = self.watch(), self.watch()
        receipt = dict(watch_id=source, name="Receipt", asset="native", direction="in", min_raw="1")
        self.ok("rule", receipt)
        out = self.ok("rule", dict(receipt, name="Payment", direction="out"))
        self.ok("rule-state", {"rule_id": out["id"], "enabled": False})
        self.ok("advance", {"watch_id": source})
        alert = self.ok(f"inbox/{source}")[0]
        case = self.ok("open", {"alert_id": alert["id"], "title": "Check receipt"})
        self.ok("archive", {"watch_id": source, "archived": True})
        self.assertEqual(self.ok("workload"), [
            {"watch_id": source, "new_alerts": 1, "open_cases": 1},
            {"watch_id": dest, "new_alerts": 0, "open_cases": 0}])
        payload = {"watch_id": dest, "source_id": source}
        self.assertEqual(self.ok("copy-rules", payload)["copied"], 2)
        self.assertEqual(self.ok("copy-rules", payload)["copied"], 0)
        self.assertEqual([r["enabled"] for r in self.ok(f"rules/{dest}")], [True, False])
        self.assertEqual(self.ok(f"inbox/{dest}"), [])
        self.assertEqual(self.ok(f"cases/{dest}"), [])
        self.ok("triage", {"alert_id": alert["id"], "status": "reviewed"})
        self.ok("case-state", {"case_id": case["id"], "status": "closed"})
        self.assertTrue(all(not r["new_alerts"] and not r["open_cases"] for r in self.ok("workload")))
        conflict = self.watch()
        self.ok("rule", dict(receipt, watch_id=conflict, name="Payment"))
        self.assertEqual(self.call("copy-rules", dict(payload, watch_id=conflict))[0], 400)
        self.assertEqual([r["name"] for r in self.ok(f"rules/{conflict}")], ["Payment"])
