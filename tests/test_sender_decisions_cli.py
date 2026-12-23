"""Independent decision CLI readback using the 2.4 sender fixture and stdlib JSON."""
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import test_compare_returns_cli as paired_fixture


SCRIPT = Path(__file__).resolve().parents[1] / "incident_handoff.py"
PAIR = ("handoff.json", "left.json", "right.json")
DECISIONS = "decisions.json"
FOLLOWUP = "Which raw amount and asset appear on the linked receipt?"
ACTIONS = ("--follow-up", "2", "Motive is outside these records.", FOLLOWUP,
           "--adopt", "1", "right", "Retain the test that contradicted the earlier window.")


def canonical_digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",",":"), ensure_ascii=False, allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


class SenderDecisionCLI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The 2.4 harness exports over loopback, prepares and returns the handoffs through
        # separate CLI processes, and removes the sqlite database and original export.
        fixture = paired_fixture.SenderComparison
        cls.addClassCleanup(fixture.doClassCleanups)
        fixture.setUpClass()
        cls.inputs = {k:(fixture.folder/k).read_bytes() for k in (*PAIR, "other.json", "other-return.json")}
        cls.original = fixture.raw

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for name, data in self.inputs.items():
            (self.folder/name).write_bytes(data)
        self.handoff, self.left, self.right = (json.loads(self.inputs[k]) for k in PAIR)
        self.pins = ("--expect-sha256", self.handoff["sha256"],
                     "--expect-left-sha256", self.left["sha256"], "--expect-right-sha256", self.right["sha256"])

    def cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=self.folder, capture_output=True,
                              encoding="utf-8", timeout=15)

    def ok(self, *args):
        result = self.cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def read(self, name):
        return json.loads((self.folder/name).read_bytes())

    def adjudicate(self, *actions):
        self.ok("adjudicate", *PAIR, *self.pins, "--by", "Originating desk", *(actions or ACTIONS), "-o", DECISIONS)
        return self.read(DECISIONS)

    def reject_new_file(self, *args):
        path = self.folder/"rejected.json"
        result = self.cli(*args,"-o",path.name)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertFalse(path.exists())
        self.assertFalse(list(self.folder.glob(".vision-handoff-*")))

    def test_unselected_fields_and_changed_sender_decisions(self):
        packet = self.adjudicate()
        self.ok("adjudicate", *PAIR, *self.pins, "--by", "Second desk",
                "--adopt", "1", "left", "Use the supported window.",
                "--unresolved", "2", "Still unknown.", "-o", "other-decision.json")
        args = ("check-decision", *PAIR, DECISIONS, *self.pins, "--expect-decision-sha256", packet["sha256"])
        unselected = self.cli(*args, "--unselected", "--format", "json")
        compare = self.cli(*args, "--compare-with", "other-decision.json", "--format", "json")
        self.assertEqual((unselected.returncode, compare.returncode), (0, 0), unselected.stderr + compare.stderr)
        spare = json.loads(unselected.stdout)
        self.assertEqual([(q["number"], q["side"], q["field"]) for q in spare["checks"]],
                         [(1, "left", "window"), (2, "right", "amount")])
        self.assertEqual(spare["checks"][1]["observed"], "native:125000000000000000")
        self.assertEqual(spare["checks"][1]["action"], "follow-up")
        self.assertIn("1100004..1100007", self.ok(*args, "--unselected"))
        changes = json.loads(compare.stdout)
        self.assertEqual([r["changes"] for r in changes["differences"]],
                         [["side", "finding", "reason"], ["action", "follow-up question", "follow-up number", "reason"]])
        self.assertEqual(changes["differences"][1]["first"]["followup_number"], 1)
        self.assertIsNone(changes["differences"][1]["second"]["followup_number"])
        self.assertIn("Use the supported window.", self.ok(*args, "--compare-with", "other-decision.json"))
        self.assertEqual(json.loads(self.ok(*args, "--compare-with", DECISIONS, "--format", "json"))["differences"], [])
        self.ok("adjudicate", PAIR[0], PAIR[2], PAIR[1], "--by", "Third desk",
                "--unresolved", "1", "Unknown.", "--unresolved", "2", "Unknown.", "-o", "swapped.json")
        self.ok("adjudicate", *PAIR, *self.pins, "--by", "Fourth desk",
                "--follow-up", "1", "Check timing.", "When did it move?", *ACTIONS[:4], "-o", "both.json")
        shifted = json.loads(self.ok(*args, "--compare-with", "both.json", "--format", "json"))
        self.assertEqual(shifted["differences"][1]["changes"], ["follow-up number"])
        self.assertEqual(shifted["differences"][1]["second"]["followup_number"], 2)
        self.reject_new_file(*args, "--compare-with", "swapped.json")
        self.reject_new_file(*args, "--compare-with", "both.json", "--expect-comparison-sha256", "0" * 64)
        self.reject_new_file(*args, "--expect-comparison-sha256", "0" * 64)
        self.reject_new_file(*args, "--compare-with", "other-return.json")
        self.reject_new_file(*args, "--compare-with", DECISIONS, "--unselected")
        self.reject_new_file(*args, "--unselected", "--expect-decision-sha256", "0" * 64)

    def test_sender_readback_binds_exact_ordered_returns_and_checked_observation(self):
        packet = self.adjudicate()
        sha = canonical_digest({k:v for k,v in packet.items() if k != "sha256"})
        self.assertEqual(packet["sha256"], sha)
        args = ("check-decision",*PAIR,DECISIONS,*self.pins,"--expect-decision-sha256",sha)
        report = json.loads(self.ok(*args,"--format","json"))
        self.assertEqual(report["schema"],"vision/sender-decision-report@1")
        self.assertEqual(report["author"],"Originating desk")
        self.assertEqual(report["decision_sha256"],sha)
        self.assertEqual(report["counts"],{"questions":2,"adopt":1,"unresolved":0,"follow-up":1})
        self.assertEqual(report["source"],dict(handoff_sha256=self.handoff["sha256"],
                    raw_sha256=hashlib.sha256(self.original).hexdigest(),packet_sha256=json.loads(self.original)["sha256"],
                    left_response_sha256=self.left["sha256"],right_response_sha256=self.right["sha256"]))
        original_case = json.loads(self.original)["case"]
        self.assertEqual(report["case"]["status"],original_case["status"])
        first, second = report["questions"]
        for n, row in enumerate((first,second),1):
            original_question = self.handoff["brief"]["questions"][n-1]
            self.assertEqual(row["question"],original_question["question"])
            self.assertEqual(row["anchor"],original_question["anchor"])
            self.assertEqual(row["decision"]["question_sha256"],canonical_digest({"number":n,**original_question}))
        adopted = first["decision"]
        event = next(a["evidence"] for a in original_case["alerts"] if a["id"] == adopted["alert_id"])
        witness = event["witness"]
        observed = f'{witness["window_start"]}..{witness["window_end"]}'
        right = self.right["answers"][0]
        self.assertEqual((adopted["side"],adopted["action"]),("right","adopt"))
        self.assertEqual(adopted["finding"],dict(response_sha256=self.right["sha256"],field="window",
                               disposition="contradicted",claim=right["claim"],observed=observed))
        independent = json.loads(self.ok("check-response",PAIR[0],PAIR[2],"--format","json"))
        self.assertEqual(independent["answers"][0]["comparison"]["observed"],adopted["finding"]["observed"])
        self.assertEqual((first["followup_number"],second["followup_number"]),(None,1))
        self.assertEqual((second["decision"]["question"],second["decision"]["action"]),(FOLLOWUP,"follow-up"))
        text = self.ok(*args)
        for literal in (FOLLOWUP, adopted["reason"], right["claim"], observed, sha):
            self.assertIn(literal,text)

    def test_followup_runs_existing_receiver_and_returns_exact_original_case_bytes(self):
        decision = self.adjudicate()
        self.ok("issue-followup",*PAIR,DECISIONS,*self.pins,"--expect-decision-sha256",decision["sha256"],"-o","next.json")
        nxt = self.read("next.json")
        self.assertEqual(nxt["schema"],self.handoff["schema"])
        self.assertEqual(nxt["source"],self.handoff["source"])
        self.assertEqual(base64.b64decode(nxt["source"]["data"],validate=True), self.original)
        self.assertEqual(nxt["sha256"],canonical_digest({k:v for k,v in nxt.items() if k!="sha256"}))
        self.assertNotEqual(nxt["sha256"],self.handoff["sha256"])
        original_question = self.handoff["brief"]["questions"][1]
        self.assertEqual(nxt["brief"]["questions"],[{**original_question,"question":FOLLOWUP}])
        self.assertIn(self.handoff["sha256"],nxt["brief"]["purpose"])
        self.assertIn(decision["sha256"],nxt["brief"]["purpose"])
        self.assertIn("Q2→Q1",nxt["brief"]["purpose"])
        self.assertEqual(nxt["brief"]["prepared_by"],"Originating desk")
        # A recipient has only the follow-up envelope, not the prior decision or returns.
        for name in (*self.inputs,DECISIONS):
            (self.folder/name).unlink()
        inspected = json.loads(self.ok("inspect","next.json","--expect-sha256",nxt["sha256"],"--format","json"))
        self.assertEqual(inspected["questions"][0]["number"],1)
        self.assertEqual(inspected["questions"][0]["anchor"],original_question["anchor"])
        self.ok("extract-source","next.json","-o","recovered.json")
        recovered = (self.folder/"recovered.json").read_bytes()
        self.assertEqual(recovered,self.original)
        a = next(a for a in json.loads(recovered)["case"]["alerts"] if a["id"] == original_question["alert_id"])
        claim = f'{a["evidence"]["contract"] or "native"}:{a["evidence"]["raw_amount"]}'
        self.ok("respond","next.json","--by","Receiving desk","--supported","1","amount",claim,
                "Read the exact asset and amount.","-o","followup-return.json")
        ret = self.read("followup-return.json")
        self.assertEqual(ret["schema"],self.right["schema"])
        check = json.loads(self.ok("check-response","next.json","followup-return.json",
                                   "--expect-sha256",nxt["sha256"],"--expect-response-sha256",ret["sha256"],"--format","json"))
        self.assertEqual(check["answers"][0]["comparison"],dict(field="amount",expected=claim,observed=claim,result="equal"))

    def test_complete_decision_without_followups_leaves_no_output(self):
        decision = self.adjudicate("--adopt","1","left","Keep the checked window.",
                                   "--unresolved","2","A cause is outside this observation.")
        report = json.loads(self.ok("check-decision",*PAIR,DECISIONS,"--format","json"))
        self.assertEqual(report["counts"],{"questions":2,"adopt":1,"unresolved":1,"follow-up":0})
        self.assertTrue(all(q["followup_number"] is None for q in report["questions"]))
        self.reject_new_file("issue-followup",*PAIR,DECISIONS,"--expect-decision-sha256",decision["sha256"])

    def test_missing_duplicate_invalid_side_or_unchecked_adoption_is_rejected(self):
        one = ("--adopt","1","left","Original witness.")
        failures = [one, (*one,"--unresolved","1","Duplicate question."),
                    (*one,"--adopt","2","left","No predicate was submitted."),
                    (*one,"--adopt","2","neither","Unknown side."),
                    (*one,"--unresolved","3","No original question.")]
        for options in failures:
            with self.subTest(options=options):
                self.reject_new_file("adjudicate",*PAIR,"--by","Desk",*options)

    def test_wrong_source_wrong_side_and_bad_pins_are_rejected_before_writing(self):
        self.adjudicate()
        bad = "0"*64
        for command in ("check-decision","issue-followup"):
            for inputs,flags in [(("other.json",PAIR[1],PAIR[2]),()),((PAIR[0],PAIR[2],PAIR[1]),()),
                                 ((PAIR[0],PAIR[1],"other-return.json"),()),
                                 (PAIR,("--expect-decision-sha256",bad))]:
                with self.subTest(command=command,inputs=inputs,flags=flags):
                    self.reject_new_file(command,*inputs,DECISIONS,*flags)
        for opt in ("--expect-sha256","--expect-left-sha256","--expect-right-sha256"):
            self.reject_new_file("adjudicate",*PAIR,opt,bad,"--by","Desk",*ACTIONS)

    def test_rehashed_finding_cannot_override_what_the_ordered_return_checked(self):
        record = self.adjudicate()
        record["entries"][0]["finding"]["observed"] = record["entries"][0]["finding"]["claim"]
        record["sha256"] = canonical_digest({k:v for k,v in record.items() if k != "sha256"})
        (self.folder/"altered.json").write_text(json.dumps(record),encoding="utf-8")
        for command in ("check-decision","issue-followup"):
            self.reject_new_file(command,*PAIR,"altered.json")

    def test_all_output_paths_preserve_existing_file_bytes(self):
        self.adjudicate()
        target = self.folder/"owned.json"
        sentinel = b"existing operator data\n"
        target.write_bytes(sentinel)
        for args in [("adjudicate",*PAIR,"--by","Desk",*ACTIONS), ("check-decision",*PAIR,DECISIONS,"--format","json"),
                     ("issue-followup",*PAIR,DECISIONS)]:
            result = self.cli(*args,"-o",target.name)
            self.assertNotEqual(result.returncode,0)
            self.assertEqual(result.stdout,"")
            self.assertEqual(target.read_bytes(),sentinel)
            self.assertFalse(list(self.folder.glob(".vision-handoff-*")))
