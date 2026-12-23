import csv
import io
import http.client
from contextlib import closing
import json
import threading
from unittest.mock import patch
from pathlib import Path
import tempfile
import unittest
from app import VisionServer
from dossier import compare_windows, daily_csv, build, coverage, event_csv, parse_scope, peer_csv, render
from store import Store, DEMO_ADDRESS as A, TOKEN, TREASURY, digest, sample_events


class Dossier(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/"test.sqlite")
    def packet(self, **params):
        return build(self.store,*parse_scope({k:[v] for k,v in params.items()}))
    def test_exact_and_scoped(self):
        p=self.packet()
        self.assertEqual(len(p['transactions']),6)
        self.assertEqual(p['peers'][TREASURY],3)
        self.assertEqual(len(p['days']),6)
        self.assertEqual(next(a for a in p['assets'] if a['asset']==TOKEN)['raw_net'],'28750000')
        self.assertEqual(next(a for a in p['assets'] if a['asset']=='native:ETH')['raw_net'],'1875000000000000000')
        self.assertEqual(self.packet(dataset="live")["events"],[])
        self.assertEqual(len(self.packet(start="1100001",end="1100001")["events"]),1)
        self.assertIn('Download evidence JSON',render(p))
    def test_filter_before_limit_and_keep_original_coverage_scope(self):
        with patch("dossier.LIMIT", 3):
            with self.assertRaisesRegex(ValueError, "Narrow"):
                self.packet()
            p = self.packet(peer=TREASURY)
            self.assertEqual(p["peers"], {TREASURY: 3})
            self.assertEqual([r["direction"] for r in p["events"]], ["in", "out", "in"])
        self.assertEqual(self.packet(peer=""), self.packet())
        self.assertNotIn("peer", self.packet())
        live = self.packet(peer=TREASURY, dataset="live", start="1", end="3")
        self.assertEqual(live["events"], [])
        self.assertEqual(live["peer"], TREASURY)
        self.assertEqual(live["unscanned_blocks"], [[1, 3]])
        self.assertEqual(live.pop("sha256"), digest(live))

    def test_asset_scope_before_limit_and_empty_coverage(self):
        with patch("dossier.LIMIT", 3):
            native = self.packet(asset="native:ETH")
            token = self.packet(asset=TOKEN)
        self.assertEqual([e["block_number"] for e in native["events"]], [1100001, 1100002, 1100005])
        self.assertEqual([e["block_number"] for e in token["events"]], [1100003, 1100004, 1100006])
        self.assertEqual(token["assets"], [{"asset": TOKEN, "events": 3, "raw_in": "48000000",
                         "raw_out": "19250000", "raw_self": "0", "raw_net": "28750000"}])
        self.assertEqual(len(token["days"]), 3)
        self.assertEqual(len(token["transactions"]), 3)
        self.assertEqual(token["peers"][TREASURY], 1)
        self.assertEqual(self.packet(asset=""), self.packet())
        self.assertNotIn("asset", self.packet())
        empty = self.packet(asset="0x" + "AB" * 20, dataset="live", start="0", end="3")
        self.assertEqual(empty["asset"], "0x" + "ab" * 20)
        self.assertEqual(empty["unscanned_blocks"], [[0, 3]])
        self.assertEqual(empty["events"], [])
        self.assertEqual(empty.pop("sha256"), digest(empty))
        for values in (["UNIT"], [TOKEN, "native:ETH"]):
            with self.assertRaises(ValueError):
                parse_scope({"asset": values})

    def test_asset_and_peer_links_preserve_each_other(self):
        scope = f"address={A}&amp;dataset=synthetic&amp;start=1100001&amp;end=1100005"
        pair = scope + "&amp;peer=" + TREASURY
        token = scope + "&amp;asset=" + TOKEN
        both = pair + "&amp;asset=" + TOKEN
        bounds = dict(start="1100001", end="1100005")
        self.assertIn('/dossier?' + both, render(self.packet(peer=TREASURY, **bounds)))
        page = render(self.packet(peer=TREASURY, asset=TOKEN, **bounds))
        self.assertIn('/dossier?' + pair + '">All assets', page)
        self.assertIn('/dossier?' + token + '">All counterparties', page)
        for ext in (".json", ".csv"):
            self.assertIn('/dossier' + ext + '?' + both, page)

    def test_counterparty_links_preserve_range_and_download_scope(self):
        with VisionServer(0, self.store) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def get(path, expected=200):
                    with closing(http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as conn:
                        conn.request("GET", path)
                        response = conn.getresponse()
                        self.assertEqual(response.status, expected)
                        return response.read().decode()

                scope = f"?address={A}&dataset=synthetic&start=1100001&end=1100004"
                pair = scope + "&peer=" + TREASURY
                self.assertIn('/dossier' + pair.replace('&', '&amp;'), get('/dossier' + scope))
                page = get('/dossier' + pair)
                self.assertIn('/dossier' + scope.replace('&', '&amp;') + '">All counterparties', page)
                for ext in (".json", ".csv"):
                    self.assertIn('/dossier' + ext + pair.replace('&', '&amp;'), page)
                packet = json.loads(get('/dossier.json' + pair))
                rows = list(csv.DictReader(io.StringIO(get('/dossier.csv' + pair))))
                for events in (packet["events"], rows):
                    self.assertEqual([r["id"] for r in events], ["fixture:eth:1", "fixture:eth:4"])
                self.assertEqual({a["asset"]: a["raw_net"] for a in packet["assets"]},
                                 {TOKEN: "-12000000", "native:ETH": "2500000000000000000"})
                selected = pair + "&asset=" + TOKEN
                packet = json.loads(get('/dossier.json' + selected))
                rows = list(csv.DictReader(io.StringIO(get('/dossier.csv' + selected))))
                for events in (packet["events"], rows):
                    self.assertEqual([r["id"] for r in events], ["fixture:eth:4"])
                self.assertEqual(packet["asset"], TOKEN)
                self.assertEqual(packet["peer"], TREASURY)
                get('/dossier.csv' + selected + '&asset=native:ETH', 400)
                for bad in (A, "invalid", TREASURY + "&peer=" + TREASURY):
                    get("/dossier.json?peer=" + bad, 400)
            finally:
                server.shutdown()
                thread.join()

    def test_transaction_links_scope_and_multi_event_transaction(self):
        first = next(sample_events())
        tx = first["tx_hash"]
        with self.store.db() as db:
            self.store.insert_event(db, 'synthetic', dict(first, id='log:1', contract=TOKEN,
                                    asset="UNIT", log_index=1, raw_amount="42"))
        with patch('dossier.LIMIT', 2):
            p = self.packet(tx='0x' + tx[2:].upper())
        self.assertEqual(p['tx'], tx)
        self.assertEqual(p['transactions'][tx], ['fixture:eth:1', 'log:1'])
        self.assertEqual(self.packet(tx=tx, asset=TOKEN)['events'][0]['raw_amount'], '42')
        self.assertIn('All transactions', render(p))
        self.assertIn('Selected transfers', render(p))
        self.assertEqual(self.packet(tx=''), self.packet())
        for values in (['wrong'], [tx, tx]):
            with self.assertRaises(ValueError):
                parse_scope({'tx': values})

    def test_peer_totals_keep_raw_units_separate_and_omit_self(self):
        first = next(sample_events())
        with self.store.db() as db:
            self.store.insert_event(db, 'synthetic', dict(first, id='self', from_address=A, to_address=A))
        rows = list(csv.DictReader(io.StringIO(peer_csv(self.packet()))))
        self.assertEqual(len(rows), 4)
        self.assertEqual(sum(int(row["events"]) for row in rows), 6)
        treasury = {r["asset_id"]: r["raw_net"] for r in rows if r["peer"] == TREASURY}
        self.assertEqual(treasury, {"native:ETH": "2625000000000000000", TOKEN: "-12000000"})
        self.assertEqual(len(list(csv.DictReader(io.StringIO(peer_csv(self.packet(dataset="live")))))), 0)

    def test_direction_scope_and_transaction_export(self):
        first = next(sample_events())
        with self.store.db() as db:
            for key, source, target, token, amount in [
                ("fee", A, TREASURY, None, "7"), ("self", A, A, None, "19"),
                ("unit", A, TREASURY, TOKEN, "42")]:
                self.store.insert_event(db, "synthetic", dict(first, id=key, from_address=source,
                                        to_address=target, contract=token, raw_amount=amount))
        with VisionServer(0, self.store) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def get(path, status=200):
                    with closing(http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as conn:
                        conn.request("GET", path)
                        response = conn.getresponse()
                        self.assertEqual(response.status, status)
                        return response.read().decode()

                scope = "?tx=" + first["tx_hash"]
                timeline = list(csv.DictReader(io.StringIO(get("/dossier-timeline.csv" + scope))))
                self.assertEqual([r["id"] for r in timeline], ["fee", first["id"], "self", "unit"])
                self.assertEqual([r["running_raw_net"] for r in timeline],
                                 ["-7", "2499999999999999993", "2499999999999999993", "-42"])
                self.assertEqual(timeline[2]["signed_raw_flow"], "0")
                self.assertEqual(timeline[2]["raw_amount"], "19")
                self.assertTrue(all(r["timestamp_utc"] == first["timestamp"] for r in timeline))
                self.assertIn("/dossier-timeline.csv?", get("/dossier" + scope))
                filtered = list(csv.DictReader(io.StringIO(get("/dossier-timeline.csv?start=1100002&asset=native:ETH"))))
                self.assertEqual([r["running_raw_net"] for r in filtered],
                                 ["-750000000000000000", "-625000000000000000"])
                self.assertEqual(len(get("/dossier-timeline.csv?dataset=live").splitlines()), 1)
                get("/dossier-timeline.csv?min_raw=1", 400)
                rows = list(csv.DictReader(io.StringIO(get("/dossier-transactions.csv" + scope))))
                self.assertEqual(len(rows), 2)
                by_asset = {r["asset_id"]: r for r in rows}
                self.assertEqual(by_asset[TOKEN]["raw_net"], "-42")
                self.assertEqual(by_asset["native:ETH"]["raw_net"], "2499999999999999993")
                self.assertEqual(by_asset["native:ETH"]["raw_self"], "19")
                with patch("dossier.LIMIT", 2):
                    query = scope + "&direction=out"
                    data = json.loads(get("/dossier.json" + query))
                    self.assertEqual([e["id"] for e in data["events"]], ["fee", "unit"])
                    self.assertEqual(data["direction"], "out")
                    self.assertIn("All directions", get("/dossier" + query))
                    self.assertIn("direction=out", get("/dossier" + query))
                    self.assertEqual(len(get("/dossier-transactions.csv" + query).splitlines()), 3)
                    self.assertEqual(len(json.loads(get("/dossier.json" + scope + "&direction=self"))["events"]), 1)
                get("/dossier.json?direction=x", 400)
                get("/dossier.json?direction=in&direction=out", 400)
            finally:
                server.shutdown()
                thread.join()

    def test_directions_self_and_transaction(self):
        row=next(sample_events())
        with self.store.db() as db:
            self.store.insert_event(db,'synthetic',dict(row,id="test",from_address=A,to_address=A,raw_amount=str(2**255)))
        p=self.packet()
        self.assertEqual(len(p['transactions']),6)
        a=next(a for a in p['assets'] if a['asset']=='native:ETH')
        self.assertEqual(a['raw_self'],str(2**255))
        self.assertEqual(a['raw_net'],'1875000000000000000')
        self.assertNotIn(A,p['peers'])
    def test_day_applies_before_limit_and_survives_navigation(self):
        with patch("dossier.LIMIT", 1):
            packet = self.packet(day="2025-03-13")
        self.assertEqual([e["id"] for e in packet["events"]], ["fixture:eth:3"])
        self.assertIn("All days", render(packet))
        self.assertIn("day=2025-03-13", render(self.packet()))
        self.assertIn("/dossier-days.csv?", render(packet))
        self.assertEqual(self.packet(day=""), self.packet())
        self.assertEqual(self.packet(day="2025-03-13", asset="native:ETH")["events"], [])
        self.assertEqual(self.packet(day="2025-03-13", dataset="live", start="2", end="5")["unscanned_blocks"], [[2,5]])
        for bad in ("2025-02-29", "20250311", "2025-03-11T00:00"):
            with self.assertRaises(ValueError):
                self.packet(day=bad)

    def test_daily_csv_keeps_self_and_mixed_assets_separate(self):
        with self.store.db() as db:
            for i, item in enumerate(list(sample_events())[1:3]):
                self.store.insert_event(db, "synthetic", dict(item, id="same" + str(i), raw_amount="127",
                    timestamp="2025-03-11T23:59:59Z", to_address=A))
        rows = list(csv.DictReader(io.StringIO(daily_csv(self.packet(day="2025-03-11")))))
        self.assertEqual(len(rows), 2)
        indexed = {row["asset_id"]: row for row in rows}
        self.assertEqual(indexed["native:ETH"]["raw_self"], "127")
        self.assertEqual(indexed["native:ETH"]["raw_net"], "2500000000000000000")
        self.assertEqual(indexed[TOKEN]["raw_net"], "127")

    def test_compare_scoped_asset_changes_and_watch_gaps(self):
        with self.store.db() as db:
            left, right = (1100001, 1100003), (1100004, 1100006)
            result = compare_windows(db, A, "synthetic", left, right, TOKEN)
            self.assertEqual(result["asset_changes"][0]["delta"], "-67250000")
            self.assertEqual(len(result["asset_changes"]), 1)
            self.assertEqual(result["before"]["packet_sha256"],
                             self.packet(start="1100001", end="1100003", asset=TOKEN)["sha256"])
            gap = compare_windows(db, A, "live", left, right)
            self.assertIsNone(gap["asset_changes"])
            self.assertIsNone(gap["peer_changes"])
            self.assertEqual(gap["before"]["gaps"], [list(left)])
            with self.assertRaises(ValueError):
                compare_windows(db, A, "synthetic", left, left)

    def test_compare_peer_filter_keeps_address_coverage(self):
        with self.store.db() as db:
            windows = ((1100001, 1100003), (1100004, 1100006))
            row = compare_windows(db, A, "synthetic", *windows, "native:ETH", peer=TREASURY)
            self.assertEqual(row["asset_changes"][0]["delta"], "-2375000000000000000")
            self.assertEqual(row["before"]["events"], 1)
            self.assertEqual(row["peer"], TREASURY)
            with self.assertRaises(ValueError):
                compare_windows(db, A, "synthetic", *windows, peer=A)
            gap = compare_windows(db, A, "live", *windows, peer=TREASURY, per_block=True)
            self.assertIsNone(gap["asset_changes"])
            self.assertEqual(gap["before"]["gaps"], [list(windows[0])])

    def test_per_block_rates_use_exact_inclusive_lengths(self):
        with self.store.db() as db:
            result = compare_windows(db, A, "synthetic", (1099985,1100004), (1100005,1100005),
                                     "native:ETH", per_block=True)
            self.assertEqual(result["before"]["blocks"], 20)
            change = result["asset_changes"][0]
            self.assertEqual(change["delta_per_block"], "37500000000000000")
            self.assertLess(int(change["delta"]), 0)
            thirds = compare_windows(db, A, "synthetic", (1100001,1100003), (1100007,1100007),
                                     "native:ETH", per_block=True)
            self.assertEqual(thirds["asset_changes"][0]["delta_per_block"], "-1750000000000000000/3")

    def test_compare_observed_peer_changes_per_asset(self):
        from store import VAULT
        with self.store.db() as db:
            report = compare_windows(db, A, "synthetic", [1100001, 1100003], [1100004, 1100006])
        changes = {(row["asset"], row["peer"]): row for row in report["peer_changes"]}
        self.assertEqual(changes[TOKEN, VAULT]["change"], "reversed")
        self.assertEqual(changes[TOKEN, TREASURY]["change"], "after only")
        self.assertIsNone(changes[TOKEN, TREASURY]["before_net"])
        self.assertEqual(changes["native:ETH", VAULT]["change"], "before only")
        self.assertNotIn(("native:ETH", TREASURY), changes)

    def test_drivers_include_offsetting_changes_and_same_direction(self):
        from store import VAULT
        with self.store.db() as db:
            result = compare_windows(db, A, "synthetic", (1100000,1100003), (1100004,1100007), drivers=True)
        native = [r for r in result["drivers"] if r["asset"] == "native:ETH"]
        self.assertEqual([(r["peer"],r["delta"]) for r in native],
                         [(TREASURY, "-2375000000000000000"), (VAULT, "750000000000000000")])
        for line in result["asset_changes"]:
            self.assertEqual(sum(int(r["delta"]) for r in result["drivers"] if r["asset"] == line["asset"]),
                             int(line["delta"]))

    def test_peer_shares_use_each_filtered_direction_and_keep_empty_windows_empty(self):
        windows = ((1100001,1100003), (1100004,1100006))
        with self.store.db() as db:
            result = compare_windows(db, A, "synthetic", *windows, TOKEN, concentration=True)
            shares = result["concentration"]
            self.assertEqual(shares["before"][0]["direction"], "in")
            self.assertEqual(shares["after"][0]["direction"], "out")
            self.assertEqual([p["share"] for p in shares["after"][0]["peers"]], ["48/77", "29/77"])
            scoped = compare_windows(db, A, "synthetic", *windows, TOKEN, peer=TREASURY, concentration=True)
            self.assertEqual(scoped["concentration"]["before"], [])
            self.assertEqual(scoped["concentration"]["after"][0]["peers"][0]["share"], "1")
            with self.assertRaisesRegex(ValueError, "synthetic"):
                compare_windows(db, A, "live", *windows, concentration=True)

    def test_omissions_reconcile_each_asset_and_group_all_matching_transaction_legs(self):
        from dossier import _concentration, _omit_transactions
        windows = ((1100001,1100003), (1100004,1100006))
        with self.store.db() as db:
            result = compare_windows(db, A, "synthetic", *windows, omit_transactions=True)
            self.assertEqual(len(result["omissions"]), 6)
            first = result["omissions"][0]["effects"][0]
            self.assertEqual((first["without"], first["reverses"]), ("875000000000000000", True))
            with self.assertRaisesRegex(ValueError, "synthetic"):
                compare_windows(db, A, "live", *windows, omit_transactions=True)
        def leg(key, asset, direction, value):
            return dict(tx_hash="combined", id=key, asset_id=asset, direction=direction,
                        raw_amount=str(value), peer=None)
        left = dict(events=[leg("a", "x", "in", 12), leg("b", "x", "out", 5),
                            leg("c", "x", "self", 100), leg("d", "y", "out", 0)])
        changes = [{"asset": "x", "delta": "-7"}, {"asset": "y", "delta": "0"}]
        [row] = _omit_transactions(left, dict(events=[]), changes)
        self.assertEqual(row["event_ids"], list("abcd"))
        self.assertEqual([(e["without"], e["reverses"]) for e in row["effects"]], [("0", False), ("0", False)])
        shares = _concentration(left)
        self.assertEqual([row["total"] for row in shares], ["12", "5", "0"])
        self.assertIsNone(shares[-1]["peers"][0]["share"])

    def test_peak_interval_uses_earliest_tie_with_sparse_and_empty_windows(self):
        with self.store.db() as db:
            windows = ((0,1100003), (1100004,2**53-1))
            peaks = compare_windows(db, A, "synthetic", *windows, peak_blocks=2)["peaks"]
            self.assertEqual([p["start"] for p in peaks], [1100001, 1100004])
            self.assertEqual(peaks[1]["event_ids"], ["fixture:eth:4", "fixture:eth:5"])
            subset = compare_windows(db, A, "synthetic", *windows, TOKEN, peer=TREASURY, peak_blocks=2)
            self.assertIsNone(subset["peaks"][0])
            self.assertEqual(subset["peaks"][1]["events"], 1)
            for width in (0, 1100005):
                with self.assertRaises(ValueError):
                    compare_windows(db, A, "synthetic", *windows, peak_blocks=width)
            with self.assertRaises(ValueError):
                compare_windows(db, A, "live", *windows, drivers=True)

    def test_volume_spans_use_whole_blocks_exact_thresholds_and_earliest_ties(self):
        from dossier import _volume_spans
        unit = 2**80 + 1
        events = [dict(asset_id="asset", direction=side, block_number=h, raw_amount=str(n * unit))
                  for side, h, n in [("in", 4, 1), ("in", 4, 2), ("in", 7, 3), ("self", 8, 0)]]
        incoming, self_row = _volume_spans({"events": events}, 50)
        self.assertEqual(incoming["span"], dict(start=4, end=4, blocks=1, share="1/2", raw=str(3 * unit)))
        self.assertIsNone(self_row["span"])
        self.assertEqual(_volume_spans({"events": events}, 51)[0]["span"]["blocks"], 4)
        self.assertEqual(_volume_spans({"events": []}, 100), [])

    def test_sweep_matches_every_fresh_split_and_keeps_the_last_block_on_the_right(self):
        with self.store.db() as db:
            report = compare_windows(db, A, "synthetic", (1100001, 1100003), (1100004, 1100006),
                                     split_sweep=True, volume_span=70)
            token = next(r for r in report["volume_spans"]["after"] if r["asset"] == TOKEN)
            self.assertEqual(token["span"]["blocks"], 3)
            for h in range(1100001, 1100006):
                split = compare_windows(db, A, "synthetic", (1100001, h), (h + 1, 1100006))
                for row, change in zip(report["split_sweep"], split["asset_changes"], strict=True):
                    values = [r["delta"] for r in row["ranges"] if r["first"] <= h <= r["last"]]
                    self.assertEqual(values, [change["delta"]])
            sparse = compare_windows(db, A, "synthetic", (0, 1100003), (1100004, 2**53-1), TOKEN,
                                     peer=TREASURY, split_sweep=True)
            self.assertEqual(sum(sparse["split_sweep"][0]["counts"].values()), 2**53-1)
            for args in (dict(volume_span=0), dict(volume_span=101), dict(split_sweep=True)):
                with self.assertRaises(ValueError):
                    compare_windows(db, A, "synthetic", (0, 1), (3, 4), **args)
            for args in (dict(volume_span=1), dict(split_sweep=True)):
                with self.assertRaises(ValueError):
                    compare_windows(db, A, "live", (0, 1), (2, 4), **args)

    def test_gross_preserves_offsetting_flows_and_keeps_self_separate(self):
        first = next(sample_events())
        big = str(2**80 + 7)
        with self.store.db() as db:
            for name, sender, target in [("i", TREASURY, A), ("o", A, TREASURY), ("s", A, A)]:
                self.store.insert_event(db, "synthetic", dict(first, id=name, block_number=8,
                                        from_address=sender, to_address=target, raw_amount=big))
        with self.store.db() as db:
            report = compare_windows(db, A, "synthetic", (7, 8), (9, 10), gross_flows=True)
            self.assertEqual(report["asset_changes"][0]["delta"], "0")
            row = report["gross_flows"][0]
            for key in ("raw_in", "raw_out", "raw_self"):
                self.assertEqual(row[key], {"before": big, "after": "0", "delta": "-" + big})
            narrow = compare_windows(db, A, "synthetic", (7, 8), (9, 10), peer=TREASURY,
                                     gross_flows=True, quiet_blocks=True)
            self.assertEqual(narrow["gross_flows"][0]["raw_self"]["before"], "0")
            self.assertEqual(narrow["quiet_blocks"]["before"]["total"], 1)

    def test_quiet_blocks_cover_edges_ties_empty_and_filtered_windows(self):
        with self.store.db() as db:
            report = compare_windows(db, A, "synthetic", (1099999, 1100003), (1100004, 1100009),
                                     gross_flows=True, quiet_blocks=True)
            self.assertEqual(report["quiet_blocks"]["before"]["longest"],
                             {"start": 1099999, "end": 1100000, "blocks": 2})
            self.assertEqual(report["quiet_blocks"]["after"]["total"], 3)
            self.assertEqual(len(report["gross_flows"]), 2)
            filtered = compare_windows(db, A, "synthetic", (1100003, 1100007), (1100008, 2**53-1),
                                       TOKEN, peer=TREASURY, quiet_blocks=True)
            self.assertEqual(filtered["quiet_blocks"]["before"]["longest"]["blocks"], 3)
            self.assertEqual(filtered["quiet_blocks"]["after"]["total"], 2**53 - 1100008)
            tie = compare_windows(db, A, "synthetic", (1100003, 1100005), (1100006, 1100006),
                                  TOKEN, peer=TREASURY, quiet_blocks=True)
            self.assertEqual(tie["quiet_blocks"]["before"]["longest"]["start"], 1100003)
            full = compare_windows(db, A, "synthetic", (1100001, 1100003), (1100004, 1100006),
                                   quiet_blocks=True)
            self.assertIsNone(full["quiet_blocks"]["before"]["longest"])
            for flag in ("quiet_blocks", "gross_flows"):
                with self.assertRaises(ValueError):
                    compare_windows(db, A, "live", (0, 1), (2, 3), **{flag: True})

    def test_shift_and_raw_filters_before_limit(self):
        start, stop = "2025-03-12T09:30:00Z", "2025-03-15T09:30:00Z"
        with patch("dossier.LIMIT", 3):
            window = self.packet(since=start, until=stop)
        self.assertEqual([e["block_number"] for e in window["events"]], [1100002, 1100003, 1100004])
        self.assertEqual(window["until"], stop)
        self.assertEqual(self.packet(since=start, day="2025-03-11")["events"], [])
        exact = "750000000000000000"
        packet = self.packet(asset="native:ETH", since=start, min_raw=exact, max_raw=exact)
        self.assertEqual([e["block_number"] for e in packet["events"]], [1100002])
        self.assertEqual(packet["assets"][0]["raw_net"], "-" + exact)
        self.assertEqual(self.packet(asset="native:ETH", min_raw=str(int(exact)+1))["events"][0]["block_number"], 1100001)
        page = render(packet)
        self.assertIn("min_raw=" + exact, page)
        self.assertIn("All times", page)
        self.assertIn("All amounts", page)
        self.assertEqual(packet.pop("sha256"), digest(packet))
        for options in [dict(since=start, until=start), dict(until="2025-02-30T00:00:00Z"),
                        dict(min_raw="1"), dict(asset=TOKEN, min_raw="10", max_raw="9"),
                        dict(asset=TOKEN, max_raw=str(2**256))]:
            with self.assertRaises(ValueError):
                self.packet(**options)

    def test_coverage(self):
        self.assertEqual(coverage([(1,6),(4,8),(11,12)],3,13),[[9,10],[13,13]])
        self.assertEqual(coverage([],0,0),[[0,0]])
        self.assertIsNone(self.packet()['unscanned_blocks'])
        self.assertEqual(self.packet(dataset="live",start="1",end="10")["unscanned_blocks"],[[1,10]])
    def test_csv_digest_and_bounds(self):
        p=self.packet()
        self.assertEqual(len(list(csv.DictReader(io.StringIO(event_csv(p))))),6)
        self.assertEqual(p.pop('sha256'),digest(p))
        for q in [{'dataset':['all']},{'end':['-1']},{'start':['3'],'end':['2']},{'foo':['x']},{'address':[A,A]}]:
            with self.assertRaises(ValueError): parse_scope(q)
    def test_never_partial(self):
        import unittest.mock
        with unittest.mock.patch('dossier.LIMIT',5), self.assertRaisesRegex(ValueError,"Narrow"):
            self.packet()
