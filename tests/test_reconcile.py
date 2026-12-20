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
