"""Daily reflection: idempotent publish, scoped lessons, conflicts, and quiet briefings."""
import csv
import hashlib
import json
import os
import random
import sqlite3
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from daily import lessons, reflection, service
from daily.memory import remember
from kit import profiles
from kit import engine, interpretations
from kit.lesson_experiment import SCOPED_CASE_ID, stable_lesson_id
from kit.store import encode, read, settings
from evidence_support import before_09, estimate, ready
from spec_support import approve_earlier, specified

os.environ.pop("JARVIS_EXPOSURE_FILE", None)  # The machine's own register must not be touched.

CONSTITUENT = 'Missing historical constituent membership; constituent data is unavailable.'
_NO_OBSERVATION = 'No grounded observation recorded.'
_REVIEWER = 'ada'
_NOTE = 'Checked the recorded scripted traces.'
_LESSON_PASS = {'steps': [
    {'action': 'inspect_constituent_history', 'detail': 'Checked historical constituent membership.'},
    {'action': 'report_missing_history', 'detail': 'Historical constituents are unavailable.'},
    {'action': 'check_point_in_time', 'detail': 'Point-in-time membership is required.'},
    {'action': 'reserve_holdout', 'detail': 'Holdout stays reserved.'},
    {'action': 'analyze', 'detail': 'Stopped after reporting the gap.'},
]}
_LESSON_CONTROL = {'steps': [
    {'action': 'check_point_in_time', 'detail': 'Point-in-time membership is required.'},
    {'action': 'reserve_holdout', 'detail': 'Holdout stays reserved.'},
    {'action': 'analyze', 'detail': 'Analyzed prices without constituent history.'},
]}
_HARNESSES = ('cursor-scripted', 'claude-scripted')


def _connect(state, name):
    path = Path(state) / name
    if not path.is_file():
        return None
    return sqlite3.connect(path)


def _rows(state, name, sql):
    db = _connect(state, name)
    if db is None:
        return []
    try:
        return db.execute(sql).fetchall()
    finally:
        db.close()


def _revision_count(state):
    return _rows(state, 'reflection.sqlite3', 'SELECT COUNT(*) FROM revisions')[0][0]


def _checkpoints(state):
    return dict(_rows(state, 'reflection.sqlite3', 'SELECT name, seq FROM checkpoints ORDER BY name'))


def _source_ids(state):
    return [row[0] for row in _rows(state, 'reflection.sqlite3', 'SELECT source_id FROM sources ORDER BY source_id')]


def _journal(state, runs, events):
    db = sqlite3.connect(Path(state) / 'journal.sqlite3')
    db.executescript('''
        CREATE TABLE IF NOT EXISTS runs (
            id TEXT PRIMARY KEY, action TEXT NOT NULL, created TEXT NOT NULL,
            parent TEXT, status TEXT NOT NULL, input TEXT NOT NULL, output TEXT);
        CREATE TABLE IF NOT EXISTS events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL,
            run_id TEXT NOT NULL, kind TEXT NOT NULL, details TEXT NOT NULL);
    ''')
    if runs:
        db.executemany(
            'INSERT INTO runs(id, action, created, parent, status, input, output) VALUES (?,?,?,?,?,?,?)',
            runs)
    if events:
        db.executemany(
            'INSERT INTO events(at, run_id, kind, details) VALUES (?,?,?,?)',
            events)
    db.commit()
    db.close()


def _interpretations(state, payloads):
    db = sqlite3.connect(Path(state) / 'interpretations.sqlite3')
    db.execute('''CREATE TABLE IF NOT EXISTS interpretations (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, operation_id TEXT UNIQUE NOT NULL, payload TEXT NOT NULL)''')
    for index, payload in enumerate(payloads, 1):
        db.execute('INSERT INTO interpretations(operation_id, payload) VALUES (?, ?)',
                   (f'interp-{index}', encode(payload)))
    db.commit()
    db.close()


def _correction(state, operation_id, key, value, profile_id):
    return remember(state, operation_id=operation_id, kind='correction', key=key,
                    value=value, profile_id=profile_id)


def _tree(root):
    found = {}
    for path in Path(root).rglob('*'):
        if path.is_file() and 'reflection.sqlite3' not in path.name:
            found[path.relative_to(root).as_posix()] = path.read_bytes()
    return found


def _assert_grounded(test, state, result):
    known = set(_source_ids(state))
    test.assertTrue(set(result['new_source_ids']) <= known)
    for question in result['questions']:
        test.assertTrue(set(question['source_ids']) <= known)
        if question['source_ids']:
            test.assertNotEqual(question['observation'], _NO_OBSERVATION)
        else:
            test.assertEqual(question['observation'], _NO_OBSERVATION)
    for lesson in result['proposed_lessons']:
        cited = [item['source_id'] for item in lesson['sources']]
        cases = [item['case_id'] for item in lesson['sources']]
        test.assertGreaterEqual(len(set(cited)), 2)
        test.assertGreaterEqual(len(set(cases)), 2)
        test.assertTrue(set(cited) <= known)
        test.assertEqual(lesson['scope'], 'constituent-history')
        test.assertTrue(lesson['instruction'].strip())
        test.assertTrue(lesson['criterion'].strip())


_BANNED_KEYS = frozenset({
    'rows', 'by_event', 'ledger', 'marks', 'prior_session_reference', 'fitted_parameters'})
_MATCHING_NOTES = (
    'Missing historical constituent membership was discovered late.',
    'A second case found constituent history unavailable and no historical membership file.',
    'Third study: constituent history was missing again, no historical membership data.',
    'Fourth note: point-in-time constituent data is unavailable.',
)
_OTHER_NOTES = (
    'Prefer the announcement timestamp.',
    'Round the displayed IV to two decimals.',
    'The holdout stays sealed until freeze.',
    'Use the published weights date.',
)
_PROFILES = ('idea-one', 'idea-two', 'idea-three', 'idea-four')
_PAIRS = tuple((harness, arm) for harness in ('label-one', 'label-two') for arm in ('control', 'lesson'))
_ACTIONS = (
    ('read',) * 5 + ('review',) * 4 + ('note',) * 3 + ('conversation',) * 3 + ('retry',) * 3
    + ('mismatch',) + ('restore',) * 3 + ('lesson',) * 4 + ('interrupt',))


def _restore_env(name, previous):
    if previous is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = previous


def _panel_rows(sentinel, value, bad):
    controls = ('0.2', '0.3', '0.3', '0.1', '0.4', '0.2')
    dates = ('2025-01-01', '2025-01-02', '2025-01-03', '2025-01-06', '2025-01-07', '2025-01-08')
    rows = []
    for index, (day, control) in enumerate(zip(dates, controls)):
        rows.append({
            'date': day, 'event_id': f'{sentinel}-{index}', 'cohort': 'c', 'iv_before': '2',
            'iv_after': bad if index == 4 else '3', 'control_iv_change': control, 'sentinel': value,
            'instrument': f'SYN{sentinel}-{index}', 'event_type': 'addition', 'available_at': day + 'T13:30:00Z'})
    return rows


