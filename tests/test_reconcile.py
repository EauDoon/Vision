import copy
import unittest
from reconcile import demo_case, reconcile


class ReconciliationTests(unittest.TestCase):
    def test_fifo_and_period(self):
        result = reconcile(demo_case())
        self.assertEqual(result['status'], 'illustrative', result['issues'])
        self.assertEqual(result['totals'], {'realized_gains': '2250', 'income': '180'})
        self.assertEqual(result['differences'], {'realized_gains': '250', 'income': '80'})
        self.assertEqual(result['disposals'][0]['basis'], '2750')
        self.assertEqual([m['quantity'] for m in result['disposals'][0]['matches']], ['2', '0.5'])
        self.assertTrue(result['human_review_required'])
        self.assertIsNone(result['pack']['jurisdiction'])

    def test_hash_stability_and_mutation(self):
        case = demo_case()
        self.assertEqual(reconcile(case)['evidence_hash'], reconcile(copy.deepcopy(case))['evidence_hash'])
        changed = copy.deepcopy(case)
        changed['events'][0]['price_source'] += '-corrected'
        self.assertNotEqual(reconcile(case)['evidence_hash'], reconcile(changed)['evidence_hash'])
        self.assertEqual(case, demo_case())

    def test_negative_difference(self):
        case = demo_case()
        case['declared']['realized_gains'] = '3000'
        self.assertEqual(reconcile(case)['differences']['realized_gains'], '-750')

    def test_missing_basis_is_all_or_nothing(self):
        case = demo_case()
        case['events'][2]['quantity'] = '4'
        result = reconcile(case)
        self.assertEqual(result['status'], 'blocked')
        self.assertIsNone(result['totals'])
        self.assertEqual(result['disposals'], [])
        self.assertIsNone(result['evidence_hash'])

    def test_invalid_inputs_block(self):
        mutations = [lambda c: c['events'][0].pop('unit_price'), lambda c: c['events'][0].update(unit_price='NaN'), lambda c: c['events'][0].update(unit_price=0.1), lambda c: c['events'][0].update(quantity='-2'), lambda c: c['events'][0].update(price_source=''), lambda c: c['events'].append(copy.deepcopy(c['events'][0])), lambda c: c['events'][1].update(source_ref=c['events'][0]['source_ref']), lambda c: c['events'][0].update(kind='transfer'), lambda c: c.update(currency='EUR'), lambda c: c.update(as_of='2026-06-01T00:00:00Z'), lambda c: c['events'][0].update(timestamp='2027-02-01T00:00:00Z'), lambda c: c['events'][0].update(timestamp='2026-01-01T00:00:00'), lambda c: c['declared'].update(income='-1')]
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                case = demo_case()
                mutation(case)
                result = reconcile(case)
                self.assertEqual(result['status'], 'blocked')
                self.assertIsNone(result['totals'])

    def test_decimal_exactness(self):
        case = demo_case()
        case['events'] = case['events'][:1] + [case['events'][2]]
        case['events'][0].update(quantity='0.3', unit_price='0.1')
        case['events'][1].update(quantity='0.3', unit_price='0.2')
        self.assertEqual(reconcile(case)['totals']['realized_gains'], '0.03')

    def test_income_lot_can_be_disposed(self):
        case = demo_case()
        case['events'] = [case['events'][3]]
        sale = dict(case['events'][0], id='sale', source_ref='synthetic://sale', timestamp='2026-05-01T00:00:00Z', kind='disposal', unit_price='2000')
        case['events'].append(sale)
        result = reconcile(case)
        self.assertEqual(result['totals'], {'realized_gains': '20', 'income': '180'})

    def test_pre_period_disposal_consumes_basis_without_current_gain(self):
        case = demo_case()
        case['events'][2]['timestamp'] = '2025-12-02T00:00:00Z'
        case['events'][2]['quantity'] = '1'
        self.assertEqual(reconcile(case)['totals']['realized_gains'], '0')

    def test_no_events(self):
        case = demo_case()
        case['events'] = []
        self.assertEqual(reconcile(case)['totals'], {'realized_gains': '0', 'income': '0'})

    def test_loss_is_not_clamped(self):
        case = demo_case()
        case['events'][2]['unit_price'] = '500'
        self.assertEqual(reconcile(case)['totals']['realized_gains'], '-1500')

    def test_malformed_case(self):
        for case in [None, [], {}, {'case_id': 'x', 'currency':'USD'}]:
            self.assertEqual(reconcile(case)['status'], 'blocked')


