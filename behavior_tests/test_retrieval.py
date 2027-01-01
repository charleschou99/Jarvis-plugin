import os
import random
import tempfile
import unittest
from unittest.mock import patch
from evidence_support import estimate, ready
from kit import retrieval

os.environ.pop("JARVIS_EXPOSURE_FILE", None)  # The machine's own register must not be touched.

class RetrievalTests(unittest.TestCase):
    def test_empty_history_is_read_only(self):
        with tempfile.TemporaryDirectory() as state:
            from pathlib import Path
            before = list(Path(state).iterdir())
            result = retrieval.search(state, query='Does humidity affect battery capacity?')
            self.assertEqual(result['match_class'], 'new')
            self.assertEqual(before, list(Path(state).iterdir()))

    def test_missing_directory_is_not_created(self):
        from pathlib import Path
        with tempfile.TemporaryDirectory() as state:
            missing = Path(state) / 'absent'
            nested = Path(state) / 'no-parent' / 'state'
            for path in (missing, nested):
                result = retrieval.search(path, query='Does humidity affect battery capacity?')
                self.assertEqual(result['match_class'], 'new')
                self.assertFalse(path.exists())
            self.assertEqual(list(Path(state).iterdir()), [])

    def test_conflicting_runs_are_not_silently_chosen(self):
        # Two successful runs of one revision used to become match_class ambiguous.
        # They are one idea: both stay visible, and a real result disagreement is flagged.
        base = {'profile_id':'p', 'revision':1, 'run_id':'one', 'question':'Do rainfall events change reservoir levels?',
                'design':{'partition':'training'}, 'conclusion':'promising', 'limitations':[], 'revisit':None,
                'evidence_sha256':'a', 'study_status':'ok', 'differences':[], 'result':{'mean': 1}}
        second = dict(base, run_id='two', conclusion='unsupported', result={'mean': -1})
        coverage = {'unavailable_findings':0, 'unreadable_revisions':[]}
        with patch.object(retrieval, '_collect', return_value=([base, second], coverage)):
            result = retrieval.search('unused', query=base['question'])
        self.assertEqual(result['match_class'], 'exact')
        self.assertEqual(len(result['candidates']), 1)
        chosen = result['candidates'][0]
        self.assertTrue(chosen['result_conflict'])
        self.assertEqual(set(chosen['conflict_run_ids']), {'one', 'two'})
        visible = {chosen['run_id']} | {item['run_id'] for item in chosen['sibling_runs']}
        self.assertEqual(visible, {'one', 'two'})
        agreed = dict(second, conclusion='promising', result={'mean': 1})
        with patch.object(retrieval, '_collect', return_value=([base, agreed], coverage)):
            quiet = retrieval.search('unused', query=base['question'])
        self.assertEqual(quiet['match_class'], 'exact')
        self.assertFalse(quiet['candidates'][0]['result_conflict'])
        self.assertEqual({quiet['candidates'][0]['run_id']} | {item['run_id'] for item in quiet['candidates'][0]['sibling_runs']},
                         {'one', 'two'})

    def test_the_strongest_evidence_of_a_design_comes_first(self):
        entry = {'profile_id':'p', 'revision':1, 'question':'Do rainfall events change reservoir levels?', 'conclusion':'inconclusive', 'limitations':[], 'revisit':None,
                 'evidence_sha256':'a', 'study_status':'ok', 'differences':[], 'result':{'mean': 1}}
        runs = [dict(entry, run_id=role, design={'partition': role}) for role in ('training', 'confirmation', 'holdout')]
        with patch.object(retrieval, '_collect', return_value=(runs, {'unavailable_findings':0, 'unreadable_revisions':[]})):
            chosen, = retrieval.search('unused', query=entry['question'])['candidates']
        self.assertEqual([chosen['run_id'], *(item['run_id'] for item in chosen['sibling_runs'])], ['confirmation', 'holdout', 'training'])

    def test_unfinished_design_is_not_completed(self):
        entry = {'profile_id':'p', 'revision':1, 'run_id':None, 'question':'Do rainfall events change reservoir levels?',
                 'design':{}, 'conclusion':'untested', 'limitations':None, 'revisit':None,
                 'evidence_sha256':None, 'study_status':'untested', 'differences':[]}
        with patch.object(retrieval, '_collect', return_value=([entry], {'unavailable_findings':0, 'unreadable_revisions':[]})):
            result = retrieval.search('unused', query=entry['question'])
        self.assertEqual(result['match_class'], 'ambiguous')
        self.assertIsNone(result['candidates'][0]['run_id'])

class OrphanedFindingTests(unittest.TestCase):
    def test_verified_orphan_is_searchable_and_unverified_is_withheld(self):
        finding = {'profile_id': 'lost', 'revision': 1, 'profile_sha256': 'hash',
                   'question': 'Does humidity affect battery capacity?', 'run_id': 'run',
                   'evidence_status': 'verified', 'status': 'ok', 'result': {'n': 5},
                   'dataset_id': 'panel-A', 'conclusion': 'inconclusive',
                   'method': {'kind': 'saved-method'}}
        with tempfile.TemporaryDirectory() as state, patch('daily.memory.notes', return_value=[]), \
             patch.object(retrieval.interpretations, 'recall', return_value={'findings': [finding]}):
            from pathlib import Path
            revision = Path(state) / 'profiles' / 'lost' / '1.json'
            revision.parent.mkdir(parents=True)
            revision.write_text('{invalid', encoding='utf-8')
            result = retrieval.search(state, query=finding['question'])
            self.assertEqual(result['match_class'], 'exact')
            self.assertEqual(result['candidates'][0]['run_id'], 'run')
            self.assertEqual(result['candidates'][0]['design']['analysis_method'], {'kind': 'saved-method'})
            self.assertTrue(any('could not be read' in warning for warning in result['warnings']))
            self.assertTrue(any('missing' in warning for warning in result['warnings']))
            finding['evidence_status'] = 'unavailable'
            result = retrieval.search(state, query=finding['question'])
            self.assertEqual(result['match_class'], 'ambiguous')
            self.assertEqual(result['candidates'], [])

    def test_structured_values_do_not_lose_identity(self):
        candidate = {'question': 'Does humidity affect battery capacity?',
                     'design': {'dataset_id': 'panel-A', 'window': '1.5 days'}}
        _, differences, _ = retrieval._compare(candidate['question'],
                                               {'dataset_id': 'panel-B', 'window': '15 days'}, candidate)
        self.assertIn('dataset_id', differences)
        self.assertIn('window', differences)

class MaterialDifferencesTests(unittest.TestCase):
    def test_changed_horizon_is_identified(self):
        candidate = {'question':'Do US stocks fill overnight gaps the next day?', 'design': {'window':'next day'}}
        _, differences, _ = retrieval._compare('Do US equity overnight gaps fill over a week?', None, candidate)
        self.assertIn('window', differences)

    def test_changed_market_is_identified_even_with_same_country(self):
        candidate = {'question':'Do US equity overnight gaps fill?', 'design':{}}
        _, differences, _ = retrieval._compare('Do US forex overnight gaps fill?', None, candidate)
        self.assertIn('universe', differences)

    def test_normalized_structured_field(self):
        candidate = {'question':'Do rainfall events change reservoir levels?', 'design':{'window':'Next Day'}}
        _, differences, _ = retrieval._compare(candidate['question'], {'window':'next day'}, candidate)
        self.assertNotIn('window', differences)


    def test_hyphenated_phrase_and_numbered_horizon(self):
        candidate = {'question':'Do overnight gaps close by next session close?', 'design': {}}
        _, differences, overlap = retrieval._compare('Do overnight-gap events close after 5 days?', None, candidate)
        self.assertGreaterEqual(overlap, 2)
        self.assertIn('window', differences)

    def test_earnings_restriction_differs_from_general_scope(self):
        candidate = {'question':'Do overnight gaps fill?', 'design': {}}
        _, differences, _ = retrieval._compare('Do earnings-only overnight gaps fill?', None, candidate)
        self.assertIn('population', differences)

