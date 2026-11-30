"""Pair genuine detached responses to a checked handoff from the normal local workflow."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from handoff_packet import build, inspect_packet, read_checked
from paired_review import compare_returns
from reviewer_response import build_response
from store import DEMO_ADDRESS, TOKEN, Store, digest
from watch_cases import Casework
from watch_collection import Collection, FIXTURE_END, FIXTURE_START


def answer(number, disposition, field=None, claim=None, note="Observed literal."):
    row = dict(number=number, disposition=disposition, note=note)
    if field is not None:
        row.update(field=field, claim=claim)
    return row


def rehash(response):
    response["sha256"] = digest({k:v for k,v in response.items() if k != "sha256"})
    return response


class PairedReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The read-back comparison runs after removing the originating database.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "source.sqlite"
            store = Store(db)
            collection = Collection(store)
            cases = Casework(store,collection)
            collection.after_window = cases.evaluate_in
            wid = collection.create_watch("Fixture", "synthetic", DEMO_ADDRESS, FIXTURE_START, FIXTURE_END)["id"]
            cases.create_rule(wid, "Token transfers", "any", TOKEN, "0")
            collection.run(wid)
            alert, = cases.inbox(wid)
            cid = cases.open_case(alert["id"], "Review question set")["id"]
            raw = json.dumps(cases.export(cid), indent=2).encode()
            db.unlink()
            brief = dict(title="Review the fixture", prepared_by="Investigator", purpose="Confirm each field.",
                         questions=[dict(alert_id=alert["id"], question=f"Question {i}?") for i in range(1,9)])
            env = build(raw,brief)
            source = root / "handoff.json"
            source.write_text(json.dumps(env),encoding="utf-8")
            cls.checked = read_checked(source)
            other = build(raw+b"\n",brief)
            cls.other = (other, *inspect_packet(other))
            cls.asset_amount = f"{TOKEN}:{alert['raw_amount']}"
            cls.event_id = alert["event_id"]
            cls.height = str(alert["block_number"])
            unresolved = lambda n: answer(n,"unresolved")
            cls.left = build_response(cls.checked,"Desk reviewer",[
                answer(1,"supported","event",cls.event_id),
                answer(2,"supported","amount",cls.asset_amount),
                answer(3,"supported","block",cls.height),
                unresolved(4),unresolved(5),
                answer(6,"contradicted","event","different:transfer"),
                answer(7,"supported","event",cls.event_id,note="Uppercase X."),
                answer(8,"contradicted","block","0"),
            ])
            cls.right = build_response(cls.checked,"Desk reviewer",[
                answer(1,"supported","event",cls.event_id),
                answer(2,"contradicted","amount",f"native:{alert['raw_amount']}"),
                answer(3,"supported","direction",alert["direction"]),
                answer(4,"supported","block",cls.height),unresolved(5),
                answer(6,"contradicted","event","different:transfer"),
                answer(7,"supported","event",cls.event_id,note="Uppercase x."),
                answer(8,"contradicted","block","1"),
            ])

    def test_all_categories_and_attention_are_independent_of_note_meaning(self):
        report = compare_returns(self.checked,self.left,self.right)
        rows = report["questions"]
        self.assertEqual(report["counts"], dict(questions=8,attention=7,by_category={
            "same-literal":3,"different-literals-same-field":2,"different-fields":1,"one-field-check":1,
            "both-unresolved":1,
        }))
        self.assertEqual(report["attention_questions"], list(range(2,9)))
        self.assertEqual([r["category"] for r in rows],[
            "same-literal","different-literals-same-field","different-fields","one-field-check","both-unresolved",
            "same-literal","same-literal","different-literals-same-field",
        ])
        self.assertFalse(rows[0]["needs_attention"])
        self.assertEqual(rows[5]["attention_reasons"],["contradicted-claim"])
        self.assertEqual(rows[6]["attention_reasons"],["different-notes"])
        self.assertFalse(rows[6]["notes_equal"])
        self.assertTrue(rows[6]["dispositions_equal"])
        self.assertTrue(rows[7]["dispositions_equal"])
        self.assertEqual(rows[7]["attention_reasons"],["different-literals-same-field","contradicted-claim"])

    def test_exact_amount_and_full_source_anchor_survive_projection(self):
        report = compare_returns(self.checked,self.left,self.right)
        row = report["questions"][1]
        alert = self.checked[1]["case"]["alerts"][0]
        self.assertEqual(row["left"]["claim"],self.asset_amount)
        self.assertNotEqual(row["right"]["claim"],self.asset_amount)
        self.assertEqual(row["left"]["observed"],self.asset_amount)
        self.assertEqual(row["right"]["observed"],self.asset_amount)
        self.assertFalse(row["dispositions_equal"])
        self.assertEqual(row["question_sha256"],self.right["answers"][1]["question_sha256"])
        self.assertEqual(row["anchor"],self.checked[2]["questions"][1]["anchor"])
        evidence = row["evidence"]
        self.assertEqual(evidence["event_id"],alert["event_id"])
        self.assertEqual(evidence["rule_id"],alert["rule_id"])
        self.assertEqual(evidence["evidence_sha256"],alert["evidence_sha256"])
        self.assertEqual(evidence["witness"]["parent_hash"],alert["evidence"]["witness"]["parent_hash"])
        self.assertEqual(evidence["raw_amount"],alert["raw_amount"])
        self.assertEqual(evidence["asset"],TOKEN)
        self.assertEqual(report["source"],self.left["source"])
        self.assertEqual(report["coverage"],self.checked[1]["case"]["coverage"])
        self.assertEqual(report["questions"][3]["left"]["observed"],None)

    def test_swapping_inputs_preserves_questions_and_reverses_sides(self):
        left, right = self.left,copy.deepcopy(self.right)
        right["reviewer"] = "Other declared label"
        rehash(right)
        forward = compare_returns(self.checked,left,right)
        backward = compare_returns(self.checked,right,left)
        self.assertFalse(forward["same_reviewer_label"])
        self.assertEqual(forward["counts"],backward["counts"])
        self.assertEqual(forward["left"],backward["right"])
        self.assertEqual(forward["right"],backward["left"])
        for a,b in zip(forward["questions"],backward["questions"]):
            self.assertEqual(a["left"],b["right"])
            self.assertEqual(a["right"],b["left"])
            self.assertEqual(a["left"]["response_sha256"],left["sha256"])
            self.assertEqual(a["right"]["reviewer"],right["reviewer"])
            self.assertEqual({k:v for k,v in a.items() if k not in ("left","right")},
                             {k:v for k,v in b.items() if k not in ("left","right")})
        self.assertTrue(compare_returns(self.checked,self.left,self.right)["same_reviewer_label"])

    def test_valid_canonical_duplicates_are_rejected_across_serializations(self):
        other_copy = json.loads(json.dumps(self.left,indent=4,sort_keys=True))
        with self.assertRaisesRegex(ValueError,"same canonical response"):
            compare_returns(self.checked,self.left,other_copy)

    def test_source_mismatch_is_attributed_to_exact_side(self):
        answers = [{k:v for k,v in a.items() if k != "question_sha256"} for a in self.left["answers"]]
        other = build_response(self.other,"Desk reviewer",answers)
        for label,a,b in (("Left",other,self.right),("Right",self.left,other)):
            with self.subTest(label=label),self.assertRaisesRegex(ValueError,label+" response failed"):
                compare_returns(self.checked,a,b)

    def test_rehashed_false_check_or_rebound_question_never_yields_comparison(self):
        forged = copy.deepcopy(self.right)
        forged["answers"][1]["disposition"] = "supported"
        with self.assertRaisesRegex(ValueError,"Right response failed"):
            compare_returns(self.checked,self.left,rehash(forged))
        wrong = copy.deepcopy(self.left)
        wrong["answers"][0]["question_sha256"] = wrong["answers"][6]["question_sha256"]
        with self.assertRaisesRegex(ValueError,"Left response failed"):
            compare_returns(self.checked,rehash(wrong),self.right)
