import unittest
from benchmark.retrieval import candidate_diagnostics


class CandidateRecallTest(unittest.TestCase):
    def test_rank_and_verified_run_are_distinct_and_paired(self):
        cases = [
            {'id': 'a', 'expected_class': 'equivalent', 'expected_designs': ['a']},
            {'id': 'b', 'expected_class': 'exact', 'expected_designs': ['b']},
            {'id': 'c', 'expected_class': 'new', 'expected_designs': []},
        ]
        results = [
            {'pass': False, 'first_response': {'match_class': 'related', 'candidates': [
                {'profile_id': 'other', 'run_id': 'run-a', 'evidence_status': 'verified'},
                {'profile_id': 'profile-a', 'run_id': 'run-a', 'evidence_status': 'unindexed'},
                {'profile_id': 'profile-a', 'run_id': 'run-a', 'evidence_status': 'verified'}]}},
            {'pass': False, 'first_response': {'match_class': 'new', 'candidates': []}},
            {'pass': True, 'first_response': {'match_class': 'new', 'candidates': []}},
        ]
        report = candidate_diagnostics(cases, results, {'a': 'profile-a', 'b': 'profile-b'},
                                       {'a': 'run-a', 'b': 'run-b'})
        self.assertEqual(report['duplicate_total'], 2)
        self.assertEqual(report['recall_counts']['profile'], {'1': 0, '3': 1, '5': 1, '10': 1})
        self.assertEqual(report['recall_counts']['verified_run']['3'], 1)
        self.assertEqual(report['missed_duplicates'][0]['profile_rank'], 2)
        self.assertEqual(report['missed_duplicates'][0]['verified_run_rank'], 3)
        self.assertIsNone(report['missed_duplicates'][1]['profile_rank'])

    def test_error_response_is_a_miss(self):
        report = candidate_diagnostics([{'id': 'e', 'expected_class': 'exact', 'expected_designs': ['a']}],
                                       [{'pass': False, 'first_response': None}], {'a': 'p'}, {'a': 'r'})
        self.assertEqual(report['recall_counts']['profile']['10'], 0)
        self.assertIsNone(report['missed_duplicates'][0]['actual_class'])


if __name__ == '__main__':
    unittest.main()