class FinancialIntentTests(unittest.TestCase):
    def entry(self, question, name):
        return {'profile_id':name, 'revision':1, 'run_id':name, 'question':question,
                'design':{}, 'conclusion':'inconclusive', 'limitations':[], 'revisit':None,
                'evidence_sha256':name, 'study_status':'ok', 'differences':[]}

    def test_general_control_prefers_general_scope(self):
        general = self.entry('Do US equity overnight gaps fill by the next close versus matched controls?', 'general')
        earnings = self.entry('Do US equity earnings-only overnight gaps fill by the next close versus matched controls?', 'earnings')
        coverage = {'unavailable_findings':0, 'unreadable_revisions':[]}
        with patch.object(retrieval, '_collect', return_value=([earnings, general], coverage)):
            result = retrieval.search('unused', query=general['question'])
        self.assertEqual(result['candidates'][0]['profile_id'], 'general')
        self.assertEqual(result['match_class'], 'exact')

    def test_changed_control_cost_and_data_are_identified(self):
        candidate = self.entry('Do US equity overnight gaps fill by next close with matched controls?', 'general')
        _, differences, _ = retrieval._compare('Do US equity overnight gaps fill by next close with zero benchmark and higher transaction costs on new data?', None, candidate)
        self.assertTrue({'benchmark', 'dataset_id', 'round_trip_cost'} <= set(differences))

    def test_no_domain_overlap_does_not_match(self):
        candidate = self.entry('Do US equity overnight gaps fill by next close?', 'general')
        coverage = {'unavailable_findings':0, 'unreadable_revisions':[]}
        with patch.object(retrieval, '_collect', return_value=([candidate], coverage)):
            result = retrieval.search('unused', query='Do soil nutrients change forest growth?')
        self.assertEqual(result['match_class'], 'new')

class BroaderDesignTests(FinancialIntentTests):
    def test_worded_horizon_and_cost_digits(self):
        item = self.entry('Do US overnight equity gaps fill by next close?', 'p')
        item['design'] = {'round_trip_cost': '1'}
        _, differences, _ = retrieval._compare('Do US overnight equity gaps fill over two sessions?', {'round_trip_cost': '2'}, item)
        self.assertIn('window', differences)
        self.assertIn('round_trip_cost', differences)

    def test_shared_difference_is_related_despite_distinct_controls(self):
        entries = [self.entry('Do US overnight equity gaps fill by next close using matched controls?', 'one'),
                   self.entry('Do US overnight equity gaps fill by next close using zero control?', 'two')]
        with patch.object(retrieval, '_collect', return_value=(entries, {'unavailable_findings':0, 'unreadable_revisions':[]})):
            result = retrieval.search('unused', query='Do US overnight equity gaps fill over two sessions?')
        self.assertEqual(result['match_class'], 'related')
        self.assertIn('window', result['differences'])

    def test_one_generic_event_anchor_is_insufficient(self):
        item = self.entry('What is the event volatility of index options?', 'p')
        with patch.object(retrieval, '_collect', return_value=([item], {'unavailable_findings':0, 'unreadable_revisions':[]})):
            result = retrieval.search('unused', query='Does tree growth respond to event volatility?')
        self.assertNotIn(result['match_class'], ('exact', 'equivalent'))


_COVERAGE = {'unavailable_findings': 0, 'unreadable_revisions': []}
_MATCHED = {
    'kind': 'matched_control', 'name': 'matched peers', 'column': 'sector_change',
}


def _study(question, name, design=None, **overrides):
    entry = {'profile_id': name, 'revision': 1, 'run_id': name, 'question': question,
             'design': dict(design or {}), 'conclusion': 'inconclusive', 'limitations': [],
             'revisit': None, 'evidence_sha256': name, 'study_status': 'ok', 'differences': []}
    entry.update(overrides)
    return entry


def _gap(name, question=None, **fields):
    base = {'universe': 'US equities', 'population': 'all gaps', 'event_definition': 'overnight gap',
            'window': 'next close', 'benchmark': dict(_MATCHED), 'partition': 'training', 'round_trip_cost': '5'}
    overrides = {key: fields.pop(key) for key in list(fields) if key in
                 {'revision', 'run_id', 'conclusion', 'study_status', 'priority', 'limitations', 'revisit', 'evidence_sha256'}}
    base.update(fields)
    text = question or 'Do US equity overnight gaps fill by the next close versus matched peers?'
    return _study(text, name, base, **overrides)


