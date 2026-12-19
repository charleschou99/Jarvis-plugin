import unittest

from behavior_tests.test_retrieval import _idea, _search_pool


class EvidenceScopeTests(unittest.TestCase):
    question = 'Do Japanese bonds react to rate decisions?'

    def run_row(self, name, partition, **overrides):
        design = {'dataset_id': 'bonds', 'version': 'v3', 'sha256': 'panel-hash',
                  'partition': partition, 'partition_id': name + '-split',
                  'training_through': '2023-02-01'}
        design.update(overrides.pop('design', {}))
        return _idea('bonds', self.question, run_id=name, profile_sha256='revision-hash',
                     design=design, **overrides)

    def setUp(self):
        self.training = self.run_row('train', 'training')
        self.holdout = self.run_row('test', 'holdout')
        self.rows = [self.training, self.holdout]

    def run_ids(self, result):
        scope = result['candidates'][0]['evidence_scope']
        return {row['run_id'] for row in scope['verified_runs']}

    def test_default_and_explicit_partition_selection(self):
        for design, expected in (({}, {'train', 'test'}), ({'partition': 'training'}, {'train'}),
                                 ({'partition_id': 'test-split'}, {'test'})):
            with self.subTest(design=design):
                result = _search_pool(self.question, self.rows, design=design)
                self.assertEqual(self.run_ids(result), expected)
        other = self.run_row('other', 'training', design={'coverage': {'start': '2021-02-01'}})
        result = _search_pool(self.question, self.rows + [other],
                              design={'coverage': {'start': '2021-02-01'}})
        self.assertEqual(self.run_ids(result), {'other'})

    def test_incompatible_siblings_stay_visible_but_outside_verified_scope(self):
        for change in ({'design': {'sha256': 'changed'}}, {'design': {'dataset_id': 'alternate'}},
                       {'design': {'training_through': '2024-01-01'}}, {'revision': 0},
                       {'study_status': 'failed'}, {'evidence_status': 'unindexed'}, {'result': None}):
            with self.subTest(change=change):
                extra = self.run_row('z', 'training', **change)
                result = _search_pool(self.question, self.rows + [extra])
                self.assertEqual(self.run_ids(result), {'train', 'test'})
                self.assertIn('z', {row['run_id'] for row in result['candidates'][0]['sibling_runs']})

    def test_joint_request_needs_both_verified_partitions(self):
        query = self.question + ' Both training and holdout.'
        complete = _search_pool(query, self.rows, reproduce=True)
        self.assertEqual(complete['match_class'], 'reproduction')
        self.assertEqual(complete['differences'], [])
        self.assertEqual(self.run_ids(complete), {'train', 'test'})
        missing = _search_pool(query, [self.training], reproduce=True)
        self.assertEqual(missing['match_class'], 'related')
        self.assertEqual(missing['candidates'][0]['evidence_scope']['missing_partitions'], ['holdout'])
        self.assertIn('partition', missing['differences'])

    def test_reproduction_intent_never_erases_conflicts_or_unknown_modifiers(self):
        for suffix in ('training instead of holdout', 'training and holdout excluding banks',
                       'training and holdout resampled'):
            with self.subTest(suffix=suffix):
                result = _search_pool(self.question + ' ' + suffix, self.rows, reproduce=True)
                self.assertEqual(result['match_class'], 'related')
                self.assertTrue(result['reproduction_requested'])
                self.assertIn('No reproduction has been executed', result['next_step'])
        disagree = self.run_row('other', 'holdout', result={'mean': -1})
        result = _search_pool(self.question, self.rows + [disagree], reproduce=True)
        self.assertIn('conflicting runs', result['next_step'])
        self.assertIn('reproduction request', result['next_step'])
        self.assertEqual(self.run_ids(result), {'train', 'test', 'other'})