if __name__ == '__main__':
    unittest.main()


class DemoReportTests(unittest.TestCase):
    def test_lot_rows_include_exhausted_and_untouched_sources(self):
        from reconcile import demo_lots
        rows = demo_lots()
        self.assertEqual([r["acquisition_id"] for r in rows], ["opening-1", "buy-2", "reward-4"])
        self.assertEqual([r["used_basis"] for r in rows], ["2000", "750", "0"])
        self.assertEqual([r["remaining_basis"] for r in rows], ["0", "750", "180"])
        self.assertEqual([r["remaining_quantity"] for r in rows], ["0", "0.5", "0.1"])
        self.assertTrue(all(row["source_ref"].endswith(row["acquisition_id"]) for row in rows))

    def test_scenario_fields_stay_independent(self):
        from reconcile import demo_scenarios
        rows = demo_scenarios([("Gain", "2250", "181"), ("Income", "2249", "180"),
                               ("Offset", "2251", "179")])["scenarios"]
        self.assertEqual([r["matches"] for r in rows], [
            {"realized_gains": True, "income": False}, {"realized_gains": False, "income": True},
            {"realized_gains": False, "income": False}])
        self.assertEqual(rows[2]["differences"], {"realized_gains": "-1", "income": "1"})
        for bad in [("A", "0", "0"), ("B", "0", "-1"), ("B", "1e2", "0")]:
            with self.assertRaises(ValueError):
                demo_scenarios([("a", "1", "0"), bad])
        with self.assertRaises(ValueError):
            demo_scenarios([(str(i), "0", "0") for i in range(33)])

    def test_distinct_price_sources_and_remaining_basis(self):
        from reconcile import demo_prices
        doc = demo_prices([("buy-2", "1600"), ("reward-4", "2000")])
        revised = doc["revised"]
        self.assertEqual(doc["original"]["inventory"]["basis"], "930")
        self.assertEqual(revised["inventory"]["basis"], "1000")
        self.assertEqual(revised["totals"], dict(realized_gains="2200", income="200"))
        sale = revised["disposals"][0]
        self.assertEqual(sale["basis"], "2800")
        self.assertEqual(sale["matches"][1]["price_source"], "hypothetical://price/buy-2")
        self.assertEqual(reconcile(demo_case())["disposals"][0]["basis"], "2750")
        for edits in [[("unknown", "0")], [("buy-2", "1"), ("buy-2", "2")], [("buy-2", "-1")]]:
            with self.assertRaises(ValueError):
                demo_prices(edits)

    def test_monthly_carries_opening_inventory_and_reconciles_to_annual_totals(self):
        from decimal import Decimal
        from reconcile import demo_monthly
        months = demo_monthly()["months"]
        self.assertEqual(len(months), 12)
        self.assertEqual(months[0]["opening"], {"quantity": "2", "basis": "2000"})
        self.assertEqual(months[1]["added"], {"quantity": "1", "basis": "1500"})
        self.assertEqual(months[2]["removed"], {"quantity": "2.5", "basis": "2750"})
        self.assertEqual(months[3]["added"], {"quantity": "0.1", "basis": "180"})
        self.assertEqual(months[-1]["closing"], {"quantity": "0.6", "basis": "930"})
        for previous, current in zip(months, months[1:]):
            self.assertEqual(previous["closing"], current["opening"])
        for field, total in reconcile(demo_case())["totals"].items():
            self.assertEqual(sum(Decimal(m["totals"][field]) for m in months), Decimal(total))

    def test_price_attribution_keeps_cancelling_changes_and_fractional_basis(self):
        from reconcile import demo_prices
        edits = [("buy-2", "1600"), ("sell-3", "2020"), ("reward-4", "2000")]
        baseline = demo_prices(edits)
        report = demo_prices(edits, attribute=True)
        attribution = report.pop("attribution")
        self.assertEqual(report, baseline)
        self.assertEqual([r["delta"]["realized_gains"] for r in attribution["individual"]], ["-50", "50", "0"])
        self.assertEqual(attribution["combined"], {"realized_gains": "0", "income": "20", "closing_basis": "70"})
        self.assertEqual(demo_prices(edits[::-1], attribute=True)["attribution"]["combined"], attribution["combined"])
        tiny = demo_prices([("buy-2", "1500.000000000000000001")], attribute=True)
        self.assertEqual(tiny["attribution"]["combined"]["closing_basis"], "0.0000000000000000005")

    def test_period_opening_consumes_prior_sales(self):
        from reconcile import demo_period
        first = demo_period("2026-01-01", "2026-03-31")
        second = demo_period("2026-04-01", "2026-04-01")
        self.assertEqual(first["opening"]["basis"], "2000")
        self.assertEqual(first["closing"]["basis"], "750")
        self.assertEqual(first["closing"], second["opening"])
        self.assertEqual(second["closing"]["basis"], "930")
        self.assertEqual(first["totals"], {"realized_gains": "2250", "income": "0"})
        self.assertEqual(second["totals"], {"realized_gains": "0", "income": "180"})
        self.assertNotIn("differences", second)
        for start in ("2025-12-31", "2026-03-02", "2026-02-30"):
            with self.assertRaises(ValueError):
                demo_period(start, "2026-03-01")

    def test_hypothetical_sale_respects_event_order_and_fifo_exhaustion(self):
        from reconcile import demo_sale
        when = "2026-05-01T00:00:00Z"
        report = demo_sale(when, "0.55", "2200")
        sale = report["sale"]
        self.assertEqual([m["quantity"] for m in sale["matches"]], ["0.5", "0.05"])
        self.assertEqual((sale["proceeds"], sale["basis"], sale["gain"]), ("1210", "840", "370"))
        self.assertEqual(report["totals"]["realized_gains"], "2620")
        self.assertEqual(report["closing"]["basis"], "90")
        self.assertEqual(demo_sale("2026-04-01T12:00:00Z", "0.6", "0")["closing"]["lots"], [])
        for args in [("2026-04-01T11:59:59Z", "0.55", "2"), (when, "0.600000000000000001", "1"),
                     (when, "0", "1"), (when, "0.1", "-1"), ("2025-12-31T23:59:59Z", "1", "1")]:
            with self.assertRaises(ValueError):
                demo_sale(*args)

    def test_omitted_evidence_exposes_shortfalls_without_partial_totals(self):
        from reconcile import demo_omissions
        for dropped, missing in [(["buy-2"], "0.5"), (["opening-1"], "1.5"), (["opening-1", "buy-2"], "2.5")]:
            result = demo_omissions(dropped)
            self.assertEqual(result["shortfall"]["event_id"], "sell-3")
            self.assertEqual(result["shortfall"]["missing"], missing)
            self.assertIsNone(result["totals"])
            self.assertIsNone(result["closing"])
        valid = demo_omissions(["reward-4"])
        self.assertEqual(valid["totals"], {"realized_gains": "2250", "income": "0"})
        self.assertEqual(valid["closing"]["basis"], "750")
        for bad in ([], ["unknown"], ["buy-2", "buy-2"]):
            with self.assertRaises(ValueError):
                demo_omissions(bad)