class DesignRetrievalTests(unittest.TestCase):
    def search(self, query, entries, **kwargs):
        with patch.object(retrieval, '_collect', return_value=(entries, _COVERAGE)):
            return retrieval.search('unused', query=query, **kwargs)

    def test_structured_matched_control_ignores_sector_column(self):
        concepts = retrieval._concepts(dict(_MATCHED))
        self.assertEqual(concepts['benchmark'], {'matched'})
        self.assertNotIn('sector', concepts['benchmark'])
        profile = retrieval._concept_profile('US equity overnight gaps', {'benchmark': dict(_MATCHED)})
        self.assertEqual(profile['benchmark'], {'matched'})
        saved = _gap('matched')
        _, peers, _ = retrieval._compare('US stocks opening gaps through the following session close vs comparable peers', None, saved)
        _, sector, _ = retrieval._compare('Do US equity overnight gaps use a sector benchmark by the next close?', None, saved)
        self.assertNotIn('benchmark', peers)
        self.assertIn('benchmark', sector)

    def test_paraphrase_does_not_become_ambiguous(self):
        query = 'US stocks opening gaps through the following session close vs comparable peers'
        matched = _gap('matched')
        # More lexical overlap than the saved wording, but a different control.
        zero = _gap('zero', query + ' versus a zero benchmark', benchmark={'kind': 'zero'})
        earnings = _gap('earn', 'Do US equity earnings-only overnight gaps fill by the next close versus matched peers?',
                        population='earnings-only')
        vague = _study('Opening gaps through the following session close versus comparable peers', 'vague',
                       {'event_definition': 'overnight gap', 'window': 'following session close', 'benchmark': dict(_MATCHED)})
        result = self.search(query, [zero, earnings, vague, matched])
        self.assertEqual(result['match_class'], 'equivalent')
        self.assertEqual(result['differences'], [])
        self.assertEqual(result['candidates'][0]['profile_id'], 'matched')
        self.assertIn('benchmark', next(c['differences'] for c in result['candidates'] if c['profile_id'] == 'zero'))
        self.assertIn('population', next(c['differences'] for c in result['candidates'] if c['profile_id'] == 'earn'))

    def test_omitted_control_and_population_are_ambiguous(self):
        matched = _gap('matched')
        zero = _gap('zero', 'Do US equity overnight gaps fill by the next close versus a zero benchmark?', benchmark={'kind': 'zero'})
        earnings = _gap('earn', 'Do US equity earnings-only overnight gaps fill by the next close versus matched peers?',
                        population='earnings-only')
        result = self.search('Do US equity overnight gaps fill?', [matched, zero, earnings])
        self.assertEqual(result['match_class'], 'ambiguous')
        self.assertEqual({c['profile_id'] for c in result['candidates']}, {'matched', 'zero', 'earn'})

    def test_material_difference_axes(self):
        saved = _gap('matched')
        cases = {
            'japan': ('Do Japanese equities fill overnight gaps by the next close versus matched peers?', 'universe'),
            'europe': ('Do European equity overnight gaps fill by the next close versus matched peers?', 'universe'),
            'hong kong': ('Do Hong Kong equity overnight gaps fill by the next close versus matched peers?', 'universe'),
            'forex': ('Do US forex overnight gaps fill by the next close versus matched peers?', 'universe'),
            'earnings': ('Do earnings-only US equity overnight gaps fill by the next close versus matched peers?', 'population'),
            'excluding': ('Do US equity overnight gaps excluding earnings fill by the next close versus matched peers?', 'population'),
            'small-cap': ('Do US small-cap equity overnight gaps fill by the next close versus matched peers?', 'population'),
            'same day': ('Do US equity opening gaps revert open to close versus matched peers?', 'window'),
            'five day': ('Do US equity overnight gaps fill over five days versus matched peers?', 'window'),
            'one month': ('Do US equity overnight gaps fill over one month versus matched peers?', 'window'),
            'zero': ('Do US equity overnight gaps fill by the next close versus a zero benchmark?', 'benchmark'),
            'sector': ('Do US equity overnight gaps fill by the next close versus a sector benchmark?', 'benchmark'),
            'market': ('Do US equity overnight gaps fill by the next close versus a market benchmark?', 'benchmark'),
            'snapshot': ('Do US equity overnight gaps fill by the next close versus matched peers on the latest snapshot?', 'dataset_id'),
            'post period': ('Do US equity overnight gaps fill by the next close versus matched peers using post-2024 data?', 'dataset_id'),
            'cost': ('Do US equity overnight gaps fill by the next close versus matched peers with higher round-trip costs?', 'round_trip_cost'),
            'after costs': ('Do US equity overnight gaps fill by the next close versus matched peers after costs?', 'round_trip_cost'),
            'holdout': ('Do US equity overnight gaps fill by the next close versus matched peers on the holdout?', 'partition'),
        }
        for name, (query, field) in cases.items():
            with self.subTest(name=name):
                _, differences, _ = retrieval._compare(query, None, saved)
                self.assertIn(field, differences)
        week = _gap('week', 'Do US equity overnight gaps fill over a week versus matched peers?', window='5-day')
        _, same_horizon, _ = retrieval._compare('Do US stocks opening gaps persist across five trading days versus comparable peers?', None, week)
        self.assertNotIn('window', same_horizon)
        _, same_day, _ = retrieval._compare('Do US equity opening gaps fill close of the same day versus matched peers?', None, saved)
        self.assertIn('window', same_day)

    def test_window_change_keeps_its_difference(self):
        matched = _gap('matched')
        zero = _gap('zero', 'Do US equity overnight gaps fill by the next close versus a zero benchmark?', benchmark={'kind': 'zero'})
        stranger = _study('Does bitcoin liquidity collapse over weekends?', 'btc', {'universe': 'crypto'})
        result = self.search('Do US equity overnight gaps fill over five days versus matched peers?', [zero, stranger, matched])
        self.assertEqual(result['match_class'], 'related')
        self.assertEqual(result['differences'], ['window'])
        self.assertEqual(result['candidates'][0]['profile_id'], 'matched')
        self.assertNotIn('btc', {c['profile_id'] for c in result['candidates']})

    def test_new_domains_are_not_suppressed(self):
        saved = [_gap('matched')]
        for query in (
            'Does bitcoin liquidity collapse over weekends?',
            'Do gold futures rally after inventory surprises?',
            'How do UK gilt yields move after Bank of England decisions?',
            'Do soil nutrients change forest growth?',
        ):
            with self.subTest(query=query):
                result = self.search(query, saved)
                self.assertEqual(result['match_class'], 'new')
                self.assertEqual(result['candidates'], [])

    def test_reproduction_incomplete_and_read_only(self):
        saved = _gap('matched')
        reproduced = self.search(saved['question'], [saved], reproduce=True)
        self.assertEqual(reproduced['match_class'], 'reproduction')
        self.assertEqual(reproduced['candidates'][0]['run_id'], 'matched')
        with patch.object(retrieval, '_collect', return_value=([saved], {'unavailable_findings': 1, 'unreadable_revisions': []})):
            incomplete = retrieval.search('unused', query=saved['question'])
        self.assertEqual(incomplete['match_class'], 'exact')
        self.assertTrue(incomplete['candidates'])
        self.assertTrue(incomplete['warnings'])
        with patch.object(retrieval, '_collect', return_value=([], {'unavailable_findings': 0, 'unreadable_revisions': [{'profile_id': 'x', 'revision': 1}]})):
            hidden = retrieval.search('unused', query='Do lunar tides predict equity gaps?')
        self.assertEqual(hidden['match_class'], 'new')
        self.assertEqual(hidden['candidates'], [])
        self.assertTrue(hidden['warnings'])
        with patch.object(retrieval, '_collect', return_value=([], {'unavailable_findings': 2, 'unknown_profile_findings': 2, 'unreadable_revisions': []})):
            blocked = retrieval.search('unused', query='Do lunar tides predict equity gaps?')
        self.assertEqual(blocked['match_class'], 'ambiguous')
        self.assertIn('2', blocked['response'])
        self.assertIn('profile_id', blocked['response'])
        with patch.object(retrieval, '_collect', return_value=([saved], {'unavailable_findings': 3, 'unknown_profile_findings': 3, 'unreadable_revisions': []})):
            kept = retrieval.search('unused', query=saved['question'])
        self.assertEqual(kept['match_class'], 'exact')
        self.assertTrue(any('3' in item and 'profile_id' in item for item in kept['warnings']))
        with tempfile.TemporaryDirectory() as state:
            from pathlib import Path
            retrieval.search(state, query='Do US equity overnight gaps fill by the next close?', reproduce=True)
            self.assertEqual(list(Path(state).iterdir()), [])

    def test_paused_revisions_and_conflicting_conclusions_stay_visible(self):
        paused = _gap('paused', priority='paused')
        found = self.search(paused['question'], [paused], include_paused=True)
        self.assertEqual(found['match_class'], 'exact')
        self.assertEqual(found['candidates'][0]['priority'], 'paused')
        older = _gap('same', revision=1, run_id='old', conclusion='unsupported')
        newer = _gap('same', revision=2, run_id='new', conclusion='promising')
        conflict = self.search(older['question'], [older, newer])
        self.assertEqual(conflict['match_class'], 'exact')
        self.assertEqual(len(conflict['candidates']), 1)
        representative = conflict['candidates'][0]
        self.assertEqual((representative['revision'], representative['conclusion']), (2, 'promising'))
        self.assertEqual({(item['revision'], item['conclusion']) for item in representative['sibling_runs']},
                         {(1, 'unsupported')})
        self.assertFalse(representative['result_conflict'])


def _concepts_of(text):
    return retrieval._concepts(text)


class ConceptNormalizationTests(unittest.TestCase):
    def test_gap_earnings_and_announcements_are_different_events(self):
        gaps = _concepts_of('earnings-only overnight gaps')
        announcements = _concepts_of('earnings announcements')
        broad = _concepts_of('all overnight gaps')
        self.assertEqual(gaps['event_definition'], {'gap'})
        self.assertIn('earnings', gaps['population'])
        self.assertNotIn('earnings', gaps['event_definition'])
        self.assertEqual(announcements['event_definition'], {'earnings'})
        self.assertNotIn('gap', announcements['event_definition'])
        self.assertNotIn('earnings', announcements['population'])
        self.assertEqual(broad['event_definition'], {'gap'})
        self.assertIn('general', broad['population'])
        self.assertNotIn('earnings', broad['population'])

    def test_paraphrase_concepts(self):
        cases = {
            'overnight jump': ('event_definition', 'gap'),
            'opening jumps': ('event_definition', 'gap'),
            'gap up': ('event_definition', 'gap'),
            'gap down': ('event_definition', 'gap'),
            'FOMC rate hike': ('event_definition', 'policy'),
            'monetary policy': ('event_definition', 'policy'),
            'rate hikes': ('event_definition', 'policy'),
            'central bank interest-rate announcements': ('event_definition', 'policy'),
            'ATM vol': ('event_definition', 'volatility'),
            'implied vol': ('event_definition', 'volatility'),
            'index options IV': ('event_definition', 'volatility'),
            'quarterly reports': ('event_definition', 'earnings'),
            'EPS releases': ('event_definition', 'earnings'),
            'corporate results': ('event_definition', 'earnings'),
        }
        for text, (field, name) in cases.items():
            with self.subTest(text=text):
                self.assertIn(name, _concepts_of(text)[field])
        self.assertIn('equity', _concepts_of('US equities')['market'])
        self.assertIn('equity', _concepts_of('U.S. stocks')['market'])
        self.assertEqual(retrieval._tokens('U.S. equities'), {'us', 'equity'})
        self.assertIn('announcement', retrieval._tokens('EPS releases'))
        self.assertIn('announcement', retrieval._tokens('earnings announcements'))
        self.assertIn('reaction', retrieval._tokens('persistence'))
        self.assertIn('reaction', retrieval._tokens('reversion'))
        self.assertEqual(retrieval._tokens('peers'), {'control'})
        self.assertEqual(retrieval._tokens('companies'), {'firm'})

    def test_windows_benchmarks_and_tenors(self):
        nextday = ('next-close', '1d', '1-day', 'overnight to close', 'following day', "by tomorrow's close")
        for text in nextday:
            with self.subTest(text=text):
                self.assertEqual(_concepts_of(text)['window'], {'nextday'})
        self.assertEqual(_concepts_of('open-to-close')['window'], {'intraday'})
        self.assertEqual(_concepts_of('same-day close')['window'], {'intraday'})
        self.assertIn('month', _concepts_of('over one month')['window'])
        self.assertNotIn('month', _concepts_of('1-month implied vol')['window'])
        self.assertIn('volatility', _concepts_of('1-month implied vol')['event_definition'])
        self.assertIn('other', _concepts_of('a longer horizon')['window'])
        self.assertIn('other', _concepts_of('multi-day holding period')['window'])
        matched = ('peer group', 'twin names', 'relative to peers', 'excess over the control',
                   'comparable firms', 'versus matched controls')
        for text in matched:
            with self.subTest(text=text):
                self.assertEqual(_concepts_of(text)['benchmark'], {'matched'})
        zero = ('unadjusted returns', 'raw returns', 'standalone', 'absolute return',
                'without a control', 'no benchmark', 'zero control')
        for text in zero:
            with self.subTest(text=text):
                self.assertIn('zero', _concepts_of(text)['benchmark'])
        self.assertEqual(_concepts_of('versus the S&P')['benchmark'], {'market'})
        self.assertIn('other', _concepts_of('a different benchmark')['benchmark'])


