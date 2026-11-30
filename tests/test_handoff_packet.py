"""Case files are produced through the existing workflow and read back without its database."""
import base64
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

import handoff_packet as hp
from store import DEMO_ADDRESS, Store, digest
from watch_cases import Casework
from watch_collection import Collection, FIXTURE_END, FIXTURE_START


def outer_checksum(envelope):
    envelope["sha256"] = digest({k: v for k, v in envelope.items() if k != "sha256"})
    return envelope


class IncidentHandoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name)
        db = cls.folder / "local.sqlite"
        store = Store(db)
        coll = Collection(store)
        cases = Casework(store, coll)
        coll.after_window = cases.evaluate_in
        watch = coll.create_watch("Hand-off sample", "synthetic", DEMO_ADDRESS, FIXTURE_START, FIXTURE_END)
        cases.create_rule(watch["id"], "Native units", "any", "native", "1")
        coll.run(watch["id"])
        a, b = cases.inbox(watch["id"])
        cid = cases.open_case(a["id"], "Review observations")["id"]
        cls.partial = cases.export(cid)
        cases.attach(cid, b["id"])
        cases.note(cid, "Unpriced transfer, 🪙. Confirm units and scope.")
        coll.run(watch["id"])
        cls.case = cases.export(cid)
        db.unlink()
        # Formatting changes the source file checksum, while preserving the case checksum.
        cls.raw = (json.dumps(cls.case, indent=2, ensure_ascii=False).replace("\n", "\r\n") + "\r\n").encode()
        cls.brief = dict(title="Transfer review", prepared_by="Desk researcher", purpose="Check observed transfers.",
                         questions=[dict(alert_id=a["id"],question="Which raw units apply?"),
                                    dict(alert_id=b["id"],question="Which window observed this?")])
        cls.envelope = hp.build(cls.raw, cls.brief)

    def updated(self, change):
        envelope = copy.deepcopy(self.envelope)
        change(envelope)
        return outer_checksum(envelope)

    def test_verified_recipient_recovers_exact_bytes_scope_and_authored_metadata(self):
        handoff = self.folder / "handoff.json"
        handoff.write_bytes((json.dumps(self.envelope, ensure_ascii=True, indent=2) + "\n").encode())
        envelope, case, brief, original = hp.read_checked(handoff)
        self.assertEqual(case, self.case)
        self.assertEqual(original, self.raw)
        self.assertEqual(hp.read_handoff(handoff), envelope)
        self.assertEqual(hp.verify_brief(brief, case), brief)
        self.assertEqual((envelope["source"]["raw_sha256"], envelope["source"]["packet_sha256"]),
                         (hashlib.sha256(self.raw).hexdigest(), self.case["sha256"]))
        alerts = {a["id"]: a for a in case["case"]["alerts"]}
        for authored, received in zip(self.brief["questions"], brief["questions"]):
            self.assertEqual(authored["question"], received["question"])
            source = alerts[authored["alert_id"]]
            self.assertEqual(received["anchor"], {key:source[key] for key in
                             ("rule_id", "event_id", "evidence_sha256", "block_number")})
        compact = hp.build(json.dumps(self.case).encode(), self.brief)
        self.assertNotEqual(compact["sha256"], envelope["sha256"])
        self.assertNotEqual(compact["source"]["raw_sha256"], envelope["source"]["raw_sha256"])
        self.assertEqual(compact["source"]["packet_sha256"], envelope["source"]["packet_sha256"])

    def test_creation_rejects_unknown_alert_duplicate_question_and_over_limit_metadata(self):
        a = self.brief["questions"][0]
        for changes in (dict(questions=[]), dict(questions=[a]*13), dict(questions=[a,a]),
                        dict(questions=[a,{**a,"question":" "+a["question"]}]),
                        dict(questions=[{**a,"alert_id":True}]), dict(questions=[{**a,"alert_id":12345}]),
                        dict(questions=[{**a,"event":"injected"}]), dict(prepared_by="\t"),
                        dict(purpose="x"*1001), dict(title="desk\x1b[A")):
            with self.subTest(changes=list(changes)), self.assertRaises(ValueError):
                hp.build(self.raw,{**self.brief, **changes})
        brief = {**self.brief,"questions":[a,{**a,"question":"Why is the value raw?"}]}
        questions = hp.build(self.raw,brief)["brief"]["questions"]
        self.assertEqual(questions[0]["anchor"], questions[1]["anchor"])

    def test_rehashed_question_anchor_must_still_match_the_linked_alert(self):
        for field, value in (("rule_id",True), ("block_number",1.0), ("evidence_sha256","0"*64), ("event_id","other")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                hp.inspect_packet(self.updated(lambda p: p["brief"]["questions"][0]["anchor"].update({field:value})))
        for change in (lambda p: p["brief"]["questions"][0].update(alert_id=9876),
                       lambda p: p["brief"]["questions"][0]["anchor"].pop("rule_id"),
                       lambda p: p["brief"]["questions"][0].update(anchor=None)):
            with self.assertRaises(ValueError):
                hp.inspect_packet(self.updated(change))

    def test_checksums_and_schema_are_independently_verified(self):
        for change in (lambda p: p.update(schema="unsupported"),lambda p: p.update(integrity="Author signed."),
                       lambda p: p["source"].update(encoding="url"), lambda p: p["source"].update(byte_length=True),
                       lambda p: p["source"].update(raw_sha256="0"*64),lambda p: p["source"].update(packet_sha256="0"*64),
                       lambda p: p["source"].update(data=":"*len(p["source"]["data"])),
                       lambda p: p["source"].update(data=p["source"]["data"]+"=="),
                       lambda p: p["source"].update(data="ß"*len(p["source"]["data"]))):
            with self.assertRaises(ValueError):
                hp.inspect_packet(self.updated(change))
        changed = copy.deepcopy(self.envelope)
        changed["brief"]["title"] += "!"
        with self.assertRaisesRegex(ValueError, "Handoff checksum"):
            hp.inspect_packet(changed)

    def test_rehashed_inner_case_cannot_bypass_evidence_or_coverage_verification(self):
        body = copy.deepcopy(self.case)
        body["case"]["coverage"]["limits"] = "All wallet activity."
        body["sha256"] = digest({k: v for k,v in body.items() if k != "sha256"})
        raw = json.dumps(body).encode()
        env = self.updated(lambda p: p["source"].update(byte_length=len(raw),raw_sha256=hashlib.sha256(raw).hexdigest(),
                              packet_sha256=body["sha256"],data=base64.b64encode(raw).decode()))
        with self.assertRaisesRegex(ValueError,"Coverage limits"):
            hp.inspect_packet(env)
        with self.assertRaisesRegex(ValueError,"Coverage limits"):
            hp.build(raw,self.brief)
        earlier = json.dumps(self.partial).encode()
        with self.assertRaisesRegex(ValueError,"outside this case"):
            hp.build(earlier,self.brief)

    def test_malformed_duplicate_nested_and_excessive_json_rejected_before_use(self):
        path = self.folder / "bad.json"
        for raw in (b'{"schema":"a","schema":"b"}',b'{"value":NaN}',b'null',b"["*22+b"]"*22,b"{\xff}",
                    b"[" + b"{},"*20000 + b"{}]"):
            with self.subTest(prefix=raw[:14]):
                path.write_bytes(raw)
                with self.assertRaises(ValueError):
                    hp.read_checked(path)
                with self.assertRaises(ValueError):
                    hp.build(raw,self.brief)
        raw = self.raw.replace(b'"sha256":', b'"sha256":"fake","sha256":', 1)
        with self.assertRaisesRegex(ValueError,"Duplicate JSON field"):
            hp.build(raw,self.brief)
        with path.open("wb") as stream:
            stream.truncate(hp.MAX_HANDOFF_BYTES+1)
        with self.assertRaises(ValueError):
            hp.read_handoff(path)
        with self.assertRaises(ValueError):
            hp.read_source(path)
        if hasattr(os, "mkfifo"):
            fifo = self.folder / "pipe"
            os.mkfifo(fifo)
            with self.assertRaises(ValueError):
                hp.read_source(fifo)
