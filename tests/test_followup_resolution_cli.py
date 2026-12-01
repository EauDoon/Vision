"""Check the final sender record with subprocesses, raw JSON, and the 2.6 reconciliation reader."""
import base64
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import test_reconcile_followup_cli as prior


INPUTS = prior.INPUTS
FINAL = "final.json"
ACTIONS = ("--keep-open","4","There was no checked field on business purpose.",
           "--accept","2","open","Accept the raw amount. The original cause remains open.")
SOURCE_PINS = {
    "--expect-sha256":"handoff_sha256", "--expect-left-sha256":"left_response_sha256",
    "--expect-right-sha256":"right_response_sha256", "--expect-decision-sha256":"decision_sha256",
    "--expect-issued-sha256":"issued_handoff_sha256", "--expect-return-sha256":"returned_response_sha256",
}


class FollowupResolutionCLI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Generate real pre-resolution artifacts: HTTP case export, two responses, sender
        # decision, and two valid returns to the SAME issued handoff. No persistent server.
        fixture=prior.ReconcileFollowupCLI
        cls.addClassCleanup(fixture.doClassCleanups)
        fixture.setUpClass()
        cls.inputs=fixture.files
        cls.raw=fixture.raw
        cls.amount=fixture.amount

    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.d=Path(temp.name)
        for name,raw in self.inputs.items():
            (self.d/name).write_bytes(raw)
        self.old=json.loads(prior.ok(self.d,"reconcile-followup",*INPUTS,"--format","json"))
        self.pins=tuple(piece for flag,key in SOURCE_PINS.items() for piece in (flag,self.old["source"][key]))

    def resolve(self, actions=ACTIONS, inputs=INPUTS, extra=(), output=FINAL):
        prior.ok(self.d,"resolve-followup",*inputs,"--by","Sending desk",*actions,*extra,"-o",output)
        return json.loads((self.d/output).read_bytes())

    def check(self, inputs=INPUTS, final=FINAL, extra=()):
        return json.loads(prior.ok(self.d,"check-resolution",*inputs,final,*extra,"--format","json"))

    def rejected(self,*args):
        path=self.d/"rejected.json"
        cmd=prior.run(self.d,*args,"-o",path.name)
        self.assertNotEqual(cmd.returncode,0)
        self.assertEqual(cmd.stdout,"")
        self.assertFalse(path.exists())
        self.assertFalse(list(self.d.glob(".vision-handoff-*")))

    def test_resolve_and_read_back_exact_checked_facts_without_issued_copy(self):
        for name in self.inputs.keys()-set(INPUTS):
            (self.d/name).unlink()
        record=self.resolve(extra=self.pins)
        self.assertEqual(record["schema"],"vision/followup-resolution@1")
        sha=prior.digest({k:v for k,v in record.items() if k!="sha256"})
        self.assertEqual(sha,record["sha256"])
        self.assertEqual(record["source"],self.old["source"])
        self.assertEqual([a["number"] for a in record["actions"]],[2,4])
        checked=self.check(extra=(*self.pins,"--expect-resolution-sha256",sha))
        self.assertEqual(checked["schema"],"vision/followup-resolution-report@1")
        self.assertEqual(checked["author"],"Sending desk")
        self.assertFalse(checked["issued_copy_checked"])
        self.assertEqual(checked["source"],{**record["source"],"resolution_sha256":sha})
        self.assertEqual(checked["queues"],dict(open=[2,3,4],complete=[],prior_retained=[1],accepted=[2],
                                               declined=[],kept_open=[4]))
        self.assertEqual(checked["counts"],{"questions":4,"reissued":2,
                         **{name:len(ids) for name,ids in checked["queues"].items()}})
        for old,row in zip(self.old["questions"], checked["questions"]):
            self.assertEqual({k:row[k] for k in old},old)
            entry=row["resolution"]
            if old["followup_number"] is None:
                self.assertIsNone(entry)
                continue
            self.assertEqual(entry["number"],old["number"])
            self.assertEqual(entry["followup_number"],old["followup_number"])
            self.assertEqual(entry["alert_id"],old["alert_id"])
            self.assertEqual(entry["evidence_sha256"],old["anchor"]["evidence_sha256"])
            self.assertEqual(entry["question_sha256"],old["question_sha256"])
            self.assertEqual(entry["followup_question_sha256"],old["returned"]["question_sha256"])
            self.assertEqual(entry["returned_answer_sha256"],prior.digest(old["returned"]))
        h=json.loads(self.inputs[INPUTS[0]])
        raw=base64.b64decode(h["source"]["data"],validate=True)
        self.assertEqual(raw,self.raw)
        self.assertEqual(hashlib.sha256(raw).hexdigest(),record["source"]["raw_sha256"])
        row=checked["questions"][1]
        event=next(a["evidence"] for a in json.loads(raw)["case"]["alerts"] if a["id"]==row["alert_id"])
        self.assertEqual(row["returned"]["observed"],f'{event["contract"] or "native"}:{event["raw_amount"]}')
        self.assertEqual((row["question"],row["sender_state"],row["finding_status"]),
                         ("Why did the transfer occur?","open","accepted"))
        text=prior.ok(self.d,"check-resolution",*INPUTS,FINAL)
        for s in (row["question"],row["returned"]["question"],self.amount,row["resolution"]["reason"],sha):
            self.assertIn(s,text)
        self.assertEqual({p.name for p in self.d.iterdir()},set(INPUTS)|{FINAL})
        self.assertTrue(all((self.d/name).read_bytes()==self.inputs[name] for name in INPUTS))

    def test_complete_is_sender_state_and_never_rewrites_case_or_prior_resolutions(self):
        actions=("--accept","2","complete","Recorded quantity review is complete.",
                 "--keep-open","4","Context remains outstanding.")
        record=self.resolve(actions,extra=("--issued","issued.json"))
        report=self.check(extra=("--issued","issued.json","--expect-resolution-sha256",record["sha256"]))
        self.assertTrue(report["issued_copy_checked"])
        self.assertEqual((report["queues"]["complete"],report["queues"]["open"],report["queues"]["prior_retained"]),
                         ([2],[3,4],[1]))
        self.assertEqual(report["case"],self.old["case"])
        self.assertEqual(report["questions"][1]["returned"]["observed"],self.amount)
        self.assertIsNone(report["questions"][0]["resolution"])
        self.assertIsNone(report["questions"][2]["resolution"])

    def test_decline_of_a_checked_contradiction_keeps_its_exact_finding_in_the_source(self):
        inputs=(*INPUTS[:-1],"contra.json")
        self.resolve(("--decline","2","Zero was the wrong comparison for this question.",
                      "--keep-open","4","Missing business context."),inputs=inputs)
        report=self.check(inputs=inputs)
        row=report["questions"][1]
        self.assertEqual(report["queues"]["declined"],[2])
        self.assertEqual(row["sender_state"],"open")
        self.assertEqual(row["finding_status"],"declined")
        self.assertEqual((row["returned"]["disposition"],row["returned"]["claim"],row["returned"]["observed"]),
                         ("contradicted","native:0",self.amount))
        self.assertIn(2,report["queues"]["open"])

    def test_numbers_are_original_only_and_every_reissue_requires_a_compatible_action(self):
        accept=("--accept","2","open","Quantity only.")
        keep=("--keep-open","4","Needs context.")
        for args in (accept,(*accept,*accept),("--accept","1","open","Follow-up ordinal only.",*keep),
                     (*accept,"--decline","4","No field to decline."),(*accept,"--accept","4","complete","No predicate."),
                     (*accept,"--keep-open","3","Prior unresolved.",*keep),
                     ("--accept","2","maybe","Unknown state.",*keep)):
            with self.subTest(args=args):
                self.rejected("resolve-followup",*INPUTS,"--by","Desk",*args)

    def test_other_genuine_return_to_the_same_issued_handoff_and_false_bindings_fail(self):
        self.resolve()
        # Only the self-declared reviewer differs. Rebuild a fully valid alternative
        # against the same canonical issued handoff, with the same predicates and notes.
        original=json.loads(self.inputs["reply.json"])
        flags=[]
        for a in original["answers"]:
            flags.extend(("--"+a["disposition"],str(a["number"])))
            if a["disposition"]!="unresolved":
                flags.extend((a["field"],a["claim"]))
            flags.append(a["note"])
        prior.ok(self.d,"respond","issued.json","--by","Another return label",*flags,"-o","other-return.json")
        alternate=json.loads(prior.ok(self.d,"reconcile-followup",*INPUTS[:-1],"other-return.json","--format","json"))
        self.assertEqual(alternate["source"]["issued_handoff_sha256"],self.old["source"]["issued_handoff_sha256"])
        self.assertNotEqual(alternate["source"]["returned_response_sha256"],self.old["source"]["returned_response_sha256"])
        self.rejected("check-resolution",*INPUTS[:-1],"other-return.json",FINAL)
        for source,field in [(FINAL,"returned_answer_sha256"),(FINAL,"evidence_sha256"),("reply.json","claim")]:
            obj=json.loads((self.d/source).read_bytes())
            row=obj["actions"][0] if source==FINAL else obj["answers"][0]
            row[field]="0"*64 if source==FINAL else "native:0"
            (self.d/"altered.json").write_bytes(prior.reseal(obj))
            args=(*INPUTS,"altered.json") if source==FINAL else (*INPUTS[:-1],"altered.json",FINAL)
            self.rejected("check-resolution",*args)

    def test_all_issued_and_final_pins_and_no_overwrite(self):
        self.resolve()
        wrong="f"*64
        for flag in SOURCE_PINS:
            self.rejected("resolve-followup",*INPUTS,"--by","Desk",*ACTIONS,flag,wrong)
            self.rejected("check-resolution",*INPUTS,FINAL,flag,wrong)
        self.rejected("check-resolution",*INPUTS,FINAL,"--expect-resolution-sha256",wrong)
        self.rejected("check-resolution",*INPUTS,FINAL,"--issued","sibling-issued.json")
        self.rejected("resolve-followup",*INPUTS,"--by","Desk",*ACTIONS,"--issued","sibling-issued.json")
        self.rejected("check-resolution",INPUTS[0],INPUTS[2],INPUTS[1],*INPUTS[3:],FINAL)
        for args in (("resolve-followup",*INPUTS,"--by","Desk",*ACTIONS),
                     ("check-resolution",*INPUTS,FINAL,"--format","json")):
            for target in (FINAL,INPUTS[-1]):
                prior_bytes=(self.d/target).read_bytes()
                result=prior.run(self.d,*args,"-o",target)
                self.assertNotEqual(result.returncode,0)
                self.assertEqual(result.stdout,"")
                self.assertEqual((self.d/target).read_bytes(),prior_bytes)
                self.assertFalse(list(self.d.glob(".vision-handoff-*")))
