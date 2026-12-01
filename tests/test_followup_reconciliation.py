"""Map checked follow-up returns onto original questions without changing sender decisions."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from decision_record import build_decision, build_followup
from followup_reconciliation import reconcile
from handoff_packet import build, inspect_packet, read_checked
from reviewer_response import build_response, read_response
from store import DEMO_ADDRESS, TOKEN, Store, digest
from watch_cases import Casework
from watch_collection import Collection, FIXTURE_END, FIXTURE_START


def rehash(packet):
    packet["sha256"] = digest({k: v for k, v in packet.items() if k != "sha256"})
    return packet


class FollowupReconciliationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name)
        db = cls.folder / "origin.sqlite"
        store = Store(db)
        collection = Collection(store)
        work = Casework(store, collection)
        collection.after_window = work.evaluate_in
        watch = collection.create_watch("Local observations","synthetic",DEMO_ADDRESS,FIXTURE_START,FIXTURE_END)["id"]
        for name, asset in (("Token", TOKEN), ("Native", "native")):
            work.create_rule(watch,name,"any",asset,"0")
        collection.run(watch)
        alerts = work.inbox(watch)
        cls.token = next(a for a in alerts if a["asset"] == TOKEN)
        cls.native = next(a for a in alerts if a["asset"] == "native")
        case_id = work.open_case(cls.token["id"],"Investigate observations")["id"]
        work.attach(case_id,cls.native["id"])
        cls.raw = json.dumps(work.export(case_id),indent=2).replace("\n","\r\n").encode()
        db.unlink()
        alerts = [cls.token,cls.native,cls.token,cls.native,cls.token,cls.native]
        cls.original,cls.left,cls.right = cls.handoff_and_pair(alerts)
        cls.entries = [
            dict(number=1,action="adopt",side="left",reason="Retain this raw amount comparison."),
            dict(number=2,action="unresolved",reason="Leave the original decision unresolved."),
            dict(number=3,action="follow-up",reason="Request the block.",question="Which height?"),
            dict(number=4,action="adopt",side="right",reason="Retain the comparison against a different asset."),
            dict(number=5,action="follow-up",reason="Request the field.",question="What is its raw amount?"),
            dict(number=6,action="follow-up",reason="Request the other alert.",question="What is its raw amount?"),
        ]
        cls.decision = build_decision(cls.original,cls.left,cls.right,"Sender",cls.entries)
        env = build_followup(cls.original,cls.left,cls.right,cls.decision)
        cls.issued = (env,*inspect_packet(env))
        cls.answers = [
            dict(number=1,disposition="supported",field="block",claim=str(cls.token["block_number"]),note="Height confirmed."),
            dict(number=2,disposition="unresolved",note="Pending additional evidence."),
            dict(number=3,disposition="contradicted",field="amount",claim=f"{TOKEN}:{cls.native['raw_amount']}",
                 note="Exact quantity but another asset."),
        ]
        cls.returned = build_response(cls.issued,"Follow-up reviewer",cls.answers)

    @classmethod
    def handoff_and_pair(cls, alerts):
        brief = dict(title="Original",prepared_by="Sender",purpose="Check source fields.",
                     questions=[dict(alert_id=a["id"],question=f"Original Q{n}?") for n,a in enumerate(alerts,1)])
        env = build(cls.raw,brief)
        checked = (env,*inspect_packet(env))
        left, right = [], []
        for n,a in enumerate(alerts,1):
            left.append(dict(number=n,disposition="supported",field="amount",claim=f"{a['asset']}:{a['raw_amount']}",
                             note="Exact field."))
            right.append(dict(number=n,disposition="contradicted",field="amount",claim="native:0",note="Different amount."))
        return checked,build_response(checked,"Desk",left),build_response(checked,"Desk",right)

    def report(self, returned=None, issued=None):
        return reconcile(self.original,self.left,self.right,self.decision,
                         self.returned if returned is None else returned,issued)

    def test_original_numbers_and_per_question_provenance_across_all_queues(self):
        report = self.report()
        self.assertEqual(report["queues"], {"retained-finding":[1,4],"earlier-unresolved":[2],
                                           "returned-field":[3,6],"returned-unresolved":[5]})
        self.assertEqual(report["counts"], {"questions":6,"followup_questions":3,"retained-finding":2,
                                           "earlier-unresolved":1,"returned-field":2,"returned-unresolved":1})
        self.assertFalse(report["issued_copy_checked"])
        self.assertEqual(report["author"],"Sender")
        self.assertEqual(report["reviewer"],"Follow-up reviewer")
        self.assertEqual(report["case"]["status"], "open")
        self.assertEqual(report["coverage"],self.original[1]["case"]["coverage"])
        for n,row in enumerate(report["questions"],1):
            self.assertEqual(row["number"],n)
            self.assertEqual(row["question"],f"Original Q{n}?")
            self.assertEqual(row["decision"],self.decision["entries"][n-1])
            self.assertEqual(row["question_sha256"],row["decision"]["question_sha256"])
            if n in (1,2,4):
                self.assertIsNone(row["returned"])
                self.assertIsNone(row["followup_number"])
                continue
            expected = {3:1,5:2,6:3}[n]
            answer = row["returned"]
            self.assertEqual((row["followup_number"],answer["number"]), (expected,expected))
            self.assertEqual(answer["question"],row["decision"]["question"])
            self.assertEqual(answer["anchor"],row["anchor"])
            self.assertEqual(answer["alert_id"],row["alert_id"])
            self.assertEqual(answer["question_sha256"],self.returned["answers"][expected-1]["question_sha256"])
            self.assertEqual(answer["reviewer"],report["reviewer"])
        rows = report["questions"]
        self.assertEqual(rows[2]["alert_id"],rows[4]["alert_id"])
        self.assertNotEqual(rows[4]["alert_id"],rows[5]["alert_id"])
        self.assertEqual(rows[4]["returned"]["question"],rows[5]["returned"]["question"])
        self.assertNotEqual(rows[4]["returned"]["question_sha256"],rows[5]["returned"]["question_sha256"])
        self.assertIsNone(rows[4]["returned"]["field"])
        self.assertEqual(rows[5]["evidence"]["evidence_sha256"],rows[5]["anchor"]["evidence_sha256"])
        self.assertEqual(rows[5]["returned"]["observed"],f"native:{self.native['raw_amount']}")
        self.assertEqual(rows[5]["returned"]["disposition"],"contradicted")
        self.assertEqual(rows[3]["decision"]["finding"]["disposition"],"contradicted")
        self.assertEqual(rows[2]["decision"]["action"],"follow-up")

    def test_actual_supplied_copy_can_be_reformatted_but_exact_source_stays_pinned(self):
        path = self.folder / "reformatted-followup.json"
        path.write_text(json.dumps(self.issued[0],indent=4,sort_keys=True))
        model = self.report(issued=read_checked(path))
        model_without_copy = self.report()
        self.assertTrue(model["issued_copy_checked"])
        self.assertEqual(model,{**model_without_copy,"issued_copy_checked":True})
        self.assertEqual(model["source"],{**self.decision["source"], "decision_sha256":self.decision["sha256"],
                         "issued_handoff_sha256":self.issued[0]["sha256"], "returned_response_sha256": self.returned["sha256"]})
        # Independent 2.2 construction from original bytes and the exact issued user-authored fields.
        brief = {**self.issued[2],"questions":[{k:q[k] for k in ("alert_id","question")} for q in self.issued[2]["questions"]]}
        self.assertEqual(build(self.raw,brief),self.issued[0])
        divergent = build(self.raw+b" ",brief)
        with self.assertRaisesRegex(ValueError,"Issued handoff copy"):
            self.report(issued=(divergent,*inspect_packet(divergent)))

    def test_reformatted_original_keeps_25_issued_file_serialization(self):
        from incident_handoff import packet_bytes
        original_file = self.folder / "reformatted-original.json"
        original_file.write_text(json.dumps(self.original[0],sort_keys=True,indent=2))
        checked = read_checked(original_file)
        self.assertNotEqual(list(checked[0]["source"]),list(self.original[0]["source"]))
        actual = build_followup(checked,self.left,self.right,self.decision)
        old_brief = {**self.issued[2], "questions":[{k:q[k] for k in ("alert_id","question")}
                                                   for q in self.issued[2]["questions"]]}
        previous_issuer = build(checked[3], old_brief)
        self.assertEqual(packet_bytes(actual),packet_bytes(previous_issuer))
        result = reconcile(checked,self.left,self.right,self.decision,self.returned,self.issued)
        self.assertEqual(result["source"]["issued_handoff_sha256"],self.issued[0]["sha256"])

    def test_same_followup_questions_and_identical_ids_across_decisions_do_not_rebind(self):
        entries = copy.deepcopy(self.entries)
        entries[0]["reason"] += " New reasoning."
        other_decision = build_decision(self.original,self.left,self.right,"Sender",entries)
        env = build_followup(self.original,self.left,self.right,other_decision)
        alternative = (env,*inspect_packet(env))
        self.assertEqual(self.issued[2]["questions"],alternative[2]["questions"])
        self.assertNotEqual(self.issued[0]["sha256"],env["sha256"])
        with self.assertRaisesRegex(ValueError,"Issued handoff copy"):
            self.report(issued=alternative)
        other_return = build_response(alternative,"Follow-up reviewer",self.answers)
        self.assertEqual([a["question_sha256"] for a in other_return["answers"]],
                         [a["question_sha256"] for a in self.returned["answers"]])
        with self.assertRaisesRegex(ValueError,"Follow-up response failed verification"):
            self.report(other_return)
        with self.assertRaises(ValueError):
            reconcile(self.original,self.left,self.right,other_decision,self.returned)

    def test_substitution_bad_projection_swapped_answers_or_boolean_number_fail_closed(self):
        with self.assertRaisesRegex(ValueError,"ordered pair"):
            reconcile(self.original,self.right,self.left,self.decision,self.returned)
        with self.assertRaisesRegex(ValueError,"Follow-up response"):
            self.report(self.left)
        for mutate in (lambda r:r["answers"][0].update(number=True),
                       lambda r:r["answers"][0].update(claim="0"),
                       lambda r:r["answers"][1].update(question_sha256=r["answers"][2]["question_sha256"]),
                       lambda r:r["answers"].reverse(), lambda r:r["answers"].pop(),
                       lambda r:r["source"].update(raw_sha256="f"*64)):
            forged = copy.deepcopy(self.returned)
            mutate(forged)
            with self.assertRaisesRegex(ValueError,"Follow-up response failed verification"):
                self.report(rehash(forged))

    def test_no_issuance_does_not_silently_return_an_empty_reconciliation(self):
        entries = [dict(number=n,action="unresolved",reason="Leave open.") for n in range(1,7)]
        decision = build_decision(self.original,self.left,self.right,"Sender",entries)
        with self.assertRaisesRegex(ValueError,"No follow-up"):
            reconcile(self.original,self.left,self.right,decision,self.returned)

    def test_twelve_answers_and_full_length_unicode_notes_reopen_from_disk(self):
        checked,left,right = self.handoff_and_pair([self.token]*12)
        entries = [dict(number=n,action="follow-up",reason="Request a comparison.",question="🪙"*998+f"{n:02d}")
                   for n in range(1,13)]
        decision = build_decision(checked,left,right,"Sender",entries)
        env = build_followup(checked,left,right,decision)
        issued = (env,*inspect_packet(env))
        answers = [dict(number=n,disposition="unresolved",note="🪙"*1000) for n in range(1,13)]
        response = build_response(issued,"Desk",answers)
        path = self.folder / "max-answers.json"
        path.write_text(json.dumps(response,ensure_ascii=True))
        model = reconcile(checked,left,right,decision,read_response(path),issued)
        self.assertEqual(model["queues"]["returned-unresolved"],list(range(1,13)))
        self.assertEqual(model["counts"]["followup_questions"],12)
        self.assertEqual(model["questions"][-1]["returned"]["note"],answers[-1]["note"])
        damaged = copy.deepcopy(response)
        damaged["answers"][-1]["note"] += "x"
        with self.assertRaises(ValueError):
            reconcile(checked,left,right,decision,rehash(damaged))
