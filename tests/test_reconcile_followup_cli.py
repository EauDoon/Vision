"""Drive reconciliation in separate processes and check it against JSON and legacy CLI readbacks."""
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import test_compare_returns_cli as fixtures


CLI = Path(__file__).resolve().parents[1] / "incident_handoff.py"
BASE = ("handoff.json", "left.json", "right.json")
INPUTS = (*BASE, "decision.json", "reply.json")


def run(folder, *args):
    return subprocess.run([sys.executable,str(CLI),*args],cwd=folder,encoding="utf-8",capture_output=True,timeout=20)


def ok(folder, *args):
    result=run(folder,*args)
    if result.returncode:
        raise AssertionError(f"{args[0]} exited {result.returncode}: {result.stderr}")
    return result.stdout


def digest(obj):
    return hashlib.sha256(json.dumps(obj,ensure_ascii=False,sort_keys=True,
                                     separators=(",",":"),allow_nan=False).encode()).hexdigest()


def reseal(obj):
    obj["sha256"]=digest({k:v for k,v in obj.items() if k!="sha256"})
    return json.dumps(obj,ensure_ascii=False).encode()


class ReconcileFollowupCLI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture=fixtures.SenderComparison
        cls.addClassCleanup(fixture.doClassCleanups)
        fixture.setUpClass()
        cls.raw=fixture.raw
        case=json.loads(cls.raw)["case"]
        alert=max(case["alerts"],key=lambda a:a["block_number"])
        cls.alert_id=aid=str(alert["id"])
        event=alert["evidence"]
        witness=event["witness"]
        cls.amount=(event["contract"] or "native")+":"+event["raw_amount"]
        window=f'{witness["window_start"]}..{witness["window_end"]}'
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp)
            (d/"case.json").write_bytes(cls.raw)
            ok(d,"prepare","case.json","--by","Desk","--title","Returned evidence",
               "--purpose","Review bounded receipts.","--question",aid,"Which window contains this receipt?",
               "--question",aid,"Why did the transfer occur?","--question",aid,"Who owns the address?",
               "--question",aid,"What was the business purpose?","-o",BASE[0])
            for dest,label in [(BASE[1],"Left"),(BASE[2],"Right")]:
                ok(d,"respond",BASE[0],"--by",label,"--supported","1","window",window,"Window witness.",
                   "--unresolved","2","Cause unknown.","--unresolved","3","Owner unknown.",
                   "--unresolved","4","Purpose unknown.","-o",dest)
            for decision,issued,by in (("decision.json","issued.json","Desk"),
                                       ("sibling.json","sibling-issued.json","Alternate desk")):
                ok(d,"adjudicate",*BASE,"--by",by,
                   "--follow-up","4","Ask for context.","What context does the record contain?",
                   "--unresolved","3","Ownership evidence absent.","--adopt","1","left","Retain the window finding.",
                   "--follow-up","2","Request a measurable field.","Which asset and raw amount were observed?",
                   "-o",decision)
                ok(d,"issue-followup",*BASE,decision,"-o",issued)
                dest="reply.json" if decision=="decision.json" else "sibling-reply.json"
                ok(d,"respond",issued,"--by","Receiving desk",
                   "--supported","1","amount",cls.amount,"Read the raw transfer amount.",
                   "--unresolved","2","No business context in a transfer record.","-o",dest)
            opts=[]
            for n in range(1,5):
                opts.extend(("--unresolved",str(n),"Pending further evidence."))
            ok(d,"adjudicate",*BASE,"--by","Desk",*opts,"-o","no-followups.json")
            ok(d,"respond","issued.json","--by","Receiving desk","--contradicted","1","amount","native:0",
               "The recorded amount differs from zero.","--unresolved","2","No purpose is recorded.","-o","contra.json")
            cls.old_decision=json.loads(ok(d,"check-decision",*BASE,"decision.json","--format","json"))
            cls.old_return=json.loads(ok(d,"check-response","issued.json","reply.json","--format","json"))
            # Candidate CLI runs in a new directory, without the database or source file.
            cls.files={p.name:p.read_bytes() for p in d.glob("*.json") if p.name!="case.json"}

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        for name,raw in self.files.items():
            (self.d/name).write_bytes(raw)
        self.pins=tuple(arg for option,name in (
            ("--expect-sha256",BASE[0]),("--expect-left-sha256",BASE[1]),("--expect-right-sha256",BASE[2]),
            ("--expect-decision-sha256","decision.json"),("--expect-issued-sha256","issued.json"),
            ("--expect-return-sha256","reply.json"))
            for arg in (option,json.loads(self.files[name])["sha256"]))

    def reconcile(self, *inputs, flags=()):
        return json.loads(ok(self.d,"reconcile-followup",*(inputs or INPUTS),*flags,"--format","json"))

    def rejected(self,inputs=INPUTS,flags=()):
        result=run(self.d,"reconcile-followup",*inputs,*flags,"--format","json","-o","rejected.json")
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(result.stdout,"")
        self.assertFalse((self.d/"rejected.json").exists())
        self.assertFalse(list(self.d.glob(".vision-handoff-*")))

    def test_lost_issued_copy_recovers_all_original_rows_without_writing_files(self):
        for name in self.files.keys()-set(INPUTS):
            (self.d/name).unlink()
        report=self.reconcile(flags=self.pins)
        self.assertFalse(report["issued_copy_checked"])
        self.assertEqual(report["schema"],"vision/followup-reconciliation@1")
        self.assertEqual(report["queues"],{"retained-finding":[1],"earlier-unresolved":[3],
                                          "returned-field":[2],"returned-unresolved":[4]})
        self.assertEqual(report["counts"],{"questions":4,"followup_questions":2,
                         **{name:len(ids) for name,ids in report["queues"].items()}})
        h=json.loads(self.files[BASE[0]])
        original=json.loads(base64.b64decode(h["source"]["data"],validate=True))
        self.assertEqual(report["case"]["status"],original["case"]["status"])
        self.assertEqual(report["source"],dict(handoff_sha256=h["sha256"],
                         raw_sha256=hashlib.sha256(self.raw).hexdigest(),packet_sha256=original["sha256"],
                         left_response_sha256=self.pins[3],right_response_sha256=self.pins[5],
                         decision_sha256=self.pins[7],issued_handoff_sha256=self.pins[9],returned_response_sha256=self.pins[11]))
        rows=report["questions"]
        self.assertEqual([r["number"] for r in rows],[1,2,3,4])
        self.assertEqual([r["followup_number"] for r in rows],[None,1,None,2])
        self.assertEqual({r["alert_id"] for r in rows},{int(self.alert_id)})
        for row,previous,source in zip(rows,self.old_decision["questions"],h["brief"]["questions"]):
            self.assertEqual((row["question"],row["anchor"]),(source["question"],source["anchor"]))
            self.assertEqual(row["decision"],previous["decision"])
        self.assertIsNone(rows[0]["returned"])
        self.assertIsNone(rows[2]["returned"])
        received=rows[1]["returned"]
        self.assertEqual(rows[1]["question"],"Why did the transfer occur?")
        self.assertEqual(received["question"],"Which asset and raw amount were observed?")
        entry=self.old_return["answers"][0]
        self.assertEqual(received["question_sha256"],entry["question_sha256"])
        self.assertEqual(digest({"number":1,**json.loads(self.files["issued.json"])["brief"]["questions"][0]}),
                         received["question_sha256"])
        self.assertEqual((received["field"],received["claim"],received["observed"]),
                         ("amount",self.amount,entry["comparison"]["observed"]))
        self.assertEqual(rows[3]["returned"]["note"],"No business context in a transfer record.")
        self.assertIsNone(rows[3]["returned"]["field"])
        self.assertIsNone(rows[3]["returned"]["observed"])
        self.assertEqual({p.name:p.read_bytes() for p in self.d.iterdir()},{k:self.files[k] for k in INPUTS})

    def test_supplied_issued_copy_allows_outer_reformat_and_checks_exact_source(self):
        path=self.d/"issued.json"
        issued=json.loads(path.read_bytes())
        path.write_text(json.dumps(issued,indent=4,sort_keys=True))
        with_copy=self.reconcile(flags=("--issued",path.name,*self.pins))
        self.assertTrue(with_copy["issued_copy_checked"])
        without=self.reconcile(flags=self.pins)
        self.assertEqual({**with_copy,"issued_copy_checked":False},without)
        # A valid handoff around the same parsed case but different raw bytes is a different source.
        original=base64.b64decode(issued["source"]["data"],validate=True)
        self.assertEqual(original,self.raw)
        rewritten=original+b"\n"
        issued["source"].update(data=base64.b64encode(rewritten).decode(),byte_length=len(rewritten),
                                raw_sha256=hashlib.sha256(rewritten).hexdigest())
        path.write_bytes(reseal(issued))
        ok(self.d,"inspect",path.name,"--format","json")
        self.rejected(flags=("--issued",path.name))

    def test_rehashed_false_field_claim_or_reordered_same_alert_binding_is_rejected(self):
        path=self.d/"tampered.json"
        for edit in ("literal","question"):
            ret=json.loads(self.files["reply.json"])
            a,b=ret["answers"]
            if edit=="literal":
                a["claim"]="native:0"
            else:
                a["question_sha256"],b["question_sha256"]=b["question_sha256"],a["question_sha256"]
            path.write_bytes(reseal(ret))
            self.rejected(inputs=(*INPUTS[:-1],path.name))
        record=json.loads(self.files["decision.json"])
        record["entries"][0]["finding"]["observed"]="0..0"
        path.write_bytes(reseal(record))
        self.rejected(inputs=(*BASE,path.name,"reply.json"))

    def test_different_issuer_lineage_and_all_six_bad_pins_leave_no_partial_report(self):
        for opts in (("--issued","sibling-issued.json"),*((f,"0"*64) for f in self.pins[::2])):
            self.rejected(flags=opts)
        for d,r in (("decision.json","sibling-reply.json"),("sibling.json","reply.json"),
                    ("no-followups.json","reply.json")):
            self.rejected(inputs=(*BASE,d,r))
        self.rejected(inputs=(BASE[0],BASE[2],BASE[1],*INPUTS[3:]))

    def test_returned_contradiction_is_a_field_for_sender_review_and_report_cannot_replace_input(self):
        report=self.reconcile(*INPUTS[:-1],"contra.json")
        row=report["questions"][1]
        self.assertEqual(row["category"],"returned-field")
        self.assertEqual((row["returned"]["disposition"],row["returned"]["claim"],row["returned"]["observed"]),
                         ("contradicted","native:0",self.amount))
        for dest in (BASE[0],"decision.json","reply.json"):
            prior=(self.d/dest).read_bytes()
            r=run(self.d,"reconcile-followup",*INPUTS,"-o",dest)
            self.assertNotEqual(r.returncode,0)
            self.assertEqual(r.stdout,"")
            self.assertEqual((self.d/dest).read_bytes(),prior)
        text=ok(self.d,"reconcile-followup",*INPUTS)
        for literal in ("Why did the transfer occur?","Which asset and raw amount were observed?",self.amount,
                        "No business context in a transfer record."):
            self.assertIn(literal,text)
