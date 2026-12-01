"""Final sender actions on actual returns from the watch, investigation and detached-review workflow."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from decision_record import build_decision, build_followup
from followup_reconciliation import reconcile
from followup_resolution import MAX_RESOLUTION_BYTES, build_resolution, read_resolution, verify_resolution
from handoff_packet import build, inspect_packet
from reviewer_response import build_response
from store import DEMO_ADDRESS, TOKEN, Store, digest
from watch_cases import Casework
from watch_collection import FIXTURE_END, FIXTURE_START, Collection


def rehash(record):
    record["sha256"] = digest({k: v for k, v in record.items() if k != "sha256"})
    return record


class ResolutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name)
        db = cls.folder / "origin.sqlite"
        store = Store(db)
        collection = Collection(store)
        cases = Casework(store, collection)
        collection.after_window = cases.evaluate_in
        wid = collection.create_watch("Source", "synthetic", DEMO_ADDRESS, FIXTURE_START, FIXTURE_END)["id"]
        cases.create_rule(wid,"Token receipts","any",TOKEN,"0")
        collection.run(wid)
        cls.alert, = cases.inbox(wid)
        cid = cases.open_case(cls.alert["id"],"Source observations")["id"]
        cls.raw = (json.dumps(cases.export(cid),indent=2)+"\r\n").encode()
        db.unlink()
        cls.original,cls.left,cls.right,cls.decision,cls.issued,cls.returned = cls.inputs(6)
        cls.reconciliation = reconcile(cls.original,cls.left,cls.right,cls.decision,cls.returned)

    @classmethod
    def inputs(cls, count, *, reissue_all=False):
        aid = cls.alert["id"]
        brief = dict(title="Questions",prepared_by="Original sender",purpose="Inspect recorded fields.",
                     questions=[dict(alert_id=aid,question=f"Original question {n}?") for n in range(1,count+1)])
        env = build(cls.raw,brief)
        checked = (env,*inspect_packet(env))
        earlier = [dict(number=n,disposition="supported",field="amount",claim=f"{TOKEN}:{cls.alert['raw_amount']}",
                        note="Bounded observation.") for n in range(1,count+1)]
        left = build_response(checked,"Review A",earlier)
        right = build_response(checked,"Review B",earlier)
        entries, followups = [], []
        for n in range(1,count+1):
            if n == 1 and not reissue_all:
                entries.append(dict(number=n,action="adopt",side="left",reason="Retain the prior field."))
            elif n == 2 and not reissue_all:
                entries.append(dict(number=n,action="unresolved",reason="Prior unresolved."))
            else:
                entries.append(dict(number=n,action="follow-up",reason="Request a literal.",question=f"Follow-up for {n}?"))
                number = len(followups)+1
                if n == 4 and not reissue_all:
                    followups.append(dict(number=number,disposition="unresolved",note="Further work."))
                elif n in (5,6):
                    followups.append(dict(number=number,disposition="contradicted",field="amount",
                                          claim=f"native:{cls.alert['raw_amount']}",note="Different asset."))
                else:
                    followups.append(dict(number=number,disposition="supported",field="block",
                                          claim=str(cls.alert["block_number"]),note="Observed."))
        decision = build_decision(checked,left,right,"Prior author",entries)
        follow = build_followup(checked,left,right,decision)
        issued = (follow,*inspect_packet(follow))
        returned = build_response(issued,"Returned reviewer",followups)
        return checked,left,right,decision,issued,returned

    def actions(self):
        return [
            dict(number=3,action="accept",state="open",reason="Accept the check. Leave the question open."),
            dict(number=4,action="keep-open",reason="No new comparison to adopt."),
            dict(number=5,action="decline",reason="This comparison does not answer the question."),
            dict(number=6,action="accept",state="complete",reason="Record the contradicted literal and finish review."),
        ]

    def record(self):
        return build_resolution(self.reconciliation,"Final author",self.actions())

    def report(self,record):
        return verify_resolution(self.reconciliation,record)

    def test_map_to_original_questions_and_distinguish_sender_completion_from_finding(self):
        record = self.record()
        self.assertEqual(record,build_resolution(self.reconciliation,"Final author",self.actions()[::-1]))
        report = self.report(record)
        self.assertEqual(report["queues"],dict(open=[2,3,4,5],complete=[6],prior_retained=[1],
                                              accepted=[3,6],declined=[5],kept_open=[4]))
        self.assertEqual(report["counts"],dict(questions=6,reissued=4,open=4,complete=1,prior_retained=1,
                                               accepted=2,declined=1,kept_open=1))
        self.assertEqual((report["author"],report["decision_author"],report["reviewer"]),
                         ("Final author","Prior author","Returned reviewer"))
        self.assertEqual(report["case"]["status"],"open")
        self.assertEqual([r["sender_state"] for r in report["questions"]],
                         ["prior-retained","open","open","open","open","complete"])
        self.assertEqual([r["finding_status"] for r in report["questions"]],
                         ["prior-retained","none","accepted","none","declined","accepted"])
        for row in report["questions"]:
            n = row["number"]
            self.assertEqual(row["decision"],self.decision["entries"][n-1])
            entry = row["resolution"]
            if n in (1,2):
                self.assertIsNone(entry)
                self.assertIsNone(row["returned"])
                continue
            self.assertEqual(entry["number"],n)
            self.assertEqual(entry["followup_number"],n-2)
            self.assertEqual(entry["followup_question_sha256"],row["returned"]["question_sha256"])
            self.assertEqual(entry["question_sha256"],row["question_sha256"])
            self.assertEqual(entry["alert_id"],self.alert["id"])
            self.assertEqual(entry["evidence_sha256"],row["anchor"]["evidence_sha256"])
            self.assertEqual(entry["returned_answer_sha256"],digest(row["returned"]))
        final = report["questions"][-1]
        self.assertEqual(final["returned"]["disposition"],"contradicted")
        self.assertEqual(final["returned"]["observed"],f"{TOKEN}:{self.alert['raw_amount']}")
        self.assertEqual(final["returned"]["claim"],f"native:{self.alert['raw_amount']}")
        self.assertEqual(report["source"],{**self.reconciliation["source"],"resolution_sha256":record["sha256"]})

    def test_missing_duplicate_extra_or_untouched_originals_fail(self):
        for change in (lambda a:a.pop(),lambda a:a.append(a[0]),lambda a:a[0].update(number=1),
                       lambda a:a[0].update(number=2),lambda a:a[0].update(number=4),lambda a:a[0].update(number=True),
                       lambda a:a[0].update(number=13),lambda a:a[1].update(state="open"),
                       lambda a:a[2].update(reason="\t"),lambda a:a[3].pop("state"),
                       lambda a:a[3].update(state=False),lambda a:a[1].update(state="complete")):
            actions = self.actions()
            change(actions)
            with self.assertRaises(ValueError):
                build_resolution(self.reconciliation,"Final author",actions)

    def test_unresolved_and_checked_returns_require_the_correct_kind_of_action(self):
        for index,action in ((0,dict(action="keep-open")),(1,dict(action="decline")),
                             (1,dict(action="accept",state="complete"))):
            actions = self.actions()
            orig = actions[index]
            actions[index] = dict(number=orig["number"],reason=orig["reason"],**action)
            with self.assertRaises(ValueError):
                build_resolution(self.reconciliation,"Final author",actions)
        for change in (lambda a:a[1].update(state="complete"),lambda a:a[2].update(state="complete"),
                       lambda a:a[0].update(action="keep-open"),lambda a:a[1].update(action="decline")):
            record = self.record()
            change(record["actions"])
            with self.assertRaises(ValueError):
                self.report(rehash(record))

    def test_all_source_pins_and_exact_answer_bindings_required_even_after_rehash(self):
        original = self.record()
        self.assertEqual(len(original["source"]),8)
        for key in original["source"]:
            for missing in (False,True):
                bad = copy.deepcopy(original)
                if missing:
                    del bad["source"][key]
                else:
                    bad["source"][key] = "f"*64
                with self.subTest(pin=key,missing=missing), self.assertRaises(ValueError):
                    self.report(rehash(bad))
        for change in (lambda a:a[0].update(question_sha256=a[2]["question_sha256"]),
                       lambda a:a[0].update(followup_question_sha256=a[2]["followup_question_sha256"]),
                       lambda a:a[0].update(returned_answer_sha256=a[1]["returned_answer_sha256"]),
                       lambda a:a[0].update(evidence_sha256="1"*64),lambda a:a[0].update(disposition="contradicted"),
                       lambda a:a[0].update(alert_id=True),lambda a:a[0].update(number=3.0),
                       lambda a:a[0].update(followup_number=True),lambda a:a[0].update(claim="native:0"),
                       lambda a:a.pop(),lambda a:a.reverse()):
            record = copy.deepcopy(original)
            change(record["actions"])
            with self.assertRaises(ValueError):
                self.report(rehash(record))

    def test_a_foreign_reviewer_note_with_same_values_requires_a_new_resolution(self):
        changed = copy.deepcopy(self.returned)
        changed["answers"][0]["note"] = "Same literal, amended reviewer wording."
        revised = reconcile(self.original,self.left,self.right,self.decision,rehash(changed))
        record = self.record()
        with self.assertRaises(ValueError):
            verify_resolution(revised,record)
        record["source"] = dict(revised["source"])
        with self.assertRaises(ValueError):
            verify_resolution(revised,rehash(record))
        new = build_resolution(revised,"Final author",self.actions())
        self.assertNotEqual(new["actions"][0]["returned_answer_sha256"],self.record()["actions"][0]["returned_answer_sha256"])
        self.assertEqual(verify_resolution(revised,new)["queues"],self.report(self.record())["queues"])

    def test_with_or_without_supplied_issued_copy_and_unsigned_reauthorship(self):
        paired = reconcile(self.original,self.left,self.right,self.decision,self.returned,self.issued)
        record = self.record()
        self.assertEqual(build_resolution(paired,"Final author",self.actions()),record)
        self.assertTrue(verify_resolution(paired,record)["issued_copy_checked"])
        edited = copy.deepcopy(record)
        edited["actions"][0]["reason"] += " Changed."
        with self.assertRaises(ValueError):
            self.report(edited)
        self.assertNotEqual(self.report(rehash(edited))["source"]["resolution_sha256"],record["sha256"])

    def test_twelve_large_reasons_fit_bounded_reader_and_compact_record_contains_no_source_payload(self):
        original,left,right,decision,issued,returned = self.inputs(12,reissue_all=True)
        reconciled = reconcile(original,left,right,decision,returned,issued)
        actions = [dict(number=n,action="accept",state="complete",reason="🪙"*1000) for n in range(1,13)]
        entry = build_resolution(reconciled,"🪙"*120,actions)
        data = json.dumps(entry,ensure_ascii=True,indent=2)
        self.assertNotIn('"evidence":',data)
        self.assertNotIn('"observed":',data)
        self.assertLess(len(data.encode()),MAX_RESOLUTION_BYTES)
        path = self.folder/"max.json"
        path.write_text(data)
        model = verify_resolution(reconciled,read_resolution(path))
        self.assertEqual(model["queues"]["complete"],list(range(1,13)))
        self.assertEqual(model["queues"]["open"],[])

    def test_reader_rejects_duplicate_deep_oversized_and_unsupported_inputs(self):
        path = self.folder/"reject.json"
        for raw in (b'{"author":"A","author":"B"}',b"null",b"["*30+b"]"*30,b'{"number":Infinity}',b'{}\xff'):
            path.write_bytes(raw)
            with self.assertRaises(ValueError):
                read_resolution(path)
        entry = self.record()
        entry["schema"] = "unknown"
        path.write_text(json.dumps(rehash(entry)))
        with self.assertRaises(ValueError):
            read_resolution(path)
        with path.open("wb") as stream:
            stream.truncate(MAX_RESOLUTION_BYTES+1)
        with self.assertRaises(ValueError):
            read_resolution(path)
