"""Paused ideas leave search by default, are never hidden without a trace, and come back on request."""
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from daily import service
from kit import interpretations, profiles, retrieval

DIVIDEND = 'Does a special dividend lower turnover among utility companies?'
DELETION = 'Does index deletion widen bid-ask spreads for small caps?'
UPGRADE = 'Do analyst upgrades lift airline stock prices?'
GAPS = 'Do US equity overnight gaps fill by the next close?'
SCOPES = (DIVIDEND, DELETION, UPGRADE, GAPS)
POINTER_KEYS = {'profile_id', 'question', 'conclusion'}


def build(state, ideas, skip=()):
    """Save profiles, notes and findings. Skipped keys are absent entirely: no profile, run or note."""
    findings, pids = [], {}
    for idea in ideas:
        if idea['key'] in skip:
            continue
        # Some journals hold deliberate twins. The duplicate gate (tested in test_duplicate_gate) is stood
        # aside here so the saved profiles stay exactly as this file's equivalence checks expect.
        with patch.object(profiles, 'find_duplicates', return_value=[]):
            created = profiles.create_profile(state, 'equity-events',
                                              {'question': idea['question'], 'market': ['equities'], **idea.get('design', {})}, idea['key'])
        pid = pids[idea['key']] = created['profile_id']
        for revision in range(2, idea.get('revisions', 1) + 1):
            profiles.revise_profile(state, pid, {'window': f'window {revision}'}, revision - 1, f"{idea['key']}-r{revision}")
        for number, run in enumerate(idea.get('runs', ())):
            revision = run.get('revision', 1)
            profile = profiles.get_profile(state, pid, revision)
            verified = run.get('verified', True)
            findings.append({
                'profile_id': pid, 'revision': revision, 'profile_sha256': profile['profile_sha256'],
                'run_id': f"{idea['key']}-run{number}", 'question': profile['research']['question'],
                'evidence_status': 'verified' if verified else 'unavailable', 'status': 'ok',
                'result': {'mean': run.get('mean', 0.5), 'n': 40}, 'dataset_id': 'synthetic-v1',
                'partition': run.get('partition', 'training'), 'conclusion': run.get('conclusion', 'unsupported'),
                'rationale': 'synthetic rationale', 'limitations': ['synthetic'], 'revisit': 'new sample',
                'evidence_sha256': f"{idea['key']}-hash{number}"})
        if idea.get('priority'):
            service.remember(state, operation_id=f"{idea['key']}-priority", profile_id=pid, kind='priority',
                             key='priority', value=idea['priority'])
    return findings, pids


class Journal:
    """A temporary journal whose findings are served from memory, everything else is real files."""

    def __init__(self, test, ideas, skip=(), serve_findings=True):
        directory = tempfile.TemporaryDirectory()
        test.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        self.findings, self.pid = build(self.state, ideas, skip)
        if serve_findings:
            patcher = patch.object(retrieval.interpretations, 'recall', side_effect=self.recall)
            patcher.start()
            test.addCleanup(patcher.stop)

    def recall(self, state, **kwargs):
        return {'findings': [dict(f) for f in self.findings], 'profiles': []}

    def search(self, query, **kwargs):
        return retrieval.search(self.state, query=query, **kwargs)

    def pause(self, key, value='paused'):
        service.remember(self.state, operation_id=f'{key}-{value}-{random.random()}', profile_id=self.pid[key],
                         kind='priority', key='priority', value=value)


def honest(result):
    """The result minus the two honesty fields: what must equal a journal without the paused idea."""
    shown = dict(result)
    shown.pop('paused_matches', None)
    shown['coverage'] = {k: v for k, v in result['coverage'].items() if k != 'paused_left_out'}
    shown['warnings'] = [w for w in result['warnings'] if 'paused' not in w]
    return shown


def idea(key, question, *runs, **extra):
    return {'key': key, 'question': question, 'runs': list(runs), **extra}