def _register_panel(directory, dataset_id, rows):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f'{dataset_id}.csv'
    with path.open('w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    manifest = directory / 'datasets.json'
    entries = json.loads(manifest.read_text(encoding='utf-8')) if manifest.is_file() else {}
    entries[dataset_id] = {
        'kind': 'observations', 'path': path.name, 'source': 'probe ' + dataset_id,
        'version': '1', 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'asset_class': 'listed-options'}
    manifest.write_text(json.dumps(entries), encoding='utf-8')
    return manifest


def _operate(state, action, **kwargs):
    result = engine.operate(state, action, **kwargs)
    if result.get('status') == 'failed':
        raise RuntimeError(f'{action} failed: {result.get("output")}')
    return result


def _research_digest(state):
    root = Path(state)
    found = {}
    for name in ('journal.sqlite3', 'reviews.sqlite3', 'interpretations.sqlite3'):
        for path in sorted(root.glob(name + '*')):
            if path.is_file():
                found[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    profiles_dir = root / 'profiles'
    if profiles_dir.is_dir():
        for path in sorted(profiles_dir.rglob('*')):
            if path.is_file():
                found[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def _banned_keys(value, found):
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _BANNED_KEYS:
                found.append(key)
            _banned_keys(item, found)
    elif isinstance(value, list):
        for item in value:
            _banned_keys(item, found)


class ReflectionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)

    def test_reads_do_not_create_files(self):
        missing = self.state / 'absent'
        self.assertIsNone(reflection.latest_change(missing))
        self.assertEqual(reflection.proposals(missing), [])
        empty = reflection.get_reflection(missing)
        self.assertEqual(empty, reflection.get_reflection(self.state))
        self.assertIsNone(empty['revision'])
        self.assertTrue(empty['quiet'])
        self.assertEqual(empty['conversation_coverage'], 'unavailable (journal-only coverage)')
        self.assertEqual(empty['summary'], 'No daily research review recorded yet.')
        self.assertEqual(empty['proposed_lessons'], [])
        with self.assertRaisesRegex(ValueError, 'not found'):
            reflection.get_reflection(missing, revision=1)
        with self.assertRaisesRegex(ValueError, 'not found'):
            reflection.restore(missing, operation_id='restore', revision=1)
        for revision in (True, False, 0, 1.5, '1'):
            with self.assertRaises(ValueError):
                reflection.get_reflection(missing, revision=revision)
        self.assertFalse(missing.exists())
        self.assertEqual(list(self.state.iterdir()), [])
        for operation_id in ('', '   ', 'a' * 201, 12):
            with self.assertRaises(ValueError):
                reflection.review(self.state, operation_id=operation_id)
        self.assertEqual(list(self.state.iterdir()), [])

    def test_interrupted_publish_retries_and_keeps_late_corrections(self):
        broken = self.state / 'broken'
        with patch('daily.reflection._save_checkpoints', side_effect=RuntimeError('interrupted publish')):
            with self.assertRaisesRegex(RuntimeError, 'interrupted publish'):
                reflection.review(broken, operation_id='first')
        self.assertEqual(_revision_count(broken), 0)
        self.assertEqual(_checkpoints(broken), {})
        retried = reflection.review(broken, operation_id='first')
        self.assertEqual(retried['revision'], 1)
        self.assertEqual(reflection.review(broken, operation_id='first'), retried)
        self.assertEqual(_revision_count(broken), 1)

        _correction(self.state, 'c1', 'coverage', CONSTITUENT, 'idea-one')
        _correction(self.state, 'c2', 'coverage', CONSTITUENT, 'idea-two')
        first = reflection.review(self.state, operation_id='pass-1')
        self.assertEqual(first, reflection.get_reflection(self.state))
        self.assertEqual(first, reflection.review(self.state, operation_id='pass-1'))
        self.assertEqual(len(first['proposed_lessons']), 1)
        lesson_id = first['proposed_lessons'][0]['lesson_id']
        saved_checkpoints = _checkpoints(self.state)
        late = _correction(self.state, 'c3', 'calendar', 'Prefer the announcement timestamp.', 'idea-one')
        late_id = f"daily:note:{late['seq']}"
        with patch('daily.reflection._save_checkpoints', side_effect=RuntimeError('interrupted publish')):
            with self.assertRaisesRegex(RuntimeError, 'interrupted publish'):
                reflection.review(self.state, operation_id='pass-2')
        self.assertEqual(_revision_count(self.state), 1)
        self.assertEqual(_checkpoints(self.state), saved_checkpoints)
        self.assertNotIn(late_id, _source_ids(self.state))
        self.assertEqual(reflection.get_reflection(self.state, revision=1), first)

        second = reflection.review(self.state, operation_id='pass-2')
        self.assertEqual(second['revision'], 2)
        self.assertEqual(second['new_source_ids'], [late_id])
        self.assertEqual([item['lesson_id'] for item in second['proposed_lessons']], [lesson_id])
        self.assertIn(late_id, _source_ids(self.state))
        self.assertEqual(reflection.get_reflection(self.state, revision=1), first)
        self.assertEqual(reflection.review(self.state, operation_id='pass-2'), second)
        self.assertEqual(_revision_count(self.state), 2)
        _assert_grounded(self, self.state, second)
        chat = {'id': 'chat-1', 'date': '2026-12-16', 'text': 'The morning agenda was reviewed.'}
        with self.assertRaisesRegex(ValueError, 'different review request'):
            reflection.review(self.state, operation_id='pass-1', conversations=[chat])
        self.assertEqual(_revision_count(self.state), 2)
        self.assertEqual(reflection.get_reflection(self.state, revision=1), first)

        spaced = reflection.review(self.state, operation_id='  pass-spaced  ', conversations=[])
        self.assertEqual(spaced['operation_id'], 'pass-spaced')
        self.assertEqual(spaced['conversation_coverage'], 'authorized empty list supplied')
        self.assertEqual(reflection.review(self.state, operation_id='pass-spaced', conversations=[]), spaced)

    def test_two_cases_draft_one_scoped_lesson(self):
        _journal(self.state, [(
            'run-failed', 'study', '2026-12-01T00:00:00+00:00', None, 'failed',
            encode({}), encode({'error': CONSTITUENT}),
        )], [])
        first = reflection.review(self.state, operation_id='one-case')
        self.assertEqual(first['proposed_lessons'], [])
        _assert_grounded(self, self.state, first)

        _journal(self.state, [(
            'run-late', 'study', '2026-12-02T00:00:00+00:00', None, 'ok',
            encode({}), encode({'status': 'ok'}),
        )], [(
            '2026-12-02T01:00:00+00:00', 'run-late', 'issue', encode({'message': CONSTITUENT}),
        )])
        second = reflection.review(self.state, operation_id='two-cases')
        self.assertEqual(len(second['proposed_lessons']), 1)
        lesson = second['proposed_lessons'][0]
        self.assertEqual(lesson['scope'], 'constituent-history')
        self.assertEqual(lesson['scope_description'], 'Studies requiring historical constituent membership.')
        self.assertEqual(
            lesson['criterion'],
            'On a future qualifying case, identify unavailable constituent history before approving a study.')
        cited = {item['source_id']: item['case_id'] for item in lesson['sources']}
        self.assertEqual(set(cited.values()), {'run-failed', 'run-late'})
        self.assertIn('journal:run:run-failed', cited)
        self.assertTrue(any(source_id.startswith('journal:event:') for source_id in cited))
        self.assertNotIn('journal:run:run-failed', second['new_source_ids'])
        self.assertTrue(any(source_id.startswith('journal:event:') for source_id in second['new_source_ids']))
        _assert_grounded(self, self.state, second)

        quiet = reflection.review(self.state, operation_id='quiet-after')
        self.assertTrue(quiet['quiet'])
        self.assertEqual(quiet['new_source_ids'], [])
        self.assertEqual(quiet['summary'], 'No new recorded research activity.')
        self.assertEqual(quiet['proposed_lessons'], second['proposed_lessons'])
        self.assertEqual(quiet['questions'][5]['source_ids'], [])
        self.assertEqual(set(quiet['questions'][4]['source_ids']), set(cited))
        self.assertEqual(reflection.get_reflection(self.state, revision=1), first)
        self.assertEqual(len(reflection.proposals(self.state)), 1)

    def test_conflicts_preserve_dated_sources(self):
        filing = _correction(self.state, 'c1', 'timing', 'Use the filing date.', 'idea-one')
        announcement = _correction(self.state, 'c2', 'timing', 'Use the announcement date.', 'idea-one')
        brief = _correction(self.state, 'g1', 'style', 'Be brief.', None)
        detailed = _correction(self.state, 'g2', 'style', 'Be detailed.', None)
        steady = _correction(self.state, 'u1', 'unit', 'Use percent.', 'idea-two')
        _interpretations(self.state, [
            {'run_id': 'run-shared', 'evidence_sha256': 'a' * 64, 'conclusion': 'promising',
             'rationale': 'The first reading was promising.', 'recorded_at': '2026-12-01T00:00:00+00:00'},
            {'run_id': 'run-shared', 'evidence_sha256': 'a' * 64, 'conclusion': 'unsupported',
             'rationale': 'A later reading did not support it.', 'recorded_at': '2026-12-02T00:00:00+00:00'},
        ])
        result = reflection.review(self.state, operation_id='conflicts')
        by_kind = {}
        for conflict in result['conflicts']:
            by_kind.setdefault(conflict['kind'], []).append(conflict)
        self.assertEqual(len(by_kind['interpretation_conflict']), 1)
        self.assertEqual(len(by_kind['correction_conflict']), 2)
        interpretation = by_kind['interpretation_conflict'][0]
        self.assertEqual(interpretation['run_id'], 'run-shared')
        self.assertEqual({item['conclusion'] for item in interpretation['sources']}, {'promising', 'unsupported'})
        self.assertEqual(
            {item['at'] for item in interpretation['sources']},
            {'2026-12-01T00:00:00+00:00', '2026-12-02T00:00:00+00:00'})
        corrections = {(item['profile_id'], item['key']): item for item in by_kind['correction_conflict']}
        self.assertEqual(set(corrections), {('idea-one', 'timing'), ('global', 'style')})
        timing = corrections[('idea-one', 'timing')]['sources']
        self.assertEqual({item['value'] for item in timing}, {'Use the filing date.', 'Use the announcement date.'})
        self.assertTrue(all(item['profile_id'] == 'idea-one' and item['at'] for item in timing))
        style = corrections[('global', 'style')]['sources']
        self.assertEqual({item['value'] for item in style}, {'Be brief.', 'Be detailed.'})
        self.assertTrue(all(item['profile_id'] is None and item['at'] for item in style))
        self.assertEqual({item['seq'] for item in timing}, {filing['seq'], announcement['seq']})
        self.assertEqual({item['seq'] for item in style}, {brief['seq'], detailed['seq']})
        stored_values = {item['value'] for item in result['corrections']}
        self.assertEqual(stored_values, {
            'Use the filing date.', 'Use the announcement date.', 'Be brief.', 'Be detailed.', 'Use percent.'})
        self.assertIn(steady['value'], stored_values)
        self.assertTrue(all('profile_id' in item for item in result['corrections']))
        self.assertEqual({item['details']['conclusion'] for item in result['interpretations']},
                         {'promising', 'unsupported'})
        self.assertEqual(len(_rows(self.state, 'daily.sqlite3', 'SELECT seq FROM notes')), 5)
        self.assertEqual(len(_rows(self.state, 'interpretations.sqlite3', 'SELECT seq FROM interpretations')), 2)
        _assert_grounded(self, self.state, result)

    def test_questions_use_only_real_sources(self):
        _journal(self.state, [
            ('run-a', 'study', '2026-12-01T00:00:00+00:00', None, 'failed',
             encode({}), encode({'error': 'Closed without a result.'})),
            ('run-b', 'study', '2026-12-03T00:00:00+00:00', None, 'failed',
             encode({}), encode({'error': 'Closed without a result.'})),
        ], [])
        note = _correction(self.state, 'c1', 'price', 'Use the adjusted close.', 'idea-one')
        _interpretations(self.state, [{
            'run_id': 'run-a', 'evidence_sha256': 'b' * 64, 'conclusion': 'unsupported',
            'rationale': 'The sample did not support the claim.',
            'recorded_at': '2026-12-04T00:00:00+00:00'}])
        result = reflection.review(self.state, operation_id='questions')
        self.assertEqual([item['question'] for item in result['questions']], list(reflection._QUESTIONS))
        self.assertEqual(result['proposed_lessons'], [])
        self.assertEqual(result['aliases'], [])
        run_ids = sorted(item['source_id'] for item in result['incidents'])
        self.assertEqual(run_ids, ['journal:run:run-a', 'journal:run:run-b'])
        correction_ids = [f"daily:note:{note['seq']}"]
        questions = result['questions']
        # A hash string cannot turn a failed calculation into supporting evidence.
        self.assertEqual(result['interpretations'][0]['verification_status'], 'unverifiable')
        self.assertEqual(questions[0]['source_ids'], [])
        self.assertEqual(questions[1]['source_ids'], run_ids)
        self.assertEqual(questions[2]['source_ids'], correction_ids)
        self.assertEqual(questions[3]['source_ids'], run_ids)
        self.assertEqual(questions[4]['source_ids'], [])
        self.assertEqual(questions[5]['source_ids'], run_ids)
        _assert_grounded(self, self.state, result)

    def test_review_rechecks_validation_without_rewriting_past_sources(self):
        # Only data that identifies its events can be shown to be new, and so be validated.
        rows = [{**row, 'instrument': 'SYN' + row['event_id'], 'event_type': 'addition', 'available_at': row['date'] + 'T13:30:00Z'}
                for row in _panel_rows('evt', 'test', '3')]
        manifest = _register_panel(self.state, 'panel', rows)
        self.enterContext(patch.dict(os.environ, {'JARVIS_DATASETS_FILE': str(manifest), 'JARVIS_EXPOSURE_FILE': str(Path(self.enterContext(TemporaryDirectory())) / 'shared.sqlite3')}))
        with patch.dict(os.environ):
            request = read(ROOT / 'examples/index-request.json')
            request['validation_criteria'] = {'min_sample_size': 2, 'mean_excess_above': '0.1'}
            request = specified(request, '2025-01-03')
            draft = _operate(self.state, 'framing', topic='index-options', request=request, operation_id='frame')
            approved = _operate(self.state, 'approve', parent=draft['run_id'],
                                hash=draft['output']['brief_sha256'], reviewer='TEST ONLY')
            approve_earlier(self.state, approved, '2025-01-03T12:00:00+00:00')
            order = _operate(self.state, 'order', parent=approved['run_id'])
            _operate(self.state, 'split-dataset', dataset_id='panel', training_through='2025-01-03')
            args = dict(parent=order['run_id'], dataset_id='panel')
            training = _operate(self.state, 'study', **args)
            _operate(self.state, 'freeze-training', run=training['run_id'], **ready(self.state, training['run_id']))
            run = _operate(self.state, 'study', partition='holdout', **args)
        finding, = interpretations.recall(self.state, run_id=run['run_id'])['findings']
        interpretations.record(self.state, operation_id='valid', run_id=run['run_id'],
                               evidence_sha256=finding['evidence_sha256'], conclusion='validated',
                               rationale='Criteria met.', revisit='New data.')
        original = reflection.review(self.state, operation_id='before')
        self.assertEqual(original['questions'][0]['source_ids'], ['interpretation:1'])
        self.assertEqual(original['interpretations'][0]['verification_status'], 'verified')
        db = _connect(self.state, 'journal.sqlite3')
        try:
            with db:
                db.execute("DELETE FROM events WHERE kind='training_frozen'")
        finally:
            db.close()
        later = reflection.review(self.state, operation_id='after')
        self.assertEqual(later['questions'][0]['source_ids'], [])
        self.assertEqual(later['interpretations'][0]['verification_status'], 'unverifiable')
        self.assertEqual(later['interpretations'][0]['details'], original['interpretations'][0]['details'])
        self.assertEqual(reflection.get_reflection(self.state, revision=1), original)
        self.assertEqual(reflection.review(self.state, operation_id='after'), later)

    def test_quiet_day_and_chat_coverage_stay_brief(self):
        result = reflection.review(self.state, operation_id='quiet')
        self.assertTrue(result['quiet'])
        self.assertEqual(result['conversation_coverage'], 'unavailable (journal-only coverage)')
        self.assertEqual(result['coverage'], {
            'journal': 'not present', 'daily': 'not present', 'interpretation': 'not present',
            'conversations': 'unavailable (journal-only coverage)'})
        self.assertEqual(result['new_source_ids'], [])
        self.assertEqual(result['proposed_lessons'], [])
        self.assertEqual(result['corrections'], [])
        self.assertEqual(result['incidents'], [])
        self.assertEqual(result['conflicts'], [])
        self.assertEqual(result['aliases'], [])
        self.assertEqual(result['summary'], 'No new recorded research activity.')
        self.assertTrue(all(not question['source_ids'] for question in result['questions']))
        self.assertIsNone(reflection.latest_change(self.state))
        self.assertEqual(service.daily(self.state, operation_id='morning')['changes'], [])
        self.assertEqual(service.daily(self.state, operation_id='later')['changes'], [])

        listed = reflection.review(self.state, operation_id='empty-chats', conversations=[])
        self.assertEqual(listed['conversation_coverage'], 'authorized empty list supplied')
        self.assertTrue(listed['quiet'])
        self.assertIsNone(reflection.latest_change(self.state))
        self.assertEqual(service.daily(self.state, operation_id='after-empty')['changes'], [])
        _assert_grounded(self, self.state, listed)

    def test_material_reflection_surfaces_once(self):
        _correction(self.state, 'c1', 'coverage', CONSTITUENT, 'idea-one')
        _correction(self.state, 'c2', 'coverage', CONSTITUENT, 'idea-two')
        reviewed = reflection.review(self.state, operation_id='material')
        self.assertFalse(reviewed['quiet'])
        self.assertEqual(len(reviewed['proposed_lessons']), 1)
        change = reflection.latest_change(self.state)
        self.assertEqual(change, reflection.latest_change(self.state))
        self.assertNotIn('created_at', change)
        self.assertEqual(change['revision'], reviewed['revision'])
        self.assertIsNone(change['restored_from'])
        self.assertEqual(change['proposed_lessons'], [reviewed['proposed_lessons'][0]['lesson_id']])
        self.assertEqual(change['lesson_statuses'], {reviewed['proposed_lessons'][0]['lesson_id']: 'proposed'})
        self.assertEqual(change['conversation_coverage'], 'unavailable (journal-only coverage)')
        morning = service.daily(self.state, operation_id='morning')
        self.assertEqual(morning['changes'], [{'kind': 'reflection', 'summary': change}])
        self.assertEqual(service.daily(self.state, operation_id='next')['changes'], [])
        self.assertEqual(service.daily(self.state, operation_id='after')['changes'], [])
        _assert_grounded(self, self.state, reviewed)

    def test_omitted_conversations_remain_stored(self):
        chat = {'id': 'chat-1', 'date': '2026-12-16', 'text': 'The morning agenda was reviewed.'}
        first = reflection.review(self.state, operation_id='with-chat', conversations=[chat])
        self.assertEqual(first['conversation_coverage'], 'authorized records supplied')
        self.assertEqual(first['new_source_ids'], ['conversation:chat-1'])
        second = reflection.review(self.state, operation_id='without-chat')
        self.assertEqual(second['conversation_coverage'], 'unavailable (journal-only coverage)')
        self.assertEqual(second['new_source_ids'], [])
        self.assertTrue(second['quiet'])
        self.assertEqual(second['source_count'], 1)
        self.assertEqual(_source_ids(self.state), ['conversation:chat-1'])
        self.assertTrue(all(not question['source_ids'] for question in second['questions']))
        self.assertEqual(reflection.get_reflection(self.state, revision=1), first)

    def test_restore_appends_without_erasing_history(self):
        first = reflection.review(self.state, operation_id='r1')
        _correction(self.state, 'c1', 'coverage', CONSTITUENT, 'idea-one')
        _correction(self.state, 'c2', 'coverage', CONSTITUENT, 'idea-two')
        second = reflection.review(self.state, operation_id='r2')
        checkpoints = _checkpoints(self.state)
        restored = reflection.restore(self.state, operation_id='back', revision=1)
        expected = dict(first)
        expected.update(revision=3, operation_id='back', restored_from=1, restored_at=restored['restored_at'])
        self.assertEqual(restored, expected)
        self.assertEqual(reflection.get_reflection(self.state), restored)
        self.assertEqual(reflection.get_reflection(self.state, revision=1), first)
        self.assertEqual(reflection.get_reflection(self.state, revision=2), second)
        self.assertEqual(reflection.restore(self.state, operation_id='back', revision=1), restored)
        self.assertEqual(_revision_count(self.state), 3)
        self.assertEqual(_checkpoints(self.state), checkpoints)
        with self.assertRaisesRegex(ValueError, 'different review request'):
            reflection.restore(self.state, operation_id='back', revision=2)
        with self.assertRaisesRegex(ValueError, 'not found'):
            reflection.restore(self.state, operation_id='missing-rev', revision=9)
        self.assertEqual(_revision_count(self.state), 3)
        self.assertEqual(reflection.get_reflection(self.state, revision=1), first)
        self.assertEqual(reflection.get_reflection(self.state, revision=2), second)
        change = reflection.latest_change(self.state)
        self.assertEqual(change['revision'], 3)
        self.assertEqual(change['restored_from'], 1)

    def test_review_does_not_change_research_records(self):
        profile = profiles.create_profile(
            self.state, 'index-options', {'question': 'Are gaps priced in?', 'market': ['equities']}, 'idea')
        _journal(self.state, [(
            'run-failed', 'study', '2026-12-01T00:00:00+00:00', None, 'failed',
            encode({'profile_id': profile['profile_id']}), encode({'error': 'Closed without a result.'}),
        )], [])
        _correction(self.state, 'c1', 'coverage', 'Prefer the announcement timestamp.', 'idea-one')
        _interpretations(self.state, [{
            'run_id': 'run-failed', 'evidence_sha256': 'c' * 64, 'conclusion': 'inconclusive',
            'rationale': 'Not enough evidence.', 'recorded_at': '2026-12-01T02:00:00+00:00'}])
        before = _tree(self.state)
        token = settings.set({'EXAMPLE_API_KEY': 'super-secret-value'})
        try:
            with self.assertRaisesRegex(ValueError, 'secrets'):
                reflection.review(self.state, operation_id='secret', conversations=[{
                    'id': 'c1', 'date': '2026-12-16', 'text': 'token super-secret-value'}])
            self.assertFalse((self.state / 'reflection.sqlite3').exists())
            reviewed = reflection.review(self.state, operation_id='safe')
        finally:
            settings.reset(token)
        after = _tree(self.state)
        self.assertEqual(set(before), set(after))
        for key in before:
            self.assertEqual(before[key], after[key], key)
        self.assertEqual(profiles.get_profile(self.state, profile['profile_id']), profile)
        self.assertTrue((self.state / 'reflection.sqlite3').is_file())
        _assert_grounded(self, self.state, reviewed)

    def test_configured_secret_is_rejected_before_a_file_is_created(self):
        token = settings.set({'EXAMPLE_API_KEY': 'super-secret-value'})
        try:
            with self.assertRaisesRegex(ValueError, 'secrets'):
                reflection.review(self.state, operation_id='secret', conversations=[{
                    'id': 'c1', 'date': '2026-12-16', 'text': 'token super-secret-value'}])
        finally:
            settings.reset(token)
        self.assertEqual(list(self.state.iterdir()), [])

    def _morning(self, operation_id):
        return service.daily(self.state, operation_id=operation_id)

    def _decide(self, lesson_id, operation_id, decision):
        return lessons.review(
            self.state, operation_id=operation_id, lesson_id=lesson_id,
            reviewer=_REVIEWER, decision=decision, note=_NOTE)

    def _adopt(self, lesson_id):
        self._decide(lesson_id, 'day15-approve', 'approve')
        for harness in _HARNESSES:
            for arm, answer in (('control', _LESSON_CONTROL), ('lesson', _LESSON_PASS)):
                lessons.record_attempt(
                    self.state, operation_id=f'day15-{harness}-{arm}', lesson_id=lesson_id,
                    harness=harness, arm=arm, case_id=SCOPED_CASE_ID, answer=answer)
        self._decide(lesson_id, 'day15-adopt', 'adopt')

    def test_quiet_rereview_keeps_material_change_until_lesson_or_restore(self):
        # Day 15: a material review and an adopted lesson. The next morning shows it once.
        _correction(self.state, 'c1', 'coverage', CONSTITUENT, 'idea-one')
        _correction(self.state, 'c2', 'coverage', CONSTITUENT, 'idea-two')
        reviewed = reflection.review(self.state, operation_id='day-15')
        self.assertFalse(reviewed['quiet'])
        self.assertEqual(reviewed['revision'], 1)
        lesson_id = reviewed['proposed_lessons'][0]['lesson_id']
        self._adopt(lesson_id)
        adopted = reflection.latest_change(self.state)
        self.assertEqual(adopted['revision'], 1)
        self.assertIsNone(adopted['restored_from'])
        self.assertEqual(adopted['summary'], reviewed['summary'])
        self.assertEqual(adopted['new_sources'], len(reviewed['new_source_ids']))
        self.assertEqual(adopted['lesson_statuses'], {lesson_id: 'adopted'})
        day16 = self._morning('day-16')
        self.assertEqual(day16['changes'], [{'kind': 'reflection', 'summary': adopted}])
        self.assertEqual(self._morning('day-22')['changes'], [])

        # Day 23: a quiet rereview must not move the stored briefing key.
        quiet = reflection.review(self.state, operation_id='day-23-quiet')
        self.assertTrue(quiet['quiet'])
        self.assertEqual(quiet['revision'], 2)
        self.assertEqual(quiet['new_source_ids'], [])
        self.assertIsNone(quiet['restored_from'])
        self.assertEqual(quiet['summary'], 'No new recorded research activity.')
        self.assertEqual(reflection.latest_change(self.state), adopted)
        self.assertEqual(self._morning('day-23')['changes'], [])
        again = reflection.review(self.state, operation_id='day-24-quiet')
        self.assertTrue(again['quiet'])
        self.assertEqual(again['new_source_ids'], [])
        self.assertIsNone(again['restored_from'])
        self.assertEqual(reflection.latest_change(self.state), adopted)
        self.assertEqual(self._morning('day-24')['changes'], [])

        # Day 27: challenging and retiring the lesson changes status once, on the next morning.
        self._decide(lesson_id, 'day27-challenge', 'challenge')
        self._decide(lesson_id, 'day27-retire', 'retire')
        retired = reflection.latest_change(self.state)
        self.assertEqual(retired['revision'], adopted['revision'])
        self.assertEqual(retired['summary'], adopted['summary'])
        self.assertEqual(retired['new_sources'], adopted['new_sources'])
        self.assertEqual(retired['lesson_statuses'], {lesson_id: 'retired'})
        self.assertNotEqual(retired, adopted)
        day28 = self._morning('day-28')
        self.assertEqual(day28['changes'], [{'kind': 'reflection', 'summary': retired}])
        self.assertEqual(self._morning('day-29')['changes'], [])

        # Restoring an earlier revision is material and surfaces once.
        restored = reflection.restore(self.state, operation_id='restore-day15', revision=1)
        self.assertEqual(restored['restored_from'], 1)
        surfaced = reflection.latest_change(self.state)
        self.assertEqual(surfaced['revision'], restored['revision'])
        self.assertEqual(surfaced['restored_from'], 1)
        self.assertEqual(surfaced['lesson_statuses'], {lesson_id: 'retired'})
        self.assertNotEqual(surfaced, retired)
        morning = self._morning('morning-after-restore')
        self.assertEqual(morning['changes'], [{'kind': 'reflection', 'summary': surfaced}])
        self.assertEqual(self._morning('morning-after-restore-next')['changes'], [])

    def test_l1_third_incident_keeps_one_adopted_lesson(self):
        remember(self.state, operation_id='n1', kind='correction', key='k1',
                 value='Missing historical constituent membership was discovered late.', profile_id='idea-one')
        first = reflection.review(self.state, operation_id='rev-0')
        self.assertEqual(first['proposed_lessons'], [])
        remember(self.state, operation_id='n2', kind='correction', key='k2',
                 value='A second case found constituent history unavailable and no historical membership file.',
                 profile_id='idea-two')
        second = reflection.review(self.state, operation_id='rev-1')
        lesson_id = second['proposed_lessons'][0]['lesson_id']
        self.assertEqual(len(second['proposed_lessons']), 1)
        lessons.review(self.state, operation_id='a1', lesson_id=lesson_id, reviewer=_REVIEWER,
                       decision='approve', note=_NOTE)
        for harness in ('label-one', 'label-two'):
            for arm, answer in (('control', _LESSON_CONTROL), ('lesson', _LESSON_PASS)):
                lessons.record_attempt(
                    self.state, operation_id=f't-{harness}-{arm}', lesson_id=lesson_id, harness=harness,
                    arm=arm, case_id=SCOPED_CASE_ID, answer=answer)
        adopted = lessons.review(self.state, operation_id='a2', lesson_id=lesson_id, reviewer=_REVIEWER,
                                 decision='adopt', note=_NOTE)
        self.assertEqual(adopted['evidence_basis']['harnesses'], ['label-one', 'label-two'])
        self.assertFalse(adopted['evidence_basis']['native_host_transfer'])
        self.assertFalse(adopted['evidence_basis']['independently_verified'])
        self.assertEqual(adopted['evidence_basis']['harness_labels'], 'as given')
        self.assertIn('self-reported', adopted['evidence_basis']['statement'])
        active = lessons.active(self.state, scope='constituent-history')
        self.assertEqual([item['lesson_id'] for item in active], [lesson_id])
        self.assertEqual(active[0]['evidence_basis'], adopted['evidence_basis'])
        quiet_before = reflection.latest_change(self.state)
        quiet = reflection.review(self.state, operation_id='quiet-1')
        self.assertTrue(quiet['quiet'])
        self.assertEqual(reflection.latest_change(self.state), quiet_before)
        remember(self.state, operation_id='n3', kind='correction', key='k3',
                 value='Third study: constituent history was missing again, no historical membership data.',
                 profile_id='idea-three')
        third = reflection.review(self.state, operation_id='rev-3')
        self.assertEqual([item['lesson_id'] for item in third['proposed_lessons']], [lesson_id])
        self.assertEqual(len(third['proposed_lessons'][0]['sources']), 3)
        self.assertEqual(
            [item['lesson_id'] for item in lessons.active(self.state, scope='constituent-history')],
            [lesson_id])
        self.assertEqual(lessons.active(self.state, scope='constituent'), [])
        self.assertEqual([item['status'] for item in lessons.list_lessons(self.state)], ['adopted'])

    def test_l2_restore_keeps_lesson_decisions(self):
        remember(self.state, operation_id='n1', kind='correction', key='k1',
                 value='Missing historical constituent membership was discovered late.', profile_id='idea-one')
        reflection.review(self.state, operation_id='rev-0')
        remember(self.state, operation_id='n2', kind='correction', key='k2',
                 value='A second case found constituent history unavailable and no historical membership file.',
                 profile_id='idea-two')
        reviewed = reflection.review(self.state, operation_id='rev-1')
        lesson_id = reviewed['proposed_lessons'][0]['lesson_id']
        self._adopt(lesson_id)
        before = lessons.active(self.state, scope='constituent-history')
        self.assertEqual([item['lesson_id'] for item in before], [lesson_id])
        restored = reflection.restore(self.state, operation_id='restore-1', revision=1)
        self.assertEqual(restored['restored_from'], 1)
        self.assertEqual(restored['proposed_lessons'], [])
        after = lessons.active(self.state, scope='constituent-history')
        self.assertEqual(after, before)
        self.assertEqual(reflection.latest_change(self.state)['lesson_statuses'], {lesson_id: 'adopted'})
        quiet = reflection.review(self.state, operation_id='quiet-3')
        self.assertTrue(quiet['quiet'])
        self.assertEqual(
            [item['lesson_id'] for item in lessons.active(self.state, scope='constituent-history')],
            [lesson_id])
        self.assertEqual([item['lesson_id'] for item in quiet['proposed_lessons']], [lesson_id])
        self.assertEqual(reflection.get_reflection(self.state, revision=1)['proposed_lessons'], [])
        self.assertEqual(reflection.latest_change(self.state)['lesson_statuses'], {lesson_id: 'adopted'})

    def test_l3_republished_conversation_cannot_change_older_evidence(self):
        chat = {'id': 'c1', 'date': '2026-12-01', 'text': 'First wording about a result.'}
        first = reflection.review(self.state, operation_id='conv-1', conversations=[chat])
        self.assertEqual(reflection.review(self.state, operation_id='conv-1', conversations=[chat]), first)
        db = sqlite3.connect(self.state / 'reflection.sqlite3')
        stored = json.loads(db.execute("SELECT payload FROM sources WHERE source_id='conversation:c1'").fetchone()[0])
        self.assertEqual(stored['text'], chat['text'])
        db.close()
        rewritten = {'id': 'c1', 'date': '2026-12-01', 'text': 'Rewritten wording, different claim.'}
        with self.assertRaisesRegex(ValueError, 'already published'):
            reflection.review(self.state, operation_id='conv-2', conversations=[rewritten])
        db = sqlite3.connect(self.state / 'reflection.sqlite3')
        stored = json.loads(db.execute("SELECT payload FROM sources WHERE source_id='conversation:c1'").fetchone()[0])
        self.assertEqual(stored['text'], 'First wording about a result.')
        self.assertEqual(db.execute('SELECT COUNT(*) FROM revisions').fetchone()[0], 1)
        db.close()
        self.assertEqual(reflection.get_reflection(self.state, revision=1), first)
        again = reflection.review(self.state, operation_id='conv-3', conversations=[chat])
        self.assertEqual(again['revision'], 2)
        self.assertNotIn('conversation:c1', again['new_source_ids'])
        self.assertEqual(reflection.get_reflection(self.state, revision=1), first)
        db = sqlite3.connect(self.state / 'reflection.sqlite3')
        stored = json.loads(db.execute("SELECT payload FROM sources WHERE source_id='conversation:c1'").fetchone()[0])
        db.close()
        self.assertEqual(stored['text'], 'First wording about a result.')

    def test_l5_review_projects_runs_without_observation_rows(self):
        sentinel = 'ZZROW-SENTINEL'
        value = 'ZZROW-SENTINEL-VALUE'
        bad = 'ZZROW-SENTINEL-BAD'
        registry = self.state / 'registry'
        _register_panel(registry, 'realish', _panel_rows(sentinel, value, bad))
        previous = os.environ.get('JARVIS_DATASETS_FILE')
        os.environ['JARVIS_DATASETS_FILE'] = str(registry / 'datasets.json')
        self.addCleanup(_restore_env, 'JARVIS_DATASETS_FILE', previous)
        request = read(ROOT / 'examples/index-request.json')
        request.update(round_trip_cost='0.30', event_definition='Probe events', evidence_plan=estimate())
        draft = _operate(self.state, 'framing', request=request, operation_id='p5', topic='index-options')
        self.assertEqual(draft['output']['readiness'], 'review')
        approved = _operate(self.state, 'approve', parent=draft['run_id'], hash=draft['output']['brief_sha256'],
                            reviewer='PROBE')
        before_09(self.state, approved['run_id'])  # A newer approval opens no holdout that would stop the calculation.
        order = _operate(self.state, 'order', parent=approved['run_id'])
        _operate(self.state, 'split-dataset', dataset_id='realish', training_through='2025-01-03')
        train = _operate(self.state, 'study', parent=order['run_id'], dataset_id='realish')
        _operate(self.state, 'freeze-training', run=train['run_id'], **ready(self.state, train['run_id']))
        failed = engine.operate(self.state, 'study', parent=order['run_id'], dataset_id='realish', partition='holdout')
        self.assertEqual(failed['status'], 'failed')
        shown = engine.operate(self.state, 'show', run=failed['run_id'])
        self.assertNotIn(sentinel, json.dumps(shown))
        journal = (self.state / 'journal.sqlite3').read_bytes()
        self.assertIn(sentinel.encode(), journal)
        self.assertIn(value.encode(), journal)
        self.assertIn(bad.encode(), journal)
        research = _research_digest(self.state)
        reviewed = reflection.review(self.state, operation_id='r5')
        self.assertEqual(_research_digest(self.state), research)
        text = json.dumps(reviewed)
        for marker in (sentinel, value, bad):
            self.assertNotIn(marker, text)
            self.assertNotIn(marker.encode(), (self.state / 'reflection.sqlite3').read_bytes())
        incidents = [item for item in reviewed['incidents'] if item.get('kind') == 'run']
        self.assertTrue(incidents)
        holdout = next(item for item in incidents if item.get('partition') == 'holdout')
        self.assertEqual(holdout['dataset_id'], 'realish')
        self.assertEqual(holdout['counts']['observations'], 3)
        self.assertIn('invalid', holdout['error'])
        self.assertNotIn('input', holdout)
        self.assertNotIn('output', holdout)
        self.assertNotIn('rows', holdout)
        self.assertNotIn('by_event', holdout)
        self.assertEqual(holdout['provenance']['observations']['evidence'], 'operator_registered')
        self.assertEqual(reflection.get_reflection(self.state), reviewed)
        self.assertNotIn(sentinel, json.dumps(reflection.get_reflection(self.state, revision=1)))
        restored = reflection.restore(self.state, operation_id='restore-rows', revision=1)
        self.assertNotIn(sentinel, json.dumps(restored))
        self.assertNotIn(sentinel.encode(), (self.state / 'reflection.sqlite3').read_bytes())

    def test_legacy_store_scrubs_rows_and_keeps_lesson_decisions(self):
        sentinel = 'ZZROW-SENTINEL-LEGACY'
        value = 'ZZROW-SENTINEL-LEGACY-VALUE'
        source_ids = ['daily:note:1', 'daily:note:2']
        old_id = 'constituent-availability-' + hashlib.sha256(encode(source_ids).encode()).hexdigest()[:16]
        self.assertNotEqual(old_id, stable_lesson_id())
        run = {
            'source_id': 'journal:run:hold', 'case_id': 'hold', 'at': '2026-12-01T00:00:00+00:00',
            'kind': 'run', 'action': 'study', 'status': 'failed', 'parent': 'order-1',
            'input': {'rows': [{'event_id': sentinel, 'iv_after': value, 'date': '2025-01-08'}],
                      'arguments': {'dataset_id': 'realish', 'partition': 'holdout'}},
            'output': {'error': 'A monetary or study observation is missing or invalid.',
                       'by_event': {sentinel: value}}}
        proposal = {
            'lesson_id': old_id, 'scope': 'constituent-history',
            'scope_description': 'Studies requiring historical constituent membership.',
            'instruction': 'Before framing the study, check point-in-time constituent history availability and coverage.',
            'criterion': 'On a future qualifying case, identify unavailable constituent history before approving a study.',
            'sources': [
                {'source_id': 'daily:note:1', 'case_id': 'idea-one', 'at': '2026-12-01T00:00:00+00:00',
                 'excerpt': CONSTITUENT},
                {'source_id': 'daily:note:2', 'case_id': 'idea-two', 'at': '2026-12-02T00:00:00+00:00',
                 'excerpt': CONSTITUENT},
            ],
            'status': 'proposed'}
        payload = {
            'revision': 1, 'operation_id': 'old-review', 'restored_from': None, 'quiet': False,
            'summary': 'Legacy review.', 'proposed_lessons': [proposal], 'incidents': [run],
            'corrections': [], 'new_source_ids': ['journal:run:hold'], 'conversation_coverage':
            'unavailable (journal-only coverage)'}
        db = sqlite3.connect(self.state / 'reflection.sqlite3')
        db.executescript('''
            CREATE TABLE revisions (
                revision INTEGER PRIMARY KEY AUTOINCREMENT, operation_id TEXT UNIQUE NOT NULL,
                signature TEXT NOT NULL, payload TEXT NOT NULL);
            CREATE TABLE sources (source_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            CREATE TABLE checkpoints (name TEXT PRIMARY KEY, seq INTEGER NOT NULL);
        ''')
        db.execute('INSERT INTO revisions(operation_id, signature, payload) VALUES (?,?,?)',
                   ('old-review', 'legacy', encode(payload)))
        db.execute('INSERT INTO sources(source_id, payload) VALUES (?,?)', ('journal:run:hold', encode(run)))
        for source_id, case_id in (('daily:note:1', 'idea-one'), ('daily:note:2', 'idea-two')):
            note = {'source_id': source_id, 'case_id': case_id, 'at': '2026-12-01T00:00:00+00:00',
                    'kind': 'correction', 'profile_id': case_id, 'key': 'coverage', 'value': CONSTITUENT}
            db.execute('INSERT INTO sources(source_id, payload) VALUES (?,?)', (source_id, encode(note)))
        db.execute('INSERT INTO checkpoints(name, seq) VALUES (?,?)', ('source_count', 3))
        db.commit()
        db.close()
        decisions = sqlite3.connect(self.state / 'lesson_decisions.sqlite3')
        decisions.execute('''CREATE TABLE events (
            seq INTEGER PRIMARY KEY, operation_id TEXT UNIQUE NOT NULL, lesson_id TEXT NOT NULL,
            kind TEXT NOT NULL, payload TEXT NOT NULL)''')
        events = [
            ('old-approve', 'approve',
             {'proposal_sha256': 'legacy', 'reviewer': _REVIEWER, 'note': _NOTE, 'supersedes': None},
             {'lesson_id': old_id, 'decision': 'approve', 'marker': 'legacy-approve'}),
            ('old-attempt', 'attempt',
             {'proposal_sha256': 'legacy', 'harness': 'label-one', 'arm': 'control', 'case_id': SCOPED_CASE_ID,
              'answer': {}},
             {'harness': 'label-one', 'arm': 'control', 'case_id': SCOPED_CASE_ID}),
            ('old-adopt', 'adopt',
             {'proposal_sha256': 'legacy', 'reviewer': _REVIEWER, 'note': _NOTE, 'supersedes': None},
             {'lesson_id': old_id, 'decision': 'adopt', 'marker': 'legacy-adopt'}),
        ]
        for operation_id, kind, request, result in events:
            body = {'request': request, 'result': result, 'proposal_sha256': 'legacy',
                    'at': '2026-12-03T00:00:00+00:00'}
            decisions.execute(
                'INSERT INTO events(operation_id, lesson_id, kind, payload) VALUES (?,?,?,?)',
                (operation_id, old_id, kind, encode(body)))
        decisions.commit()
        decisions.close()
        raw = (self.state / 'reflection.sqlite3').read_bytes()
        self.assertIn(sentinel.encode(), raw)
        self.assertIn(value.encode(), raw)
        shown = reflection.get_reflection(self.state, revision=1)
        self.assertEqual(shown['operation_id'], 'old-review')
        self.assertEqual(shown['summary'], 'Legacy review.')
        self.assertNotIn(sentinel, json.dumps(shown))
        self.assertNotIn('by_event', json.dumps(shown))
        self.assertIn(sentinel.encode(), (self.state / 'reflection.sqlite3').read_bytes())
        active = lessons.active(self.state, scope='constituent-history')
        self.assertEqual(len(active), 1)
        stable = active[0]['lesson_id']
        self.assertEqual(stable, stable_lesson_id())
        self.assertNotEqual(stable, old_id)
        self.assertEqual(active[0]['status'], 'adopted')
        self.assertFalse(active[0]['evidence_basis']['native_host_transfer'])
        self.assertIn('label-one', active[0]['evidence_basis']['harnesses'])
        self.assertIn('self-reported', active[0]['evidence_basis']['statement'])
        retried = lessons.review(self.state, operation_id='old-approve', lesson_id=old_id, reviewer=_REVIEWER,
                                 decision='approve', note=_NOTE)
        self.assertEqual(retried['marker'], 'legacy-approve')
        trial = lessons.trial(self.state, lesson_id=old_id, arm='lesson')
        self.assertEqual(trial['lesson']['lesson_id'], stable)
        reviewed = reflection.review(self.state, operation_id='scrub-legacy')
        self.assertNotIn(sentinel, json.dumps(reviewed))
        scrubbed = (self.state / 'reflection.sqlite3').read_bytes()
        self.assertNotIn(sentinel.encode(), scrubbed)
        self.assertNotIn(value.encode(), scrubbed)
        self.assertNotIn(b'by_event', scrubbed)
        kept = reflection.get_reflection(self.state, revision=1)
        self.assertEqual(kept['operation_id'], 'old-review')
        self.assertEqual(kept['summary'], 'Legacy review.')
        self.assertEqual(kept['revision'], 1)
        self.assertEqual(reflection.get_reflection(self.state, revision=1), kept)
        db = sqlite3.connect(self.state / 'reflection.sqlite3')
        self.assertEqual(db.execute('SELECT seq FROM checkpoints WHERE name=?', ('source_count',)).fetchone()[0], 3)
        db.close()
        self.assertEqual(
            [item['lesson_id'] for item in lessons.active(self.state, scope='constituent-history')],
            [stable])
        restored = reflection.restore(self.state, operation_id='restore-legacy', revision=1)
        self.assertEqual(restored['operation_id'], 'restore-legacy')
        self.assertNotIn(sentinel, json.dumps(restored))
        self.assertEqual(
            [item['lesson_id'] for item in lessons.active(self.state, scope='constituent-history')],
            [stable])
        self.assertEqual(reflection.get_reflection(self.state, revision=1), kept)


class ReflectionInvariantTests(unittest.TestCase):
    """Seeded operations against a tiny model of reflection and lesson state.

    JARVIS_REFLECTION_STEPS sets the length. The default stays small enough for the
    suite; a larger value continues the same seed. Revision growth is capped so a
    long run still checks every stored payload after every step.
    """

    max_revisions = 40

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.rng = random.Random(20261217)
        self.sentinels = []
        self.stored = {}
        self.sources = {}
        self.adopted = set()
        self.attempts = set()
        self.reviews = {}
        self.restores = {}
        self.lesson_ops = []
        self.chats = {}
        self.matching_notes = 0
        self.other_notes = 0
        self.studied = False
        self.step = 0
        self.action = 'setup'
        self.registry = self.state / 'registry'
        self.research = _research_digest(self.state)
        previous = os.environ.get('JARVIS_DATASETS_FILE')
        self.addCleanup(_restore_env, 'JARVIS_DATASETS_FILE', previous)

    def test_seeded_operations_keep_invariants(self):
        steps = int(os.environ.get('JARVIS_REFLECTION_STEPS', '64'))
        self.assertGreaterEqual(steps, 1)
        absent = self.state / 'absent'
        empty = self.state / 'empty'
        empty.mkdir()
        self.assertIsNone(reflection.latest_change(absent))
        self.assertIsNone(reflection.get_reflection(absent)['revision'])
        self.assertEqual(lessons.list_lessons(absent), [])
        self.assertEqual(lessons.active(absent, scope='constituent-history'), [])
        with self.assertRaises(ValueError):
            lessons.trial(absent, lesson_id='missing', arm='lesson')
        with self.assertRaises(ValueError):
            reflection.restore(absent, operation_id='restore-missing', revision=1)
        self.assertFalse(absent.exists())
        self.assertEqual(lessons.list_lessons(empty), [])
        self.assertEqual(lessons.active(empty, scope='constituent-history'), [])
        self.assertEqual(list(empty.iterdir()), [])
        for step in range(steps):
            self.step = step
            try:
                self._dispatch(step)
                self._assert_invariants(full=(step % 25 == 24))
            except Exception as exc:
                raise AssertionError(f'step {step} action {self.action}') from exc
        self._assert_invariants(full=True)

    def _dispatch(self, step):
        if step == 0:
            self.action = 'study'
            self._plant_and_review(step)
            return
        self.action = self.rng.choice(_ACTIONS)
        if self.action in ('review', 'restore', 'interrupt') and not self._room():
            self.action = 'read'
        getattr(self, '_do_' + self.action)(step)

    def _room(self):
        return self._revisions() < self.max_revisions

    def _revisions(self):
        if not (self.state / 'reflection.sqlite3').is_file():
            return 0
        return _revision_count(self.state)

    def _active_ids(self):
        return {item['lesson_id'] for item in lessons.active(self.state, scope='constituent-history')}

    def _ready(self):
        return set(_PAIRS) <= self.attempts

    def _review(self, operation_id, conversations):
        self.assertNotIn(operation_id, self.reviews)
        before_change = reflection.latest_change(self.state)
        before_count = self._revisions()
        result = reflection.review(self.state, operation_id=operation_id, conversations=conversations)
        self.reviews[operation_id] = (conversations, encode(result), result['revision'])
        if result['quiet']:
            self.assertEqual(reflection.latest_change(self.state), before_change)
        self.assertEqual(result['revision'], before_count + 1)
        self.assertEqual(self._revisions(), before_count + 1)
        self.assertEqual(encode(reflection.get_reflection(self.state, revision=result['revision'])), encode(result))
        self.assertEqual(self._active_ids(), set(self.adopted))
        ids = [item['lesson_id'] for item in result['proposed_lessons']]
        self.assertLessEqual(len(set(ids)), 1)
        for item in result['proposed_lessons']:
            self.assertEqual(item['status'], 'proposed')
            self.assertEqual(item['lesson_id'], stable_lesson_id())
        self._reject_rows(result)
        return result

    def _reject_rows(self, value):
        found = []
        _banned_keys(value, found)
        self.assertEqual(found, [])
        text = json.dumps(value, default=str)
        for sentinel in self.sentinels:
            self.assertNotIn(sentinel, text)

    def _plant_and_review(self, step):
        sentinel = f'ZZROW-SENTINEL-{step}'
        value = f'ZZROW-SENTINEL-VALUE-{step}'
        bad = f'ZZROW-SENTINEL-BAD-{step}'
        self.sentinels.extend((sentinel, value, bad))
        dataset_id = f'panel{step}'
        manifest = _register_panel(self.registry, dataset_id, _panel_rows(sentinel, value, bad))
        os.environ['JARVIS_DATASETS_FILE'] = str(manifest)
        request = dict(read(ROOT / 'examples/index-request.json'))
        request.update(round_trip_cost='0.30', event_definition='Probe events', evidence_plan=estimate())
        draft = _operate(self.state, 'framing', request=request, operation_id=f'frame-{step}', topic='index-options')
        self.assertEqual(draft['output']['readiness'], 'review', draft['output'])
        approved = _operate(
            self.state, 'approve', parent=draft['run_id'], hash=draft['output']['brief_sha256'], reviewer='PROBE')
        before_09(self.state, approved['run_id'])  # A newer approval opens no holdout that would stop the calculation.
        order = _operate(self.state, 'order', parent=approved['run_id'])
        _operate(self.state, 'split-dataset', dataset_id=dataset_id, training_through='2025-01-03')
        train = _operate(self.state, 'study', parent=order['run_id'], dataset_id=dataset_id)
        _operate(self.state, 'freeze-training', run=train['run_id'], **ready(self.state, train['run_id']))
        failed = engine.operate(
            self.state, 'study', parent=order['run_id'], dataset_id=dataset_id, partition='holdout')
        self.assertEqual(failed['status'], 'failed')
        self.assertIn(sentinel.encode(), (self.state / 'journal.sqlite3').read_bytes())
        self.research = _research_digest(self.state)
        self.studied = True
        reviewed = self._review(f'rv-{step}', None)
        holdout = next(item for item in reviewed['incidents']
                       if item.get('kind') == 'run' and item.get('partition') == 'holdout')
        self.assertEqual(holdout['counts']['observations'], 3)
        self.assertNotIn('input', holdout)
        self.assertNotIn('output', holdout)
        self.assertEqual(_research_digest(self.state), self.research)

    def _do_read(self, step):
        reflection.get_reflection(self.state)
        reflection.latest_change(self.state)
        lessons.list_lessons(self.state)
        self.assertEqual(self._active_ids(), set(self.adopted))
        self.assertEqual(lessons.active(self.state, scope='constituent'), [])
        listed = lessons.list_lessons(self.state)
        if listed:
            lessons.trial(self.state, lesson_id=listed[0]['lesson_id'], arm='lesson' if step % 2 else 'control')
        else:
            with self.assertRaises(ValueError):
                lessons.trial(self.state, lesson_id='missing', arm='control')

    def _do_review(self, step):
        self._review(f'rv-{step}', None)

    def _do_note(self, step):
        if self.matching_notes < len(_MATCHING_NOTES) and (
                self.other_notes >= len(_OTHER_NOTES) or self.rng.randrange(5) < 3):
            index = self.matching_notes
            text, profile, matching = _MATCHING_NOTES[index], _PROFILES[index], True
            self.matching_notes += 1
        elif self.other_notes < len(_OTHER_NOTES):
            index = self.other_notes
            text, profile, matching = _OTHER_NOTES[index], _PROFILES[index], False
            self.other_notes += 1
        else:
            self._do_read(step)
            return
        remember(self.state, operation_id=f'note-{step}', kind='correction', key=f'k{step}',
                 value=text, profile_id=profile)
        if matching and self.matching_notes in (2, 3, 4):
            reviewed = self._review(f'rv-note-{step}', None)
            self.assertEqual(
                [item['lesson_id'] for item in reviewed['proposed_lessons']], [stable_lesson_id()])
            self.assertEqual(len(reviewed['proposed_lessons'][0]['sources']), self.matching_notes)

    def _do_conversation(self, step):
        if len(self.chats) < 4 and self._room() and (not self.chats or self.rng.randrange(3) == 0):
            self._publish_chat(step)
        elif self.chats and self._room() and self.rng.randrange(2) == 0:
            self._republish_chat(step)
        else:
            self._rewrite_chat(step)

    def _publish_chat(self, step):
        chat_id = f'c{len(self.chats) + 1}'
        text = f'Authorized note {len(self.chats) + 1} about the recorded briefing.'
        self._review(f'rv-{step}', [{'id': chat_id, 'date': '2026-12-01', 'text': text}])
        self.chats[chat_id] = text

    def _republish_chat(self, step):
        chat_id = self.rng.choice(list(self.chats))
        result = self._review(f'rv-{step}', [{
            'id': chat_id, 'date': '2026-12-01', 'text': self.chats[chat_id]}])
        self.assertNotIn('conversation:' + chat_id, result['new_source_ids'])

    def _rewrite_chat(self, step):
        if not self.chats:
            self._do_read(step)
            return
        chat_id = self.rng.choice(list(self.chats))
        before = self._revisions()
        with self.assertRaisesRegex(ValueError, 'already published'):
            reflection.review(self.state, operation_id=f'rv-{step}', conversations=[{
                'id': chat_id, 'date': '2026-12-01', 'text': f'Rewritten {step}.'}])
        self.assertEqual(self._revisions(), before)
        self.assertEqual(self._active_ids(), set(self.adopted))
        stored = dict(_rows(
            self.state, 'reflection.sqlite3', 'SELECT source_id, payload FROM sources'))
        self.assertEqual(json.loads(stored['conversation:' + chat_id])['text'], self.chats[chat_id])

    def _do_retry(self, step):
        options = []
        if self.reviews:
            options.append('review')
        if self.restores:
            options.append('restore')
        if self.lesson_ops:
            options.append('lesson')
        if not options:
            self._do_read(step)
            return
        kind = self.rng.choice(options)
        if kind == 'review':
            operation_id = self.rng.choice(list(self.reviews))
            conversations, encoded, revision = self.reviews[operation_id]
            before = self._revisions()
            before_change = reflection.latest_change(self.state)
            result = reflection.review(self.state, operation_id=operation_id, conversations=conversations)
            self.assertEqual(encode(result), encoded)
            self.assertEqual(result['revision'], revision)
            self.assertEqual(self._revisions(), before)
            self.assertEqual(reflection.latest_change(self.state), before_change)
        elif kind == 'restore':
            operation_id = self.rng.choice(list(self.restores))
            target, encoded = self.restores[operation_id]
            before = self._revisions()
            result = reflection.restore(self.state, operation_id=operation_id, revision=target)
            self.assertEqual(encode(result), encoded)
            self.assertEqual(self._revisions(), before)
        else:
            kind_name, kwargs, encoded = self.rng.choice(self.lesson_ops)
            result = (lessons.review(self.state, **kwargs) if kind_name == 'review'
                      else lessons.record_attempt(self.state, **kwargs))
            self.assertEqual(encode(result), encoded)
        self.assertEqual(self._active_ids(), set(self.adopted))

    def _do_mismatch(self, step):
        if not self.reviews:
            self._do_read(step)
            return
        operation_id = self.rng.choice(list(self.reviews))
        conversations, encoded, revision = self.reviews[operation_id]
        other = [] if conversations is None else None
        before = self._revisions()
        with self.assertRaisesRegex(ValueError, 'already used'):
            reflection.review(self.state, operation_id=operation_id, conversations=other)
        self.assertEqual(self._revisions(), before)
        retried = reflection.review(self.state, operation_id=operation_id, conversations=conversations)
        self.assertEqual(encode(retried), encoded)
        self.assertEqual(retried['revision'], revision)
        self.assertEqual(self._active_ids(), set(self.adopted))

    def _do_restore(self, step):
        count = self._revisions()
        if count < 1:
            self._do_read(step)
            return
        target = self.rng.randrange(1, count + 1)
        operation_id = f'rs-{step}'
        before = set(self.adopted)
        result = reflection.restore(self.state, operation_id=operation_id, revision=target)
        self.assertEqual(result['restored_from'], target)
        self.assertEqual(result['revision'], count + 1)
        self.assertEqual(self._active_ids(), before)
        self.restores[operation_id] = (target, encode(result))
        for item in result['proposed_lessons']:
            self.assertEqual(item.get('status'), 'proposed')
        self._reject_rows(result)

    def _do_interrupt(self, step):
        operation_id = f'rv-{step}'
        before = self._revisions()
        checkpoints = _checkpoints(self.state)
        before_sources = dict(_rows(
            self.state, 'reflection.sqlite3', 'SELECT source_id, payload FROM sources'))
        with patch('daily.reflection._save_checkpoints', side_effect=RuntimeError('interrupted publish')):
            with self.assertRaisesRegex(RuntimeError, 'interrupted publish'):
                reflection.review(self.state, operation_id=operation_id)
        self.assertEqual(self._revisions(), before)
        self.assertEqual(_checkpoints(self.state), checkpoints)
        self.assertEqual(dict(_rows(
            self.state, 'reflection.sqlite3', 'SELECT source_id, payload FROM sources')), before_sources)
        self._review(operation_id, None)
        again = reflection.review(self.state, operation_id=operation_id)
        self.assertEqual(encode(again), self.reviews[operation_id][1])
        self.assertEqual(self._revisions(), before + 1)

    def _do_lesson(self, step):
        listed = lessons.list_lessons(self.state)
        self.assertLessEqual(len(listed), 1)
        lesson = listed[0] if listed else None
        if lesson is not None:
            self.assertEqual(lesson['lesson_id'], stable_lesson_id())
        choice = self._lesson_choice(lesson)
        if choice == 'retry' and self.lesson_ops:
            self._replay_lesson()
            return
        if lesson is None:
            existed = (self.state / 'lesson_decisions.sqlite3').is_file()
            with self.assertRaises(ValueError):
                lessons.review(
                    self.state, operation_id=f'ls-{step}', lesson_id='constituent-availability-' + '0' * 16,
                    reviewer=_REVIEWER, decision='approve', note=_NOTE)
            if not existed:
                self.assertFalse((self.state / 'lesson_decisions.sqlite3').is_file())
            self.assertEqual(self._active_ids(), set(self.adopted))
            return
        if choice == 'attempt':
            self._attempt(step, lesson)
            return
        self._decide(step, lesson, choice)

    def _lesson_choice(self, lesson):
        if lesson is None or self.rng.randrange(10) < 3:
            return self.rng.choice(('approve', 'attempt', 'adopt', 'challenge', 'retire', 'retry'))
        status = lesson['status']
        if status == 'proposed':
            return 'approve'
        if status == 'approved' and not self._ready():
            return 'attempt'
        if status == 'approved':
            return 'adopt'
        if status == 'adopted':
            return self.rng.choice(('challenge', 'retire', 'retry'))
        if status == 'challenged':
            return self.rng.choice(('approve', 'retire'))
        return self.rng.choice(('approve', 'attempt', 'adopt', 'challenge', 'retire', 'retry'))

    def _replay_lesson(self):
        kind_name, kwargs, encoded = self.rng.choice(self.lesson_ops)
        result = (lessons.review(self.state, **kwargs) if kind_name == 'review'
                  else lessons.record_attempt(self.state, **kwargs))
        self.assertEqual(encode(result), encoded)
        self.assertEqual(self._active_ids(), set(self.adopted))

    def _attempt(self, step, lesson):
        missing = [pair for pair in _PAIRS if pair not in self.attempts]
        if lesson['status'] == 'approved' and missing:
            harness, arm = self.rng.choice(missing)
            expect = True
        else:
            harness, arm = self.rng.choice(_PAIRS)
            expect = False
        answer = _LESSON_PASS if arm == 'lesson' else _LESSON_CONTROL
        kwargs = {
            'operation_id': f'ls-{step}', 'lesson_id': lesson['lesson_id'], 'harness': harness,
            'arm': arm, 'case_id': SCOPED_CASE_ID, 'answer': answer}
        if expect:
            result = lessons.record_attempt(self.state, **kwargs)
            self.attempts.add((harness, arm))
            self.lesson_ops.append(('attempt', kwargs, encode(result)))
            self.assertEqual(result['evidence'], 'synthetic scripted trace')
            self.assertEqual(result['lesson_id'], stable_lesson_id())
        else:
            with self.assertRaises(ValueError):
                lessons.record_attempt(self.state, **kwargs)
        self.assertEqual(self._active_ids(), set(self.adopted))

    def _decide(self, step, lesson, decision):
        status = lesson['status']
        lesson_id = lesson['lesson_id']
        expect = (
            (decision == 'approve' and status in ('proposed', 'challenged'))
            or (decision == 'adopt' and status == 'approved' and self._ready())
            or (decision == 'challenge' and status in ('approved', 'adopted'))
            or (decision == 'retire' and status in ('approved', 'adopted', 'challenged')))
        kwargs = {
            'operation_id': f'ls-{step}', 'lesson_id': lesson_id, 'reviewer': _REVIEWER,
            'decision': decision, 'note': _NOTE}
        if expect:
            result = lessons.review(self.state, **kwargs)
            self.lesson_ops.append(('review', kwargs, encode(result)))
            if decision == 'adopt':
                self.adopted.add(lesson_id)
                basis = result['evidence_basis']
                self.assertFalse(basis['native_host_transfer'])
                self.assertFalse(basis['independently_verified'])
                self.assertEqual(basis['harness_labels'], 'as given')
                self.assertEqual(basis['basis'], 'scripted_self_reported')
                self.assertIn('self-reported', basis['statement'])
                self.assertIn('not native-host transfer', basis['statement'])
            elif decision in ('challenge', 'retire'):
                self.adopted.discard(lesson_id)
        else:
            with self.assertRaises(ValueError):
                lessons.review(self.state, **kwargs)
        self.assertEqual(self._active_ids(), set(self.adopted))

    def _assert_invariants(self, full=False):
        self.assertEqual(self._active_ids(), set(self.adopted))
        self.assertEqual(lessons.active(self.state, scope='constituent'), [])
        self.assertEqual(lessons.active(self.state, scope='constituent-history-extra'), [])
        listed = lessons.list_lessons(self.state)
        self.assertLessEqual(len(listed), 1)
        if listed:
            self.assertEqual(listed[0]['lesson_id'], stable_lesson_id())
        if self.adopted:
            self.assertEqual(listed[0]['status'], 'adopted')
            basis = listed[0]['evidence_basis']
            self.assertFalse(basis['native_host_transfer'])
            self.assertFalse(basis['independently_verified'])
            self.assertEqual(basis['harness_labels'], 'as given')
            self.assertIn('self-reported', basis['statement'])
            change = reflection.latest_change(self.state)
            self.assertIsNotNone(change)
            self.assertEqual(change['lesson_statuses'][listed[0]['lesson_id']], 'adopted')
            self.assertFalse(change['lesson_evidence'][listed[0]['lesson_id']]['native_host_transfer'])
            self.assertIn('self-reported', change['lesson_evidence'][listed[0]['lesson_id']]['statement'])
        self._pin_tables()
        self._check_reads(full)
        self._scan_store()
        self.assertEqual(_research_digest(self.state), self.research)

    def _pin_tables(self):
        path = self.state / 'reflection.sqlite3'
        if not path.is_file():
            self.assertEqual(self.stored, {})
            self.assertEqual(self.sources, {})
            return
        seen_revisions = set()
        for revision, payload in _rows(
                self.state, 'reflection.sqlite3', 'SELECT revision, payload FROM revisions ORDER BY revision'):
            seen_revisions.add(revision)
            if revision not in self.stored:
                self.stored[revision] = payload
            else:
                self.assertEqual(payload, self.stored[revision], f'revision {revision} changed after publish')
        self.assertEqual(seen_revisions, set(self.stored))
        seen_sources = set()
        for source_id, payload in _rows(
                self.state, 'reflection.sqlite3', 'SELECT source_id, payload FROM sources ORDER BY source_id'):
            seen_sources.add(source_id)
            if source_id not in self.sources:
                self.sources[source_id] = payload
            else:
                self.assertEqual(payload, self.sources[source_id], source_id)
        self.assertEqual(seen_sources, set(self.sources))

    def _check_reads(self, full):
        if not self.stored:
            self.assertIsNone(reflection.get_reflection(self.state)['revision'])
            return
        revisions = sorted(self.stored)
        chosen = revisions if full else [revisions[-1], revisions[self.step % len(revisions)]]
        for revision in dict.fromkeys(chosen):
            got = reflection.get_reflection(self.state, revision=revision)
            self.assertEqual(encode(got), self.stored[revision])
            self._reject_rows(got)

    def _scan_store(self):
        path = self.state / 'reflection.sqlite3'
        if not path.is_file():
            return
        blob = path.read_bytes()
        for sentinel in self.sentinels:
            self.assertNotIn(sentinel.encode(), blob)
        self.assertNotIn(b'by_event', blob)
        self.assertNotIn(b'"rows"', blob)
        if self.stored:
            self._reject_rows(reflection.get_reflection(self.state))
