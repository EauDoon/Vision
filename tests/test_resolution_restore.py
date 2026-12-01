"""Interrupted file publication and recovery for the receiver."""
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from incident_handoff import restore_inputs
from resolution_archive import ROLE_NAMES


class RestorePublication(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.target = self.root / "received"
        self.members = {name: name.encode() for name in ROLE_NAMES}

    def test_failed_write_or_publication_leaves_no_output_and_can_retry(self):
        for method in ("incident_handoff.os.fsync", "pathlib.Path.rename"):
            with self.subTest(method=method), mock.patch(method, side_effect=OSError("test failure")):
                with self.assertRaises(OSError):
                    restore_inputs(self.target, self.members)
                self.assertEqual(list(self.root.iterdir()), [])
        restore_inputs(self.target, self.members)
        self.assertEqual((self.target / "inputs" / "final.json").read_bytes(), self.members["final.json"])
