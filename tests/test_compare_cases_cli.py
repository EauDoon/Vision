"""Exercise the file-only comparison using real exports from separate app processes."""
from pathlib import Path
import json
import subprocess
import sys
import unittest

import test_watch_http as app_test
from compare_cases import render_html, render_text


ROOT = Path(__file__).resolve().parents[1]


class ComparisonCommand(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = app_test.WatchHTTP()
        server.setUp()
        cls.addClassCleanup(server.doCleanups)
        watch_id = server.watch()
        server.ok("rule", dict(watch_id=watch_id,name="Large incoming",asset="native",direction="in",min_raw="125000000000000000"))
        server.ok("advance", {"watch_id": watch_id})
        alert = server.ok(f"inbox/{watch_id}")[0]["id"]
        case = server.ok("open", {"alert_id": alert, "title": "Review receipts"})["id"]
        cls.folder = server.db.parent
        cls.before = cls.folder / "earlier.json"
        cls.after = cls.folder / "later.json"
        cls.before.write_text(json.dumps(server.ok(f"export/{case}")))
        server.stop()
        server.start()
        server.ok("advance", {"watch_id": watch_id})
        second = server.ok(f"inbox/{watch_id}")[0]["id"]
        server.ok("triage", {"alert_id": second, "status": "reviewed"})
        server.ok("attach", {"case_id": case, "alert_id": second})
        server.ok("note", {"case_id": case, "text": "<review>bounded observations</review>"})
        server.ok("case-state", {"case_id": case, "status": "closed"})
        cls.after.write_text(json.dumps(server.ok(f"export/{case}")))
        server.stop()
        # The CLI must require only the two files. Removing this test's private
        # database prevents a hidden dependency on the exporter's workspace.
        server.db.unlink()

    def compare(self, left, right, mode="json", *options):
        return subprocess.run([sys.executable, str(ROOT / "compare_cases.py"), str(left), str(right),
                               "--format", mode, *options], cwd=self.folder, capture_output=True, encoding="utf-8", timeout=10)

    def test_series_preserves_reverse_step_and_verifies_all_files_before_writing(self):
        options = ["--then", self.before]
        result = self.compare(self.before, self.after, "json", *options)
        series = json.loads(result.stdout)
        self.assertEqual(series["endpoints"], "identical")
        self.assertEqual(series["review_steps"], [2])
        self.assertEqual([s["relationship"] for s in series["steps"]], ["forward-consistent", "reverse-consistent"])
        self.assertEqual(series["steps"][1]["impact"]["flows"][0]["delta"], "-125000000000000000")
        text = self.compare(self.before, self.after, "text", *options)
        self.assertEqual(text.returncode, 0, text.stderr)
        self.assertIn("Endpoints identical. Steps to review 1", text.stdout)
        self.assertIn("-125000000000000000", text.stdout)
        self.assertEqual(self.compare(self.before, self.after, "json", *(options * 7)).returncode, 2)
        output = self.folder / "invalid-series.json"
        fail = self.compare(self.before, self.after, "json", *options, "--then", self.folder / "missing", "-o", output)
        self.assertIn("Input 4", fail.stderr)
        self.assertFalse(output.exists())

    def test_timeline_keeps_temporary_extremes_and_pending_work(self):
        options = ["--then", self.before, "--timeline"]
        report = self.compare(self.before, self.after, "json", *options)
        self.assertEqual(report.returncode, 0, report.stderr)
        data = json.loads(report.stdout)["timeline"]
        self.assertEqual(data["assets"], [dict(asset="native", minimum="2500000000000000000",
                         maximum="2625000000000000000", minimum_file=1, maximum_file=2,
                         interim_delta="125000000000000000", interim_file=2, endpoint_delta="0")])
        self.assertEqual(data["pending"], [dict(event_id="fixture:eth:1", spans=[[1, 3]], every_file=True,
                         reason_history=[dict(file=1, reasons=["unreviewed"])])])
        for mode in ("text", "html"):
            rendered = self.compare(self.before, self.after, mode, *options)
            self.assertIn("Linked net extremes by asset", rendered.stdout)
            self.assertIn("Queue history by event", rendered.stdout)
            self.assertIn("1–3", rendered.stdout)
        self.assertEqual(self.compare(self.before, self.after, "json", "--timeline").returncode, 2)

    def test_timeline_refuses_to_bridge_incompatible_files(self):
        from store import digest
        other = json.loads(self.before.read_text())
        other["case"]["title"] = "Unrelated review"
        other["sha256"] = digest({k: v for k, v in other.items() if k != "sha256"})
        path = self.folder / "other.json"
        path.write_text(json.dumps(other))
        result = self.compare(self.before, path, "json", "--then", self.before, "--timeline")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertIsNone(report["timeline"])
        self.assertEqual([(r["start"], r["end"]) for r in report["incompatible_pairs"]], [(1, 2), (2, 3)])
        self.assertIn("Timeline withheld", render_text(report))

    def test_distinct_units_ties_and_recurring_queue_entries(self):
        from watch_compare import _series_timeline
        rows = [({"a": -9}, {"x": ["unreviewed"]}), ({"b": 11}, {}),
                ({"b": 11}, {"x": ["unreviewed"]}), ({"a": -9}, {"x": ["mixed decisions"]})]
        data = _series_timeline(rows)
        self.assertEqual([(r["asset"], r["maximum_file"], r["interim_delta"]) for r in data["assets"]],
                         [("a", 2, "9"), ("b", 2, "11")])
        item, = data["pending"]
        self.assertEqual(item["spans"], [[1, 1], [3, 4]])
        self.assertEqual([r["file"] for r in item["reason_history"]], [1, 3, 4])
        self.assertFalse(item["every_file"])
        self.assertEqual(_series_timeline([({}, {})] * 3), dict(assets=[], pending=[]))

    def test_branches_ignore_later_attachments_and_reject_a_later_base(self):
        result = self.compare(self.before, self.after, "json", "--base", self.before)
        self.assertEqual(json.loads(result.stdout)["decisions"], [])
        failed = self.compare(self.before, self.after, "json", "--base", self.after)
        self.assertEqual(failed.returncode, 1)
        self.assertIn("baseline", failed.stderr)
        self.assertEqual(self.compare(self.before, self.after, "json", "--base", self.before, "--impact").returncode, 2)
        duplicate = self.compare(self.before, self.after, "json", "--base", self.before, "--base", self.after)
        self.assertEqual(duplicate.returncode, 2)

    def test_named_output_matches_stdout_and_refuses_to_replace_a_report(self):
        for mode in ("text", "json", "html"):
            with self.subTest(mode=mode):
                expected = self.compare(self.before, self.after, mode)
                self.assertEqual(expected.returncode, 0, expected.stderr)
                target = self.folder / f"saved comparison.{mode}"
                saved = self.compare(self.before, self.after, mode, "-o", target)
                self.assertEqual(saved.returncode, 0, saved.stderr)
                self.assertEqual(saved.stdout, "")
                self.assertEqual(target.read_bytes(), expected.stdout.encode("utf-8"))
                refused = self.compare(self.after, self.before, mode, "--output", target)
                self.assertEqual(refused.returncode, 1)
                self.assertIn("already exists", refused.stderr)
                self.assertEqual(refused.stdout, "")
                self.assertEqual(target.read_bytes(), expected.stdout.encode("utf-8"))

    def test_failed_comparison_leaves_recipient_files_intact(self):
        invalid = self.folder / "incomplete-case.json"
        invalid.write_text("{}")
        target = self.folder / "unwritten.html"
        failed = self.compare(self.before, invalid, "html", "-o", target)
        self.assertEqual(failed.returncode, 1)
        self.assertIn("Right input failed", failed.stderr)
        self.assertEqual(failed.stdout, "")
        self.assertFalse(target.exists())

        original = self.before.read_bytes()
        source = self.folder / "recipient-copy.json"
        source.write_bytes(original)
        for right, message in ((invalid, "Right input failed"), (self.after, "already exists")):
            result = self.compare(source, right, "html", "-o", source)
            self.assertEqual(result.returncode, 1)
            self.assertIn(message, result.stderr)
            self.assertEqual(result.stdout, "")
            self.assertEqual(source.read_bytes(), original)

        missing = self.compare(self.before, self.after, "text", "-o", self.folder / "absent" / "report.txt")
        self.assertEqual(missing.returncode, 1)
        self.assertIn("Unable to write", missing.stderr)
        self.assertEqual(missing.stdout, "")

    def test_json_report_matches_genuine_saved_exports_in_both_directions(self):
        run = self.compare(self.before, self.after)
        self.assertEqual(run.returncode, 0, run.stderr)
        report = json.loads(run.stdout)
        self.assertEqual(report["relationship"], "forward-consistent")
        self.assertEqual(report["origin"], "unproven")
        self.assertEqual(report["coverage"]["observed_gained"], [[1100004,1100007]])
        self.assertEqual(report["coverage"]["empty_gained"], [[1100007,1100007]])
        self.assertEqual(report["after"]["counts"]["attached_unique_events"], 2)
        self.assertEqual(report["after"]["counts"]["observed_events"], 6)
        reversed_run = self.compare(self.after, self.before)
        self.assertEqual(reversed_run.returncode, 0, reversed_run.stderr)
        self.assertEqual(json.loads(reversed_run.stdout)["relationship"], "reverse-consistent")
        same = self.compare(self.before, self.before)
        self.assertEqual(json.loads(same.stdout)["relationship"], "identical")

    def test_single_file_html_and_text_describe_the_same_new_evidence(self):
        html = self.compare(self.before, self.after, "html")
        self.assertEqual(html.returncode, 0, html.stderr)
        self.assertIn("&lt;review&gt;bounded observations&lt;/review&gt;", html.stdout)
        self.assertNotIn("<review>", html.stdout)
        self.assertNotIn("<script", html.stdout)
        self.assertIn("default-src 'none'", html.stdout)
        for mode in ("text", "html"):
            run = self.compare(self.before, self.after, mode)
            self.assertEqual(run.returncode, 0, run.stderr)
            for value in ("Origin unproven", "1100004–1100007", "Case attachments", "Case state", "closed"):
                self.assertIn(value, run.stdout)

    def test_rendered_conflicts_show_evidence_and_attachments_are_identifiable(self):
        # The engine has its own verified-packet conflict tests. These facts
        # exercise the independent text/HTML presentation of those decisions.
        report = json.loads(self.compare(self.before, self.after).stdout)
        report["relationship"] = "divergent"
        report["conflicts"] = [dict(kind="observed-block-occupancy-changed", ranges=[[1100004,1100005]]),
                               dict(kind="mixed-order", directions=["forward", "reverse"])]
        for render in (render_text, render_html):
            content = render(report)
            for fact in ("1100004–1100005", "forward and reverse", "fixture:eth:5", "Rule ID", "1100005"):
                self.assertIn(fact, content)

    def test_invalid_input_fails_with_side_and_no_partial_report(self):
        invalid = self.folder / "invalid.json"
        invalid.write_text('{"schema":"vision/watch-case@1","schema":"example"}')
        for side, left, right in [("Right", self.before, invalid), ("Left", self.folder / "absent", self.after)]:
            result = self.compare(left, right)
            self.assertEqual(result.returncode, 1)
            self.assertIn(side, result.stderr)
            self.assertEqual(result.stdout, "")