def _family():
    matched = dict(_MATCHED)
    zero = {'kind': 'zero', 'name': 'zero'}
    common = {'universe': 'US equities', 'window': 'next close'}
    broad = {'population': 'all gaps', 'event_definition': 'all overnight gaps', 'benchmark': matched, **common}
    return (
        _study('Do broad US equity overnight gaps fill by the next close versus matched controls?', 'A', broad),
        _study('Do earnings-only US equity overnight gaps fill by the next close versus matched controls?', 'B',
               {'population': 'earnings-only', 'event_definition': 'earnings-only overnight gaps', 'benchmark': matched, **common}),
        _study('Do broad US equity overnight gaps fill by the next close versus a zero benchmark?', 'C',
               {'population': 'all gaps', 'event_definition': 'all overnight gaps', 'benchmark': zero, **common}),
        _study('Do US equity earnings announcements drift by the next close versus matched controls?', 'D',
               {'population': 'all stocks', 'event_definition': 'earnings announcements', 'benchmark': matched, **common}),
    )


class FamilyDisambiguationTests(unittest.TestCase):
    def search(self, query, entries, **kwargs):
        with patch.object(retrieval, '_collect', return_value=(entries, _COVERAGE)):
            return retrieval.search('unused', query=query, **kwargs)

    def test_vague_gap_question_stays_ambiguous(self):
        A, B, C, D = _family()
        result = self.search('Did we look at overnight gaps?', [A, B, C, D])
        self.assertEqual(result['match_class'], 'ambiguous')
        self.assertTrue({'A', 'B', 'C'} <= {item['profile_id'] for item in result['candidates']})
        self.assertNotIn('D', {item['profile_id'] for item in result['candidates']})

    def test_broad_matched_gap_is_not_the_earnings_or_zero_study(self):
        A, B, C, D = _family()
        result = self.search('Do all US equity overnight gaps fill by the next close versus matched controls?', [D, C, B, A])
        self.assertEqual(result['match_class'], 'equivalent')
        self.assertEqual(result['differences'], [])
        self.assertEqual(result['candidates'][0]['profile_id'], 'A')
        self.assertIn('population', next(item['differences'] for item in result['candidates'] if item['profile_id'] == 'B'))
        self.assertIn('benchmark', next(item['differences'] for item in result['candidates'] if item['profile_id'] == 'C'))
        self.assertIn('event_definition', next(item['differences'] for item in result['candidates'] if item['profile_id'] == 'D'))

    def test_earnings_only_gaps_are_not_announcements_or_the_broad_gap(self):
        A, B, C, D = _family()
        result = self.search('Do earnings-only US equity overnight gaps fill by the next close versus matched peers?', [A, D, C, B])
        self.assertEqual(result['match_class'], 'equivalent')
        self.assertEqual(result['candidates'][0]['profile_id'], 'B')
        self.assertIn('population', next(item['differences'] for item in result['candidates'] if item['profile_id'] == 'A'))
        self.assertIn('event_definition', next(item['differences'] for item in result['candidates'] if item['profile_id'] == 'D'))

    def test_earnings_announcements_are_not_earnings_gaps(self):
        A, B, C, D = _family()
        result = self.search(D['question'], [B, A, C, D])
        self.assertEqual(result['match_class'], 'exact')
        self.assertEqual(result['candidates'][0]['profile_id'], 'D')
        self.assertIn('event_definition', next(item['differences'] for item in result['candidates'] if item['profile_id'] == 'B'))
        self.assertIn('event_definition', next(item['differences'] for item in result['candidates'] if item['profile_id'] == 'A'))

    def test_named_control_prevents_a_tie(self):
        A, B, C, _D = _family()
        peers = self.search('Do US equity overnight gaps fill by the next close relative to peers?', [C, B, A])
        self.assertEqual(peers['match_class'], 'equivalent')
        self.assertEqual(peers['candidates'][0]['profile_id'], 'A')
        self.assertIn('benchmark', next(item['differences'] for item in peers['candidates'] if item['profile_id'] == 'C'))
        raw = self.search('Do US equity overnight gaps fill by the next close on an unadjusted basis?', [A, B, C])
        self.assertEqual(raw['candidates'][0]['profile_id'], 'C')
        self.assertIn('benchmark', next(item['differences'] for item in raw['candidates'] if item['profile_id'] == 'A'))
        omitted = self.search('Do all US equity overnight gaps fill by the next close?', [A, B, C])
        self.assertEqual(omitted['match_class'], 'ambiguous')
        self.assertTrue({'A', 'C'} <= {item['profile_id'] for item in omitted['candidates']})

    def test_concise_unique_topic_is_equivalent(self):
        saved = _gap('only')
        result = self.search('Did we look at overnight gaps?', [saved])
        self.assertEqual(result['match_class'], 'equivalent')
        self.assertEqual(result['candidates'][0]['profile_id'], 'only')
        fed = _study('Do US equities react to central bank interest-rate announcements by the next close?', 'fed',
                     {'universe': 'US equities', 'event_definition': 'central bank interest-rate announcements', 'window': 'next close'})
        gap = _gap('gap')
        policy = self.search('What did we find on Fed rate announcements?', [gap, fed])
        self.assertEqual(policy['match_class'], 'equivalent')
        self.assertEqual(policy['candidates'][0]['profile_id'], 'fed')
        iv = _study('Does one-month ATM implied volatility of index options react around index weight announcements?', 'iv',
                    {'universe': 'index options', 'event_definition': 'one-month ATM implied volatility', 'window': 'next close'})
        vol = self.search('Did we test ATM index options IV?', [gap, iv])
        self.assertEqual(vol['match_class'], 'equivalent')
        self.assertEqual(vol['candidates'][0]['profile_id'], 'iv')
        self.assertNotIn('window', vol['candidates'][0]['differences'])
        tenor = self.search('Did 1-month implied vol move?', [iv])
        self.assertEqual(tenor['match_class'], 'equivalent')
        self.assertNotIn('window', tenor['candidates'][0]['differences'])

    def test_concise_query_is_ambiguous_only_when_siblings_disagree(self):
        shared = {'universe': 'US equities', 'event_definition': 'central bank interest-rate announcements'}
        nxt = _study('Do US equities react to Fed rate announcements by the next close?', 'next',
                     {**shared, 'window': 'next close'})
        intra = _study('Do US equities react to Fed rate announcements open to close?', 'intra',
                       {**shared, 'window': 'same-day close'})
        vague = self.search('Fed rate announcements', [nxt, intra])
        self.assertEqual(vague['match_class'], 'ambiguous')
        named = self.search('Fed rate announcements by the next close', [intra, nxt])
        self.assertEqual(named['match_class'], 'equivalent')
        self.assertEqual(named['candidates'][0]['profile_id'], 'next')
        self.assertIn('window', next(item['differences'] for item in named['candidates'] if item['profile_id'] == 'intra'))

    def test_wording_paraphrases_are_admitted(self):
        A, B, _C, D = _family()
        paraphrases = (
            'Do overnight jumps in US stocks revert by the following day versus the peer group?',
            'Do opening jumps gap up versus comparable firms by the next close?',
            'US equity gap up and gap down through the next session versus twin names',
        )
        for query in paraphrases:
            with self.subTest(query=query):
                result = self.search(query, [B, D, A])
                self.assertEqual(result['match_class'], 'equivalent')
                self.assertEqual(result['candidates'][0]['profile_id'], 'A')
        reports = self.search('US equity quarterly reports versus matched controls by the next close', [B, A, D])
        self.assertEqual(reports['match_class'], 'equivalent')
        self.assertEqual(reports['candidates'][0]['profile_id'], 'D')
        self.assertIn('event_definition', next(item['differences'] for item in reports['candidates'] if item['profile_id'] == 'B'))

    def test_unrelated_domains_stay_new(self):
        saved = [_gap('matched')]
        for query in (
            'Do shipping delays change freight schedules?',
            'Does the weather change crop yields?',
            'Do treasury bonds sell off after auctions?',
            'Does bitcoin liquidity collapse over weekends?',
            'Do soil nutrients change forest growth?',
        ):
            with self.subTest(query=query):
                result = self.search(query, saved)
                self.assertEqual(result['match_class'], 'new')
                self.assertEqual(result['candidates'], [])

    def test_every_material_difference_is_labeled(self):
        saved = _gap('matched')
        cases = {
            'intraday': ('Do US equity overnight gaps fill open-to-close versus matched peers?', 'window'),
            'two day': ('Do US equity overnight gaps fill over 2 days versus matched peers?', 'window'),
            'three day': ('Do US equity overnight gaps fill over 3 days versus matched peers?', 'window'),
            'ten day': ('Do US equity overnight gaps fill over 10 days versus matched peers?', 'window'),
            'monthly': ('Do US equity overnight gaps fill monthly versus matched peers?', 'window'),
            'multi day': ('Do US equity overnight gaps fill over a multi-day horizon versus matched peers?', 'window'),
            'longer': ('Do US equity overnight gaps fill over a longer holding period versus matched peers?', 'window'),
            'different window': ('Do US equity overnight gaps fill over a different horizon versus matched peers?', 'window'),
            'raw': ('Do US equity overnight gaps fill by the next close as raw returns?', 'benchmark'),
            'standalone': ('Do US equity overnight gaps fill by the next close standalone?', 'benchmark'),
            'absolute': ('Do US equity overnight gaps fill by the next close as an absolute return?', 'benchmark'),
            'different control': ('Do US equity overnight gaps fill by the next close versus a different benchmark?', 'benchmark'),
            'large cap': ('Do only large-cap US equity overnight gaps fill by the next close versus matched peers?', 'population'),
            'tech': ('Do tech stocks only show US equity overnight gaps filling by the next close versus matched peers?', 'population'),
            'outside': ('Do US equity overnight gaps outside earnings fill by the next close versus matched peers?', 'population'),
            'panel': ('Do US equity overnight gaps fill by the next close versus matched peers on a more recent panel?', 'dataset_id'),
            'history': ('Do US equity overnight gaps fill by the next close versus matched peers on extended history?', 'dataset_id'),
            'years': ('Do US equity overnight gaps fill by the next close versus matched peers for different years?', 'dataset_id'),
            'dates': ('Do US equity overnight gaps fill by the next close versus matched peers on a new window of dates?', 'dataset_id'),
            'snapshot year': ('Do US equity overnight gaps fill by the next close versus matched peers on the 2026 snapshot?', 'dataset_id'),
            'slippage': ('Do US equity overnight gaps fill by the next close versus matched peers including slippage?', 'round_trip_cost'),
            'bps': ('Do US equity overnight gaps fill by the next close versus matched peers with 5 bps?', 'round_trip_cost'),
            'trading costs': ('Do US equity overnight gaps fill by the next close versus matched peers with trading costs?', 'round_trip_cost'),
            'canada': ('Do Canadian equity overnight gaps fill by the next close versus matched peers?', 'universe'),
            'futures': ('Do US equity-futures overnight gaps fill by the next close versus matched peers?', 'universe'),
            'event': ('Do US equity earnings announcements drift by the next close versus matched peers?', 'event_definition'),
        }
        for name, (query, field) in cases.items():
            with self.subTest(name=name):
                _score, differences, _overlap = retrieval._compare(query, None, saved)
                self.assertIn(field, differences)

    def test_related_candidate_keeps_every_difference(self):
        saved = _gap('matched')
        query = ('Do earnings-only Japanese equity overnight gaps fill over five days versus a zero benchmark '
                 'on the 2026 snapshot with higher round-trip costs on the holdout?')
        result = self.search(query, [saved])
        expected = {'population', 'universe', 'window', 'benchmark', 'dataset_id', 'round_trip_cost', 'partition'}
        self.assertEqual(result['match_class'], 'related')
        self.assertTrue(expected <= set(result['differences']))
        self.assertTrue(expected <= set(result['candidates'][0]['differences']))
        self.assertEqual(result['differences'], result['candidates'][0]['differences'])


