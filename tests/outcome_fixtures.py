"""Isolated synthetic panel fixtures reusable by outcome tests."""
import csv
import hashlib
import json
from pathlib import Path
from tests.check_mcp import call

ROOT = Path(__file__).resolve().parents[1]


def packet_registry(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    entries, packets = {}, {}
    for version in (1, 2):
        packet = json.loads((ROOT / 'tests' / 'fixtures' / f'index-options-panel-v{version}.json').read_text(encoding='utf-8'))
        packets[version] = packet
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


async def packet_studies(session, selections=None):
    example = await call(session, 'jarvis_get_example', {'topic': 'index-options'})
    request = {**example['request'], 'round_trip_cost': '0.30',
               'event_definition': 'Synthetic one-month ATM index-option events'}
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
    return reports
