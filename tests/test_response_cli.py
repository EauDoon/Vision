"""End-to-end detached response acceptance with a standard-library source oracle."""
from pathlib import Path
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest

import test_watch_http as app_test


ROOT = Path(__file__).resolve().parents[1]


def cli(folder, *args):
    return subprocess.run([sys.executable, str(ROOT/"incident_handoff.py"), *map(str, args)],
                          cwd=folder, capture_output=True, encoding="utf-8", timeout=10)


def checksum(obj):
    # Independent of the Vision response implementation. This is used to
    # challenge semantic verification even with a recomputed wrapper digest.
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    return hashlib.sha256(raw).hexdigest()


class ReturnedReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cls.sender = root/"sender"
        cls.reviewer = root/"reviewer"
        cls.sender.mkdir()
        cls.reviewer.mkdir()
        owner = app_test.WatchHTTP()
        owner.setUp()
        cls.addClassCleanup(owner.doCleanups)
        watch = owner.watch()
        owner.ok("rule", dict(watch_id=watch, name="Incoming ETH", asset="native", direction="in", min_raw="1"))
        owner.ok("advance", {"watch_id":watch})
        first = owner.ok(f"inbox/{watch}")[0]["id"]
        case_id = owner.ok("open", dict(alert_id=first, title="Review receipts"))["id"]
        owner.ok("advance", {"watch_id":watch})
        second = owner.ok(f"inbox/{watch}")[0]["id"]
        owner.ok("attach", dict(case_id=case_id,alert_id=second))
        original = (json.dumps(owner.ok(f"export/{case_id}"), indent=3).replace("\n","\r\n")+"\r\n").encode()
        owner.stop()
        owner.db.unlink()
        case_path = cls.sender/"case.json"
        case_path.write_bytes(original)
        cls.handoff = cls.sender/"handoff.json"
        cls.alternate = cls.sender/"alternate.json"
        for path, motive in [(cls.handoff, "What explains this receipt?"), (cls.alternate, "Who caused this receipt?")]:
            result = cli(cls.sender, "prepare", case_path, "--title", "Receipt review", "--by", "Desk A",
                         "--purpose", "Review saved evidence", "--question", second, "Which block window observed it?",
                         "--question", second, motive, "-o", path)
            if result.returncode:
                raise AssertionError(result.stderr)
        recovered = cls.sender/"recovered.json"
        restore = cli(cls.sender, "extract-source",cls.handoff,"-o",recovered)
        if restore.returncode or original != recovered.read_bytes():
            raise AssertionError("2.2 source recovery failed")
        # Read the recovered case directly, without the new response checker.
        packet = json.loads(recovered.read_bytes())
        alert = next(a for a in packet["case"]["alerts"] if a["id"] == second)
        event = alert["evidence"]
        cls.expected = f'{event["witness"]["window_start"]}..{event["witness"]["window_end"]}'
        cls.amount = f'{event["contract"] or "native"}:{event["raw_amount"]}'
        cls.witness = hashlib.sha256(json.dumps(event, sort_keys=True, ensure_ascii=False,
                                         separators=(",", ":")).encode()).hexdigest()
        shutil.copyfile(cls.handoff, cls.reviewer/"received.json")
        cls.received = cls.reviewer/"received.json"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=self.reviewer)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.output = self.folder/"reply.json"

    def respond(self, *answers):
        return cli(self.reviewer, "respond",self.received,"--by","Desk B",*answers,"-o",self.output)

    def good(self):
        return self.respond("--supported",1,"window",self.expected,"The saved block window contains this receipt.",
                            "--unresolved",2,"The export records a transfer and provides no motive evidence.")

    def test_detached_reply_roundtrip_checked_against_independent_source_oracle(self):
        self.assertEqual(self.expected, "1100004..1100007")
        self.assertEqual(self.amount, "native:125000000000000000")
        send = self.good()
        self.assertEqual(send.returncode, 0, send.stderr)
        receiver_dir = self.folder/"receiving desk"
        receiver_dir.mkdir()
        detached = receiver_dir/"reply.json"
        shutil.copyfile(self.output, detached)
        handoff = receiver_dir/"original.json"
        shutil.copyfile(self.handoff, handoff)
        verified = cli(receiver_dir,"check-response",handoff,detached,"--format","json")
        self.assertEqual(verified.returncode, 0, verified.stderr)
        report = json.loads(verified.stdout)
        self.assertEqual(report["counts"]["submitted_answers"],2)
        self.assertEqual(report["counts"]["unresolved"],1)
        first, second = report["answers"]
        self.assertEqual(first["comparison"]["observed"], self.expected)
        self.assertEqual(first["comparison"]["result"], "equal")
        self.assertEqual(first["anchor"]["evidence_sha256"], self.witness)
        self.assertIsNone(second["comparison"])
        self.assertEqual(second["disposition"], "unresolved")
        body = json.loads(detached.read_bytes())
        self.assertNotIn("data", body["source"])
        self.assertNotIn("case", body)
        self.assertEqual(cli(receiver_dir,"check-response",handoff,detached,"--expect-response-sha256",
                             body["sha256"].upper()).returncode,0)

    def test_different_question_same_alert_rejected_without_writing_report(self):
        self.assertEqual(self.good().returncode, 0)
        out = self.folder/"wrong.html"
        different = cli(self.folder,"check-response",self.alternate,self.output,"--format","html","-o",out)
        self.assertEqual(different.returncode, 1)
        self.assertFalse(out.exists())
        changed = json.loads(self.output.read_bytes())
        changed["answers"][0]["claim"] = "1100003..1100007"
        changed["sha256"] = checksum({k:v for k,v in changed.items() if k!="sha256"})
        altered = self.folder/"altered.json"
        altered.write_text(json.dumps(changed))
        mismatch = cli(self.folder,"check-response",self.handoff,altered,"--format","html","-o",out)
        self.assertEqual(mismatch.returncode, 1)
        self.assertEqual(mismatch.stdout,"")
        self.assertFalse(out.exists())

    def test_false_claim_incomplete_response_and_duplicate_question_fail_closed(self):
        for args in [
            ("--supported",1,"window","1100003..1100007","Wrong first block.","--unresolved",2,"No motive evidence."),
            ("--contradicted",1,"window",self.expected,"Contradiction claimed.","--unresolved",2,"No motive evidence."),
            ("--supported",1,"window",self.expected,"Expected window."),
            ("--unresolved",1,"Unclear.","--unresolved",1,"Repeated."),
            ("--supported",1,"amount","0x" + "44"*20 + ":125000000000000000","Wrong asset.","--unresolved",2,"Unclear."),
        ]:
            result = self.respond(*args)
            self.assertEqual(result.returncode, 1, args)
            self.assertFalse(self.output.exists())

    def test_contradiction_and_semantically_irrelevant_true_predicate_are_labeled(self):
        result = self.respond("--contradicted",1,"window","1100000..1100003","An earlier window was suggested.",
                              "--supported",2,"amount",self.amount,"This figure alone cannot establish motive.")
        self.assertEqual(result.returncode, 0,result.stderr)
        check = cli(self.folder,"check-response",self.handoff,self.output,"--format","json")
        model = json.loads(check.stdout)
        first, second = model["answers"]
        self.assertEqual(first["comparison"]["result"], "different")
        self.assertEqual(first["comparison"]["observed"],self.expected)
        self.assertEqual(second["comparison"]["result"],"equal")
        self.assertEqual(second["comparison"]["field"],"amount")
        self.assertEqual(second["comparison"]["observed"],self.amount)
        self.assertEqual(model["counts"]["field_checks"],2)
        self.assertIn("motive",second["note"])