_EVENTS = (
    'overnight gaps', 'earnings announcements', 'central bank rate decisions', 'CPI releases',
    'nonfarm payrolls', 'profit warnings', 'share buybacks', 'dividend ex-dates', 'price momentum',
    'analyst rating upgrades',
)
_UNIVERSES = ('US equities', 'Japanese equities', 'UK equities', 'US forex', 'European equities')
_WINDOWS = ('by the next close', 'open to close', 'over five days', 'over one month', 'over two days')
_BENCHMARKS = (
    'versus matched controls', 'versus a zero benchmark', 'versus a sector benchmark', 'versus a market benchmark',
)
_METRICS = ('the return', 'the trading volume', 'the Sharpe ratio')
_PERIODS = ('during 2008', 'in 1999', 'during the financial crisis')
_THRESHOLDS = ('above 5%', 'greater than 2 percent', 'at least 10%')
_REWRITES = {
    'US equities': ('US stocks', 'American equities'),
    'Japanese equities': ('Japanese stocks',),
    'UK equities': ('British shares',),
    'US forex': ('US currencies',),
    'European equities': ('European stocks',),
    'overnight gaps': ('opening jumps', 'overnight jumps'),
    'earnings announcements': ('quarterly results', 'EPS releases'),
    'central bank rate decisions': ('FOMC rate decisions',),
    'CPI releases': ('inflation prints',),
    'nonfarm payrolls': ('payroll surprises',),
    'profit warnings': ('profit alerts',),
    'share buybacks': ('share repurchases',),
    'dividend ex-dates': ('dividends',),
    'price momentum': ('momentum',),
    'analyst rating upgrades': ('analyst upgrades',),
    'by the next close': ('by the following close',),
    'open to close': ('open-to-close',),
    'over five days': ('over 5 days',),
    'over one month': ('over 1 month',),
    'over two days': ('over 2 days',),
    'versus matched controls': ('versus matched peers',),
    'versus a zero benchmark': ('as raw returns',),
    'versus a sector benchmark': ('sector-adjusted',),
    'versus a market benchmark': ('versus the S&P',),
    'the return': ('the returns',),
    'the trading volume': ('share turnover',),
    'the Sharpe ratio': ('sharpe',),
}


def _render(event, universe, window, benchmark, metric, period='', threshold=''):
    extra = ' '.join(part for part in (threshold, period) if part)
    text = f'Do {universe} {event} change {metric} {window} {benchmark} {extra}?'
    return ' '.join(text.split())


def _metamorphic_cases(seed=20261217, bases=24):
    """Meaning-preserving rewrites, then one-field perturbations, from a fixed seed."""
    rng = random.Random(seed)
    chosen = []
    while len(chosen) < bases:
        item = (rng.randrange(len(_EVENTS)), rng.randrange(len(_UNIVERSES)), rng.randrange(len(_WINDOWS)),
                rng.randrange(len(_BENCHMARKS)), rng.randrange(len(_METRICS)))
        if item not in chosen:
            chosen.append(item)
    rewrites, perturbations = [], []
    for event_i, universe_i, window_i, benchmark_i, metric_i in chosen:
        slots = [_EVENTS[event_i], _UNIVERSES[universe_i], _WINDOWS[window_i],
                 _BENCHMARKS[benchmark_i], _METRICS[metric_i]]
        text = _render(*slots)
        options = []
        for phrase, alternatives in _REWRITES.items():
            if phrase in text:
                options.extend(text.replace(phrase, alternative, 1) for alternative in alternatives)
        rng.shuffle(options)
        rewrites.extend((text, query) for query in options[:8])
        named = (
            ('event_definition', _EVENTS, event_i), ('universe', _UNIVERSES, universe_i),
            ('window', _WINDOWS, window_i), ('benchmark', _BENCHMARKS, benchmark_i),
            ('metric', _METRICS, metric_i),
        )
        for field, vocab, index in named:
            alternatives = [item for item in range(len(vocab)) if item != index]
            rng.shuffle(alternatives)
            for alt in alternatives[:2]:
                changed = list(slots)
                changed[('event_definition', 'universe', 'window', 'benchmark', 'metric').index(field)] = vocab[alt]
                perturbations.append((field, text, _render(*changed)))
        for phrase in _PERIODS[:2]:
            perturbations.append(('period', text, _render(*slots, phrase, '')))
        for phrase in _THRESHOLDS[:2]:
            perturbations.append(('threshold', text, _render(*slots, '', phrase)))
    return rewrites, perturbations


def _search_pool(query, pool, coverage=None, **kwargs):
    coverage = coverage or {'unavailable_findings': 0, 'unreadable_revisions': [], 'unknown_profile_findings': 0}
    with patch.object(retrieval, '_collect', return_value=([dict(item) for item in pool], dict(coverage))):
        return retrieval.search('unused', query=query, **kwargs)


