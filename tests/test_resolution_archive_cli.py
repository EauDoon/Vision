"""Transfer the six-file final review through the actual CLI and a plain ZIP/JSON reader."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

import test_reconcile_followup_cli as workflow


NAMES = ("handoff.json","left.json","right.json","decision.json","reply.json","final.json")
ACTIONS = ("--accept","2","open","Accept the measured amount only.",
           "--keep-open","4","No business context was recorded.")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def repack_member(archive_bytes, *, alternate_reply=None):
    """Independently rewrite a ZIP. Retain the normative metadata; repair the member manifest."""
    rebuilt = BytesIO()
    with zipfile.ZipFile(BytesIO(archive_bytes)) as original:
        infos = original.infolist()
        files = {i.filename:original.read(i) for i in infos}
        if alternate_reply is not None:
            files["reply.json"] = alternate_reply
            manifest=json.loads(files["manifest.json"])
            row = next(r for r in manifest["files"] if r["name"]=="reply.json")
            row.update(size=len(alternate_reply),sha256=sha256(alternate_reply))
            files["manifest.json"]=(json.dumps(manifest,ensure_ascii=False,sort_keys=True,
                                              separators=(",",":"))+"\n").encode()
        with zipfile.ZipFile(rebuilt,"w",compression=zipfile.ZIP_STORED) as target:
            for info in infos:
                target.writestr(info,files[info.filename])
    return rebuilt.getvalue()


class ResolutionArchiveCLI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture=workflow.ReconcileFollowupCLI
        cls.addClassCleanup(fixture.doClassCleanups)
        fixture.setUpClass()
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for name in (*NAMES[:-1],"issued.json"):
                (root/name).write_bytes(fixture.files[name])
            workflow.ok(root,"resolve-followup",*NAMES[:-1],"--by","Local desk",*ACTIONS,"-o",NAMES[-1])
            cls.inputs={name:(root/name).read_bytes() for name in NAMES}
            # Change only the formatting of an entire input file. Its original CRLF bytes
            # and its canonical JSON identity exercise distinct promises of the format.
            parsed=json.loads(cls.inputs["left.json"])
            cls.inputs["left.json"]=(json.dumps(parsed,indent=3,ensure_ascii=False)+"\n").replace("\n","\r\n").encode()
            (root/"left.json").write_bytes(cls.inputs["left.json"])
            cls.legacy_report=json.loads(workflow.ok(root,"check-resolution",*NAMES,"--format","json"))
            cls.final_digest=json.loads(cls.inputs["final.json"])["sha256"]
            cls.alternate=fixture.files["contra.json"]
            # Each return is genuine against the same issued handoff.
            (root/"alternate.json").write_bytes(cls.alternate)
            alternate_report=json.loads(workflow.ok(root,"check-response","issued.json","alternate.json","--format","json"))
            assert alternate_report["source"]["handoff_sha256"] == cls.legacy_report["source"]["issued_handoff_sha256"]

    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.sender=self.root/"sender"
        self.sender.mkdir()
        self.receiver=self.root/"receiver"
        self.receiver.mkdir()
        for name,data in self.inputs.items():
            (self.sender/name).write_bytes(data)

    def transfer(self):
        workflow.ok(self.sender,"pack-resolution",*NAMES,"--expect-resolution-sha256",self.final_digest,
                    "-o","exchange.zip")
        z=(self.sender/"exchange.zip").read_bytes()
        (self.receiver/"only-file.zip").write_bytes(z)
        return z

    def rejected_restore(self,*args):
        dest=self.receiver/"rejected"
        before=set(self.receiver.iterdir())
        result=workflow.run(self.receiver,"restore-resolution","only-file.zip",*args,"-o",dest.name)
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(result.stdout,"")
        self.assertFalse(dest.exists())
        self.assertEqual(set(self.receiver.iterdir()),before)

    def test_inspect_needs_only_the_zip_and_checks_both_pins(self):
        archive = self.transfer()
        args = ("inspect-resolution", "only-file.zip", "--format", "json")
        report = workflow.ok(self.receiver, *args, "--expect-archive-sha256", sha256(archive),
                             "--expect-resolution-sha256", self.final_digest)
        self.assertEqual(json.loads(report), self.legacy_report)
        for option in ("--expect-archive-sha256", "--expect-resolution-sha256"):
            result = workflow.run(self.receiver, *args, option, "0"*64, "-o", "no.json")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
        self.assertEqual(list(self.receiver.iterdir()), [self.receiver/"only-file.zip"])

    def test_open_worklist_preserves_distinct_questions_about_one_event(self):
        self.transfer()
        args = ("inspect-resolution", "only-file.zip", "--worklist")
        result = json.loads(workflow.ok(self.receiver, *args, "--format", "json"))
        self.assertEqual(result, json.loads(workflow.ok(self.sender, "check-resolution", *NAMES,
                                                        "--worklist", "--format", "json")))
        self.assertEqual((result["event_count"], result["open_count"]), (1, 3))
        self.assertEqual([(x["number"], x["reason_code"]) for x in result["events"][0]["items"]],
                         [(2, "accepted_open"), (3, "prior_unresolved"), (4, "returned_unresolved")])
        self.assertIn("Unresolved before follow-up", workflow.ok(self.receiver, *args))

    def test_one_file_full_recovery_with_stdlib_manifest_oracle_and_deterministic_repack(self):
        archive=self.transfer()
        self.assertEqual([p.name for p in self.receiver.iterdir()],["only-file.zip"])
        with zipfile.ZipFile(BytesIO(archive)) as z:
            self.assertIsNone(z.testzip())
            self.assertEqual(z.namelist(),[*NAMES,"manifest.json"])
            self.assertTrue(all(i.compress_type==zipfile.ZIP_STORED for i in z.infolist()))
            manifest=json.loads(z.read("manifest.json"))
            self.assertEqual(manifest["schema"],"vision/resolution-archive@1")
            self.assertEqual(manifest["resolution_sha256"],self.final_digest)
            self.assertEqual(manifest["files"],[dict(name=n,size=len(self.inputs[n]),sha256=sha256(self.inputs[n]))
                                                for n in NAMES])
            for name,data in self.inputs.items():
                self.assertEqual(z.read(name),data)
        self.assertIn(b"\r\n",self.inputs["left.json"])
        self.assertNotEqual(sha256(self.inputs["final.json"]),self.final_digest)
        workflow.ok(self.receiver,"restore-resolution","only-file.zip","--expect-archive-sha256",sha256(archive),
                    "--expect-resolution-sha256",self.final_digest,"-o","restored")
        recovered=self.receiver/"restored"
        self.assertEqual([p.name for p in recovered.iterdir()],["inputs"])
        destination=recovered/"inputs"
        self.assertEqual({p.name:p.read_bytes() for p in destination.iterdir()},self.inputs)
        checked=json.loads(workflow.ok(destination,"check-resolution",*NAMES,"--format","json"))
        self.assertEqual(checked,self.legacy_report)
        workflow.ok(destination,"pack-resolution",*NAMES,"-o","repacked.zip")
        self.assertEqual(archive,(destination/"repacked.zip").read_bytes())
        self.assertTrue(all((self.sender/n).read_bytes()==data for n,data in self.inputs.items()))

    def test_two_raw_representations_preserve_one_resolution_but_change_archive_pin(self):
        first=self.transfer()
        path=self.sender/"left.json"
        path.write_text(json.dumps(json.loads(path.read_bytes()),sort_keys=True))
        workflow.ok(self.sender,"pack-resolution",*NAMES,"--expect-resolution-sha256",self.final_digest,"-o","compact.zip")
        changed=(self.sender/"compact.zip").read_bytes()
        self.assertNotEqual(sha256(first),sha256(changed))
        (self.receiver/"only-file.zip").write_bytes(changed)
        self.rejected_restore("--expect-archive-sha256",sha256(first))
        workflow.ok(self.receiver,"restore-resolution","only-file.zip","--expect-resolution-sha256",self.final_digest,
                    "-o","new")
        self.assertEqual((self.receiver/"new"/"inputs"/"left.json").read_bytes(),path.read_bytes())

    def test_repaired_manifest_for_alternate_genuine_reply_fails_full_chain(self):
        archive=self.transfer()
        # Rewriting without mutation reproduces the original ZIP bytes. The negative case
        # changes only the complete valid reply plus its corresponding size/hash metadata.
        self.assertEqual(repack_member(archive),archive)
        counterfeit=repack_member(archive,alternate_reply=self.alternate)
        (self.receiver/"only-file.zip").write_bytes(counterfeit)
        with zipfile.ZipFile(BytesIO(counterfeit)) as z:
            for entry in json.loads(z.read("manifest.json"))["files"]:
                raw=z.read(entry["name"])
                self.assertEqual((len(raw),sha256(raw)),(entry["size"],entry["sha256"]))
        self.rejected_restore("--expect-archive-sha256",sha256(counterfeit),"--expect-resolution-sha256",self.final_digest)
        (self.sender/"reply.json").write_bytes(self.alternate)
        result=workflow.run(self.sender,"pack-resolution",*NAMES,"-o","wrong.zip")
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(result.stdout,"")
        self.assertFalse((self.sender/"wrong.zip").exists())

    def test_pins_and_invalid_archive_leave_no_destination_or_stage(self):
        archive=self.transfer()
        self.rejected_restore("--expect-archive-sha256","0"*64)
        self.rejected_restore("--expect-resolution-sha256","f"*64)
        (self.receiver/"only-file.zip").write_bytes(archive[:-17])
        self.rejected_restore()
        for args in [("--expect-resolution-sha256","0"*64),("--expect-resolution-sha256","invalid")]:
            result=workflow.run(self.sender,"pack-resolution",*NAMES,*args,"-o","rejected.zip")
            self.assertNotEqual(result.returncode,0)
            self.assertEqual(result.stdout,"")
            self.assertFalse((self.sender/"rejected.zip").exists())

    def test_existing_archive_empty_directory_and_nonempty_directory_preserved(self):
        archive=self.transfer()
        existing=self.sender/"exchange.zip"
        result=workflow.run(self.sender,"pack-resolution",*NAMES,"-o",existing.name)
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(existing.read_bytes(),archive)
        for populated in (False,True):
            dest=self.receiver/("populated" if populated else "empty")
            dest.mkdir()
            if populated:
                (dest/"operator.txt").write_bytes(b"retain\n")
            before={p.name:p.read_bytes() for p in dest.iterdir()}
            result=workflow.run(self.receiver,"restore-resolution","only-file.zip","-o",dest.name)
            self.assertNotEqual(result.returncode,0)
            self.assertEqual(result.stdout,"")
            self.assertEqual({p.name:p.read_bytes() for p in dest.iterdir()},before)

    def test_two_restores_compete_for_one_new_directory(self):
        self.transfer()
        def runner(_):
            return workflow.run(self.receiver,"restore-resolution","only-file.zip","-o","result")
        with ThreadPoolExecutor(max_workers=2) as pool:
            runs=list(pool.map(runner,range(2)))
        self.assertEqual(sum(r.returncode==0 for r in runs),1)
        self.assertEqual({p.name:p.read_bytes() for p in (self.receiver/"result"/"inputs").iterdir()},self.inputs)
        self.assertEqual({p.name for p in self.receiver.iterdir()},{"only-file.zip","result"})
