import unittest

from kit import retrieval
from behavior_tests.test_retrieval import _idea, _search_pool


class TypedDesignComparisonTests(unittest.TestCase):
    question = 'Do US equity overnight gaps fill by the next close?'

    def compare(self, saved, request):
        row = _idea('gap', self.question, design=saved)
        return retrieval._compare(self.question, request, row)[1]

    def test_changed_typed_dimensions_are_reported(self):
        cases = {
            'universe': ('US equities', 'European equities'),
            'population': ('large cap stocks', 'small cap stocks'),
            'event_definition': ('overnight gap', 'earnings announcement'),
            'window': ('20 trading days', '30 trading days'),
            'metric': ('return', 'volatility'),
            'unit': ('percent', 'basis points'),
            'benchmark': ({'kind': 'matched_control', 'name': 'peers'}, {'kind': 'zero'}),
            'analysis_method': ({'kind': 'regression'}, {'kind': 'bootstrap'}),
            'round_trip_cost': (5, 10),
            'dataset_id': ('panel-A', 'panel-B'),
            'partition': ('training', 'holdout'),
            'hypothesis': ('returns increase', 'returns decrease'),
        }
        for field, (old, new) in cases.items():
            with self.subTest(field=field):
                self.assertIn(field, self.compare({field: old}, {field: new}))

    def test_partial_nested_values_match_and_changed_components_do_not(self):
        for field, saved, partial, changed in [
            ('benchmark', {'kind': 'matched_control', 'name': 'peers', 'column': 'sector'},
             {'kind': 'matched_control', 'name': 'peers'}, {'kind': 'matched_control', 'name': 'rivals'}),
            ('analysis_method', {'kind': 'regression', 'estimator': 'OLS', 'lags': 5},
             {'kind': 'regression', 'estimator': 'OLS'}, {'kind': 'regression', 'estimator': 'IV'}),
        ]:
            with self.subTest(field=field):
                self.assertNotIn(field, self.compare({field: saved}, {field: partial}))
                self.assertIn(field, self.compare({field: saved}, {field: changed}))

    def test_cost_sign_and_timing_are_material(self):
        self.assertIn('round_trip_cost', self.compare({'round_trip_cost': -5}, {'round_trip_cost': 5}))
        self.assertIn('round_trip_cost', self.compare({'round_trip_cost': 'pre-cost'}, {'round_trip_cost': 'post-cost'}))

    def test_control_changes_are_material(self):
        saved = _idea('gap', self.question + ' versus matched controls')
        result = _search_pool(self.question + ' versus zero control', [saved])
        self.assertNotIn(result['match_class'], ('exact', 'equivalent'))
        self.assertIn('benchmark', result['differences'])

    def test_title_cannot_override_actual_training_partition(self):
        saved = _idea('gap', self.question + ' Holdout study', design={'partition': 'training'})
        result = _search_pool(self.question, [saved], design={'partition': 'holdout'})
        self.assertIn('partition', result['differences'])
        self.assertNotIn(result['match_class'], ('exact', 'equivalent'))

    def test_explicit_direction_and_open_versus_close(self):
        for saved, requested in [
            ('Do US equity overnight gaps increase returns?', 'Do US equity overnight gaps decrease returns?'),
            ('Do US equity overnight gaps fill at the open?', 'Do US equity overnight gaps fill at the close?'),
        ]:
            with self.subTest(requested=requested):
                result = _search_pool(requested, [_idea('gap', saved)])
                self.assertNotIn(result['match_class'], ('exact', 'equivalent'))

    def test_cross_domain_equivalent_phrases(self):
        for saved, requested in [
            ('Does rainfall affect reservoir levels?', 'Do rainfall events affect reservoir levels?'),
            ('Does humidity affect battery capacity?', 'Does humidity affect battery capacity?'),
        ]:
            with self.subTest(saved=saved):
                result = _search_pool(requested, [_idea('study', saved)])
                self.assertIn(result['match_class'], ('exact', 'equivalent'))

    def test_verified_sibling_leads_unavailable_without_false_conflict(self):
        good = _idea('gap', self.question, design={'partition': 'training'}, run_id='verified')
        missing = _idea('gap', self.question, design={'partition': 'training'}, run_id='unavailable',
                        evidence_status='unavailable', result=None, conclusion=None)
        for rows in ([missing, good], [good, missing]):
            with self.subTest(first=rows[0]['run_id']):
                candidate = _search_pool(self.question, rows)['candidates'][0]
                self.assertEqual(candidate['run_id'], 'verified')
                self.assertFalse(candidate['result_conflict'])

    def test_unstated_adjustment_or_exit_requires_confirmation(self):
        saved = _idea('rating', 'Do analyst upgrades change next-close returns versus matched peers?',
                      design={'benchmark': {'kind': 'matched_control'}, 'window': 'next close'})
        for query, field in [
            ('Do analyst upgrades change excess returns?', 'benchmark'),
            ('Do analyst upgrades change one-session returns versus matched peers?', 'window'),
        ]:
            with self.subTest(query=query):
                result = _search_pool(query, [saved])
                self.assertIn(field, result['candidates'][0]['confirm_before_reuse'])
                self.assertIn(field, result['next_step'])

    def test_requested_nested_ids_and_coverage_must_match(self):
        saved = {'dataset_id': 'panel-A', 'partition_id': 'partition-X',
                 'coverage': {'start': '2021-02-01', 'end': '2024-01-01'},
                 'analysis_method': {'module': 'paired', 'implementation_sha256': 'abc'},
                 'benchmark': {'kind': 'matched_control', 'column': 'peer_A'}}
        for key, changed in [('partition_id', 'partition-x'), ('dataset_id', 'panel-a'),
                             ('coverage', {'end': '2024-01-02'}),
                             ('analysis_method', {'implementation_sha256': 'ABC'}),
                             ('benchmark', {'column': 'peer_B'})]:
            with self.subTest(field=key):
                self.assertIn(key, self.compare(saved, {key: changed}))
        self.assertEqual([], self.compare(saved, {'coverage': {'start': '2021-02-01'}}))

    def test_directional_hypothesis_and_numeric_boundaries_survive_normalization(self):
        for saved, requested, field, design in [
            ('Do gaps revert over 20 trading days?', 'Do gaps revert over 30 trading days?', 'window', {}),
            ('Do gaps revert with 5 bps costs?', 'Do gaps revert with -5 bps costs?', 'round_trip_cost', {}),
            ('Do gaps revert?', 'Do gaps persist?', 'hypothesis', {'hypothesis': 'Gaps revert.'}),
            ('Do overnight gaps revert?', 'Do open versus close gaps revert?', 'event_definition', {}),
        ]:
            with self.subTest(requested=requested):
                result = _search_pool(requested, [_idea('gap', saved, design=design)])
                self.assertEqual(result['match_class'], 'related')
                self.assertIn(field, result['differences'])
        self.assertEqual([], self.compare({'round_trip_cost': '0.30'}, {'round_trip_cost': '0.3'}))


if __name__ == '__main__':
    unittest.main()
