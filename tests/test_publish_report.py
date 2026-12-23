"""The static replay site is a reproducible offline export."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from publish_report import ARCHIVE_LICENSE, ASSET_DIR, ASSETS, publish
from replay_compare import CAPTURE_PATH, packet_bytes
from test_replay_compare import FIRST, observed
from transfer_review import build_packet


ROOT = Path(__file__).resolve().parents[1]


class StaticReplaySite(unittest.TestCase):
    def run_cli(self, directory, script, *args):
        return subprocess.run([sys.executable, str(ROOT / script), *args], cwd=directory,
                              capture_output=True, timeout=10)

    def test_static_recipient_can_verify_the_selected_capture(self):
        capture = json.loads(CAPTURE_PATH.read_bytes())
        first = next(block for block in build_packet()["blocks"] if block["block_number"] == FIRST)
        provider = next(source for source in capture["providers"] if source["id"] == "1rpc")
        provider["blocks"][0] = observed(first)
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "original capture.json"
            source.write_text(json.dumps(capture), encoding="utf-8")
            site = Path(folder) / "recipient site"
            result = self.run_cli(folder, "publish_report.py", "--capture", source, "--output", site)
            self.assertEqual(result.returncode, 0, result.stderr)
            expected = self.run_cli(folder, "replay_compare.py", "--capture", source)
            self.assertEqual(expected.returncode, 0, expected.stderr)
            packet = site / "packet.json"
            self.assertEqual(packet.read_bytes(), expected.stdout)
            sources = {row["id"]: row for row in json.loads(packet.read_bytes())["sources"]}
            self.assertEqual(sources["1rpc"]["blocks"][0]["decision"], "matched")
            verified = self.run_cli(folder, "replay_compare.py", "--capture", source, "--verify", packet)
            self.assertEqual(verified.returncode, 0, verified.stderr)
            self.assertEqual(self.run_cli(folder, "replay_compare.py", "--verify", packet).returncode, 1)
            self.assertEqual({path.name for path in site.iterdir()}, {*ASSETS, "packet.json", "archive-LICENSE.txt"})

    def test_invalid_capture_neither_creates_a_site_nor_replaces_existing_output(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "capture.json"
            site = Path(folder) / "new-site"
            for data in ("{}", "null", "{"):
                with self.subTest(data=data):
                    source.write_text(data, encoding="utf-8")
                    failed = self.run_cli(folder, "publish_report.py", "--capture", source, "--output", site)
                    self.assertEqual(failed.returncode, 1)
                    self.assertEqual(failed.stdout, b"")
                    self.assertFalse(site.exists())
            site.mkdir()
            previous = site / "packet.json"
            previous.write_bytes(b"previous review")
            for data in (b"{}", CAPTURE_PATH.read_bytes()):
                source.write_bytes(data)
                failed = self.run_cli(folder, "publish_report.py", "--capture", source, "--output", site)
                self.assertEqual(failed.returncode, 1)
                self.assertEqual(list(site.iterdir()), [previous])
                self.assertEqual(previous.read_bytes(), b"previous review")

    def test_new_directories_get_only_the_public_report_bytes(self):
        expected = {name: (ASSET_DIR / name).read_bytes()
                    for name in ("index.html", "style.css", "review.js", "atlas.html", "atlas.js", "atlas.css", "favicon.svg")}
        expected["packet.json"] = packet_bytes()
        expected["archive-LICENSE.txt"] = ARCHIVE_LICENSE.read_bytes()
        with tempfile.TemporaryDirectory() as folder:
            for name in ("first", "second"):
                output = Path(folder) / name
                publish(output)
                self.assertEqual({p.name: p.read_bytes() for p in output.iterdir()}, expected)

    def test_existing_directory_is_never_reused(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            with self.assertRaises(FileExistsError):
                publish(output)
            self.assertEqual(list(output.iterdir()), [])
            existing = output / "packet.json"
            existing.write_bytes(b"previous release")
            with self.assertRaises(FileExistsError):
                publish(output)
            self.assertEqual(list(output.iterdir()), [existing])
            self.assertEqual(existing.read_bytes(), b"previous release")
