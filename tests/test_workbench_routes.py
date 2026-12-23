"""Routes and index behavior behind the shared workbench pages."""
from contextlib import closing
import http.client
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import unittest

from app import PUBLIC_RPC, VisionServer
from store import DEMO_ADDRESS as A, Store, TOKEN, TREASURY, _match

ROOT = Path(__file__).resolve().parents[1]


class WorkbenchRoutes(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / "test.sqlite")
        server = VisionServer(0, self.store)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.port = server.server_port
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def get(self, path):
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            conn.request("GET", path)
            response = conn.getresponse()
            return response.status, response.headers, response.read().decode()

    def test_directory_paths_redirect_and_keep_the_query(self):
        for path, target in (("/watch?watch=2", "/watch/?watch=2"), ("/replay", "/replay/"),
                             (f"/dossier/?address={A}", f"/dossier?address={A}")):
            with self.subTest(path=path):
                status, headers, _ = self.get(path)
                self.assertEqual((status, headers["Location"]), (308, target))
                self.assertEqual(self.get(target)[0], 200)

    def test_a_rejected_form_returns_a_form_and_exports_keep_json_errors(self):
        for query in ("address=bad", f"address={A}&start=9&end=1", f"address={A}&address={A}", "unknown=1"):
            with self.subTest(query=query):
                status, headers, body = self.get("/dossier?" + query)
                self.assertEqual((status, headers["Content-Type"]), (400, "text/html; charset=utf-8"))
                self.assertIn('role="alert"', body)
                self.assertIn('action="/dossier"', body)
                for path in ("/dossier.json", "/dossier.csv"):
                    status, headers, body = self.get(path + "?" + query)
                    self.assertEqual((status, headers["Content-Type"]), (400, "application/json; charset=utf-8"))
                    self.assertIn("error", json.loads(body))
        self.assertIn('value="bad"', self.get("/dossier?address=bad")[2])

    def test_label_directory_carries_units_but_events_stay_raw(self):
        labels = {row["address"]: row for row in json.loads(self.get("/api/labels")[2])["labels"]}
        self.assertEqual(len(labels), json.loads(self.get("/api/status")[2])["counts"]["labels"])
        self.assertEqual((labels[TOKEN]["symbol"], labels[TOKEN]["decimals"]), ("UNIT", 6))
        self.assertNotIn("decimals", labels[TREASURY])
        found = json.loads(self.get("/api/search?q=usdc")[2])
        self.assertTrue(all("symbol" not in row for row in found["labels"]))

    def test_public_endpoint_is_opt_in(self):
        self.assertFalse(json.loads(self.get("/api/status")[2])["rpc_configured"])
        self.assertRegex(PUBLIC_RPC, r"\Ahttps://")

    def test_exact_lookups_use_an_index(self):
        """A full scan took about 150 ms on 200,000 events for each of these."""
        with self.store.db() as db:
            for q in (A, "0x" + "ab" * 32, "1100003", "fixture:eth:1", "eip155:1/erc20:" + TOKEN):
                clause, args = _match(q, [])
                plan = " ".join(r["detail"] for r in db.execute("EXPLAIN QUERY PLAN SELECT * FROM events WHERE " + clause, args))
                with self.subTest(q=q):
                    self.assertNotRegex(plan, r"SCAN events")
            newest = " ".join(r["detail"] for r in db.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM events ORDER BY timestamp DESC,dataset,id LIMIT 101"))
            self.assertIn("ev_newest", newest)
            self.assertNotIn("TEMP B-TREE", newest)

    def test_typed_lookup_finds_what_the_full_scan_found(self):
        columns = ("id", "tx_hash", "block_hash", "from_address", "to_address", "contract", "lower(asset)", "lower(kind)",
                   "CAST(block_number AS TEXT)")
        with self.store.db() as db:
            values = {str(row[0]).lower() for column in columns
                      for row in db.execute(f"SELECT DISTINCT {column} FROM events") if row[0] is not None}
            for q in sorted(values | {"nothing", "0", "0x12", "11000030"}):
                expected = {row["id"] for row in db.execute(
                    "SELECT id FROM events WHERE " + " OR ".join(f"{c}=?" for c in columns), [q] * len(columns))}
                result = self.store.search(q)
                found = {row["id"] for row in result["events"]}
                with self.subTest(q=q):
                    # A matching label also returns the transfers of its address.
                    (self.assertLessEqual if result["labels"] else self.assertEqual)(expected, found)

    def test_searching_eth_does_not_return_tokens_with_eth_in_their_name(self):
        tokens = {"usdt": "0xdac17f958d2ee523a2206206994597c13d831ec7", "weth": "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"}
        with self.store.db() as db:
            for n, address in enumerate((None, *tokens.values())):
                self.store.insert_event(db, "live", dict(
                    id=f"live:{n}", tx_hash="0x" + f"{n:064x}", block_number=n, block_hash="0x" + "cd" * 32,
                    timestamp="2026-01-01T00:00:00Z", kind="erc20_transfer" if address else "native_transfer",
                    from_address=A, to_address=TREASURY, asset=address or "ETH", raw_amount="1",
                    decimals=None if address else 18, contract=address, log_index=n if address else None, status="success"))

        def found(q):
            return {row["id"] for row in self.store.search(q, dataset="live")["events"]}
        self.assertEqual(found("eth"), {"live:0"})
        self.assertEqual(found("usdt"), {"live:1"})
        self.assertEqual(found("tether"), {"live:1"})
        self.assertEqual(found("ether"), {"live:2"})
        self.assertEqual(found("weth"), {"live:2"})
        # Any other part of a name finds the label and its transfers together.
        for q in ("teth", "wrapped", "sdt"):
            result = self.store.search(q, dataset="live")
            with self.subTest(q=q):
                self.assertTrue(result["labels"] and result["events"])
        self.assertEqual(self.store.search("eth", dataset="live")["labels"], [])

    @unittest.skipUnless(shutil.which("node"), "Node.js is optional; CI runs this check.")
    def test_browser_amounts_match_the_server_rendering(self):
        from dossier_page import scale
        cases = [(raw, decimals) for raw in (0, 1, 999, 1000, 1234567, 10**18, 2**256 - 1) for decimals in (0, 6, 8, 18, 36)]
        script = (ROOT / "static" / "format.js").read_text(encoding="utf-8") + (
            "\nconsole.log(JSON.stringify(" + json.dumps([[str(r), d] for r, d in cases]) + ".map(c => VisionFormat.scale(...c))));")
        output = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10, check=True).stdout
        self.assertEqual(json.loads(output), [scale(*case) for case in cases])

    @unittest.skipUnless(shutil.which("node"), "Node.js is optional; CI runs this check.")
    def test_browser_units_come_from_the_event_or_the_exact_contract(self):
        usdc = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"
        cases = [
            (dict(asset=usdc, contract=usdc, decimals=None, live=True), "2.5 USDC"),
            (dict(asset=usdc, contract=usdc, decimals=None, live=False), "2,500,000 raw units"),
            (dict(asset="UNIT", contract=TOKEN, decimals=6, live=False), "2.5 UNIT"),
            (dict(asset="USDC", contract="0x" + "ab" * 20, decimals=None, live=True), "2,500,000 raw units"),
            (dict(asset="ETH", contract=None, decimals=18, live=True), "0.0000000000025 ETH"),
        ]
        script = (ROOT / "static" / "format.js").read_text(encoding="utf-8") + (
            "\nVisionFormat.setDirectory(" + json.dumps(self.store.directory()) + ");"
            "\nconsole.log(JSON.stringify(" + json.dumps([row for row, _ in cases])
            + ".map(row => VisionFormat.amount('2500000', row).text)));")
        output = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10, check=True).stdout
        self.assertEqual(json.loads(output), [text for _, text in cases])

    def test_visible_strings_use_plain_ranges(self):
        for name in ("index.html", "watch.html", "app.js", "watch.js", "format.js"):
            text = (ROOT / "static" / name).read_text(encoding="utf-8")
            self.assertIsNone(re.search("[\u2013\u2014]", text), name)


if __name__ == "__main__":
    unittest.main()
