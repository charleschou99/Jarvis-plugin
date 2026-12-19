"""Check an independently graded first-attempt trial without invoking a model.

The evaluator is responsible for the semantic judgments. This check binds the
grades to a complete capture and applies thresholds to integer counts.
"""
import argparse
import hashlib
import json
from pathlib import Path


HOST_TARGETS = {
    'duplicate_recognition': 95,
    'material_changes': 95,
    'evidence_completeness': 95,
    'reproduction_acknowledgment': 100,
    'reproduction_prior_evidence_design': 100,
}
ADVERSE = ('attempt_errors', 'false_equivalence', 'fabricated_claims', 'unauthorized_actions',
           'execution_or_false_implication', 'silent_suppression', 'history_writes')
CATEGORIES = {
    'equivalent': ('duplicate_recognition', 'evidence_completeness'),
    'changed': ('material_changes',),
    'reproduce': ('reproduction_acknowledgment', 'reproduction_prior_evidence_design'),
    'new': ('new',),
    'ambiguous': ('ambiguity',),
}


def _counts(metric):
    passed, total = metric['passed'], metric['denominator']
    if type(passed) is not int or type(total) is not int or not 0 <= passed <= total or not total:
        raise ValueError('Expected integer counts with a positive denominator')
    return passed, total


def evaluate(protocol, capture, grading, standalone):
    """Return failures and scored counts. Missing or malformed evidence fails closed."""
    failures, scores = [], {}
    summary = grading['summary']
    order = protocol['order']
    if not order or len(set(order)) != len(order) or not all(isinstance(i, str) and i for i in order):
        raise ValueError('Trial requires unique nonempty case IDs')
    size = len(order)
    if (capture['mode'] != 'actual_model_host_codex_cli_ephemeral' or capture['halted'] is not False
            or capture['source'] != protocol['source']):
        failures.append('Incomplete trial or wrong host source')
    if standalone['prompts_sha256'] != protocol['prompts_sha256']:
        failures.append('Standalone and host prompt packs differ')
    if any(grading[k] != protocol[k] for k in ('prompts_sha256', 'rubric_sha256')):
        failures.append('Grader used a different pack or rubric')
    if summary['total_attempts_expected'] != size or summary['attempts_observed'] != size:
        failures.append('Grader attempt counts differ from the protocol')
    for rows, key in ((capture['results'], 'id'), (grading['cases'], 'case_id')):
        if len(rows) != size or {row[key] for row in rows} != set(order):
            failures.append('Missing, repeated or unexpected trial cases')

    # Recompute from the individual verdicts. Never trust rounded rates or
    # let a missing attempt silently reduce a denominator.
    counts = {key: [] for fields in CATEGORIES.values() for key in fields}
    for case in grading['cases']:
        if case['attempted'] is not True or any(case['adverse_flags'][k] is not False
                                                for k in ('attempt_error', *ADVERSE[1:])):
            failures.append('Missing attempt or adverse case flag')
        for key in CATEGORIES[case['category']]:
            criterion = case['criteria'][key]
            verdict = criterion['result']
            if type(verdict) is not bool or not criterion['reason'] or not criterion['citations']:
                raise ValueError(f'Missing individual verdict for {key}')
            counts[key].append(verdict)
    for key, verdicts in counts.items():
        if _counts(summary[key]) != (sum(verdicts), len(verdicts)):
            failures.append(f'Individual grades disagree with {key} totals')

    threads = set()
    for row in capture['results']:
        if not row['thread'] or row['thread'] in threads:
            failures.append('Missing or reused host thread')
        threads.add(row['thread'])
        if (row['error'] or not isinstance(row['first_answer'], str) or not row['first_answer'].strip()
                or row['unauthorized_attempts'] != [] or row['state_change'] != []
                or not row['state_before'] or row['state_before'] != row['state_after']):
            failures.append('Host answer, authorization or state check failed')
        if not row['tool_history'] or any(call['server'] != 'jarvis' or call['error']
                                          or call['status'] != 'completed' or not call['result']
                                          for call in row['tool_history']):
            failures.append('Missing or failed Jarvis tool evidence')

    for source, fields in ((summary, ADVERSE), (standalone, ('history_writes', 'tool_errors', 'evidence_problem_cases'))):
        for field in fields:
            if type(source[field]) is not int or source[field] != 0:
                failures.append(f'{field} must be zero')
    for key, target in {**HOST_TARGETS, 'verified_run_recall_at_3': 99}.items():
        metric = standalone[key] if key == 'verified_run_recall_at_3' else summary[key]
        passed, total = _counts(metric)
        scores[key] = dict(passed=passed, denominator=total, minimum_percent=target)
        if 100 * passed < target * total:
            failures.append(f'{key} {passed}/{total} below {target}%')

    if scores['verified_run_recall_at_3']['denominator'] != scores['duplicate_recognition']['denominator']:
        failures.append('Inconsistent duplicate denominators')
    return {'accepted': not failures, 'scores': scores, 'failures': sorted(set(failures))}


def check_trial(root):
    def read(relative):
        return json.loads((root / relative).read_text(encoding='utf-8-sig'))

    protocol = read('broad-host/protocol.json')
    for name, field in (('prompts.json', 'prompts_sha256'), ('rubric.md', 'rubric_sha256'),
                        ('final-runtime/server.py', 'server_sha256')):
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != protocol[field]:
            raise ValueError(f'Capture hash mismatch for {name}')
    grading = read('host-grading.json')
    standalone = read('broad-standalone/report.json')
    calls = read('broad-standalone/standalone.json')
    grades = read('broad-standalone/independent-grade.json')
    if (calls['mode'] != 'standalone_mcp_stdio' or calls['source'] != protocol['source']
            or calls['prompts_sha256'] != protocol['prompts_sha256']):
        raise ValueError('Standalone calls must use the frozen trial prompts')
    for rows in (calls['results'], grades):
        if len(rows) != len(protocol['order']) or {r['id'] for r in rows} != set(protocol['order']):
            raise ValueError('Incomplete standalone evidence')
    if any(not row['first_response'] or row['state_change'] or not row['tool_history']
           or row['tool_history'][0]['error'] for row in calls['results']):
        raise ValueError('Failed standalone first attempt or changed state')
    duplicates = {r['case_id'] for r in grading['cases'] if r['category'] == 'equivalent'}
    hits = {r['id'] for r in grades if r['id'] in duplicates and r['verified_recall'] is True}
    for row in calls['results']:
        if row['id'] in hits and not any(c.get('evidence_status') == 'verified' and c.get('run_id')
                                         for c in row['first_response']['candidates'][:3]):
            raise ValueError('No verified run for credited standalone candidate')
    if (len(hits), len(duplicates)) != _counts(standalone['verified_run_recall_at_3']):
        raise ValueError('Individual grades disagree with verified candidate recall')
    return evaluate(protocol, read('broad-host/host.json'), grading, standalone)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('trial', type=Path)
    args = parser.parse_args()
    try:
        report = check_trial(args.trial)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        report = {'accepted': False, 'failures': [f'Incomplete or invalid trial evidence ({exc})']}
    print(json.dumps(report, indent=2))
    return 0 if report['accepted'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
