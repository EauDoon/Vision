"""Replay complete amendment chains from genuine archived investigations, including independent branches."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from decision_record import build_decision, build_followup
from followup_reconciliation import reconcile
from followup_resolution import build_resolution, verify_resolution
from handoff_packet import build, inspect_packet
from resolution_archive import ROLE_NAMES, pack, unpack
from resolution_amendments import MAX_HISTORY_BYTES, append, inspect, open_base, read_history
from reviewer_response import build_response
from store import DEMO_ADDRESS, Store, digest, encode
from watch_cases import Casework
from watch_collection import Collection, FIXTURE_END, FIXTURE_START


def seal(obj):
    obj["sha256"] = digest({k:v for k,v in obj.items() if k!="sha256"})
    return obj


def reseal_history(history):
    parent = history["base_resolution_sha256"]
    for step in history["revisions"]:
        step["parent_sha256"] = parent
        parent = seal(step)["sha256"]
    history["head_sha256"] = parent
    return seal(history)


class AmendmentsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.folder = Path(tmp.name)
        path = cls.folder/"origin.sqlite"
        store = Store(path)
        coll = Collection(store)
        work = Casework(store,coll)
        coll.after_window = work.evaluate_in
        wid = coll.create_watch("Watch","synthetic",DEMO_ADDRESS,FIXTURE_START,FIXTURE_END)["id"]
        work.create_rule(wid,"ETH","any","native","0")
        coll.run(wid)
        alert = work.inbox(wid)[0]
        cid = work.open_case(alert["id"],"Review")["id"]
        cls.case_bytes = (json.dumps(work.export(cid),indent=2)+"\r\n").encode()
        cls.alert_id = alert["id"]
        path.unlink()
        cls.base,cls.raw,cls.paths = cls.make_base(5,False)

    @classmethod
    def make_base(cls,count,reissue_all):
        brief = dict(title="Question set",prepared_by="Origin",purpose="Review the evidence.",
                     questions=[dict(alert_id=cls.alert_id,question=f"Original Q{n}?") for n in range(1,count+1)])
        handoff = build(cls.case_bytes,brief)
        checked = (handoff,*inspect_packet(handoff))
        inputs = [dict(number=n,disposition="contradicted",field="event",claim="different:event",note="Comparison.")
                  for n in range(1,count+1)]
        left,right = [build_response(checked,label,inputs) for label in ("A","B")]
        entries,answers,final_actions = [],[],[]
        for n in range(1,count+1):
            if n==1 and not reissue_all:
                entries.append(dict(number=n,action="adopt",side="left",reason="Earlier finding."))
            elif n==3 and not reissue_all:
                entries.append(dict(number=n,action="unresolved",reason="Earlier question."))
            else:
                entries.append(dict(number=n,action="follow-up",reason="Ask again.",question=f"Return Q{n}?"))
                ordinal = len(answers)+1
                if n==4 and not reissue_all:
                    answers.append(dict(number=ordinal,disposition="unresolved",note="Need evidence."))
                    final_actions.append(dict(number=n,action="keep-open",reason="Hold."))
                else:
                    answers.append(dict(number=ordinal,disposition="contradicted",field="block",claim="0",note="Wrong height."))
                    final_actions.append(dict(number=n,action="accept",state="open",reason="Checked."))
        decision=build_decision(checked,left,right,"Decision author",entries)
        envelope=build_followup(checked,left,right,decision)
        issued=(envelope,*inspect_packet(envelope))
        reply=build_response(issued,"Reply author",answers)
        model=reconcile(checked,left,right,decision,reply)
        final=build_resolution(model,"Base author",final_actions)
        paths={}
        for name,obj in zip(ROLE_NAMES,(handoff,left,right,decision,reply,final)):
            path=cls.folder/f"{count}-{name}"
            path.write_bytes((encode(obj)+"\n").encode())
            paths[name]=path
        raw,manifest=pack(paths)
        base=open_base(raw)
        assert base["final"]["sha256"]==manifest["resolution_sha256"]
        return base,raw,paths

    def first(self):
        return append(self.base,None,self.base["final"]["sha256"].upper(),"First actor","Correct the disposition.",
                      [dict(number=2,action="decline",reason="Not the field this question asks for.")])

    def second(self,first):
        return append(self.base,first,first["head_sha256"],"Second actor","Complete this review item.",
                      [dict(number=5,action="accept",state="complete",reason="Recorded the contradiction.")])

    def test_two_revisions_restore_legacy_snapshot_and_preserve_last_author_by_question(self):
        first = self.first()
        before = copy.deepcopy(first)
        second = self.second(first)
        self.assertEqual(first,before)
        self.assertEqual(second["revisions"][:-1],first["revisions"])
        report,snapshot=inspect(self.base,second,second["head_sha256"].upper())
        self.assertEqual(report["final_resolution"],snapshot)
        expected=build_resolution(self.base["reconciliation"],"Second actor",[
            dict(number=2,action="decline",reason="Not the field this question asks for."),
            dict(number=4,action="keep-open",reason="Hold."),
            dict(number=5,action="accept",state="complete",reason="Recorded the contradiction."),
        ])
        self.assertEqual(snapshot,expected)
        self.assertEqual(verify_resolution(self.base["reconciliation"],snapshot)["queues"],report["current_queues"])
        self.assertEqual(report["questions"][0]["last_changed_by"],"Decision author")
        self.assertIsNone(report["questions"][2]["last_changed_revision"])
        self.assertEqual([(r["last_changed_by"],r["last_changed_revision"]) for r in report["questions"]],
                         [("Decision author",None),("First actor",1),("Decision author",None),("Base author",0),("Second actor",2)])
        self.assertEqual(report["base_queues"]["declined"],[])
        self.assertEqual(report["previous_queues"]["declined"],[2])
        self.assertEqual(report["previous_queues"]["complete"],[])
        self.assertEqual(report["current_queues"]["complete"],[5])
        self.assertEqual(report["source"]["resolution_sha256"],expected["sha256"])
        self.assertEqual(report["source"]["history_sha256"],second["sha256"])
        one,two=report["revisions"]
        self.assertEqual(two["before_resolution_sha256"],one["after_resolution_sha256"])
        self.assertEqual(two["parent_sha256"],one["sha256"])
        self.assertEqual(one["changes"],[dict(number=2,old=dict(number=2,action="accept",state="open",reason="Checked."),
                                             new=first["revisions"][0]["actions"][0])])

    def test_base_without_history_and_snapshot_reversion_preserves_new_history_head(self):
        report,base_final=inspect(self.base,None,self.base["final"]["sha256"])
        self.assertEqual(report["revision_count"],0)
        self.assertEqual(report["base_queues"],report["previous_queues"])
        self.assertEqual(report["head_sha256"],base_final["sha256"])
        h=self.first()
        restored=append(self.base,h,h["head_sha256"],"Base author","Return to original instruction.",
                        [dict(number=2,action="accept",state="open",reason="Checked.")])
        report,final=inspect(self.base,restored)
        self.assertEqual(final,base_final)
        self.assertNotEqual(report["head_sha256"],base_final["sha256"])
        self.assertEqual(report["questions"][1]["last_changed_revision"],2)

    def test_pin_refuses_valid_truncation_and_sibling_branch(self):
        first=self.first()
        second=self.second(first)
        branch=append(self.base,first,first["head_sha256"],"Alternative","Reconsider.",
                      [dict(number=2,action="accept",state="open",reason="Changed rationale.")])
        inspect(self.base,branch)
        self.assertNotEqual(branch["head_sha256"],second["head_sha256"])
        for candidate in (None,first,branch):
            with self.assertRaises(ValueError):
                inspect(self.base,candidate,second["head_sha256"])
            with self.assertRaises(ValueError):
                append(self.base,candidate,second["head_sha256"],"A","Why.",
                       [dict(number=4,action="keep-open",reason="Other rationale.")])
        for pin in (None,True,"not-a-digest","f"*64):
            with self.assertRaises(ValueError):
                append(self.base,None,pin,"A","Why.",[dict(number=4,action="keep-open",reason="Pending.")])

    def test_noop_duplicate_illegal_or_type_confused_sparse_actions_fail(self):
        pin=self.base["final"]["sha256"]
        valid=dict(number=2,action="decline",reason="Reason.")
        for actions in ([],[valid,valid], [dict(number=2,action="accept",state="open",reason="Checked.")],
                        [valid,dict(number=4,action="keep-open",reason="Hold.")],
                        [{**valid,"number":True}],[{**valid,"number":2.0}],[{**valid,"number":1}],
                        [{**valid,"number":3}],[{**valid,"number":4}],[{**valid,"state":"open"}],
                        [{**valid,"reason":"\t"}], [dict(number=2,action="keep-open",reason="Cannot.")]):
            with self.subTest(actions=actions),self.assertRaises(ValueError):
                append(self.base,None,pin,"A","Because.",actions)
        h=append(self.base,None,pin,"Reason author","Clarify the reason.",
                 [dict(number=2,action="accept",state="open",reason="A different rationale.")])
        self.assertEqual(inspect(self.base,h)[0]["current_queues"],inspect(self.base,None)[0]["current_queues"])
        self.assertNotEqual(h["revisions"][0]["after_resolution_sha256"],pin)

    def test_exact_archive_binding_and_unchanged_archive_verification(self):
        raw_final=self.paths["final.json"].read_bytes()+b"\n"
        path=self.folder/"new-final.json"
        path.write_bytes(raw_final)
        other,manifest=pack({**self.paths,"final.json":path})
        self.assertEqual(manifest["resolution_sha256"],self.base["final"]["sha256"])
        alternative=open_base(other)
        self.assertNotEqual(alternative["archive_sha256"],self.base["archive_sha256"])
        with self.assertRaises(ValueError):
            inspect(alternative,self.first())
        with self.assertRaises(ValueError):
            open_base(other+b"x")
        members,verified=unpack(self.raw)
        self.assertEqual(verified["resolution_sha256"],open_base(self.raw)["final"]["sha256"])
        self.assertEqual(members["final.json"],self.paths["final.json"].read_bytes())

    def test_rehashed_revisions_still_require_computed_snapshots(self):
        for mutate in (lambda s:s.update(after_resolution_sha256="0"*64),
                       lambda s:s.update(before_resolution_sha256="0"*64),
                       lambda s:s["actions"][0].update(number=True),
                       lambda s:s["actions"][0].update(reason="Not originally bound."),
                       lambda s:s.update(author="Not originally bound."),lambda s:s.update(number=True),
                       lambda s:s["actions"].append(s["actions"][0])):
            altered=self.first()
            mutate(altered["revisions"][0])
            with self.assertRaises(ValueError):
                inspect(self.base,reseal_history(altered))
        for mutate in (lambda h:h.pop("base_archive_sha256"),lambda h:h.update(head_sha256="0"*64),
                       lambda h:h["revisions"][1].update(parent_sha256="0"*64),
                       lambda h:h["revisions"].reverse()):
            altered=self.second(self.first())
            mutate(altered)
            with self.assertRaises(ValueError):
                inspect(self.base,seal(altered))

    def test_sparse_order_normalizes_inputs_and_preserves_inherited_objects(self):
        a=dict(number=2,action="decline",reason="One.")
        b=dict(number=4,action="keep-open",reason="Two.")
        pin=self.base["final"]["sha256"]
        h=append(self.base,None,pin,"A","Ordered.",[b,a])
        self.assertEqual(h,append(self.base,None,pin,"A","Ordered.",[a,b]))
        altered=copy.deepcopy(h)
        altered["revisions"][0]["actions"].reverse()
        with self.assertRaises(ValueError):
            inspect(self.base,reseal_history(altered))
        h2=self.second(h)
        h2["revisions"][0]["actions"][0]["reason"]="Independent copy"
        self.assertEqual(h["revisions"][0]["actions"][0]["reason"],"One.")

    def test_bounded_reader_and_history_cap(self):
        history=None
        for n in range(1,33):
            pin=history["head_sha256"] if history else self.base["final"]["sha256"]
            history=append(self.base,history,pin,"Actor","Revise.",
                           [dict(number=2,action="accept",state="open",reason=f"New reason {n}")])
        with self.assertRaisesRegex(ValueError,"32 revisions"):
            append(self.base,history,history["head_sha256"],"Actor","Revise.",
                   [dict(number=2,action="decline",reason="Another.")])
        path=self.folder/"history.json"
        path.write_bytes((encode(history)+"\n").encode())
        self.assertEqual(inspect(self.base,read_history(path))[0]["revision_count"],32)
        for raw in (b'{"a":1,"a":2}',b"null",b"["*22+b"]"*22,b"{}\xff"):
            path.write_bytes(raw)
            with self.assertRaises(ValueError):
                read_history(path)
        with path.open("wb") as f:
            f.truncate(MAX_HISTORY_BYTES+1)
        with self.assertRaises(ValueError):
            read_history(path)

    def test_twelve_multibyte_actions_remain_exportable_and_verifiable(self):
        base,_,_=self.make_base(12,True)
        actions=[dict(number=n,action="accept",state="complete",reason="🪙"*998+f"{n:02}") for n in range(1,13)]
        h=append(base,None,base["final"]["sha256"],"🪙"*120,"🪙"*1000,actions)
        path=self.folder/"wide.json"
        path.write_bytes((encode(h)+"\n").encode())
        report,final=inspect(base,read_history(path),h["head_sha256"])
        self.assertEqual(report["current_queues"]["complete"],list(range(1,13)))
        self.assertEqual(final,build_resolution(base["reconciliation"],"🪙"*120,actions))

    def test_export_bytes_match_released_cli_with_carried_accept_and_sorted_history(self):
        from argparse import Namespace
        from incident_handoff import final_actions, packet_bytes
        pin=self.base["final"]["sha256"]
        first=append(self.base,None,pin,"A","Explain the hold.",
                     [dict(number=4,action="keep-open",reason="Still pending.")])
        # Incoming JSON order and history reformatting must not affect the released snapshot representation.
        second=append(self.base,first,first["head_sha256"],"B","Complete Q5.",
                      [{"reason":"Satisfied.","state":"complete","action":"accept","number":5}])
        parsed=json.loads(json.dumps(second,sort_keys=True,indent=2))
        for history,actor,q5_state,q5_reason in ((json.loads(json.dumps(first,sort_keys=True)),"A","open","Checked."),
                                                (parsed,"B","complete","Satisfied.")):
            cli=Namespace(accept=[("2","open","Checked."),("5",q5_state,q5_reason)],
                          decline=[],keep_open=[("4","Still pending.")])
            expected=build_resolution(self.base["reconciliation"],actor,final_actions(cli))
            _,actual=inspect(self.base,history)
            self.assertEqual(packet_bytes(actual),packet_bytes(expected))
