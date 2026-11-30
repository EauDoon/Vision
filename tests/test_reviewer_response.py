"""Verify detached responses using genuine cases and handoffs, including colliding local IDs."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

import handoff_packet
from reviewer_response import MAX_RESPONSE_BYTES, build_response, check_response, read_response
from store import DEMO_ADDRESS, TOKEN, Store, digest
from watch_cases import Casework, read_packet
from watch_collection import FIXTURE_END, FIXTURE_START, Collection


def rehash(response):
    response["sha256"] = digest({k:v for k,v in response.items() if k != "sha256"})
    return response


class ReviewerResponseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name)
        cls.checked = cls.make_handoff("primary")
        cls.other = cls.make_handoff("other")

    @classmethod
    def make_handoff(cls, suffix):
        db = cls.folder / f"{suffix}.sqlite"
        store = Store(db)
        collection = Collection(store)
        work = Casework(store, collection)
        collection.after_window = work.evaluate_in
        wid = collection.create_watch("Sample", "synthetic", DEMO_ADDRESS, FIXTURE_START, FIXTURE_END)["id"]
        work.create_rule(wid, "Token", "any", TOKEN, "0")
        work.create_rule(wid, "Native", "any", "native", "0")
        collection.run(wid)
        alerts = work.inbox(wid)
        native = next(a for a in alerts if a["asset"] == "native")
        token = next(a for a in alerts if a["asset"] != "native")
        cid = work.open_case(native["id"], "Review " + suffix)["id"]
        work.attach(cid, token["id"])
        case = work.export(cid)
        db.unlink()
        path = cls.folder / f"{suffix}-source.json"
        path.write_bytes(json.dumps(case,indent=2).encode() + b"\r\n")
        assert read_packet(path) == case
        brief = dict(title="Review", prepared_by="Operator", purpose="Review observations.",
                     questions=[dict(alert_id=(native if i % 2 else token)["id"],question=f"Review item {i}?")
                                for i in range(1,7)])
        envelope = handoff_packet.build(handoff_packet.read_source(path), brief)
        path = cls.folder / f"{suffix}-handoff.json"
        path.write_bytes(json.dumps(envelope).encode())
        return handoff_packet.read_checked(path)

    def answers(self):
        _, packet, brief, _ = self.checked
        by_id = {a["id"]:a for a in packet["case"]["alerts"]}
        native, token = [by_id[q["alert_id"]] for q in brief["questions"][:2]]
        witness = token["evidence"]["witness"]
        return [
            dict(number=1,disposition="supported",field="event",claim=native["event_id"],note="Compare the ID."),
            dict(number=2,disposition="supported",field="amount",claim=f"{TOKEN}:{token['raw_amount']}",note="Raw units."),
            dict(number=3,disposition="supported",field="block",claim=str(native["block_number"]),note="Recorded height."),
            dict(number=4,disposition="supported",field="window",claim=f"{witness['window_start']}..{witness['window_end']}",note="Inclusive."),
            dict(number=5,disposition="contradicted",field="direction",claim="self",note="Both sides did not match."),
            dict(number=6,disposition="unresolved",note="Further provenance needed."),
        ]

    def response(self):
        return build_response(self.checked,"Reviewer",self.answers())

    def test_fields_and_unresolved_return_in_original_order(self):
        answers = self.answers()
        response = build_response(self.checked,"Reviewer",list(reversed(answers)))
        self.assertEqual(response,self.response())
        results = check_response(self.checked,response)
        self.assertEqual([r["number"] for r in results],list(range(1,7)))
        self.assertEqual(len({a["question_sha256"] for a in results}),6)
        for i in range(4):
            self.assertEqual(results[i]["observed"],answers[i]["claim"])
        self.assertNotEqual(results[4]["observed"],results[4]["claim"])
        self.assertEqual([results[5][k] for k in ("field","claim","observed")],[None]*3)
        path = self.folder / "submitted.json"
        path.write_bytes(json.dumps(response,ensure_ascii=True).encode())
        self.assertEqual(check_response(self.checked,read_response(path)),results)

    def test_two_independent_cases_with_same_ids_do_not_exchange_responses(self):
        left, right = [checked[1]["case"] for checked in (self.checked,self.other)]
        for k in ("id","watch_id"):
            self.assertEqual(left[k],right[k])
        self.assertEqual([a["id"] for a in left["alerts"]],[a["id"] for a in right["alerts"]])
        with self.assertRaisesRegex(ValueError,"exact handoff"):
            check_response(self.other,self.response())

    def test_same_case_different_bytes_or_brief_changes_binding(self):
        env, packet, brief, raw = self.checked
        authored = {**brief,"questions":[{k:q[k] for k in ("alert_id","question")} for q in brief["questions"]]}
        for variant in (handoff_packet.build(raw+b"\n",authored),
                        handoff_packet.build(raw,{**authored,"questions":authored["questions"][::-1]})):
            alt = (variant,*handoff_packet.inspect_packet(variant))
            self.assertEqual(packet["sha256"],alt[1]["sha256"])
            with self.assertRaises(ValueError):
                check_response(alt,self.response())
        reordered = alt
        response = self.response()
        response["source"]["handoff_sha256"] = reordered[0]["sha256"]
        with self.assertRaisesRegex(ValueError,"different question"):
            check_response(reordered,rehash(response))

    def test_rehashed_dispositions_and_witnesses_are_recomputed(self):
        for mutate in (lambda r:r["answers"][1].update(claim="native:"+r["answers"][1]["claim"].split(":")[1]),
                       lambda r:r["answers"][2].update(disposition="contradicted"),
                       lambda r:r["answers"][4].update(disposition="supported"),
                       lambda r:r["answers"][0].update(question_sha256="0"*64),
                       lambda r:r["source"].update(raw_sha256="f"*64),
                       lambda r:r["source"].update(packet_sha256="f"*64),
                       lambda r:r["answers"][5].update(field="event"),
                       lambda r:r["answers"].pop()):
            response = self.response()
            mutate(response)
            with self.assertRaises(ValueError):
                check_response(self.checked,rehash(response))

    def test_wrong_amount_asset_is_a_contradiction_even_when_quantity_matches(self):
        answers = self.answers()
        amount = answers[1]["claim"].split(":")[1]
        answers[1].update(claim=f"native:{amount}",disposition="contradicted")
        verified = check_response(self.checked,build_response(self.checked,"Desk",answers))
        self.assertEqual(verified[1]["observed"],f"{TOKEN}:{amount}")
        answers[1]["disposition"] = "supported"
        with self.assertRaises(ValueError):
            build_response(self.checked,"Desk",answers)
        answers = self.answers()
        answers[0].update(field="amount",claim="native:0",disposition="contradicted")
        verified = check_response(self.checked,build_response(self.checked,"Desk",answers))
        self.assertTrue(verified[0]["observed"].startswith("native:"))

    def test_malformed_claims_do_not_count_as_contradictions(self):
        for field, claims in {
                "event": ["", "  abc","line\nother","a\x1b[0m","x"*257],
                "block": ["01","-1","0x1","１",str(2**53)],
                "window":["10..1","1...2","1..02","one..two","1..2..3","-1..0"],
                "amount":["eth:0","native:01","native:+1","native:"+str(2**256),
                          "0x"+"Aa"*20+":2","0x12:4","native:1.2"],
                "direction":["incoming","any","OUT"],
                "surprise":["example"]}.items():
            for claim in claims:
                with self.subTest(field=field,claim=claim), self.assertRaises(ValueError):
                    answers = self.answers()
                    answers[0].update(field=field,claim=claim,disposition="contradicted")
                    build_response(self.checked,"Desk",answers)

    def test_missing_duplicate_extra_or_mistyped_questions_are_rejected(self):
        for mutate in (lambda a:a.pop(),lambda a:a.append(a[0]),lambda a:a[4].update(number=1),
                       lambda a:a[0].update(number=True),lambda a:a[0].update(number=7),
                       lambda a:a[2].update(note=""),lambda a:a[0].update(observed="forged"),
                       lambda a:a[0].update(disposition="unresolved")):
            with self.assertRaises(ValueError):
                answers = self.answers()
                mutate(answers)
                build_response(self.checked,"Reviewer",answers)

    def test_file_checks_duplicate_keys_size_depth_and_own_checksum(self):
        path = self.folder / "bad-review.json"
        for raw in (b'{"reviewer":"A","reviewer":"B"}',b'null',b"["*100+b"]"*100,b'{"field":Infinity}',
                    b'{"reviewer":"bad\xff"}'):
            path.write_bytes(raw)
            with self.assertRaises(ValueError):
                read_response(path)
        response = copy.deepcopy(self.response())
        response["reviewer"] = "Different"
        path.write_bytes(json.dumps(response).encode())
        with self.assertRaisesRegex(ValueError,"checksum"):
            read_response(path)
        with path.open("wb") as stream:
            stream.truncate(MAX_RESPONSE_BYTES+1)
        with self.assertRaises(ValueError):
            read_response(path)

    def test_swapping_stored_question_bindings_fails_but_a_new_valid_response_can_be_authored(self):
        original = self.response()
        swapped = copy.deepcopy(original)
        a, b = swapped["answers"][0], swapped["answers"][2]
        a["question_sha256"], b["question_sha256"] = b["question_sha256"], a["question_sha256"]
        with self.assertRaisesRegex(ValueError,"different question"):
            check_response(self.checked,rehash(swapped))
        rewritten = self.answers()
        rewritten[0]["note"] = "A second reviewer recorded the same event identifier."
        replacement = build_response(self.checked,"Self-declared alias",rewritten)
        self.assertNotEqual(original["sha256"],replacement["sha256"])
        self.assertEqual(check_response(self.checked,original)[0]["observed"],
                         check_response(self.checked,replacement)[0]["observed"])