RUN = {}
JOURNALS = {
    'paused idea is the exact match': (
        [idea('dividend', DIVIDEND, RUN, priority='paused'), idea('deletion', DELETION, RUN)], 'dividend'),
    'paused idea has sibling runs and revisions': (
        [idea('dividend', DIVIDEND, RUN, {'partition': 'holdout'}, {'revision': 2, 'conclusion': 'promising'},
              revisions=2, priority='paused'),
         idea('deletion', DELETION, RUN), idea('upgrade', UPGRADE, RUN)], 'dividend'),
    'paused near-duplicate of an active idea': (
        [idea('gaps', GAPS, RUN), idea('gaps-copy', GAPS, {'conclusion': 'promising'}, priority='paused')], 'gaps-copy'),
    'paused idea with only unverified and no runs': (
        [idea('dividend', DIVIDEND, {'verified': False}, priority='paused'), idea('deletion', DELETION),
         idea('upgrade', UPGRADE, RUN)], 'dividend'),
    'two paused ideas': (
        [idea('dividend', DIVIDEND, RUN, priority='paused'), idea('deletion', DELETION, RUN, priority='paused'),
         idea('upgrade', UPGRADE, RUN)], 'dividend'),
}


class PausedLeavesSearch(unittest.TestCase):
    def queries(self, key_question):
        return (key_question, f'Have we studied this before: {key_question}', *SCOPES)

    def test_default_search_equals_a_journal_without_the_paused_ideas(self):
        for name, (ideas, _paused_key) in JOURNALS.items():
            paused = [i['key'] for i in ideas if i.get('priority') == 'paused']
            with self.subTest(journal=name):
                with_it = Journal(self, ideas)
                without = Journal(self, ideas, skip=paused)
                for query in self.queries(ideas[0]['question']):
                    for kwargs in ({}, {'reproduce': True}, {'design': {'window': 'next day'}}):
                        left = with_it.search(query, **kwargs)
                        right = without.search(query, **kwargs)
                        self.assertEqual(honest(left), honest(right), (name, query, kwargs))
                        self.assertEqual(right['coverage']['paused_left_out'], 0)
                        self.assertEqual(left['coverage']['paused_left_out'], len(paused))
                        listed = {c['profile_id'] for c in left['candidates']}
                        listed |= {s['profile_id'] for c in left['candidates'] for s in c['sibling_runs']}
                        self.assertFalse(listed & {with_it.pid[k] for k in paused})

    def test_randomized_journals_keep_the_equivalence(self):
        rng = random.Random(20260512)
        for trial in range(30):
            ideas = []
            for number, question in enumerate(rng.sample(SCOPES, rng.randint(2, 4))):
                runs = [{'partition': rng.choice(('training', 'holdout')), 'conclusion': rng.choice(('unsupported', 'promising')),
                         'verified': rng.random() < 0.8, 'mean': rng.random()} for _ in range(rng.randint(0, 3))]
                ideas.append(idea(f'i{number}', question, *runs, priority=rng.choice((None, 'paused', 'paused', 'low'))))
                if rng.random() < 0.3:  # a near-duplicate that may sit on either side of the pause
                    ideas.append(idea(f'i{number}b', question, {'conclusion': 'promising'}, priority=rng.choice((None, 'paused'))))
            paused = [i['key'] for i in ideas if i.get('priority') == 'paused']
            with_it, without = Journal(self, ideas), Journal(self, ideas, skip=paused)
            for query in rng.sample(SCOPES, 2) + [ideas[0]['question']]:
                with self.subTest(trial=trial, query=query):
                    self.assertEqual(honest(with_it.search(query)), honest(without.search(query)))

    def test_include_paused_restores_the_full_history(self):
        for name, (ideas, key) in JOURNALS.items():
            with self.subTest(journal=name):
                journal = Journal(self, ideas)
                everything = Journal(self, [dict(i, priority=None) for i in ideas])
                question = next(i['question'] for i in ideas if i['key'] == key)
                shown = journal.search(question, include_paused=True)
                self.assertNotIn('paused_matches', shown)
                self.assertEqual(shown['coverage']['paused_left_out'], 0)
                self.assertEqual({c['profile_id'] for c in shown['candidates']} & set(journal.pid.values()),
                                 {c['profile_id'] for c in everything.search(question)['candidates']} & set(journal.pid.values()))
                # priority is the only thing the pause notes add to a candidate
                plain = everything.search(question)
                for field in ('match_class', 'differences', 'response', 'next_step', 'warnings'):
                    self.assertEqual(shown[field], plain[field], field)
                self.assertEqual([c['sibling_runs'] for c in shown['candidates']],
                                 [c['sibling_runs'] for c in plain['candidates']])

    def test_exact_match_that_is_paused_becomes_new_with_a_pointer_not_a_candidate(self):
        ideas, _ = JOURNALS['paused idea is the exact match']
        journal = Journal(self, ideas)
        found = journal.search(DIVIDEND)
        self.assertEqual(found['match_class'], 'new')
        self.assertEqual(found['candidates'], [])
        self.assertEqual(found['coverage']['paused_left_out'], 1)
        self.assertEqual(len(found['paused_matches']), 1)
        self.assertTrue(any('include_paused' in w for w in found['warnings']))
        self.assertEqual(journal.search(DIVIDEND, include_paused=True)['match_class'], 'exact')

    def test_pointer_list_holds_three_fields_and_only_real_matches(self):
        ideas, _ = JOURNALS['paused idea has sibling runs and revisions']
        journal = Journal(self, ideas)
        found = journal.search(DIVIDEND)
        pointer, = found['paused_matches']
        self.assertEqual(set(pointer), POINTER_KEYS)
        self.assertEqual(pointer['profile_id'], journal.pid['dividend'])
        self.assertEqual(pointer['question'], DIVIDEND)
        self.assertIsInstance(pointer['conclusion'], str)
        flattened = repr(found['paused_matches'])
        for leaked in ('synthetic-v1', 'mean', 'hash', 'holdout', 'run0', 'window'):
            self.assertNotIn(leaked, flattened)
        # A query the paused idea does not match leaves the count but no pointer.
        other = journal.search(GAPS)
        self.assertEqual(other['paused_matches'], [])
        self.assertEqual(other['coverage']['paused_left_out'], 1)
        self.assertTrue(any('include_paused' in w for w in other['warnings']))

    def test_pointer_does_not_feed_classification(self):
        ideas, _ = JOURNALS['paused near-duplicate of an active idea']
        journal = Journal(self, ideas)
        without = Journal(self, ideas, skip=['gaps-copy'])
        self.assertEqual(honest(journal.search(GAPS)), honest(without.search(GAPS)))
        self.assertTrue(journal.search(GAPS)['paused_matches'])

    def test_resume_brings_the_idea_back_on_the_next_search(self):
        ideas, _ = JOURNALS['paused idea is the exact match']
        for value in ('high', 'normal', 'low'):
            with self.subTest(value=value):
                journal = Journal(self, ideas)
                self.assertEqual(journal.search(DIVIDEND)['candidates'], [])
                journal.pause('dividend', value)
                back = journal.search(DIVIDEND)
                self.assertEqual(back['match_class'], 'exact')
                self.assertEqual(back['candidates'][0]['profile_id'], journal.pid['dividend'])
                self.assertEqual(back['coverage']['paused_left_out'], 0)
                self.assertEqual(back['paused_matches'], [])
                self.assertFalse(any('paused' in w for w in back['warnings']))
                journal.pause('dividend', 'paused')
                self.assertEqual(journal.search(DIVIDEND)['candidates'], [])

    def test_include_paused_must_be_boolean(self):
        journal = Journal(self, JOURNALS['two paused ideas'][0])
        with self.assertRaises(ValueError):
            journal.search(DIVIDEND, include_paused='yes')

    def test_direct_lookups_still_reach_a_paused_idea(self):
        ideas, _ = JOURNALS['paused idea is the exact match']
        journal = Journal(self, ideas, serve_findings=False)
        pid = journal.pid['dividend']
        profile = profiles.get_profile(journal.state, pid)
        self.assertEqual(profile['research']['question'], DIVIDEND)
        def resolved(state, profile_id=None, run_id=None, stored=None):
            return [(dict(f, evidence_status='verified', conclusion='unsupported'), None) for f in journal.findings
                    if profile_id in (None, f['profile_id']) and run_id in (None, f['run_id'])]

        with patch.object(interpretations, 'resolved_findings', side_effect=resolved):
            by_profile = interpretations.recall(journal.state, profile_id=pid)
            by_run = interpretations.recall(journal.state, run_id='dividend-run0')
            self.assertEqual([f['run_id'] for f in by_profile['findings']], ['dividend-run0'])
            self.assertEqual([f['run_id'] for f in by_run['findings']], ['dividend-run0'])
            self.assertIn(pid, {p['profile_id'] for p in by_profile['profiles']})
            self.assertNotIn('paused_left_out', by_profile)
            # What the server passes for a free-text query alone: paused ideas stay out, and are counted.
            quiet = interpretations.recall(journal.state, query='dividend', include_paused=False)
            self.assertEqual(quiet['findings'], [])
            self.assertEqual(quiet['profiles'], [])
            self.assertEqual(quiet['paused_left_out'], 1)


if __name__ == '__main__':
    unittest.main()