class MetamorphicRetrievalTests(unittest.TestCase):
    def test_rewrites_stay_known_and_single_field_changes_are_not_equivalent(self):
        first = _metamorphic_cases()
        second = _metamorphic_cases()
        self.assertEqual(first, second)
        rewrites, perturbations = first
        self.assertGreaterEqual(len(rewrites) + len(perturbations), 300)
        for saved, query in rewrites:
            with self.subTest(kind='rewrite', query=query):
                result = _search_pool(query, [_idea('base', saved)])
                self.assertNotEqual(result['match_class'], 'new')
        for field, saved, query in perturbations:
            with self.subTest(field=field, query=query):
                result = _search_pool(query, [_idea('base', saved)])
                self.assertNotIn(result['match_class'], ('exact', 'equivalent'))
                visible = set(result['differences'])
                for candidate in result['candidates']:
                    visible.update(candidate.get('differences') or [])
                self.assertIn(field, visible)

    def test_unknown_content_words_are_never_equivalent(self):
        cases = _unknown_content_cases()
        self.assertEqual(cases, _unknown_content_cases())
        self.assertGreaterEqual(len(cases), 300)
        for saved, query, word in cases:
            with self.subTest(query=query):
                result = _search_pool(query, [_idea('base', saved)])
                self.assertNotIn(result['match_class'], ('exact', 'equivalent'))
                if result['candidates']:
                    self.assertIn(word, result['candidates'][0]['unaccounted_terms'])
                    self.assertTrue(result['differences'])

    def test_verbatim_is_exact_and_function_word_edits_stay_matched(self):
        question = 'Do overnight US equity gaps persist to the next close relative to matched controls?'
        saved = _idea('gap', question)
        verbatim = _search_pool(question, [saved])
        self.assertEqual(verbatim['match_class'], 'exact')
        self.assertEqual(verbatim['candidates'][0]['unaccounted_terms'], [])
        edited = (
            'Do the overnight US equity gaps persist to the next close relative to matched controls?',
            'Relative to matched controls, do overnight US equity gaps persist to the next close?',
            'Please do overnight US equity gaps persist to the next close relative to matched controls',
        )
        for query in edited:
            with self.subTest(query=query):
                result = _search_pool(query, [saved])
                self.assertIn(result['match_class'], ('exact', 'equivalent'))
                self.assertEqual(result['candidates'][0]['unaccounted_terms'], [])

    def test_deleted_or_stopword_event_is_related(self):
        """An omitted event is a material difference, so the class is related, not a tie."""
        bases = _generator_bases()
        self.assertGreaterEqual(len(bases), 16)
        standins = ('research', 'study', 'test', 'findings', 'results')
        for saved, slots in bases:
            queries = [_render('', *slots[1:])]
            queries.extend(_render(word, *slots[1:]) for word in standins)
            for query in queries:
                with self.subTest(query=query):
                    result = _search_pool(query, [_idea('base', saved)])
                    self.assertNotIn(result['match_class'], ('exact', 'equivalent', 'new'))
                    self.assertEqual(result['match_class'], 'related')
                    self.assertIn('event_definition', result['differences'])
                    self.assertTrue(result['candidates'][0]['unstated_event'])

    def test_lookup_wrappers_around_the_saved_question_stay_matched(self):
        wrappers = (
            'Recall the study of {q}',
            'Remind me about the result on {q}',
            'What happened in the analysis of {q}',
            'Did we ever test whether {q}',
        )
        for saved, _slots in _generator_bases():
            for template in wrappers:
                query = template.format(q=saved)
                with self.subTest(query=query):
                    result = _search_pool(query, [_idea('base', saved)])
                    self.assertIn(result['match_class'], ('exact', 'equivalent'))
                    self.assertEqual(result['candidates'][0]['unstated_event'], [])

    def test_lookup_word_as_event_noun_with_unknown_modifier_is_not_equivalent(self):
        from pathlib import Path
        source = Path(__file__).resolve().parents[1].joinpath('kit', 'retrieval.py').read_text(encoding='utf-8').casefold()
        self.assertNotIn('orchid', source)
        self.assertNotIn('qxkrmnp', source)
        for saved, slots in _generator_bases():
            for event in ('orchid recall announcements', 'qxkrmnp recall announcements',
                          'orchid trial results', 'qxkrmnp trial results'):
                query = _render(event, *slots[1:])
                with self.subTest(query=query):
                    result = _search_pool(query, [_idea('base', saved)])
                    self.assertNotIn(result['match_class'], ('exact', 'equivalent'))


_OUTSIDE_WORDS = (
    'orchid', 'marble', 'violin', 'cactus', 'lantern', 'pelican', 'kayak', 'walnut',
    'sphinx', 'tornado', 'goblet', 'pebble', 'cinder', 'harbor', 'plume', 'nectar',
)


def _generator_bases(seed=20261217, bases=24):
    """The same base designs the metamorphic generator draws, without its rewrites."""
    rng = random.Random(seed)
    chosen = []
    while len(chosen) < bases:
        item = (rng.randrange(len(_EVENTS)), rng.randrange(len(_UNIVERSES)), rng.randrange(len(_WINDOWS)),
                rng.randrange(len(_BENCHMARKS)), rng.randrange(len(_METRICS)))
        if item not in chosen:
            chosen.append(item)
    rows = []
    for event_i, universe_i, window_i, benchmark_i, metric_i in chosen:
        slots = [_EVENTS[event_i], _UNIVERSES[universe_i], _WINDOWS[window_i],
                 _BENCHMARKS[benchmark_i], _METRICS[metric_i]]
        rows.append((_render(*slots), slots))
    return rows


def _unknown_content_cases(seed=20261218):
    """Insert and substitute words that retrieval.py does not define."""
    from pathlib import Path
    source = Path(__file__).resolve().parents[1].joinpath('kit', 'retrieval.py').read_text(encoding='utf-8').casefold()
    real = [word for word in _OUTSIDE_WORDS if word not in source]
    if len(real) < 8:
        raise AssertionError('outside words collided with the matcher source')
    rng = random.Random(seed)
    letters = 'bcdfghjklmnpqrstvwxyz'
    invented = []
    while len(invented) < 8:
        word = 'qx' + ''.join(rng.choice(letters) for _ in range(5))
        if word not in source and word not in invented:
            invented.append(word)
    words = real[:4] + invented[:4]
    chosen = []
    while len(chosen) < 16:
        item = (rng.randrange(len(_EVENTS)), rng.randrange(len(_UNIVERSES)), rng.randrange(len(_WINDOWS)),
                rng.randrange(len(_BENCHMARKS)), rng.randrange(len(_METRICS)))
        if item not in chosen:
            chosen.append(item)
    cases = []
    for event_i, universe_i, window_i, benchmark_i, metric_i in chosen:
        slots = [_EVENTS[event_i], _UNIVERSES[universe_i], _WINDOWS[window_i],
                 _BENCHMARKS[benchmark_i], _METRICS[metric_i]]
        saved = _render(*slots)
        for word in words:
            event, universe, window, benchmark, metric = slots
            cases.append((saved, _render(f'{event} {word}', universe, window, benchmark, metric), word))
            cases.append((saved, _render(event, f'{universe} {word}', window, benchmark, metric), word))
            cases.append((saved, _render(word, universe, window, benchmark, metric), word))
            cases.append((saved, _render(event, universe, window, benchmark, f'the {word}'), word))
            cases.append((saved, _render(event, universe, window, f'versus the {word}', metric), word))
            cases.append((saved, _render(event, universe, f'over the {word} horizon', benchmark, metric), word))
    return cases


def _idea(profile_id, question, **overrides):
    design = dict(overrides.pop('design', {}) or {})
    row = {'profile_id': profile_id, 'revision': 1, 'run_id': profile_id + '-run', 'question': question,
           'design': design, 'conclusion': 'inconclusive', 'limitations': [], 'revisit': None,
           'evidence_sha256': profile_id, 'evidence_status': 'verified', 'study_status': 'ok',
           'result': {'mean': 1}, 'differences': []}
    row.update(overrides)
    return row


