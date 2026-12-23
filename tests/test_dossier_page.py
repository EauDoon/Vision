"""The readable dossier: exact scaling, scoped names, charts and form errors."""
from html.parser import HTMLParser
from pathlib import Path
import tempfile
import unittest

from dossier import build, parse_scope
from dossier_page import NAV, Names, brief, error_page, flow_figure, render, scale, shell
from store import DEMO_ADDRESS as A, TOKEN, TOKENS, TREASURY, VAULT, Store

USDC = "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48"
VOID = {"meta", "link", "input", "br", "path", "rect"}


class Balanced(HTMLParser):
    """Fail on an unclosed or crossed tag, and collect the element identifiers."""

    def __init__(self, page):
        super().__init__()
        self.stack, self.tags = [], []
        self.feed(page)
        if self.stack:
            raise AssertionError(f"Unclosed tags: {self.stack}")

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        if tag not in VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_endtag(self, tag):
        if self.stack.pop() != tag:
            raise AssertionError(f"Crossed tag: {tag}")


class DossierPage(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / "test.sqlite")

    def packet(self, **params):
        return build(self.store, *parse_scope({k: [v] for k, v in params.items()}))

    def event(self, raw, *, contract=None, asset="ETH", decimals=18, sender=TREASURY, receiver=A, n=1):
        return dict(id=f"live:{n}", tx_hash="0x" + f"{n:064x}", block_number=n, block_hash="0x" + "ab" * 32,
                    timestamp=f"2026-01-{n:02d}T00:00:00Z", kind="erc20_transfer", from_address=sender,
                    to_address=receiver, asset=asset, raw_amount=str(raw), decimals=decimals, contract=contract,
                    asset_id=contract or "native:ETH", direction="in" if receiver == A else "out",
                    peer=sender if receiver == A else receiver, dataset="live", log_index=0)

    def live(self, events):
        """A live packet shape around chosen events. No provider is contacted."""
        base = self.packet(address=A, dataset="live")
        flows = {}
        for event in events:
            row = flows.setdefault(event["asset_id"], {"asset": event["asset_id"], "events": 0, "in": 0, "out": 0})
            row["events"] += 1
            row[event["direction"]] += int(event["raw_amount"])
        assets = [dict(asset=r["asset"], events=r["events"], raw_in=str(r["in"]), raw_out=str(r["out"]), raw_self="0",
                       raw_net=str(r["in"] - r["out"])) for r in flows.values()]
        return {**base, "events": events, "assets": assets, "transactions": {e["tx_hash"]: [e["id"]] for e in events},
                "peers": {e["peer"]: 1 for e in events}}

    def test_scaling_is_exact_at_any_size(self):
        for raw, decimals, text in ((0, 18, "0"), (1, 18, "0.000000000000000001"), (1234567, 6, "1.234567"),
                                    (-12_000_000, 6, "(12)"), (2**256 - 1, 0, f"{2**256 - 1:,}"),
                                    (10**30 + 1, 18, "1,000,000,000,000.000000000000000001")):
            with self.subTest(raw=raw):
                self.assertEqual(scale(raw, decimals), text)

    def test_a_shortened_chart_label_says_that_it_is_shortened(self):
        names = Names((), "live")
        self.assertEqual(brief(1234567890000000000, "native:ETH", names), "≈ 1.2345 ETH")
        self.assertEqual(brief(-1234567890000000000, "native:ETH", names), "≈ (1.2345) ETH")
        self.assertEqual(brief(1500000000000000000, "native:ETH", names), "1.5 ETH")

    def test_chart_labels_fit_beside_the_chart(self):
        unknown = "0x" + "ee" * 20
        for asset, raw in ((unknown, 1234567890123456789012345), (unknown, -(2**256 - 1)), ("native:ETH", 2**256 - 1),
                           ("native:ETH", 123456789012 * 10**18 + 1)):
            text = brief(raw, asset, Names((), "live"))
            with self.subTest(text=text):
                self.assertLessEqual(len(text), 28)
                self.assertTrue(text.startswith("≈ "))
        self.assertEqual(brief(1234567890123456789012345, unknown, Names((), "live")), "≈ 1.234e24 raw units")
        self.assertEqual(brief(2_500_000, unknown, Names((), "live")), "2,500,000 raw units")

    def test_identical_legs_of_one_transaction_stay_distinct(self):
        tx = "0x" + "77" * 32
        events = [{**self.event(5, contract=USDC, asset=USDC, decimals=None), "id": f"eth:log:{n}", "log_index": n, "tx_hash": tx}
                  for n in (1, 2)]
        page = render({**self.live(events), "tx": tx}, self.store.directory())
        self.assertIn("eth:log:1", page)
        self.assertIn("eth:log:2", page)

    def test_reference_decimals_apply_to_the_exact_live_contract_only(self):
        directory = self.store.directory()
        lookalike = "0x" + "a0" * 20
        page = render(self.live([self.event(2_500_000, contract=USDC, asset=USDC, decimals=None),
                                 self.event(2_500_000, contract=lookalike, asset=lookalike, decimals=None, n=2)]), directory)
        self.assertIn("2.5 USDC", page)
        self.assertIn("6 decimals, from the label directory", page)
        self.assertIn("2,500,000 raw units", page)
        self.assertIn("Decimals unverified", page)

    def test_fictional_names_never_describe_live_addresses(self):
        directory = self.store.directory()
        self.assertIn("Sample treasury", render(self.packet(), directory))
        page = render(self.live([self.event(10**18)]), directory)
        self.assertNotIn("Sample treasury", page)
        self.assertNotIn("Atlas sample wallet", page)
        self.assertIn("Unlabeled address", page)

    def test_page_is_well_formed_and_obeys_the_content_policy(self):
        directory = self.store.directory()
        pages = [render(self.packet(), directory), render(self.packet(asset="native", start="1100001", end="1100004"), directory),
                 render(self.packet(address=TREASURY, dataset="live"), directory), error_page("Problem.", {"address": '"><script>'})]
        for page in pages:
            with self.subTest(size=len(page)):
                tags = Balanced(page).tags
                self.assertFalse([t for t, attrs in tags if t == "script" or "style" in attrs])
                self.assertNotRegex(page, "[\u2013\u2014]")

    def test_only_active_filters_get_a_clear_link(self):
        page = render(self.packet(asset="NATIVE", start="1100001"))
        for label, shown in (("All assets", True), ("All blocks", True), ("All days", False), ("All counterparties", False)):
            self.assertEqual(f">{label}</a>" in page, shown, label)

    def test_no_match_explains_the_next_step(self):
        live = render(self.packet(dataset="live"))
        self.assertIn("No indexed transfers match this scope", live)
        self.assertIn("Import a window", live)
        self.assertNotIn("<svg viewBox=\"0 0 640", live)
        self.assertIn("Clear a filter", render(self.packet(day="2020-01-01")))

    def test_ribbons_share_one_scale_and_group_the_tail(self):
        peers = {"0x" + f"{n:040x}": {"in": 100, "out": 0} for n in range(1, 9)}
        figure = flow_figure("native:ETH", peers, Names((), "live"))
        self.assertIn("3 more", figure)
        widths = [float(a["stroke-width"]) for t, a in Balanced(figure).tags if t == "path"]
        self.assertEqual(len(widths), 6)
        self.assertAlmostEqual(widths[-1] / widths[0], 3, places=1)
        self.assertEqual(flow_figure("native:ETH", {VAULT: {"in": 0, "out": 0}}, Names((), "live")), "")

    def test_asset_aliases_match_the_explorer(self):
        for alias in ("native", "ETH", "native:eth", "Native:ETH"):
            self.assertEqual(parse_scope({"asset": [alias]})[5], "native:ETH")
        with self.assertRaises(ValueError):
            parse_scope({"asset": ["UNIT"]})
        self.assertEqual(self.packet(asset=TOKEN)["asset"], TOKEN)

    def test_error_page_keeps_the_entered_values_as_text(self):
        page = error_page("Check <this>.", {"address": "0xabc", "peer": '"x"', "dataset": "live"})
        self.assertIn('value="0xabc"', page)
        self.assertIn("&quot;x&quot;", page)
        self.assertIn("Check &lt;this&gt;.", page)
        self.assertIn('<option value="live" selected>', page)
        self.assertIn("<details open>", page)

    def test_reference_tokens_are_exact_addresses(self):
        for address, (symbol, decimals, _) in TOKENS.items():
            self.assertRegex(address, r"\A0x[0-9a-f]{40}\Z")
            self.assertTrue(symbol and 0 <= decimals <= 36)

    def test_every_page_carries_the_same_navigation(self):
        def links(page):
            tags = Balanced(page).tags
            return [(a["href"], a.get("data-view")) for t, a in tags if t == "a" and "nav-item" in a.get("class", "")]

        root = Path(__file__).resolve().parents[1] / "static"
        expected = [(href, view) for _, items in NAV for href, _, view in items]
        self.assertEqual(links(shell("Any", "")), expected)
        self.assertEqual(links((root / "watch.html").read_text(encoding="utf-8")), expected)
        # The explorer switches its own views by hash, which keeps the search and any draft.
        local = [(href.removeprefix("/") if view else href, view) for href, view in expected]
        self.assertEqual(links((root / "index.html").read_text(encoding="utf-8")), local)


if __name__ == "__main__":
    unittest.main()
