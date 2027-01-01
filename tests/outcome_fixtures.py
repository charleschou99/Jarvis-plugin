"""Isolated synthetic panel fixtures reusable by outcome tests."""
import csv
import hashlib
import json
from pathlib import Path
from tests.check_mcp import call

ROOT = Path(__file__).resolve().parents[1]
# What an honest plan of these four events says. It estimates, because so few events confirm nothing.
PLAN = {'study_type': 'event', 'claim': 'estimate', 'expected_effect': '0.45', 'effect_basis': 'The training events of the first panel.', 'variability': '0.10',
        'variability_basis': 'The training events of the first panel.', 'expected_observations': 2, 'earlier_looks': [],
        'attempts_elsewhere': {'count': 0, 'note': 'Nothing else was tried.'}, 'search': None}


def packet_registry(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    entries, packets = {}, {}
    for version in (1, 2):
        packet = json.loads((ROOT / 'tests' / 'fixtures' / f'index-options-panel-v{version}.json').read_text(encoding='utf-8'))
        packets[version] = packet
        packet['rows'] = [{**row, 'instrument': 'SYN-' + row['event_id'], 'event_type': row['cohort'], 'available_at': row['date'] + 'T13:30:00Z'} for row in packet['rows']]
        # The same data keeps one split, so the earlier cutoff needs data of its own.
        for suffix, rows in {'': packet['rows'], **({'-early': packet['rows'][:-1]} if version == 2 else {})}.items():
            path = directory / f'panel-v{version}{suffix}.csv'
            with path.open('w', encoding='utf-8', newline='') as f:
                writer = csv.DictWriter(f, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
            entries[f'packet-v{version}{suffix}'] = {'kind': 'observations', 'path': path.name,
                'source': f'Synthetic test panel v{version}', 'version': str(version),
                'sha256': hashlib.sha256(path.read_bytes()).hexdigest(), 'evidence': 'synthetic'}
    bad_path = directory / 'missing-control.csv'
    with bad_path.open('w', encoding='utf-8', newline='') as f:
        rows = packets[1]['rows']
        fields = [k for k in rows[0] if k != 'control_iv_change']
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)
    entries['packet-missing-control'] = {'kind': 'observations', 'path': bad_path.name,
        'source': 'Synthetic malformed fixture missing matched control', 'version': '1',
        'sha256': hashlib.sha256(bad_path.read_bytes()).hexdigest(), 'evidence': 'synthetic'}
    manifest = directory / 'datasets.json'
    manifest.write_text(json.dumps(entries), encoding='utf-8')
    return manifest, packets


async def packet_studies(session, selections=None, after_first=None, *, plan=PLAN):
    """The training reports. ``after_first`` gets the first one before any other panel is studied, so that its holdout is opened as the plan says."""
    example = await call(session, 'jarvis_get_example', {'topic': 'index-options'})
    request = {**example['request'], 'round_trip_cost': '0.30',
               'event_definition': 'Synthetic one-month ATM index-option events', 'evidence_plan': plan}
    draft = await call(session, 'jarvis_frame_brief', {'topic': 'index-options', 'request': request})
    assert draft['output']['readiness'] == 'review', draft
    decision = await call(session, 'jarvis_approve_brief', {'draft_id': draft['run_id'],
        'brief_sha256': draft['output']['brief_sha256'], 'reviewer': 'SYNTHETIC FIXTURE DECISION'})
    order = await call(session, 'jarvis_create_work_order', {'approval_id': decision['approval_id']})
    reports = []
    for identifier, cutoff in (selections if selections is not None else [('packet-v1', '2024-03-04'), ('packet-v2', '2024-03-04'), ('packet-v2-early', '2024-03-01')]):
        await call(session, 'jarvis_split_dataset', {'dataset_id': identifier, 'date_column': 'date', 'training_through': cutoff})
        reports.append(await call(session, 'jarvis_run_study', {'order_id': order['run_id'], 'dataset_id': identifier,
            'partition': 'training'}))
        if after_first and len(reports) == 1:
            await after_first(reports[0])
    return reports


async def packet_opened(session, training_run_id, person='SYNTHETIC FIXTURE DECISION'):
    """The second decision: say that nothing came before, read the check, and open the holdout with its hash."""
    run = {'training_run_id': training_run_id}
    await call(session, 'jarvis_attach_log', {**run, 'nothing_to_add': True, 'person': person})
    found = await call(session, 'jarvis_check_study', run)
    assert found['ready'], found['blockers']
    return await call(session, 'jarvis_freeze_training', {**run, 'readiness_sha256': found['readiness_sha256'], 'person': person,
        'accepted_warnings': sorted({item['code'] for item in found['warnings']})})