class RetrievalPropertyTests(unittest.TestCase):
    def test_extra_runs_and_evidence_status_do_not_change_match_class(self):
        questions = (
            'Do rainfall events change reservoir levels?',
            'Do soil nutrients change forest growth?',
            'Does humidity affect battery capacity?',
        )
        pool = [_idea(f'p{index}', question) for index, question in enumerate(questions)]
        queries = (
            questions[0],
            questions[1],
            'Do rainfall events change reservoir levels over five days?',
            'Does lunar phase predict soybean futures volatility?',
        )
        baseline = tuple(_search_pool(query, pool)['match_class'] for query in queries)
        self.assertEqual(baseline[0], 'exact')
        self.assertEqual(baseline[-1], 'new')
        extras = []
        for row in pool:
            design = dict(row['design'])
            extras.append(_idea(row['profile_id'], row['question'], run_id=row['run_id'] + '-hold',
                                 design={**design, 'partition': 'holdout'}))
            extras.append(_idea(row['profile_id'], row['question'], run_id=row['run_id'] + '-fail',
                                 study_status='failed', conclusion='failed', result=None))
            extras.append(_idea(row['profile_id'], row['question'], revision=row['revision'] + 1, run_id=None,
                                 study_status='untested', conclusion='untested', evidence_status=None, result=None))
        self.assertEqual(tuple(_search_pool(query, pool + extras)['match_class'] for query in queries), baseline)
        withheld = []
        for row in pool:
            changed = _idea(row['profile_id'], row['question'], evidence_status='unindexed', result=None)
            withheld.append(changed)
        coverage = {'unavailable_findings': len(withheld), 'unreadable_revisions': [], 'unknown_profile_findings': 0}
        self.assertEqual(tuple(_search_pool(query, withheld, coverage)['match_class'] for query in queries), baseline)
        blocked = _search_pool(queries[-1], pool, {'unavailable_findings': 0, 'unreadable_revisions': [],
                                                    'unknown_profile_findings': 3})
        self.assertEqual(blocked['match_class'], 'ambiguous')
        self.assertIn('3', blocked['response'])
        self.assertIn('profile_id', blocked['response'])
        kept = _search_pool(queries[0], pool, {'unavailable_findings': 0, 'unreadable_revisions': [],
                                                'unknown_profile_findings': 3})
        self.assertEqual(kept['match_class'], 'exact')
        rng = random.Random(20261217)
        random_pool = [_idea(f'r{index}', f'Do factor {index} change series {index} levels?') for index in range(6)]
        random_queries = [row['question'] for row in random_pool]
        random_base = tuple(_search_pool(query, random_pool)['match_class'] for query in random_queries)
        grown = list(random_pool)
        for row in random_pool:
            if rng.random() < .7:
                grown.append(_idea(row['profile_id'], row['question'], run_id=row['run_id'] + '-b',
                                    design={'partition': rng.choice(('training', 'holdout'))}))
            if rng.random() < .7:
                grown.append(_idea(row['profile_id'], row['question'], revision=2, run_id=None,
                                    study_status='untested', conclusion='untested', result=None))
        self.assertEqual(tuple(_search_pool(query, grown)['match_class'] for query in random_queries), random_base)


class ProbeRetrievalTests(unittest.TestCase):
    def test_contract_indexation_and_permit_banking_are_not_policy_releases(self):
        policy = _idea("policy", "How do equities react to a central bank rate decision?",
                       design={"event_definition": "interest rate decision", "universe": "equities"})
        prices = _idea("prices", "How do currencies react to inflation surprises?",
                       design={"event_definition": "inflation surprise", "universe": "currencies"})
        for query in ("Can permit banking lower the cost of insurance?", "Is farmland a good hedge for inflation-indexed debt?"):
            self.assertEqual(_search_pool(query, [policy, prices])["match_class"], "new")
        self.assertNotEqual(_search_pool("How do currencies react to inflation releases?", [prices])["match_class"], "new")

    def test_one_unnamed_event_with_several_controls_needs_clarification(self):
        event = {"universe": "US equities", "event_definition": "all overnight gaps", "window": "next close"}
        first = _idea("peer", "Do overnight US stock gaps persist relative to matched controls?",
                      design={**event, "benchmark": {"kind": "matched_control", "name": "peers", "column": "sector_change"}})
        second = _idea("zero", "Do overnight US stock gaps persist relative to zero?",
                       design={**event, "benchmark": {"kind": "zero"}})
        prompt = "Recall our overnight stock idea."
        self.assertEqual(_search_pool(prompt, [first])["match_class"], "related")
        self.assertEqual(_search_pool(prompt, [first, second])["match_class"], "ambiguous")

    def test_review_queries_are_not_false_equivalents(self):
        matched = {'kind': 'matched_control', 'name': 'matched peers', 'column': 'sector_change'}
        macro = _idea('macro', 'How do markets react to central bank interest-rate announcements?', design={
            'universe': 'US market', 'event_definition': 'interest-rate announcement', 'window': 'next close',
            'benchmark': {'kind': 'zero'}})
        gap = _idea('gap', 'Do overnight US equity gaps persist to the next close relative to matched controls?', design={
            'universe': 'US equities', 'event_definition': 'all overnight gaps', 'window': 'next close',
            'benchmark': matched})
        earn = _idea('earn', 'How do US stock returns react to earnings announcements versus matched firms?', design={
            'universe': 'US equities', 'event_definition': 'earnings announcements', 'window': 'next close',
            'benchmark': matched})
        pool = [macro, gap, earn]
        related = {
            'How do US equities react to CPI inflation releases?': 'event_definition',
            'Do nonfarm payrolls surprises move US stocks by the next close?': 'event_definition',
            'How do markets react to macroeconomic data surprises?': 'event_definition',
            'How do US stocks react to profit warnings versus matched firms?': 'event_definition',
            'Do overnight gaps in US equities predict next-day trading volume?': 'metric',
            'Do overnight US equity gaps persist to the next close relative to matched controls during 2008?': 'period',
            'Do large overnight US equity gaps above 5% persist to the next close relative to matched controls?': 'threshold',
        }
        for query, field in related.items():
            with self.subTest(query=query):
                result = _search_pool(query, pool)
                self.assertEqual(result['match_class'], 'related')
                self.assertIn(field, result['differences'])
                self.assertNotEqual(result['match_class'], 'equivalent')
        reverse = _search_pool(
            'Do overnight US equity gaps reverse by the next close relative to matched controls?', pool)
        self.assertEqual(reverse['match_class'], 'equivalent')
        self.assertEqual(reverse['differences'], [])
        self.assertEqual(reverse['candidates'][0]['profile_id'], 'gap')
        warnings = _search_pool('How do US stocks react to profit warnings versus matched firms?', pool)
        self.assertNotEqual(warnings['match_class'], 'ambiguous')
        self.assertIn('earn', {item['profile_id'] for item in warnings['candidates']})

    def test_one_idea_many_runs_and_reproduction_needs_a_completed_match(self):
        question = 'Do overnight US equity gaps persist to the next close relative to matched controls?'
        design = {'universe': 'US equities', 'event_definition': 'all overnight gaps', 'window': 'next close',
                  'benchmark': {'kind': 'matched_control', 'name': 'matched peers', 'column': 'sector_change'}}
        untested = _idea('gap', question, design=design, revision=1, run_id=None, study_status='untested',
                         conclusion='untested', evidence_status=None, result=None)
        tested = _idea('gap', question, design=design, revision=2, run_id='gap-run2')
        found = _search_pool(question, [untested, tested])
        self.assertEqual(found['match_class'], 'exact')
        self.assertEqual(len(found['candidates']), 1)
        self.assertEqual(found['candidates'][0]['revision'], 2)
        self.assertEqual({item['revision'] for item in found['candidates'][0]['sibling_runs']}, {1})
        self.assertFalse(found['candidates'][0]['result_conflict'])
        failed = _idea('gap', question, design=design, run_id='gap-failed', study_status='failed',
                       conclusion='failed', result=None)
        rerun = _search_pool(question, [failed, _idea('gap', question, design=design)])
        self.assertEqual(rerun['match_class'], 'exact')
        self.assertEqual(rerun['candidates'][0]['run_id'], 'gap-run')
        self.assertFalse(rerun['candidates'][0]['result_conflict'])
        self.assertIn('gap-failed', {item['run_id'] for item in rerun['candidates'][0]['sibling_runs']})
        window = _search_pool('Reproduce the US overnight gap study over a five-day holding period',
                              [_idea('gap', question, design=design)], reproduce=True)
        self.assertEqual(window['match_class'], 'related')
        self.assertIn('window', window['differences'])
        self.assertIn('source design still needs confirmation', window['response'])
        self.assertIn('No reproduction has been executed', window['next_step'])
        bare = _search_pool(question, [untested], reproduce=True)
        self.assertEqual(bare['match_class'], 'ambiguous')
        self.assertIn('source design still needs confirmation', bare['response'])
        self.assertTrue(bare['reproduction_requested'])

    def test_query_that_does_not_state_the_event_is_related(self):
        # related, not ambiguous: an unstated event is one design difference, not a tie
        # between two compatible studies.
        matched = {'kind': 'matched_control', 'name': 'matched peers', 'column': 'sector_change'}
        pool = [
            _idea('macro', 'How do markets react to central bank interest-rate announcements?', design={
                'universe': 'US market', 'event_definition': 'interest-rate announcement', 'window': 'next close',
                'benchmark': {'kind': 'zero'}}),
            _idea('gap', 'Do overnight US equity gaps persist to the next close relative to matched controls?', design={
                'universe': 'US equities', 'event_definition': 'all overnight gaps', 'window': 'next close',
                'benchmark': matched}),
            _idea('earn', 'How do US stock returns react to earnings announcements versus matched firms?', design={
                'universe': 'US equities', 'event_definition': 'earnings announcements', 'window': 'next close',
                'benchmark': matched}),
        ]
        queries = (
            'How do markets react to central banks?',
            'How do US stock returns react versus matched firms?',
            'How do markets react to central bank research?',
        )
        for query in queries:
            with self.subTest(query=query):
                result = _search_pool(query, pool)
                self.assertEqual(result['match_class'], 'related')
                self.assertIn('event_definition', result['differences'])
                self.assertTrue(result['candidates'][0]['unstated_event'])

    def test_before_and_after_are_different_windows(self):
        saved = 'Does the S&P 500 drift upward in the day before scheduled FOMC announcements?'
        pool = [_idea('fomc', saved, design={
            'universe': 'S&P 500 index', 'event_definition': 'scheduled FOMC announcements', 'window': 'day before',
            'benchmark': {'kind': 'zero'}})]
        self.assertEqual(_search_pool(saved, pool)['match_class'], 'exact')
        swapped = _search_pool(saved.replace('before', 'after'), pool)
        self.assertEqual(swapped['match_class'], 'related')
        self.assertIn('window', swapped['differences'])
        self.assertIn('after', swapped['candidates'][0]['unaccounted_terms'])


