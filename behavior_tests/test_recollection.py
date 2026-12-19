import unittest
from unittest.mock import patch

from kit import retrieval


class RecollectionMetamorphicTests(unittest.TestCase):
    def setUp(self):
        self.question = 'Does shade reduce soil temperature in urban gardens?'
        self.entry = {
            'profile_id': 'garden', 'revision': 1, 'run_id': 'garden-run',
            'question': self.question,
            'design': {'population': 'urban gardens', 'window': 'summer', 'dataset_id': 'garden-v1'},
            'conclusion': 'inconclusive', 'limitations': [], 'revisit': None,
            'evidence_sha256': 'garden-evidence', 'study_status': 'ok', 'differences': [],
        }
        self.coverage = {'unavailable_findings': 0, 'unreadable_revisions': []}

    def search(self, query, design=None):
        with patch.object(retrieval, '_collect', return_value=([self.entry], self.coverage)):
            return retrieval.search('unused', query=query, design=design)

    def test_natural_recall_wrappers_preserve_the_saved_question(self):
        for query in (self.question, 'Have we studied this before: ' + self.question,
                      'Please remind me what we found about this: ' + self.question):
            with self.subTest(query=query):
                result = self.search(query)
                self.assertIn(result['match_class'], ('exact', 'equivalent'))
                self.assertEqual(result['candidates'][0]['run_id'], 'garden-run')

    def test_explicit_scope_and_data_changes_cannot_be_exact(self):
        for changed in ({'population': 'rural gardens'}, {'window': 'winter'},
                        {'dataset_id': 'garden-v2'}):
            with self.subTest(changed=changed):
                result = self.search(self.question, changed)
                self.assertNotIn(result['match_class'], ('exact', 'equivalent'))
                self.assertIn(next(iter(changed)), result['candidates'][0]['differences'])

    def test_unknown_modifier_does_not_silently_become_equivalent(self):
        result = self.search('Does shade reduce soil temperature in urban gardens with reflective mulch?')
        self.assertNotIn(result['match_class'], ('exact', 'equivalent'))
        self.assertTrue(result['candidates'])

    def test_wrapper_does_not_hide_extra_restriction(self):
        query = 'Have we studied this before: ' + self.question + ' Only consider rooftop gardens.'
        result = self.search(query)
        self.assertNotIn(result['match_class'], ('exact', 'equivalent'))
        self.assertTrue(result['candidates'])

    def test_embedded_action_is_part_of_the_event(self):
        self.entry['question'] = 'How do seedlings grow when we study soil?'
        result = self.search('How do seedlings grow when we test soil?')
        self.assertNotIn(result['match_class'], ('exact', 'equivalent'))
        self.assertIn('event_definition', result['differences'])

    def test_omitting_a_saved_restriction_is_not_equivalence(self):
        self.entry['question'] = 'Does compost increase tomato yield without irrigation?'
        result = self.search('Does compost increase tomato yield?')
        self.assertNotIn(result['match_class'], ('exact', 'equivalent'))
        self.assertTrue(result['candidates'])

    def test_comparator_wording_transfers_across_markets_without_erasing_costs(self):
        for event in ('Japanese bond reactions to rate decisions', 'UK stock reactions to buybacks',
                      'Canadian energy stock reactions to dividends'):
            self.entry.update(question=event + ' versus zero benchmark', design={})
            for phrase, field in (
                ('against no change', None),
                ('compared with zero', None),
                ('in the study that used zero, not matched peers', None),
                ('in the study that used matched peers, not zero', 'benchmark'),
                ('using zero fees', 'round_trip_cost'),
                ('using zero slippage', 'round_trip_cost'),
            ):
                with self.subTest(event=event, phrase=phrase):
                    result = self.search(f'Recall {event} {phrase}.')
                    if field:
                        self.assertEqual(result['match_class'], 'related')
                        self.assertIn(field, result['differences'])
                    else:
                        self.assertEqual(result['match_class'], 'equivalent')

    def test_verbatim_titles_have_priority_over_request_parsing(self):
        for question in ('Have we studied the gardens before?', 'We examined rooftop gardens.'):
            with self.subTest(question=question):
                self.entry['question'] = question
                self.assertEqual(self.search(question)['match_class'], 'exact')
                self.assertEqual(self.search(question, {'window': 'winter'})['match_class'], 'related')


if __name__ == '__main__':
    unittest.main()
