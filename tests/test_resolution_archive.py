"""Transport a genuine offline resolution chain and reject inconsistent content or ZIP framing."""
import copy
import hashlib
import json
import os
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from decision_record import build_decision, build_followup
from followup_reconciliation import reconcile
from followup_resolution import build_resolution
from handoff_packet import build, inspect_packet
from resolution_archive import MAX_ARCHIVE_BYTES, ROLE_NAMES, pack, read_archive, unpack
from reviewer_response import build_response
from store import DEMO_ADDRESS, Store, digest, encode
from watch_cases import Casework
from watch_collection import Collection, FIXTURE_END, FIXTURE_START


def compact(obj):
    return (encode(obj)+"\n").encode()


def fixture_zip_bytes(entries, *, method=ZIP_STORED):
    # Independent standard-library writer for false manifests, validly encoded sibling records and malformed layouts.
    output = BytesIO()
    with ZipFile(output,"w") as archive:
        for name,raw in entries.items():
            metadata = ZipInfo(name,date_time=(1980,1,1,0,0,0))
            metadata.create_system = 0
            metadata.external_attr = 0x20
            metadata.compress_type = method
            archive.writestr(metadata,raw)
    return output.getvalue()


class ResolutionArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.directory = Path(tmp.name)
        path = cls.directory/"source.sqlite"
        store = Store(path)
        collection = Collection(store)
        casework = Casework(store,collection)
        collection.after_window = casework.evaluate_in
        wid = collection.create_watch("Archive fixture","synthetic",DEMO_ADDRESS,FIXTURE_START,FIXTURE_END)["id"]
        casework.create_rule(wid,"Native transfers","any","native","0")
        collection.run(wid)
        alert = casework.inbox(wid)[0]
        cid = casework.open_case(alert["id"],"Archive review")["id"]
        source = json.dumps(casework.export(cid),indent=4).replace("\n","\r\n").encode()
        path.unlink()
        handoff = build(source,dict(title="Archive 🪙",prepared_by="Desk",purpose="Check source evidence.",
                                    questions=[dict(alert_id=alert["id"],question="Which window?")]))
        checked = (handoff,*inspect_packet(handoff))
        answer = dict(number=1,disposition="supported",field="block",claim=str(alert["block_number"]),note="From the source.")
        left,right = [build_response(checked,reviewer,[answer]) for reviewer in ("A","B")]
        decision = build_decision(checked,left,right,"Sender",[dict(number=1,action="follow-up",reason="Need units.",question="Which asset?")])
        followup = build_followup(checked,left,right,decision)
        issued = (followup,*inspect_packet(followup))
        reply = build_response(issued,"C",[dict(number=1,disposition="unresolved",note="Keep open.")])
        model = reconcile(checked,left,right,decision,reply)
        final = build_resolution(model,"Sender",[dict(number=1,action="keep-open",reason="Need further evidence.")])
        cls.other_reply = build_response(issued,"C",[dict(number=1,disposition="unresolved",note="Different record.")])
        cls.final = final
        cls.original = {name:compact(obj) for name,obj in zip(ROLE_NAMES,(handoff,left,right,decision,reply,final))}
        cls.paths = {}
        for n,(name,raw) in enumerate(cls.original.items()):
            p = cls.directory/str(n)
            p.write_bytes(raw)
            cls.paths[name] = p
        cls.archive,cls.manifest = pack(cls.paths)

    def parts(self, members=None, manifest=None):
        return {**(self.original if members is None else members),
                "manifest.json":compact(self.manifest if manifest is None else manifest)}

    def test_determinism_exact_members_and_standard_library_reader(self):
        reordered = dict(reversed(list(self.paths.items())))
        self.assertEqual(pack(reordered,self.final["sha256"].upper()),(self.archive,self.manifest))
        recovered,manifest = unpack(self.archive,self.final["sha256"].upper())
        self.assertEqual(recovered,self.original)
        self.assertEqual(manifest["resolution_sha256"],self.final["sha256"])
        self.assertEqual(manifest["files"],[dict(name=n,size=len(raw),sha256=hashlib.sha256(raw).hexdigest())
                                           for n,raw in self.original.items()])
        with ZipFile(BytesIO(self.archive)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.namelist(),[*ROLE_NAMES,"manifest.json"])
            for info in archive.infolist():
                self.assertEqual((info.compress_type,info.date_time,info.create_system,info.extra,info.comment),
                                 (ZIP_STORED,(1980,1,1,0,0,0),0,b"",b""))
                self.assertEqual(archive.read(info.filename),self.parts()[info.filename])

    def test_file_reformatting_changes_raw_hashes_but_same_resolution_can_be_pinned(self):
        formatted = json.dumps(self.final,indent=3).replace("\n","\r\n").encode()
        path = self.directory/"formatted"
        path.write_bytes(formatted)
        alternative,meta = pack({**self.paths,"final.json":path},self.final["sha256"])
        self.assertNotEqual(alternative,self.archive)
        self.assertEqual(meta["resolution_sha256"],self.manifest["resolution_sha256"])
        self.assertNotEqual(meta["files"][-1]["sha256"],self.manifest["files"][-1]["sha256"])
        self.assertEqual(unpack(alternative,self.final["sha256"])[0]["final.json"],formatted)

    def test_pin_rejects_a_valid_reauthored_resolution(self):
        other = copy.deepcopy(self.final)
        other["actions"][0]["reason"] = "Another self-declared reason."
        other["sha256"] = digest({k:v for k,v in other.items() if k != "sha256"})
        path = self.directory/"reauthored"
        path.write_bytes(compact(other))
        paths = {**self.paths,"final.json":path}
        alternative,manifest = pack(paths)
        self.assertEqual(unpack(alternative,other["sha256"])[1],manifest)
        for action in (lambda:pack(paths,self.final["sha256"]),lambda:unpack(alternative,self.final["sha256"]),
                       lambda:unpack(self.archive,True),lambda:pack(paths," " + self.final["sha256"])):
            with self.assertRaises(ValueError):
                action()

    def test_manifest_raw_digest_sizes_roles_and_final_identifier_are_verified(self):
        for edit in (lambda m:m["files"].reverse(),lambda m:m["files"].pop(),lambda m:m["files"][1].update(name="other.json"),
                     lambda m:m["files"][0].update(size=float(m["files"][0]["size"])),
                     lambda m:m["files"][0].update(sha256="a"*64),lambda m:m.update(resolution_sha256="0"*64),
                     lambda m:m.update(schema="unknown")):
            manifest = copy.deepcopy(self.manifest)
            edit(manifest)
            with self.assertRaises(ValueError):
                unpack(fixture_zip_bytes(self.parts(manifest=manifest)))
        raw = compact(self.manifest).replace(b'"schema":',b'"schema":"duplicate","schema":')
        with self.assertRaises(ValueError):
            unpack(fixture_zip_bytes({**self.original,"manifest.json":raw}))

    def test_recomputed_manifest_and_genuine_sibling_return_cannot_replace_original_inputs(self):
        mixed = {**self.original,"reply.json":compact(self.other_reply)}
        manifest = copy.deepcopy(self.manifest)
        manifest["files"][4].update(size=len(mixed["reply.json"]),sha256=hashlib.sha256(mixed["reply.json"]).hexdigest())
        with self.assertRaises(ValueError):
            unpack(fixture_zip_bytes(self.parts(mixed,manifest)))
        sibling = self.directory/"sibling"
        sibling.write_bytes(mixed["reply.json"])
        with self.assertRaises(ValueError):
            pack({**self.paths,"reply.json":sibling})
        wrong = self.directory/"not-the-case"
        wrong.write_bytes(b'{"schema":"vision/followup-resolution-report@1"}')
        with self.assertRaises(ValueError):
            pack({**self.paths,"final.json":wrong})

    def test_fixed_framing_rejects_alternate_members_prefixes_gaps_and_corrupt_bytes(self):
        entries = self.parts()
        renamed = {("../outside" if k=="reply.json" else k):v for k,v in entries.items()}
        directory_offset = int.from_bytes(self.archive[-6:-2],"little")
        modified_crc = bytearray(self.archive)
        modified_crc[30+len(ROLE_NAMES[0])+5] ^= 1
        incorrect_count = bytearray(self.archive)
        incorrect_count[-12:-10] = b"\xff\xff"
        wrong_central_offset = bytearray(self.archive)
        wrong_central_offset[directory_offset+42:directory_offset+46] = b"\xff"*4
        inflated_length = bytearray(self.archive)
        inflated_length[18:26] = b"\xff"*8
        for raw in (b"", self.archive[:-1], self.archive+b"tail", b"prefix"+self.archive,
                    self.archive[:directory_offset]+b"x"+self.archive[directory_offset:],
                    fixture_zip_bytes(renamed),fixture_zip_bytes(dict(reversed(list(entries.items())))),
                    fixture_zip_bytes({**entries,"extra.json":b"{}"}),fixture_zip_bytes(entries,method=ZIP_DEFLATED),
                    bytes(modified_crc),bytes(incorrect_count),bytes(wrong_central_offset),bytes(inflated_length)):
            with self.assertRaises(ValueError):
                unpack(raw)

    def test_oversized_role_and_archive_and_missing_roles_fail_at_reader_boundaries(self):
        too_big = self.directory/"large"
        with too_big.open("wb") as stream:
            stream.truncate(MAX_ARCHIVE_BYTES+1)
        with self.assertRaises(ValueError):
            read_archive(too_big)
        with self.assertRaises(ValueError):
            pack({**self.paths,"left.json":too_big})
        with self.assertRaises(ValueError):
            pack({k:v for k,v in self.paths.items() if k!="right.json"})
        if hasattr(os,"mkfifo"):
            fifo = self.directory/"pipe"
            os.mkfifo(fifo)
            with self.assertRaises(ValueError):
                pack({**self.paths,"final.json":fifo})
        archive_path = self.directory/"verified.zip"
        archive_path.write_bytes(self.archive)
        self.assertEqual(read_archive(archive_path),self.archive)
