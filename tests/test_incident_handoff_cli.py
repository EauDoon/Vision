"""Exercise the portable handoff like an offline recipient with no database or provider."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_watch_http as app_test
from incident_handoff import write_new


ROOT = Path(__file__).resolve().parents[1]


class IncidentHandoffCommand(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        owner = app_test.WatchHTTP()
        owner.setUp()
        cls.addClassCleanup(owner.doCleanups)
        watch = owner.watch()
        owner.ok("rule", dict(watch_id=watch, name="Incoming ETH", asset="native", direction="in", min_raw="1"))
        owner.ok("advance", {"watch_id": watch})
        first = owner.ok(f"inbox/{watch}")[0]["id"]
        case = owner.ok("open", dict(alert_id=first, title="Review receipts"))["id"]
        owner.ok("advance", {"watch_id": watch})
        second = owner.ok(f"inbox/{watch}")[0]["id"]
        owner.ok("attach", dict(case_id=case, alert_id=second))
        owner.ok("note", dict(case_id=case, text="Local review before handoff."))
        packet = owner.ok(f"export/{case}")
        cls.raw = (json.dumps(packet, ensure_ascii=False, indent=3).replace("\n","\r\n") + "\r\n").encode()
        cls.alert = second
        cls.packet_digest = packet["sha256"]
        owner.stop()
        owner.db.unlink()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.source = self.directory / "first case.json"
        self.source.write_bytes(self.raw)
        self.handoff = self.directory / "portable.json"

    def cli(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "incident_handoff.py"), *map(str, args)],
                              cwd=self.directory, capture_output=True, encoding="utf-8", timeout=10)

    def prepare(self, alert=None, output=None):
        return self.cli("prepare",self.source,"--title","Second review","--by","Desk A","--purpose","Check receipt scope",
                        "--question",str(self.alert if alert is None else alert),"Which window supported this receipt?",
                        "--output",output or self.handoff)

    def test_sole_transferred_file_preserves_original_source_and_anchored_review(self):
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        receiver = self.directory / "recipient"
        receiver.mkdir()
        transferred = receiver / "received.json"
        self.handoff.rename(transferred)
        self.source.unlink()
        review = self.cli("inspect", transferred, "--format", "json")
        self.assertEqual(review.returncode, 0, review.stderr)
        model = json.loads(review.stdout)
        self.assertEqual(model["source"]["raw_sha256"], hashlib.sha256(self.raw).hexdigest())
        self.assertEqual(model["source"]["packet_sha256"], self.packet_digest)
        self.assertEqual(model["source"]["byte_length"], len(self.raw))
        self.assertEqual(model["counts"]["attached_alerts"], 2)
        self.assertEqual(model["counts"]["focused_alerts"], 1)
        self.assertEqual(model["questions"][0]["anchor"]["event_id"], "fixture:eth:5")
        self.assertEqual(model["brief"]["prepared_by"], "Desk A")
        recovered = receiver / "restored.json"
        self.assertEqual(self.cli("extract-source", transferred, "-o", recovered,
                                  "--expect-sha256", model["source"]["handoff_sha256"].upper()).returncode, 0)
        self.assertEqual(recovered.read_bytes(), self.raw)
        verify = subprocess.run([sys.executable,str(ROOT/"watch_cases.py"),"--verify",str(recovered)],
                                cwd=receiver, capture_output=True, encoding="utf-8")
        self.assertEqual(verify.returncode, 0, verify.stderr)
        self.assertIn(self.packet_digest, verify.stdout)
        self.assertEqual(self.cli("inspect", transferred, "--format", "json").stdout, review.stdout)
        self.assertEqual(sorted(p.name for p in receiver.iterdir()), ["received.json","restored.json"])

    def test_invalid_intake_creates_no_output_and_all_commands_refuse_clobber(self):
        self.assertNotEqual(self.prepare(alert=999999).returncode, 0)
        self.assertFalse(self.handoff.exists())
        self.assertEqual(self.prepare().returncode, 0)
        protected = self.handoff.read_bytes()
        for call in (lambda:self.prepare(output=self.handoff),
                     lambda:self.cli("extract-source",self.handoff,"--output",self.handoff),
                     lambda:self.cli("inspect",self.handoff,"--output",self.handoff)):
            failed = call()
            self.assertEqual(failed.returncode, 1)
            self.assertIn("already exists", failed.stderr)
            self.assertEqual(self.handoff.read_bytes(), protected)
        self.assertEqual(self.source.read_bytes(), self.raw)
        changed = json.loads(protected)
        changed["brief"]["prepared_by"] = "Different signer"
        self.handoff.write_text(json.dumps(changed))
        dest = self.directory / "received.html"
        for command in ("inspect", "extract-source"):
            failed = self.cli(command,self.handoff,"--output",dest)
            self.assertEqual(failed.returncode, 1)
            self.assertEqual(failed.stdout, "")
            self.assertFalse(dest.exists())

    def test_previously_recorded_digest_blocks_another_valid_handoff(self):
        self.assertEqual(self.prepare().returncode, 0)
        second = self.directory / "another.json"
        self.assertEqual(self.prepare(alert=1, output=second).returncode, 0)
        digest = json.loads(self.handoff.read_bytes())["sha256"]
        output = self.directory / "unpublished"
        for cmd in ("inspect", "extract-source"):
            mismatch = self.cli(cmd, second, "--expect-sha256", digest, "-o", output)
            self.assertEqual(mismatch.returncode, 1)
            self.assertIn("previously recorded", mismatch.stderr)
            self.assertEqual(mismatch.stdout, "")
            self.assertFalse(output.exists())
        self.assertEqual(self.cli("inspect", self.handoff, "--expect-sha256", digest).returncode, 0)

    def test_output_is_atomic_under_contention_and_disk_failure(self):
        target = self.directory / "report"
        def publish(i):
            try:
                write_new(target, str(i).encode() * 512)
                return i
            except FileExistsError:
                return None
        with ThreadPoolExecutor(max_workers=6) as pool:
            winners = [i for i in pool.map(publish, range(6)) if i is not None]
        self.assertEqual(len(winners), 1)
        self.assertEqual(target.read_bytes(), str(winners[0]).encode() * 512)
        failed = self.directory / "unwritten"
        with patch("file_output.os.fsync", side_effect=OSError("test write failure")):
            with self.assertRaises(OSError):
                write_new(failed,b"partial")
        self.assertFalse(failed.exists())
        self.assertFalse(list(self.directory.glob(".vision-handoff-*")))
