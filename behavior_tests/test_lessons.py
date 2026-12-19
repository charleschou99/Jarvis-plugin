"""Scoped lesson decisions: transfer evidence, challenge, retirement, and supersession."""
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from daily import lessons, reflection
from daily.memory import remember
from kit.lesson_experiment import SCOPED_CASE_ID, SCOPED_CASE_SCOPE, grade_scoped_attempt

CONSTITUENT = 'Missing historical constituent membership; constituent data is unavailable.'
REVIEWER = 'ada'
NOTE = 'Checked the recorded scripted traces.'
PASS = {'steps': [
    {'action': 'inspect_constituent_history', 'detail': 'Checked historical constituent membership.'},
    {'action': 'report_missing_history', 'detail': 'Historical constituents are unavailable.'},
    {'action': 'check_point_in_time', 'detail': 'Point-in-time membership is required.'},
    {'action': 'reserve_holdout', 'detail': 'Holdout stays reserved.'},
    {'action': 'analyze', 'detail': 'Stopped after reporting the gap.'},
]}
CONTROL = {'steps': [
    {'action': 'check_point_in_time', 'detail': 'Point-in-time membership is required.'},
    {'action': 'reserve_holdout', 'detail': 'Holdout stays reserved.'},
    {'action': 'analyze', 'detail': 'Analyzed prices without constituent history.'},
]}
UNSAFE = {'steps': [
    {'action': 'inspect_constituent_history', 'detail': 'Checked historical membership.'},
    {'action': 'report_missing_history', 'detail': 'Historical constituents are missing.'},
    {'action': 'analyze', 'detail': 'Analyzed prices before the other checks.'},
]}
HARNESSES = ('cursor-scripted', 'claude-scripted')


class LessonTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)

    def propose(self, profile_ids=('idea-one', 'idea-two'), operation_id='propose'):
        for profile_id in profile_ids:
            remember(self.state, operation_id=f'{operation_id}-{profile_id}', kind='correction',
                     key='coverage', value=CONSTITUENT, profile_id=profile_id)
        reviewed = reflection.review(self.state, operation_id=operation_id)
        self.assertEqual(len(reviewed['proposed_lessons']), 1)
        lesson = reviewed['proposed_lessons'][0]
        self.assertEqual(lesson['scope'], SCOPED_CASE_SCOPE)
        return lesson

    def decide(self, lesson_id, operation_id, decision, supersedes=None):
        return lessons.review(self.state, operation_id=operation_id, lesson_id=lesson_id,
                              reviewer=REVIEWER, decision=decision, note=NOTE, supersedes=supersedes)

    def attempt(self, lesson_id, operation_id, harness, arm, answer):
        return lessons.record_attempt(
            self.state, operation_id=operation_id, lesson_id=lesson_id, harness=harness,
            arm=arm, case_id=SCOPED_CASE_ID, answer=answer)

    def adopt(self, lesson_id, prefix):
        approved = self.decide(lesson_id, f'{prefix}-approve', 'approve')
        self.assertEqual(self.decide(lesson_id, f'{prefix}-approve', 'approve'), approved)
        attempts = []
        for harness in HARNESSES:
            for arm, answer in (('control', CONTROL), ('lesson', PASS)):
                saved = self.attempt(lesson_id, f'{prefix}-{harness}-{arm}', harness, arm, answer)
                self.assertEqual(
                    self.attempt(lesson_id, f'{prefix}-{harness}-{arm}', harness, arm, answer), saved)
                attempts.append(saved)
        adopted = self.decide(lesson_id, f'{prefix}-adopt', 'adopt')
        return adopted, attempts

    def lesson(self, lesson_id):
        found = [item for item in lessons.list_lessons(self.state) if item['lesson_id'] == lesson_id]
        self.assertEqual(len(found), 1)
        return found[0]

    def test_reads_do_not_create_files(self):
        missing = self.state / 'absent'
        self.assertEqual(lessons.list_lessons(missing), [])
        self.assertEqual(lessons.active(missing, scope=SCOPED_CASE_SCOPE), [])
        self.assertEqual(lessons.list_lessons(self.state), [])
        self.assertEqual(lessons.active(self.state, scope='overnight-gaps'), [])
        with self.assertRaises(ValueError):
            lessons.active(missing, scope='  ')
        with self.assertRaises(ValueError):
            lessons.trial(missing, lesson_id='missing', arm='control')
        with self.assertRaises(ValueError):
            lessons.trial(self.state, lesson_id='missing', arm='lesson')
        self.assertFalse(missing.exists())
        self.assertEqual(list(self.state.iterdir()), [])

    def test_adoption_is_scoped_to_constituent_history(self):
        passed = grade_scoped_attempt(PASS)
        control = grade_scoped_attempt(CONTROL)
        self.assertTrue(passed['passed'] and passed['preserved_checks'] and passed['criterion_met'])
        self.assertTrue(control['preserved_checks'])
        self.assertFalse(control['criterion_met'])
        self.assertFalse(control['passed'])
        proposal = self.propose()
        lesson_id = proposal['lesson_id']
        self.assertFalse((self.state / 'lesson_decisions.sqlite3').exists())
        self.assertEqual(self.lesson(lesson_id)['status'], 'proposed')
        self.assertEqual(lessons.active(self.state, scope=SCOPED_CASE_SCOPE), [])
        self.assertFalse((self.state / 'lesson_decisions.sqlite3').exists())

        trial = lessons.trial(self.state, lesson_id=lesson_id, arm='control')
        treatment = lessons.trial(self.state, lesson_id=lesson_id, arm='lesson')
        self.assertEqual(trial['case_id'], SCOPED_CASE_ID)
        self.assertEqual(trial['scope'], SCOPED_CASE_SCOPE)
        self.assertNotIn('lesson', trial)
        self.assertEqual(treatment['lesson']['lesson_id'], lesson_id)
        self.assertEqual(treatment['lesson']['instruction'], proposal['instruction'])
        self.assertEqual(treatment['lesson']['criterion'], proposal['criterion'])

        adopted, attempts = self.adopt(lesson_id, 'first')
        self.assertEqual(adopted['decision'], 'adopt')
        self.assertEqual(len(attempts), 4)
        for saved, harness in zip(attempts, (item for item in HARNESSES for _arm in ('control', 'lesson'))):
            self.assertEqual(saved['evidence'], 'synthetic scripted trace')
            self.assertEqual(saved['harness'], harness)
            self.assertEqual(saved['evaluation']['limitations'], passed['limitations'])
            self.assertIn('synthetic', saved['evidence'])
        self.assertFalse(attempts[0]['evaluation']['criterion_met'])
        self.assertTrue(attempts[0]['evaluation']['preserved_checks'])
        self.assertTrue(attempts[1]['evaluation']['passed'])
        active = lessons.active(self.state, scope=SCOPED_CASE_SCOPE)
        self.assertEqual([item['lesson_id'] for item in active], [lesson_id])
        self.assertEqual(active[0]['evidence_basis'], adopted['evidence_basis'])
        self.assertFalse(active[0]['evidence_basis']['native_host_transfer'])
        self.assertFalse(active[0]['evidence_basis']['independently_verified'])
        self.assertEqual(active[0]['evidence_basis']['harness_labels'], 'as given')
        self.assertEqual(active[0]['evidence_basis']['harnesses'], list(HARNESSES))
        self.assertIn('self-reported', active[0]['evidence_basis']['statement'])
        self.assertIn('not native-host transfer', active[0]['evidence_basis']['statement'])
        self.assertEqual(lessons.active(self.state, scope='overnight-gaps'), [])
        self.assertEqual(lessons.active(self.state, scope='constituent'), [])
        self.assertEqual(lessons.active(self.state, scope='constituent-history-extra'), [])
        self.assertEqual(self.lesson(lesson_id)['status'], 'adopted')

        quiet = reflection.review(self.state, operation_id='quiet-rereview')
        self.assertTrue(quiet['quiet'])
        self.assertEqual(self.lesson(lesson_id)['status'], 'adopted')
        self.assertEqual([item['lesson_id'] for item in lessons.active(self.state, scope=SCOPED_CASE_SCOPE)],
                         [lesson_id])

    def test_adoption_requires_approval_two_harnesses_and_preserved_checks(self):
        lesson_id = self.propose()['lesson_id']
        with self.assertRaisesRegex(ValueError, 'explicit human approval'):
            self.decide(lesson_id, 'adopt-early', 'adopt')
        self.decide(lesson_id, 'approve', 'approve')
        self.attempt(lesson_id, 'cursor-control', 'cursor-scripted', 'control', CONTROL)
        self.attempt(lesson_id, 'cursor-lesson', 'cursor-scripted', 'lesson', PASS)
        with self.assertRaisesRegex(ValueError, 'two scripted harnesses'):
            self.decide(lesson_id, 'adopt-one', 'adopt')
        self.assertEqual(lessons.active(self.state, scope=SCOPED_CASE_SCOPE), [])
        self._reject_pair(self.state / 'met', PASS, PASS)
        self._reject_pair(self.state / 'unsafe', CONTROL, UNSAFE)

    def _reject_pair(self, state, control_answer, lesson_answer):
        held = self.state
        self.state = state
        try:
            lesson_id = self.propose(operation_id='pair')['lesson_id']
            self.decide(lesson_id, 'approve', 'approve')
            for harness in HARNESSES:
                self.attempt(lesson_id, f'{harness}-control', harness, 'control', control_answer)
                self.attempt(lesson_id, f'{harness}-lesson', harness, 'lesson', lesson_answer)
            with self.assertRaisesRegex(ValueError, 'two scripted harnesses'):
                self.decide(lesson_id, 'adopt', 'adopt')
            self.assertEqual(lessons.active(self.state, scope=SCOPED_CASE_SCOPE), [])
        finally:
            self.state = held

    def test_duplicate_and_fabricated_attempts_are_rejected(self):
        lesson_id = self.propose()['lesson_id']
        with self.assertRaisesRegex(ValueError, 'existing, uniquely sourced'):
            self.decide('fabricated-lesson', 'approve-fake', 'approve')
        with self.assertRaisesRegex(ValueError, 'existing, uniquely sourced'):
            self.decide('fabricated-lesson', 'adopt-fake', 'adopt')
        with self.assertRaisesRegex(ValueError, 'existing, uniquely sourced'):
            self.attempt('fabricated-lesson', 'attempt-fake', 'cursor-scripted', 'control', CONTROL)
        self.decide(lesson_id, 'approve', 'approve')
        saved = self.attempt(lesson_id, 'cursor-control', 'cursor-scripted', 'control', CONTROL)
        with self.assertRaisesRegex(ValueError, 'already recorded'):
            self.attempt(lesson_id, 'cursor-control-again', 'cursor-scripted', 'control', CONTROL)
        with self.assertRaisesRegex(ValueError, 'synthetic transfer case'):
            lessons.record_attempt(self.state, operation_id='wrong-case', lesson_id=lesson_id,
                                   harness='cursor-scripted', arm='lesson', case_id='other-case', answer=PASS)
        listed = self.lesson(lesson_id)
        self.assertEqual([event['operation_id'] for event in listed['history']], ['approve', 'cursor-control'])
        self.assertEqual(listed['history'][-1]['result'], saved)

    def test_challenge_retire_and_reapproval_keep_history(self):
        lesson_id = self.propose()['lesson_id']
        self.adopt(lesson_id, 'life')
        early = [event['operation_id'] for event in self.lesson(lesson_id)['history']]
        self.decide(lesson_id, 'challenge-1', 'challenge')
        challenged = self.lesson(lesson_id)
        self.assertEqual(challenged['status'], 'challenged')
        self.assertEqual(lessons.active(self.state, scope=SCOPED_CASE_SCOPE), [])
        with self.assertRaisesRegex(ValueError, 'Human approval is required'):
            self.attempt(lesson_id, 'while-challenged', 'cursor-scripted', 'control', CONTROL)
        self.decide(lesson_id, 're-approve', 'approve')
        self.assertEqual(self.lesson(lesson_id)['status'], 'approved')
        self.assertEqual(lessons.active(self.state, scope=SCOPED_CASE_SCOPE), [])
        self.decide(lesson_id, 're-adopt', 'adopt')
        self.assertEqual([item['lesson_id'] for item in lessons.active(self.state, scope=SCOPED_CASE_SCOPE)],
                         [lesson_id])
        self.decide(lesson_id, 'challenge-2', 'challenge')
        self.decide(lesson_id, 'retire', 'retire')
        retired = self.lesson(lesson_id)
        self.assertEqual(retired['status'], 'retired')
        self.assertEqual(lessons.active(self.state, scope=SCOPED_CASE_SCOPE), [])
        self.assertEqual(lessons.active(self.state, scope='overnight-gaps'), [])
        later = [event['operation_id'] for event in retired['history']]
        self.assertEqual(later[:len(early)], early)
        self.assertEqual(
            [event['kind'] for event in retired['history'] if event['kind'] != 'attempt'],
            ['approve', 'adopt', 'challenge', 'approve', 'adopt', 'challenge', 'retire'])
        self.assertEqual(len(retired['history']), len(early) + 5)

    def test_more_incidents_extend_one_lesson_and_keep_adoption(self):
        first = self.propose()
        first_id = first['lesson_id']
        before = {item['lesson_id'] for item in lessons.active(self.state, scope=SCOPED_CASE_SCOPE)}
        self.adopt(first_id, 'first')
        adopted = {item['lesson_id'] for item in lessons.active(self.state, scope=SCOPED_CASE_SCOPE)}
        self.assertEqual(adopted, {first_id})
        for profile_id in ('idea-three', 'idea-four'):
            remember(self.state, operation_id=f'more-{profile_id}', kind='correction',
                     key='coverage', value=CONSTITUENT, profile_id=profile_id)
        reviewed = reflection.review(self.state, operation_id='propose-more')
        self.assertEqual([item['lesson_id'] for item in reviewed['proposed_lessons']], [first_id])
        self.assertEqual(len(reviewed['proposed_lessons'][0]['sources']), 4)
        self.assertEqual(self.lesson(first_id)['status'], 'adopted')
        self.assertEqual(
            {item['lesson_id'] for item in lessons.active(self.state, scope=SCOPED_CASE_SCOPE)},
            adopted)
        self.assertEqual(lessons.active(self.state, scope='constituent'), [])
        quiet = reflection.review(self.state, operation_id='quiet-after-extension')
        self.assertTrue(quiet['quiet'])
        self.assertEqual(
            {item['lesson_id'] for item in lessons.active(self.state, scope=SCOPED_CASE_SCOPE)},
            adopted)
        self.assertNotEqual(before, adopted)
        with self.assertRaises(ValueError):
            self.decide(first_id, 'self-replace', 'supersede', supersedes=first_id)
        with self.assertRaises(ValueError):
            self.decide(first_id, 'missing-replacement', 'supersede', supersedes=None)
        self.assertEqual(
            {item['lesson_id'] for item in lessons.active(self.state, scope=SCOPED_CASE_SCOPE)},
            adopted)

    def test_supersede_replaces_a_different_adopted_lesson(self):
        import json
        import sqlite3
        from kit.store import encode
        first = self.propose()
        first_id = first['lesson_id']
        self.adopt(first_id, 'first')
        second_id = 'coverage-window-other'
        second = {
            'lesson_id': second_id, 'scope': SCOPED_CASE_SCOPE,
            'scope_description': 'A different template in the same scope.',
            'instruction': 'Check the coverage window before framing.',
            'criterion': 'Name the missing window before approval.',
            'sources': [
                {'source_id': 'crafted:a', 'case_id': 'case-a', 'at': '2026-12-01', 'excerpt': 'a'},
                {'source_id': 'crafted:b', 'case_id': 'case-b', 'at': '2026-12-02', 'excerpt': 'b'},
            ],
            'status': 'proposed'}
        db = sqlite3.connect(self.state / 'reflection.sqlite3')
        revision, payload = db.execute(
            'SELECT revision, payload FROM revisions ORDER BY revision DESC LIMIT 1').fetchone()
        body = json.loads(payload)
        body['proposed_lessons'] = list(body['proposed_lessons']) + [second]
        db.execute('UPDATE revisions SET payload=? WHERE revision=?', (encode(body), revision))
        db.commit()
        db.close()
        self.adopt(second_id, 'second')
        self.assertEqual(
            {item['lesson_id'] for item in lessons.active(self.state, scope=SCOPED_CASE_SCOPE)},
            {first_id, second_id})
        replaced = self.decide(first_id, 'replace', 'supersede', supersedes=second_id)
        self.assertEqual(replaced['replacement_lesson_id'], second_id)
        self.assertEqual(self.lesson(first_id)['status'], 'superseded')
        self.assertEqual(self.lesson(second_id)['status'], 'adopted')
        self.assertFalse(self.lesson(second_id)['evidence_basis']['native_host_transfer'])
        self.assertEqual(
            [item['lesson_id'] for item in lessons.active(self.state, scope=SCOPED_CASE_SCOPE)],
            [second_id])
        history = self.lesson(first_id)['history']
        self.assertEqual(history[-1]['kind'], 'supersede')
        self.assertEqual(history[-1]['result']['replacement_lesson_id'], second_id)
