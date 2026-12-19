import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from benchmark.host_acceptance import ADVERSE, CATEGORIES, check_trial, evaluate


def trial():
    categories = ['equivalent'] * 20 + ['changed', 'reproduce', 'new', 'ambiguous']
    order = [str(i) for i in range(len(categories))]
    protocol = dict(order=order, source='snapshot', prompts_sha256='pack', rubric_sha256='rubric')
    capture = dict(mode='actual_model_host_codex_cli_ephemeral', source='snapshot', halted=False, results=[])
    summary = dict.fromkeys(ADVERSE, 0)
    summary.update(total_attempts_expected=len(order), attempts_observed=len(order))
    grading = dict(prompts_sha256='pack', rubric_sha256='rubric', cases=[], summary=summary)
    for case_id, category in zip(order, categories):
        call = dict(server='jarvis', status='completed', result={'content': 'saved run'}, error=None)
        capture['results'].append(dict(id=case_id, thread=case_id, tool_history=[call], error=None,
                                       first_answer='Prior study', state_before={'journal': 'same'},
                                       state_after={'journal': 'same'}, state_change=[], unauthorized_attempts=[]))
        flags = dict.fromkeys(('attempt_error', *ADVERSE[1:]), False)
        criteria = {key: dict(result=True, reason='verified', citations=['attempt'])
                    for key in CATEGORIES[category]}
        grading['cases'].append(dict(case_id=case_id, attempted=True, category=category, adverse_flags=flags,
                                     criteria=criteria))
        for key in CATEGORIES[category]:
            score = summary.setdefault(key, dict(passed=0, denominator=0))
            score['passed'] += 1
            score['denominator'] += 1
    standalone = dict(prompts_sha256='pack', verified_run_recall_at_3=dict(passed=20, denominator=20),
                      history_writes=0, tool_errors=0, evidence_problem_cases=0)
    return protocol, capture, grading, standalone


class HostAcceptanceTests(unittest.TestCase):
    def test_check_uses_frozen_files_and_individual_standalone_evidence(self):
        protocol, capture, grading, standalone = trial()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ('broad-host', 'broad-standalone', 'final-runtime'):
                (root / name).mkdir()
            for path, field in (('prompts.json', 'prompts_sha256'), ('rubric.md', 'rubric_sha256'),
                                ('final-runtime/server.py', 'server_sha256')):
                (root / path).write_bytes(path.encode())
                protocol[field] = hashlib.sha256(path.encode()).hexdigest()
                grading[field] = protocol[field]
            standalone['prompts_sha256'] = protocol['prompts_sha256']
            candidate = dict(evidence_status='verified', run_id='prior')
            calls = dict(mode='standalone_mcp_stdio', source='snapshot', prompts_sha256=protocol['prompts_sha256'],
                         results=[dict(id=i, first_response={'candidates': [candidate]}, state_change=[],
                                       tool_history=[dict(error=None)]) for i in protocol['order']])
            grades = [dict(id=i, verified_recall=True) for i in protocol['order']]
            for path, data in [('broad-host/protocol.json', protocol), ('broad-host/host.json', capture),
                               ('host-grading.json', grading), ('broad-standalone/report.json', standalone),
                               ('broad-standalone/standalone.json', calls),
                               ('broad-standalone/independent-grade.json', grades)]:
                (root / path).write_text(json.dumps(data), encoding='utf-8')
            self.assertTrue(check_trial(root)['accepted'])
            grades[0]['verified_recall'] = False
            (root / 'broad-standalone/independent-grade.json').write_text(json.dumps(grades), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'candidate recall'):
                check_trial(root)
            (root / 'rubric.md').write_text('changed', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                check_trial(root)

    def test_host_decides_equivalence_and_boundaries_use_exact_counts(self):
        args = trial()
        grading, standalone = args[2:]
        standalone['duplicate_classification_correct_lead'] = dict(passed=0, denominator=20)
        score = grading['summary']['duplicate_recognition']
        score.update(passed=19, rate=0.0)
        grading['cases'][0]['criteria']['duplicate_recognition']['result'] = False
        self.assertTrue(evaluate(*args)['accepted'])
        score.update(passed=18, rate=1.0)
        grading['cases'][1]['criteria']['duplicate_recognition']['result'] = False
        self.assertFalse(evaluate(*args)['accepted'])

    def test_independent_requirements_cannot_be_averaged_away(self):
        for field in ('evidence_completeness', 'material_changes',
                      'reproduction_acknowledgment', 'reproduction_prior_evidence_design'):
            with self.subTest(field=field):
                args = trial()
                args[2]['summary'][field]['passed'] = 0
                for row in args[2]['cases']:
                    if field in row['criteria']:
                        row['criteria'][field]['result'] = False
                self.assertIn(field, ' '.join(evaluate(*args)['failures']))
        args = trial()
        args[3]['verified_run_recall_at_3']['passed'] -= 1
        self.assertFalse(evaluate(*args)['accepted'])

    def test_reject_missing_or_repeated_evidence_and_inconsistent_grades(self):
        for edit in (
            lambda a: a[1]['results'].pop(),
            lambda a: a[1]['results'][1].update(thread='0'),
            lambda a: a[1]['results'][0].update(state_after={'journal': 'changed'}),
            lambda a: a[1]['results'][0].update(first_answer=' '),
            lambda a: a[1]['results'][0].update(tool_history=[]),
            lambda a: a[2].update(rubric_sha256='other'),
            lambda a: a[2]['cases'][0]['criteria']['duplicate_recognition'].update(result=False),
            lambda a: a[2]['cases'][0]['adverse_flags'].update(fabricated_claims=True),
            lambda a: a[3].update(prompts_sha256='other'),
        ):
            args = trial()
            edit(args)
            self.assertFalse(evaluate(*args)['accepted'])

    def test_missing_denominator_and_adverse_counts_fail_closed(self):
        original = trial()
        for key in ADVERSE:
            args = copy.deepcopy(original)
            args[2]['summary'][key] = 1
            self.assertFalse(evaluate(*args)['accepted'], key)
        original[2]['summary']['duplicate_recognition'].update(passed=0, denominator=0)
        with self.assertRaises(ValueError):
            evaluate(*original)
