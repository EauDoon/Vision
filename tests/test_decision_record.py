"""Detached decisions over genuine handoffs and responses after the original database is removed."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

import handoff_packet
from decision_record import MAX_DECISION_BYTES, build_decision, build_followup, read_decision, verify_decision
from reviewer_response import build_response
from store import DEMO_ADDRESS, Store, digest, sample_events
from watch_cases import Casework
from watch_collection import Collection, FIXTURE_END, FIXTURE_START


def rehash(record):
    record["sha256"] = digest({k:v for k,v in record.items() if k != "sha256"})
    return record


class DecisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name)
        path = cls.folder / "origin.sqlite"
        store = Store(path)
        coll = Collection(store)
        cases = Casework(store,coll)
        coll.after_window = cases.evaluate_in
        watch = coll.create_watch("Bounded fixture", "synthetic", DEMO_ADDRESS, FIXTURE_START, FIXTURE_END)
        cases.create_rule(watch["id"], "Native", "any", "native", "0")
        coll.run(watch["id"])
        a,b = cases.inbox(watch["id"])
        cid = cases.open_case(a["id"], "Sender decisions")["id"]
        cases.attach(cid,b["id"])
        cls.raw = (json.dumps(cases.export(cid),indent=2)+"\r\n").encode()
        path.unlink()
        cls.a,cls.b = a,b
        cls.checked,cls.left,cls.right = cls.pair([a,a,b,a,b])

    @classmethod
    def pair(cls, alerts, extra=b""):
        brief = dict(title="Original handoff",prepared_by="Sender",purpose="Check fields.",
                     questions=[dict(alert_id=a["id"], question=f"Original Q{i}?") for i,a in enumerate(alerts,1)])
        env = handoff_packet.build(cls.raw+extra,brief)
        checked = (env,*handoff_packet.inspect_packet(env))
        left, right = [], []
        for n,alert in enumerate(alerts,1):
            supported = dict(number=n,disposition="supported",field="amount",claim="native:"+alert["raw_amount"],
                             note="Checked exact amount.")
            left.append(dict(number=n,disposition="unresolved",note="Missing a decision.") if n==4 else supported)
            right.append(supported if n==1 else dict(number=n,disposition="contradicted",field="amount",
                         claim="0x"+"ab"*20+":"+alert["raw_amount"],note="Different claimed asset."))
        return checked,build_response(checked,"Desk",left),build_response(checked,"Desk",right)

    def entries(self):
        return [
            dict(number=1,action="adopt",side="left",reason="Select matching literal."),
            dict(number=2,action="follow-up",reason="Check window.",question="Which window observed this?"),
            dict(number=3,action="unresolved",reason="No sender conclusion."),
            dict(number=4,action="adopt",side="right",reason="Selected the comparison against the wrong asset."),
            dict(number=5,action="follow-up",reason="Check units.",question="Which window observed this?"),
        ]

    def make(self, entries=None):
        return build_decision(self.checked,self.left,self.right,"Desk sender",self.entries() if entries is None else entries)

    def verify(self, record):
        return verify_decision(self.checked,self.left,self.right,record)

    def test_adopted_field_is_literally_the_selected_verified_comparison(self):
        record = self.make()
        self.assertEqual(self.make(self.entries()[::-1]),record)
        model = self.verify(record)
        self.assertEqual(model["counts"],{"questions":5,"adopt":2,"unresolved":1,"follow-up":2})
        self.assertFalse(model["questions"][0]["needs_attention"])  # Sender action required even here.
        for i,side in [(0,"left"),(3,"right")]:
            row = model["questions"][i]
            selected = row[side]
            adopted = row["decision"]["finding"]
            self.assertEqual(adopted,{k:selected[k] for k in
                             ("response_sha256","field","disposition","claim","observed")})
            self.assertEqual(row["question_sha256"],row["decision"]["question_sha256"])
        self.assertEqual(model["questions"][3]["decision"]["finding"]["disposition"],"contradicted")
        self.assertEqual(model["case"]["status"],"open")
        self.assertNotIn("finding",model["questions"][2]["decision"])
        self.assertEqual([q["followup_number"] for q in model["questions"]],[None,1,None,None,2])

    def test_followup_reopens_with_standard_verifier_exact_source_and_correct_alerts(self):
        decision = self.make()
        next_handoff = build_followup(self.checked,self.left,self.right,decision)
        self.assertEqual(next_handoff,build_followup(self.checked,self.left,self.right,decision))
        out = self.folder / "follow-up.json"
        out.write_text(json.dumps(next_handoff))
        _, case, brief, raw = handoff_packet.read_checked(out)
        self.assertEqual(raw,self.raw)
        self.assertEqual(case,self.checked[1])
        self.assertEqual(brief["prepared_by"],decision["author"])
        for text in (decision["sha256"],self.checked[0]["sha256"],"Q2→Q1","Q5→Q2"):
            self.assertIn(text,brief["purpose"])
        self.assertEqual([q["alert_id"] for q in brief["questions"]],[self.a["id"],self.b["id"]])
        for original, new in zip((1,4),brief["questions"]):
            self.assertEqual(new["question"],self.entries()[original]["question"])
            self.assertEqual(new["anchor"],self.checked[2]["questions"][original]["anchor"])

    def test_duplicate_followups_rejected_when_deciding_on_same_alert(self):
        entries = self.entries()
        entries[0] = {**entries[1],"number":1,"question":" "+entries[1]["question"]+" "}
        with self.assertRaisesRegex(ValueError,"Repeated follow-up"):
            self.make(entries)
        # Two separate questions about the same alert remain individually addressable.
        entries[0]["question"] = "Which transfer was observed?"
        valid = self.make(entries)
        _, brief, _ = handoff_packet.inspect_packet(build_followup(self.checked,self.left,self.right,valid))
        self.assertEqual([q["alert_id"] for q in brief["questions"]],[self.a["id"],self.a["id"],self.b["id"]])

    def test_unresolved_cannot_be_adopted_and_all_original_questions_are_required(self):
        for change in (lambda e:e[3].update(side="left"),lambda e:e.pop(0),lambda e:e[0].update(number=2),
                       lambda e:e[0].update(number=True),lambda e:e[3].update(side="right/left"),
                       lambda e:e[2].update(side="left"),lambda e:e[1].update(reason="\t"),
                       lambda e:e[0].update(finding={}),lambda e:e[4].update(question="x"*1001)):
            entries = self.entries()
            change(entries)
            with self.assertRaises(ValueError):
                self.make(entries)
        only = [dict(number=i,action="unresolved",reason="Pending review.") for i in range(1,6)]
        decision = self.make(only)
        self.assertEqual(self.verify(decision)["counts"]["unresolved"],5)
        with self.assertRaisesRegex(ValueError,"No follow-up"):
            build_followup(self.checked,self.left,self.right,decision)

    def test_rehash_cannot_change_binding_evidence_or_disposition(self):
        for change in (lambda r:r["source"].update(handoff_sha256="f"*64),
                       lambda r:r["source"].update(raw_sha256="1"*64),
                       lambda r:r["entries"][0].update(question_sha256=r["entries"][1]["question_sha256"]),
                       lambda r:r["entries"][2].update(alert_id=self.a["id"]),
                       lambda r:r["entries"][0].update(side="right"),
                       lambda r:r["entries"][0]["finding"].update(claim="native:0",observed="native:0"),
                       lambda r:r["entries"][0]["finding"].update(disposition="contradicted"),
                       lambda r:r["entries"][3]["finding"].update(response_sha256=r["source"]["left_response_sha256"]),
                       lambda r:r["entries"].pop()):
            bad = self.make()
            change(bad)
            with self.assertRaises(ValueError):
                self.verify(rehash(bad))

    def test_wrong_order_substituted_return_and_same_ids_in_a_different_file_fail(self):
        decision = self.make()
        other,left,right = self.pair([self.a,self.a,self.b,self.a,self.b],b"\n")
        self.assertEqual(self.checked[1]["sha256"],other[1]["sha256"])
        with self.assertRaises(ValueError):
            verify_decision(other,left,right,decision)
        with self.assertRaises(ValueError):
            verify_decision(self.checked,self.right,self.left,decision)
        with self.assertRaises(ValueError):
            verify_decision(self.checked,self.left,self.left,decision)
        changed = copy.deepcopy(self.right)
        changed["answers"][0]["note"] = "Reauthored note."
        with self.assertRaises(ValueError):
            verify_decision(self.checked,self.left,rehash(changed),decision)
        decision["entries"][2]["reason"] = "New self-declared sender reasoning."
        with self.assertRaises(ValueError):
            self.verify(decision)
        # Anyone can fully reauthor an unsigned reason; the resulting record has a new digest.
        self.assertNotEqual(self.verify(rehash(decision))["decision_sha256"],self.make()["sha256"])

    def test_bounded_reader_and_maximal_followup_records(self):
        path = self.folder / "decision.json"
        for raw in (b'{"schema":1,"schema":2}',b"["*23+b"]"*23,b"null",b'{"v":NaN}',b'{}\xff'):
            path.write_bytes(raw)
            with self.assertRaises(ValueError):
                read_decision(path)
        with path.open("wb") as stream:
            stream.truncate(MAX_DECISION_BYTES+1)
        with self.assertRaises(ValueError):
            read_decision(path)
        checked,left,right = self.pair([self.a]*12)
        entries = [dict(number=n,action="follow-up",reason="🪙"*1000,
                        question="🪙"*998 + f"{n:02}") for n in range(1,13)]
        decision = build_decision(checked,left,right,"🪙"*120,entries)
        path.write_text(json.dumps(decision,ensure_ascii=True))
        self.assertLess(path.stat().st_size,MAX_DECISION_BYTES)
        reread = read_decision(path)
        _,brief,raw = handoff_packet.inspect_packet(build_followup(checked,left,right,reread))
        self.assertEqual([q["question"] for q in brief["questions"]],[entry["question"] for entry in entries])
        self.assertEqual(raw,self.raw)

    def opaque_rpc(self, name, identifier):
        event = next(sample_events())
        event.update(id=identifier, status="confirmed")
        first = event["block_number"]
        def adapter(address, **_):
            return dict(chain_id=1,address=address,from_block=first,to_block=first,provider_finalized_block=first,
                        events=[event],blocks=[dict(number=first,hash=event["block_hash"],parent_hash="0x"+"12"*32)])
        store = Store(self.folder / name)
        coll = Collection(store,"https://ethereum.publicnode.com",adapter)
        cases = Casework(store,coll)
        coll.after_window = cases.evaluate_in
        wid = coll.create_watch("RPC", "rpc", DEMO_ADDRESS,first,first)["id"]
        cases.create_rule(wid,"Amount","any","native","0")
        self.assertEqual(coll.run(wid)["state"],"complete")
        alert, = cases.inbox(wid)
        cid = cases.open_case(alert["id"],"Legacy event ID")["id"]
        raw = json.dumps(cases.export(cid)).encode()
        q = {"alert_id":alert["id"],"question":"Which ID was stored?"}
        env = handoff_packet.build(raw, dict(title="Opaque ID",prepared_by="Desk",purpose="Audit.",questions=[q]))
        checked = (env,*handoff_packet.inspect_packet(env))
        answers = [dict(number=1,disposition="contradicted",field="event",claim="literal-id",note="Different identifier.")]
        return checked,build_response(checked,"A",answers),build_response(checked,"B",answers)

    def test_opaque_legacy_rpc_id_is_preserved_without_new_author_text_rules(self):
        identifier = " "*300 + "legacy\u0085id"
        c,l,r = self.opaque_rpc("opaque.sqlite",identifier)
        decision = build_decision(c,l,r,"Desk",[dict(number=1,action="adopt",side="right",reason="Record the mismatch.")])
        path = self.folder / "opaque-decision.json"
        path.write_text(json.dumps(decision))
        actual = verify_decision(c,l,r,read_decision(path))["questions"][0]["decision"]["finding"]
        self.assertEqual(actual["observed"],identifier)

    def test_genuine_legacy_event_id_over_budget_fails_at_creation(self):
        # Valid V2 case IDs can contain significant padding. Each string fits the byte cap in code points,
        # but the UTF-8 serialization including the rest of the decision exceeds the artifact limit.
        identifier = "\u2003"*(MAX_DECISION_BYTES//3) + "legacy"
        c,l,r = self.opaque_rpc("large-opaque.sqlite",identifier)
        with self.assertRaisesRegex(ValueError,"512 KiB"):
            build_decision(c,l,r,"Desk",[dict(number=1,action="adopt",side="left",reason="Too large.")])
        record = build_decision(c,l,r,"Desk",[dict(number=1,action="follow-up",reason="Inspect.",question="Use block height?")])
        _, brief, raw = handoff_packet.inspect_packet(build_followup(c,l,r,record))
        self.assertEqual(brief["questions"][0]["alert_id"],1)
        self.assertEqual(raw,c[3])

    def test_followup_file_budget_uses_exact_serialization_at_decision_creation(self):
        from unittest.mock import patch
        from store import encode
        entries = self.entries()
        entries[1]["question"] = "🪙"*1000
        record = self.make(entries)
        output = build_followup(self.checked,self.left,self.right,record)
        size = len(encode(output).encode("utf-8")) + 1
        self.assertGreater(size,len(encode(self.checked[0]).encode("utf-8"))+1)
        with patch("decision_record.MAX_HANDOFF_BYTES",size):
            self.assertEqual(self.make(entries),record)
            self.assertEqual(self.verify(record)["decision_sha256"],record["sha256"])
        with patch("decision_record.MAX_HANDOFF_BYTES",size-1):
            with self.assertRaisesRegex(ValueError,"handoff file budget"):
                self.make(entries)
            with self.assertRaisesRegex(ValueError,"handoff file budget"):
                self.verify(record)
