"""Separate-process amendment acceptance using exact base ZIP bytes and a legacy-format oracle."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import test_reconcile_followup_cli as cli
import test_resolution_archive_cli as fixture


NAMES = fixture.NAMES
FIRST = ("--accept","2","complete","Quantity review completed.")
SECOND = ("--decline","2","The amount does not answer the original motive question.")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def apply_inputs(actions, changes):
    current = {a["number"]:a.copy() for a in actions}
    for change in changes:
        current[change["number"]] = change
    return [current[n] for n in sorted(current)]


def action_flags(actions):
    opts=[]
    for row in actions:
        opts.extend(("--"+row["action"],str(row["number"])))
        if row["action"]=="accept":
            opts.append(row["state"])
        opts.append(row["reason"])
    return opts


class ResolutionAmendmentCLI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source=fixture.ResolutionArchiveCLI
        cls.addClassCleanup(source.doClassCleanups)
        source.setUpClass()
        cls.inputs=dict(source.inputs)
        cls.final=json.loads(cls.inputs["final.json"])
        cls.base_head=cls.final["sha256"]
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            for name,raw in cls.inputs.items():
                (p/name).write_bytes(raw)
            cli.ok(p,"pack-resolution",*NAMES,"-o","base.zip")
            cls.base=(p/"base.zip").read_bytes()
            # Valid alternate base: same JSON packets and resolution, different outer
            # return whitespace. Its member and whole-ZIP byte digests change.
            (p/"left.json").write_text(json.dumps(json.loads(cls.inputs["left.json"]),sort_keys=True))
            cli.ok(p,"pack-resolution",*NAMES,"-o","twin.zip")
            cls.twin=(p/"twin.zip").read_bytes()
            (p/"reply.json").write_bytes(source.alternate)
            cli.ok(p,"resolve-followup",*NAMES[:-1],"--by",cls.final["author"],*action_flags(cls.final["actions"]),
                   "-o","foreign-final.json")
            cli.ok(p,"pack-resolution",*NAMES[:-1],"foreign-final.json","-o","foreign.zip")
            cls.foreign=(p/"foreign.zip").read_bytes()

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.d=self.root/"sender"
        self.d.mkdir()
        (self.d/"base.zip").write_bytes(self.base)

    def amend(self,previous,head,author,because,actions,dest):
        flags=("--history",previous) if previous else ()
        cli.ok(self.d,"amend-resolution","base.zip",*flags,"--expect-head-sha256",head,
               "--expect-archive-sha256",sha(self.base),"--by",author,"--because",because,*actions,"-o",dest)
        return json.loads((self.d/dest).read_bytes())

    def history(self):
        one=self.amend(None,self.base_head,"First desk","Revisit the recorded quantity.",FIRST,"one.json")
        two=self.amend("one.json",one["head_sha256"],"Second desk","Review the scope of the original question.",
                       SECOND,"two.json")
        return one,two

    def rejected(self,*args):
        before={p.name:p.read_bytes() for p in self.d.iterdir()}
        result=cli.run(self.d,*args,"-o","rejected.json")
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(result.stdout,"")
        self.assertEqual({p.name:p.read_bytes() for p in self.d.iterdir()},before)

    def test_compare_archives_in_file_order_requires_same_prior_returns(self):
        self.history()
        cli.ok(self.d, "export-amended", "base.zip", "one.json", "--zip", "-o", "fixed.zip")
        (self.d/"alternate.zip").write_bytes(self.foreign)
        (self.d/"same.zip").write_bytes(self.twin)
        def compare(a, b):
            return json.loads(cli.ok(self.d, "compare-resolutions", a, b))
        result = compare("base.zip", "fixed.zip")
        self.assertEqual(result["closed"], [2])
        self.assertEqual(result["still_open"], [3, 4])
        self.assertEqual(compare("fixed.zip", "base.zip")["reopened"], [2])
        self.assertFalse(compare("base.zip", "same.zip")["changes"])
        self.assertNotEqual(cli.run(self.d, "compare-resolutions", "base.zip", "alternate.zip").returncode, 0)

    def test_reissue_uses_open_original_questions_and_preserves_source(self):
        args = ("reissue-open", "base.zip", "--by", "Desk")
        result = json.loads(cli.ok(self.d, *args, "-o", "new.json"))
        after = json.loads((self.d/"new.json").read_bytes())
        prior = json.loads(self.inputs["handoff.json"])
        self.assertEqual(result["original_numbers"], [2, 3, 4])
        self.assertEqual(after["brief"]["questions"], prior["brief"]["questions"][1:])
        self.assertEqual(after["source"], prior["source"])
        chosen = json.loads(cli.ok(self.d, *args, "--only", "4", "--only", "2", "-o", "subset.json"))
        self.assertEqual(chosen["original_numbers"], [2, 4])
        self.rejected(*args, "--only", "1")
        self.rejected(*args, "--only", "3", "--only", "3")

    def test_revision_export_reconstructs_prior_bytes_and_checks_current_head(self):
        one, two = self.history()
        cli.ok(self.d, "export-amended", "base.zip", "one.json", "--zip", "-o", "expected.zip")
        args = ("export-amended", "base.zip", "two.json", "--revision")
        cli.ok(self.d, *args, "1", "--expect-head-sha256", two["head_sha256"], "--zip", "-o", "prior.zip")
        self.assertEqual((self.d/"expected.zip").read_bytes(), (self.d/"prior.zip").read_bytes())
        self.rejected(*args, "1", "--expect-head-sha256", one["head_sha256"])
        self.rejected(*args, "-1")
        self.rejected(*args, "3")

    def test_backlog_detects_reopened_question_and_ignores_reason_only_edits(self):
        _, two = self.history()
        self.amend("two.json", two["head_sha256"], "Third desk", "Clarify",
                   ("--keep-open", "4", "Need more context."), "three.json")
        doc = json.loads(cli.ok(self.d, "check-amendments", "base.zip", "three.json", "--backlog", "--format", "json"))
        self.assertEqual(doc["continuously_open"], [3, 4])
        self.assertEqual(doc["reopened_now"], [2])
        self.assertEqual(doc["steps"][1]["completed"], [2])
        self.assertEqual(doc["steps"][2]["reopened"], [2])
        self.assertEqual(doc["steps"][3], dict(number=3, open=[2, 3, 4], completed=[], reopened=[]))

    def test_corrected_exchange_matches_manual_restore_and_repack(self):
        one, two = self.history()
        args = ("export-amended", "base.zip", "one.json", "--expect-head-sha256", one["head_sha256"])
        cli.ok(self.d, *args, "--zip", "-o", "new.zip")
        cli.ok(self.d, *args, "-o", "corrected.json")
        self.rejected("export-amended", "base.zip", "one.json", "--zip", "--expect-head-sha256", two["head_sha256"])
        cli.ok(self.d, "restore-resolution", "base.zip", "-o", "old")
        paths = [str(Path("old/inputs") / name) for name in NAMES[:-1]]
        cli.ok(self.d, "pack-resolution", *paths, "corrected.json", "-o", "expected.zip")
        self.assertEqual((self.d/"expected.zip").read_bytes(), (self.d/"new.zip").read_bytes())
        self.assertEqual((self.d/"base.zip").read_bytes(), self.base)

    def test_triage_distinguishes_state_judgment_reason_and_reversion(self):
        one, two = self.history()
        self.amend(None, self.base_head, "Desk", "Different scope", SECOND, "other.json")
        self.amend(None, self.base_head, "Desk", "New note", ("--keep-open", "4", "Find context."), "note.json")
        self.amend("one.json", one["head_sha256"], "Desk", "Return to original", fixture.ACTIONS[:4], "undo.json")
        def comparison(left, right):
            return json.loads(cli.ok(self.d, "compare-amendments", "base.zip", left, right, "--triage", "--format", "json"))
        self.assertEqual(comparison("one.json", "other.json")["triage"]["state"], [2])
        self.assertEqual(comparison("other.json", "note.json")["triage"]["judgment"], [2])
        report = comparison("undo.json", "note.json")
        self.assertEqual(report["triage"], {"state": [], "judgment": [], "reason": [4], "same": [2]})
        self.assertEqual(len(report["questions"][0]["left"]), 2)
        self.assertIn("Reason only · Q4", cli.ok(self.d, "compare-amendments", "base.zip", "undo.json", "note.json", "--triage"))

    def legacy_oracle(self,all_actions,actor):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            for n in NAMES[:-1]:
                (p/n).write_bytes(self.inputs[n])
            cli.ok(p,"resolve-followup",*NAMES[:-1],"--by",actor,*action_flags(all_actions),"-o","expected.json")
            obj=json.loads((p/"expected.json").read_bytes())
            report=json.loads(cli.ok(p,"check-resolution",*NAMES[:-1],"expected.json","--format","json"))
            return obj,report

    def test_two_amendments_replay_after_transfer_and_export_matches_independent_legacy_rebuild(self):
        one,two=self.history()
        self.assertEqual(two["revisions"][0],one["revisions"][0])
        self.assertEqual(two["sha256"],cli.digest({k:v for k,v in two.items() if k!="sha256"}))
        self.assertEqual(two["base_archive_sha256"],sha(self.base))
        self.assertEqual(two["base_resolution_sha256"],self.base_head)
        a,b=two["revisions"]
        self.assertEqual((a["parent_sha256"],b["parent_sha256"]),(self.base_head,a["sha256"]))
        for rev in (a,b):
            self.assertEqual(rev["sha256"],cli.digest({k:v for k,v in rev.items() if k!="sha256"}))
        receiver=self.root/"receiver"
        receiver.mkdir()
        (receiver/"base.zip").write_bytes(self.base)
        (receiver/"two.json").write_bytes((self.d/"two.json").read_bytes())
        args=("base.zip","two.json","--expect-head-sha256",b["sha256"],"--expect-archive-sha256",sha(self.base))
        report=json.loads(cli.ok(receiver,"check-amendments",*args,"--format","json"))
        self.assertEqual(report["schema"],"vision/resolution-amendment-report@1")
        self.assertEqual(report["revision_count"],2)
        self.assertEqual(report["head_sha256"],b["sha256"])
        self.assertEqual(report["source"]["history_sha256"],two["sha256"])
        self.assertEqual((report["base_author"],report["author"]),(self.final["author"],"Second desk"))
        q2,q4=report["questions"][1],report["questions"][3]
        self.assertEqual((q2["last_changed_by"],q2["last_changed_revision"]),("Second desk",2))
        self.assertEqual((q4["last_changed_by"],q4["last_changed_revision"]),(self.final["author"],0))
        old=self.final["actions"]
        after_one=apply_inputs(old,[dict(number=2,action="accept",state="complete",reason=FIRST[-1])])
        after_two=apply_inputs(after_one,[dict(number=2,action="decline",state="open",reason=SECOND[-1])])
        first_expected,first_check=self.legacy_oracle(after_one,"First desk")
        expected,checked=self.legacy_oracle(after_two,"Second desk")
        self.assertEqual((a["before_resolution_sha256"],a["after_resolution_sha256"]),
                         (self.base_head,first_expected["sha256"]))
        self.assertEqual((b["before_resolution_sha256"],b["after_resolution_sha256"]),
                         (first_expected["sha256"],expected["sha256"]))
        self.assertEqual(report["previous_queues"],first_check["queues"])
        self.assertEqual(report["current_queues"],checked["queues"])
        self.assertEqual(expected,report["final_resolution"])
        self.assertEqual(expected["actions"][1],old[1])
        self.assertEqual(report["revisions"][0]["author"],"First desk")
        self.assertEqual(report["revisions"][0]["because"],a["because"])
        self.assertEqual(report["revisions"][1]["because"],b["because"])
        self.assertIn(2,report["current_queues"]["declined"])
        self.assertIn(2,report["current_queues"]["open"])
        cli.ok(receiver,"export-amended",*args,"-o","exported.json")
        exported=json.loads((receiver/"exported.json").read_bytes())
        self.assertEqual(exported,expected)
        text=cli.ok(receiver,"check-amendments",*args)
        for literal in ("First desk","Second desk",a["because"],b["because"],FIRST[-1],SECOND[-1]):
            self.assertIn(literal,text)
        self.assertEqual((receiver/"base.zip").read_bytes(),self.base)

    def test_two_valid_forks_have_distinct_heads_and_wrong_predecessors_fail(self):
        one,two=self.history()
        branch=self.amend(None,self.base_head,"Alternative desk","Take another review path.",SECOND,"branch.json")
        self.assertNotEqual(branch["head_sha256"],one["head_sha256"])
        for packet in ("one.json","two.json","branch.json"):
            cli.ok(self.d,"check-amendments","base.zip",packet)
        for mismatch in (self.base_head,branch["head_sha256"],one["revisions"][0]["after_resolution_sha256"]):
            self.rejected("amend-resolution","base.zip","--history","one.json","--expect-head-sha256",mismatch,
                          "--by","Desk","--because","Incorrect predecessor.",*SECOND)
        self.rejected("check-amendments","base.zip","one.json","--expect-head-sha256",two["head_sha256"])
        self.rejected("export-amended","base.zip","two.json","--expect-head-sha256",branch["head_sha256"])
        # Repair the checksum on a spliced history, leaving its two internally
        # well-formed revision records. Their parent and prior resolution disagree.
        two["revisions"][0]=branch["revisions"][0]
        (self.d/"spliced.json").write_bytes(cli.reseal(two))
        self.rejected("check-amendments","base.zip","spliced.json")
        self.rejected("export-amended","base.zip","spliced.json")

    def test_raw_archive_identity_and_evidence_binding_are_checked(self):
        h=self.amend(None,self.base_head,"Desk","Document completion.",FIRST,"one.json")
        self.assertNotEqual(sha(self.twin),sha(self.base))
        for n,raw in (("twin.zip",self.twin),("foreign.zip",self.foreign)):
            (self.d/n).write_bytes(raw)
            self.rejected("check-amendments",n,"one.json","--expect-archive-sha256",sha(raw))
            self.rejected("export-amended",n,"one.json")
        for cmd in ("check-amendments","export-amended"):
            self.rejected(cmd,"base.zip","one.json","--expect-archive-sha256",sha(self.twin))
        self.rejected("amend-resolution","base.zip","--history","one.json","--expect-head-sha256",h["head_sha256"],
                      "--expect-archive-sha256",sha(self.twin),"--by","Desk","--because","Wrong raw ZIP.",*SECOND)

    def test_noop_missing_guard_ineligible_and_duplicate_questions_emit_no_history(self):
        action=self.final["actions"][0]
        old=("--accept","2",action["state"],action["reason"])
        pre=("amend-resolution","base.zip","--by","Desk","--because","Review.")
        for actions in ((),old,("--accept","1","complete","Not reissued."),
                        ("--accept","4","complete","No returned field."),(*FIRST,*SECOND)):
            self.rejected(*pre,"--expect-head-sha256",self.base_head,*actions)
        self.rejected(*pre,*FIRST)
        self.rejected(*pre,"--expect-head-sha256","f"*64,*FIRST)

    def test_receive_preserves_the_exact_continuation_and_replays_at_a_clean_desk(self):
        one, two = self.history()
        incoming = json.dumps(two, indent=3).replace("\n", "\r\n").encode()
        (self.d / "incoming.json").write_bytes(incoming)
        receiver = self.root / "receiving desk"
        receiver.mkdir()
        for name in ("base.zip", "one.json", "incoming.json"):
            (receiver / name).write_bytes((self.d / name).read_bytes())
        result = cli.ok(receiver, "receive-amendments", "base.zip", "one.json", "incoming.json",
                        "--expect-local-head-sha256", one["head_sha256"],
                        "--expect-head-sha256", two["head_sha256"], "-o", "accepted.json")
        self.assertIn("1 new revision", result)
        self.assertEqual((receiver / "accepted.json").read_bytes(), incoming)
        self.assertEqual(cli.ok(receiver, "check-amendments", "base.zip", "accepted.json", "--format", "json"),
                         cli.ok(self.d, "check-amendments", "base.zip", "two.json", "--format", "json"))
        equal = cli.ok(receiver, "receive-amendments", "base.zip", "accepted.json", "incoming.json",
                       "-o", "duplicate.json")
        self.assertIn("0 new revision", equal)
        self.assertEqual((receiver / "duplicate.json").read_bytes(), incoming)

    def test_receive_refuses_rollback_and_equal_outcome_on_a_sibling(self):
        one, two = self.history()
        fork = self.amend("one.json", one["head_sha256"], "Second desk", "A different review occurred.",
                          SECOND, "fork.json")
        self.assertEqual(fork["revisions"][-1]["after_resolution_sha256"],
                         two["revisions"][-1]["after_resolution_sha256"])
        wrong = cli.run(self.d, "receive-amendments", "base.zip", "two.json", "fork.json", "-o", "bad.json")
        self.assertNotEqual(wrong.returncode, 0)
        self.assertIn("revision 2", wrong.stderr)
        self.assertIn(one["head_sha256"], wrong.stderr)
        self.assertFalse((self.d / "bad.json").exists())
        self.rejected("receive-amendments", "base.zip", "two.json", "one.json")
        self.rejected("receive-amendments", "base.zip", "one.json", "two.json",
                      "--expect-local-head-sha256", fork["head_sha256"])
        self.rejected("receive-amendments", "base.zip", "one.json", "two.json",
                      "--expect-head-sha256", two["revisions"][-1]["after_resolution_sha256"])
        (self.d / "other.zip").write_bytes(self.twin)
        self.rejected("receive-amendments", "other.zip", "one.json", "two.json")
        before = (self.d / "one.json").read_bytes()
        existing = cli.run(self.d, "receive-amendments", "base.zip", "one.json", "two.json", "-o", "one.json")
        self.assertNotEqual(existing.returncode, 0)
        self.assertEqual((self.d / "one.json").read_bytes(), before)

    def test_new_outputs_cannot_overwrite_archive_prior_history_or_existing_export(self):
        one=self.amend(None,self.base_head,"Desk","Document completion.",FIRST,"one.json")
        (self.d/"owned.json").write_bytes(b"existing sender data\n")
        for args in (("amend-resolution","base.zip","--history","one.json","--expect-head-sha256",one["head_sha256"],
                      "--by","Another desk","--because","Document disagreement.",*SECOND),
                     ("check-amendments","base.zip","one.json","--format","json"),
                     ("export-amended","base.zip","one.json")):
            for dest in ("one.json","owned.json","base.zip"):
                before=(self.d/dest).read_bytes()
                result=cli.run(self.d,*args,"-o",dest)
                self.assertNotEqual(result.returncode,0)
                self.assertEqual(result.stdout,"")
                self.assertEqual((self.d/dest).read_bytes(),before)
                self.assertFalse(list(self.d.glob(".vision-handoff-*")))

    def test_compare_equal_dispositions_with_distinct_review_records(self):
        one, two = self.history()
        fork = self.amend("one.json", one["head_sha256"], "Second desk", "Independent rationale.",
                          SECOND, "fork.json")
        before = {p.name: p.read_bytes() for p in self.d.iterdir()}
        report = json.loads(cli.ok(self.d, "compare-amendments", "base.zip", "two.json", "fork.json",
                                   "--expect-left-sha256", two["head_sha256"], "--expect-right-sha256",
                                   fork["head_sha256"], "--format", "json"))
        self.assertEqual(report["relation"], "diverged")
        self.assertEqual(report["shared_head_sha256"], one["head_sha256"])
        self.assertEqual(report["left_final_sha256"], report["right_final_sha256"])
        q, = report["questions"]
        self.assertEqual((q["number"], q["same_final_action"]), (2, True))
        for side, history in (("left", two), ("right", fork)):
            self.assertEqual(q[side][0]["because"], history["revisions"][1]["because"])
            self.assertEqual(q[side + "_action"], history["revisions"][1]["actions"][0])
        self.assertEqual({p.name: p.read_bytes() for p in self.d.iterdir()}, before)
        self.rejected("compare-amendments", "base.zip", "two.json", "fork.json",
                      "--expect-left-sha256", fork["head_sha256"])
        (self.d / "other.zip").write_bytes(self.twin)
        self.rejected("compare-amendments", "other.zip", "two.json", "fork.json")

    def test_compare_independent_questions_and_continuations_at_clean_recipient(self):
        one, two = self.history()
        self.amend("one.json", one["head_sha256"], "Third desk", "Track the open follow-up.",
                   ("--keep-open", "4", "Request further evidence."), "right.json")
        receiver = self.root / "recipient"
        receiver.mkdir()
        for name in ("base.zip", "one.json", "two.json", "right.json"):
            (receiver / name).write_bytes((self.d / name).read_bytes())
        def compare(left, right):
            return json.loads(cli.ok(receiver, "compare-amendments", "base.zip", left, right, "--format", "json"))
        split = compare("two.json", "right.json")
        q2, q4 = split["questions"]
        self.assertEqual([(q["number"], len(q["left"]), len(q["right"]), q["same_final_action"])
                          for q in (q2, q4)], [(2, 1, 0, False), (4, 0, 1, False)])
        for side, name in (("left", "two.json"), ("right", "right.json")):
            cli.ok(receiver, "export-amended", "base.zip", name, "-o", side + "-final.json")
            exported = json.loads((receiver / (side + "-final.json")).read_bytes())
            self.assertEqual(exported["sha256"], split[side + "_final_sha256"])
            by_number = {row["number"]: row for row in exported["actions"]}
            for q in split["questions"]:
                action = q[side + "_action"]
                self.assertEqual(action, {k: by_number[q["number"]][k] for k in action})
        self.assertEqual(compare("one.json", "two.json")["relation"], "right_extends_left")
        self.assertEqual(compare("two.json", "one.json")["relation"], "left_extends_right")
        same = compare("two.json", "two.json")
        self.assertEqual((same["relation"], same["questions"]), ("identical", []))
        self.assertIn("Original Q4", cli.ok(receiver, "compare-amendments", "base.zip", "two.json", "right.json"))
