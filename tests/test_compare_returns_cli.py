"""Sender-side CLI acceptance using real offline returns and a plain JSON oracle."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import test_watch_http as app_test


ROOT = Path(__file__).resolve().parents[1]


class SenderComparison(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage = tempfile.TemporaryDirectory()
        cls.addClassCleanup(storage.cleanup)
        cls.folder = Path(storage.name)
        owner = app_test.WatchHTTP()
        owner.setUp()
        cls.addClassCleanup(owner.doCleanups)
        watch = owner.watch()
        owner.ok("rule", dict(watch_id=watch,name="Receipts",asset="native",direction="in",min_raw="1"))
        owner.ok("advance", {"watch_id":watch})
        first = owner.ok(f"inbox/{watch}")[0]["id"]
        case = owner.ok("open", dict(alert_id=first,title="Incoming receipts"))["id"]
        owner.ok("advance", {"watch_id":watch})
        alert_id = owner.ok(f"inbox/{watch}")[0]["id"]
        owner.ok("attach",dict(case_id=case,alert_id=alert_id))
        packet = owner.ok(f"export/{case}")
        owner.stop()
        owner.db.unlink()
        cls.raw = json.dumps(packet,indent=3).encode()
        (cls.folder/"case.json").write_bytes(cls.raw)
        args = ["prepare","case.json","--purpose","Review bounded evidence","--title","Receipt review",
                "--by","Fixture desk","--question",alert_id,"Which window contains this receipt?", "--question",alert_id]
        for name, q in (("handoff.json","Why did it move?"), ("other.json","Who controls it?")):
            result = cls.run_cli(*args,q,"-o",name)
            if result.returncode:
                raise AssertionError(result.stderr)
        for name, handoff, fields in (
            ("left.json","handoff.json",["--supported",1,"window","1100004..1100007","Source window.",
                                       "--unresolved",2,"Motive unknown."]),
            ("right.json","handoff.json",["--contradicted",1,"window","1100000..1100003","Earlier window differs.",
                                        "--supported",2,"amount","native:125000000000000000","This checks quantity only."]),
            ("other-return.json","other.json",["--unresolved",1,"More review needed.","--unresolved",2,"Insufficient data."]),
        ):
            result = cls.run_cli("respond",handoff,"--by","Same desk label",*fields,"-o",name)
            if result.returncode:
                raise AssertionError(result.stderr)
        # Oracle uses source JSON and the two older single-return commands.
        cls.event = next(a["evidence"] for a in json.loads(cls.raw)["case"]["alerts"] if a["id"] == alert_id)
        cls.singles = [json.loads(cls.run_cli("check-response","handoff.json",file,"--format","json").stdout)
                       for file in ("left.json","right.json")]
        (cls.folder/"case.json").unlink()

    @classmethod
    def run_cli(cls, *args):
        return subprocess.run([sys.executable, str(ROOT/"incident_handoff.py"), *map(str,args)],
                              cwd=cls.folder, encoding="utf-8", capture_output=True, timeout=10)

    def test_pair_matches_source_oracle_and_single_return_checks_when_reversed(self):
        event = self.event
        window = f'{event["witness"]["window_start"]}..{event["witness"]["window_end"]}'
        amount = f'{event["contract"] or "native"}:{event["raw_amount"]}'
        for reverse in (False, True):
            files = ["left.json","right.json"]
            singles = self.singles
            if reverse:
                files.reverse()
                singles = singles[::-1]
            args = ["compare-responses","handoff.json",*files,"--format","json",
                    "--expect-sha256",singles[0]["source"]["handoff_sha256"],
                    "--expect-left-sha256",singles[0]["source"]["response_sha256"],
                    "--expect-right-sha256",singles[1]["source"]["response_sha256"]]
            done = self.run_cli(*args)
            self.assertEqual(done.returncode,0,done.stderr)
            report = json.loads(done.stdout)
            self.assertTrue(report["same_reviewer_label"])
            self.assertEqual(report["source"]["raw_sha256"],hashlib.sha256(self.raw).hexdigest())
            first, second = report["questions"]
            self.assertEqual(first["category"], "different-literals-same-field")
            self.assertEqual(second["category"], "one-field-check")
            for side, single in zip(("left","right"),singles):
                self.assertEqual(first[side]["observed"],window)
                self.assertEqual(first[side]["claim"],single["answers"][0]["comparison"]["expected"])
                if second[side]["field"] is None:
                    self.assertIsNone(second[side]["observed"])
                else:
                    self.assertEqual(second[side]["observed"],amount)
            self.assertEqual(report["attention_questions"],[1,2])

    def test_duplicate_cross_handoff_rehashed_error_and_pin_mismatch_emit_no_report(self):
        path = self.folder
        response = json.loads((path/"right.json").read_bytes())
        (path/"reformatted.json").write_text(json.dumps(response,indent=4))
        response["answers"][0]["disposition"] = "supported"
        body = {k:v for k,v in response.items() if k != "sha256"}
        response["sha256"] = hashlib.sha256(json.dumps(body,ensure_ascii=False,separators=(",",":"),sort_keys=True).encode()).hexdigest()
        (path/"rehashed.json").write_text(json.dumps(response))
        for left, right, extras in [("right.json","reformatted.json",[]),("left.json","other-return.json",[]),
                                    ("left.json","rehashed.json",[]),("left.json","right.json",["--expect-right-sha256","0"*64])]:
            result = self.run_cli("compare-responses","handoff.json",left,right,*extras,"--format","html","-o","not-written.html")
            self.assertEqual(result.returncode,1)
            self.assertEqual(result.stdout,"")
            self.assertFalse((path/"not-written.html").exists())
