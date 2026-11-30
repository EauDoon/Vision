"""Offline verifier regressions using packets emitted by the normal case workflow."""
import copy
from pathlib import Path
import tempfile
import unittest

from store import DEMO_ADDRESS, Store, digest, encode, sample_events
from watch_cases import Casework, read_packet, verify
from watch_collection import Collection, FIXTURE_END, FIXTURE_START


def rehash(packet):
    for alert in packet["case"]["alerts"]:
        alert["evidence_sha256"] = digest(alert["evidence"])
    packet["sha256"] = digest({k: v for k, v in packet.items() if k != "sha256"})
    return packet


class WatchVerification(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = Path(tmp.name)
        store = Store(cls.tmp / "index.sqlite3")
        cls.synthetic = cls.make_case(store, Collection(store), "synthetic", FIXTURE_START, FIXTURE_END)

        def adapter(address, *, start, end, **_):
            blocks = [dict(number=n, hash=f"0x{n+1:064x}", parent_hash=f"0x{n:064x}") for n in range(start,end+1)]
            events = []
            for block, event in zip(blocks, sample_events()):
                event.update(block_number=block["number"], block_hash=block["hash"], status="confirmed",
                             id=f"eip155:1:{event['tx_hash']}:native")
                events.append(event)
            return dict(chain_id=1, address=address, from_block=start, to_block=end,
                        events=events, blocks=blocks, provider_finalized_block=end)
        rpc = Collection(store, "https://ethereum.publicnode.com", adapter)
        cls.rpc = cls.make_case(store, rpc, "rpc", 0, 1)

    @staticmethod
    def make_case(store, collection, source, first, last):
        work = Casework(store, collection)
        collection.after_window = work.evaluate_in
        wid = collection.create_watch("Watch", source, DEMO_ADDRESS, first, last)["id"]
        for name in ("First", "Second"):
            work.create_rule(wid, name, "any", "native", "0")
        collection.run(wid)
        first_alert, *others = work.inbox(wid)
        cid = work.open_case(first_alert["id"], "Review")["id"]
        for item in others:
            work.attach(cid, item["id"])
        work.note(cid, "A reviewed observation.")
        work.triage(first_alert["id"], "reviewed")
        return work.export(cid)

    def assert_rejected(self, original, mutate):
        packet = copy.deepcopy(original)
        mutate(packet["case"])
        with self.assertRaises(ValueError):
            verify(rehash(packet))

    def test_genuine_exports_retain_complete_round_trip(self):
        for packet in (self.synthetic, self.rpc):
            with self.subTest(source=packet["case"]["watch"]["source"]):
                path = self.tmp / "case.json"
                path.write_text(encode(packet), encoding="utf-8")
                self.assertEqual(read_packet(path), packet)
                self.assertEqual(verify(packet), packet["sha256"])

    def test_false_coverage_and_rehashed_fixture_parent_are_rejected(self):
        for field, value in (("parent_hash","0x"+"0"*64), ("provider","operator-approved RPC"),
                             ("window_end",FIXTURE_START+2), ("observed_at","not a date")):
            with self.subTest(field=field):
                self.assert_rejected(self.synthetic,
                    lambda c: c["alerts"][0]["evidence"]["witness"].update({field:value}))
        for original in (self.synthetic, self.rpc):
            self.assert_rejected(original, lambda c: c["coverage"].update(limits="All activity observed."))
            self.assert_rejected(original, lambda c: c["coverage"].update(extra="Unsupported claim"))
            self.assert_rejected(original, lambda c: c["coverage"].update(empty_ranges={}))
        self.assert_rejected(self.rpc, lambda c: c["coverage"].update(event_count=2001))

    def test_boolean_measurements_and_ragged_ranges_are_rejected(self):
        for field in ("observed_blocks", "requested_blocks", "event_count"):
            with self.subTest(field=field):
                self.assert_rejected(self.rpc, lambda c: c["coverage"].update({field:True}))
        for field in ("window_start", "window_end", "block_number", "finalized_tip", "scan_id"):
            with self.subTest(field=field):
                self.assert_rejected(self.rpc,
                    lambda c: c["alerts"][0]["evidence"]["witness"].update({field:True}))
        for field in ("history_total", "watch_id", "id"):
            with self.subTest(field=field):
                self.assert_rejected(self.synthetic, lambda c: c.update({field:True}))
        self.assert_rejected(self.rpc, lambda c: c["coverage"].update(observed_ranges=[[0,0],[1,1]]))
        self.assert_rejected(self.rpc, lambda c: c["coverage"].update(observed_ranges=[[0,True]]))

    def test_missing_metadata_and_impossible_history_are_rejected(self):
        for mutate in (lambda c: c["alerts"][0]["rule"].update(enabled=1),
                       lambda c: c["alerts"][0].update(created_at=""),
                       lambda c: c["alerts"][0]["triage"][0].update(at="broken"),
                       lambda c: c["alerts"][1]["triage"][0].update(id=c["alerts"][0]["triage"][0]["id"]),
                       lambda c: c["history"][0].update(text="hidden operator note"),
                       lambda c: c["history"][-1].update(alert_id=True),
                       lambda c: c["history"][0].pop("at"),
                       lambda c: c.pop("title")):
            self.assert_rejected(self.synthetic, mutate)

    def test_conflicting_records_under_same_rule_or_event_cannot_verify(self):
        def rename_one_occurrence(c):
            a = c["alerts"][0]
            a["rule"]["name"] = a["rule_name"] = "Other rule name"
        self.assert_rejected(self.synthetic, rename_one_occurrence)
        def duplicate_pair(c):
            a = c["alerts"][0]
            b = next(item for item in c["alerts"] if item["event_id"] == a["event_id"] and item["id"] != a["id"])
            b.update(rule=a["rule"], rule_name=a["rule_name"], rule_id=a["rule_id"])
        self.assert_rejected(self.synthetic, duplicate_pair)
        def change_one_observation(c):
            a = c["alerts"][0]
            a["evidence"]["raw_amount"] = a["raw_amount"] = "123"
        self.assert_rejected(self.rpc, change_one_observation)

    def test_invalid_rpc_provenance_or_measurements_are_rejected(self):
        def break_parent(c):
            for a in c["alerts"]:
                if a["block_number"] == 1:
                    a["evidence"]["witness"]["parent_hash"] = "0x" + "a"*64
        self.assert_rejected(self.rpc, break_parent)
        for mutate in (lambda c: c["alerts"][0]["evidence"]["witness"].update(provider="https://provider.invalid/key"),
                       lambda c: c["alerts"][0]["evidence"].update(decimals=True),
                       lambda c: c["alerts"][0]["evidence"].update(status="failed"),
                       lambda c: c["alerts"][0]["evidence"].update(kind="erc20_transfer")):
            self.assert_rejected(self.rpc, mutate)

    def test_reader_rejects_malformed_json_and_nonfinite_values(self):
        path = self.tmp / "invalid.json"
        for raw in (b'{"schema":1,"schema":2}', b'{"x":NaN}', b'{"x":Infinity}', b'{}\xff',
                    b'['*1100 + b']'*1100, b'null', b'{"a":[]} {}'):
            with self.subTest(prefix=raw[:20]):
                path.write_bytes(raw)
                with self.assertRaises(ValueError):
                    read_packet(path)