class RealPipelineRetrievalTests(unittest.TestCase):
    def test_training_then_holdout_stays_one_idea(self):
        import csv
        import hashlib
        import json
        import os
        import sqlite3
        from pathlib import Path
        from kit import engine, outcomes, profiles
        from kit.store import read
        root = Path(__file__).resolve().parents[1]
        previous_state = os.environ.get('JARVIS_STATE_DIR')
        previous_data = os.environ.get('JARVIS_DATASETS_FILE')
        try:
            with tempfile.TemporaryDirectory(prefix='jarvis-retrieval-pipeline-') as tmp:
                base = Path(tmp)
                state = base / 'state'
                os.environ['JARVIS_STATE_DIR'] = str(state)
                data = base / 'data'
                data.mkdir()
                rows = [{'date': date, 'event_id': f'e{index}', 'cohort': 'c' + str(index % 2),
                         'iv_before': '2', 'iv_after': '3', 'control_iv_change': control,
                         'instrument': f'S{index}', 'event_type': 'addition', 'available_at': date + 'T13:30:00Z'}
                        for index, (date, control) in enumerate(zip(
                            ('2025-01-01', '2025-01-02', '2025-01-03', '2025-01-06', '2025-01-07', '2025-01-08'),
                            ('0.2', '0.3', '0.3', '0.1', '0.4', '0.2')))]
                path = data / 'panel.csv'
                with path.open('w', encoding='utf-8', newline='') as handle:
                    writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
                    writer.writeheader()
                    writer.writerows(rows)
                manifest = data / 'datasets.json'
                manifest.write_text(json.dumps({'panel': {
                    'kind': 'observations', 'path': path.name, 'source': 'retrieval pipeline panel',
                    'version': '1', 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                    'evidence': 'synthetic'}}), encoding='utf-8')
                os.environ['JARVIS_DATASETS_FILE'] = str(manifest.resolve())
                request = read(root / 'examples' / 'index-request.json')
                request.update(round_trip_cost='0.30', event_definition='Probe matched events', evidence_plan=estimate())
                question = request['question']

                def operate(action, **kwargs):
                    result = engine.operate(state, action, **kwargs)
                    self.assertNotEqual(result.get('status'), 'failed', result)
                    return result

                draft = operate('framing', request=request, operation_id='pipeline-frame', topic='index-options')
                self.assertEqual(draft['output']['readiness'], 'review', draft['output'])
                approved = operate('approve', parent=draft['run_id'], hash=draft['output']['brief_sha256'],
                                   reviewer='RETRIEVAL TEST')
                order = operate('order', parent=approved['run_id'])
                operate('split-dataset', dataset_id='panel', training_through='2025-01-03')
                training = operate('study', parent=order['run_id'], dataset_id='panel')
                trained = retrieval.search(state, query=question)
                self.assertEqual(trained['match_class'], 'exact')
                self.assertEqual(len(trained['candidates']), 1)
                self.assertEqual(trained['candidates'][0]['design'].get('partition'), 'training')
                operate('freeze-training', run=training['run_id'], **ready(state, training['run_id']))
                holdout = operate('study', parent=order['run_id'], dataset_id='panel', partition='holdout')
                finished = retrieval.search(state, query=question)
                self.assertEqual(finished['match_class'], 'exact')
                self.assertEqual(len(finished['candidates']), 1)
                representative = finished['candidates'][0]
                self.assertEqual(representative['design'].get('partition'), 'holdout')
                self.assertEqual({item['partition'] for item in representative['sibling_runs']}, {'training'})
                scope = representative['evidence_scope']
                self.assertEqual({row['partition']: row['run_id'] for row in scope['verified_runs']},
                                 {'training': training['run_id'], 'holdout': holdout['run_id']})
                self.assertEqual(scope['missing_partitions'], [])
                self.assertFalse(representative['result_conflict'])
                profile_id = representative['profile_id']
                profiles.revise_profile(
                    state, profile_id, {'hypothesis': 'The same volatility question, recorded again.'},
                    representative['revision'], 'pipeline-hypothesis')
                revised = retrieval.search(state, query=question)
                self.assertEqual(revised['match_class'], 'exact')
                self.assertEqual(len(revised['candidates']), 1)
                self.assertEqual(revised['candidates'][0]['run_id'], representative['run_id'])
                self.assertIn(None, {item['run_id'] for item in revised['candidates'][0]['sibling_runs']})
                journal = sqlite3.connect(state / 'journal.sqlite3')
                journal.execute('DELETE FROM outcome_receipts WHERE run_id=?', (holdout['run_id'],))
                journal.execute('DELETE FROM outcome_index WHERE run_id=?', (holdout['run_id'],))
                journal.commit()
                journal.close()
                statuses = {item['run_id']: item['evidence_status'] for item in outcomes.findings(state)}
                self.assertEqual(statuses[holdout['run_id']], 'unindexed')
                before = sorted(item.relative_to(state).as_posix() for item in state.rglob('*') if item.is_file())
                lunar = retrieval.search(state, query='Does lunar phase predict soybean futures volatility?')
                self.assertEqual(lunar['match_class'], 'new')
                self.assertEqual(lunar['candidates'], [])
                self.assertTrue(lunar['warnings'])
                still = retrieval.search(state, query=question)
                self.assertEqual(still['match_class'], 'exact')
                self.assertEqual(len(still['candidates']), 1)
                holdout_row = still['candidates'][0]
                self.assertEqual(holdout_row['run_id'], holdout['run_id'])
                self.assertEqual(holdout_row['evidence_status'], 'unindexed')
                self.assertIsNone(holdout_row['result'])
                scoped = retrieval.search(state, query=question, design={'partition': 'holdout'})
                self.assertEqual(scoped['candidates'][0]['evidence_scope']['verified_runs'], [])
                self.assertEqual(scoped['candidates'][0]['evidence_scope']['missing_partitions'], ['holdout'])
                training_sibling = next(item for item in holdout_row['sibling_runs'] if item['run_id'] == training['run_id'])
                self.assertEqual(training_sibling['evidence_status'], 'verified')
                after = sorted(item.relative_to(state).as_posix() for item in state.rglob('*') if item.is_file())
                self.assertEqual(before, after)
                reproduced = retrieval.search(state, query=question, reproduce=True)
                self.assertEqual(reproduced['match_class'], 'reproduction')
        finally:
            if previous_state is None:
                os.environ.pop('JARVIS_STATE_DIR', None)
            else:
                os.environ['JARVIS_STATE_DIR'] = previous_state
            if previous_data is None:
                os.environ.pop('JARVIS_DATASETS_FILE', None)
            else:
                os.environ['JARVIS_DATASETS_FILE'] = previous_data


if __name__ == '__main__':
    unittest.main()
