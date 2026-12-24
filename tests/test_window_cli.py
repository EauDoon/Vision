"""Replay the synthetic address comparison from a separate process."""
import csv
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from store import Store, DEMO_ADDRESS, TOKEN, TREASURY, VAULT


class WindowCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "fixture.sqlite"
        Store(self.db)
        self.initial = self.db.read_bytes()

    def cli(self, *args, code=0):
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parents[1] / "dossier.py"),
             "--db", str(self.db), "--address", DEMO_ADDRESS, "--dataset", "synthetic",
             "--before", "1100001", "1100003", "--after", "1100004", "1100006", *args],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertEqual(self.db.read_bytes(), self.initial)
        return result.stdout

    def test_filter_before_all_reports(self):
        report = json.loads(self.cli("--direction", "in", "--asset", "native:ETH", "--gross-flows"))
        self.assertEqual([report[k]["events"] for k in ("before", "after")], [1, 1])
        self.assertEqual(report["asset_changes"][0]["delta"], "-2375000000000000000")
        self.assertEqual(report["gross_flows"][0]["raw_out"]["before"], "0")
        bound = "750000000000000000"
        report = json.loads(self.cli("--asset", "eth", "--min-raw", bound, "--quiet-blocks"))
        self.assertEqual([report[k]["events"] for k in ("before", "after")], [2, 0])
        self.assertEqual(report["asset_changes"][0]["after_net"], "0")
        exact = json.loads(self.cli("--asset", "eth", "--min-raw", bound, "--max-raw", bound))
        self.assertEqual(exact["asset_changes"][0]["before_net"], "-" + bound)

    def test_export_tracks_each_peer_and_asset(self):
        rows = list(csv.DictReader(io.StringIO(self.cli("--drivers", "--csv"))))
        nets = {(r["asset"], r["peer"]): (int(r["before_net"]), int(r["after_net"])) for r in rows}
        self.assertEqual(len(rows), 4)
        self.assertEqual(nets, {("native:ETH", TREASURY): (2500000000000000000, 125000000000000000),
                                ("native:ETH", VAULT): (-750000000000000000, 0),
                                (TOKEN, TREASURY): (0, -12000000), (TOKEN, VAULT): (48000000, -7250000)})
        for r in rows:
            self.assertEqual(int(r["delta"]), int(r["after_net"]) - int(r["before_net"]))
        scope = ["--asset", TOKEN, "--min-raw", "12000000", "--direction", "out"]
        row, = csv.DictReader(io.StringIO(self.cli("--drivers", "--csv", *scope)))
        report = json.loads(self.cli(*scope))
        self.assertEqual(row["peer"], TREASURY)
        self.assertEqual(row["after_packet_sha256"], report["after"]["packet_sha256"])
        self.assertEqual(row["delta"], "-12000000")
        empty = self.cli("--drivers", "--csv", "--asset", TOKEN, "--min-raw", "48000001")
        self.assertEqual(len(empty.splitlines()), 1)

    def test_reject_ambiguous_scope_or_lost_reports(self):
        for args in [("--min-raw", "0"), ("--asset", TOKEN, "--min-raw", "10", "--max-raw", "2"),
                     ("--max-raw", ""), ("--csv",), ("--drivers", "--csv", "--per-block"),
                     ("--direction", "self", "--peer", TREASURY), ("--drivers", "--csv", "--direction", "self")]:
            with self.subTest(args=args):
                self.assertEqual(self.cli(*args, code=2), "")
