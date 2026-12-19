"""Score versioned development packs through a disposable MCP server."""
import argparse
import csv
import asyncio
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'benchmark' / 'retrieval_cases.json'
FLOORS = ROOT / 'benchmark' / 'retrieval_floors.json'
# Digests of the LF-normalized files, so a CRLF checkout and an LF checkout agree.
PACK_SHA256 = 'f3c55b2d2594ae080eeeca8d5ab99e8c3d0f2b6506d7edd99bc4c25acc32d902'
NEARMISS_SHA256 = 'e2013ebca606c3305cc8359fc5f8fa34fb2a56c89879cf583730c42b79f9e0fd'
HELDOUT_SHA256 = '587e333c2e18de7015fbe04508cfabcc3ac666ddd7edb12246d61dc67782cf7b'
PACKS = {
    'frozen': (PACK, PACK_SHA256),
    'nearmiss': (ROOT / 'benchmark' / 'retrieval_nearmiss_cases.json', NEARMISS_SHA256),
    'heldout': (ROOT / 'benchmark' / 'retrieval_heldout_cases.json', HELDOUT_SHA256),
}
_CLASSES = ('exact', 'equivalent', 'related', 'new', 'ambiguous')


def load_pack(name='frozen'):
    path, digest = PACKS[name]
    raw = path.read_bytes().replace(b'\r\n', b'\n')
    if hashlib.sha256(raw).hexdigest() != digest:
        label = 'Frozen retrieval pack' if name == 'frozen' else f'Retrieval pack {name}'
        raise ValueError(f'{label} has changed')
    return json.loads(raw)['cases']


def load_floors():
    return json.loads(FLOORS.read_text(encoding='utf-8'))


def score(case, response, identities, verified_runs=None):
    verified_runs = verified_runs or {}
    expected = case['expected_class']
    actual = response.get('match_class')
    valid_classes = {'exact', 'equivalent'} if expected in {'exact', 'equivalent'} else {expected}
    candidates = response.get('candidates', [])
    ids = {c.get('profile_id') for c in candidates if isinstance(c, dict)}
    expected_ids = {identities[key] for key in case['expected_designs']}
    id_ok = expected_ids.issubset(ids) if expected in {'ambiguous', 'related'} else (not expected_ids or bool(expected_ids & ids))
    if expected == 'new':
        id_ok = not ids
    differences = set(response.get('differences') or [])
    for candidate in candidates:
        differences.update(candidate.get('differences') or [])
    difference_ok = set(case['differences']).issubset(differences)
    if expected in {'exact', 'equivalent'}:
        first = candidates[0] if candidates else {}
        id_ok = first.get('profile_id') in expected_ids
        expected_runs = {verified_runs[k] for k in case['expected_designs'] if k in verified_runs}
        if expected_runs:
            id_ok = id_ok and first.get('run_id') in expected_runs
    if expected == 'related' and expected_ids:
        matching = [c for c in candidates if c.get('profile_id') in expected_ids]
        difference_ok = any(set(case['differences']).issubset(set(c.get('differences') or [])) for c in matching)
    return {'pass': actual in valid_classes and id_ok and difference_ok,
            'class_ok': actual in valid_classes, 'ids_ok': id_ok, 'differences_ok': difference_ok}


def candidate_diagnostics(cases, results, identities, verified_runs):
    """Recall among duplicate queries; a run hit must belong to its expected profile."""
    cutoffs = (1, 3, 5, 10)
    counts = {kind: {str(k): 0 for k in cutoffs} for kind in ('profile', 'verified_run')}
    missed = []
    total = 0
    for case, row in zip(cases, results):
        if case['expected_class'] not in {'exact', 'equivalent'}:
            continue
        total += 1
        candidates = (row.get('first_response') or {}).get('candidates') or []
        keys = case['expected_designs']
        profile_ids = {identities[key] for key in keys if key in identities}
        pairs = {(identities[key], verified_runs[key]) for key in keys
                 if key in identities and key in verified_runs}
        profile_rank = next((i for i, candidate in enumerate(candidates, 1)
                             if candidate.get('profile_id') in profile_ids), None)
        run_rank = next((i for i, candidate in enumerate(candidates, 1)
                         if candidate.get('evidence_status') == 'verified'
                         and (candidate.get('profile_id'), candidate.get('run_id')) in pairs), None)
        for k in cutoffs:
            counts['profile'][str(k)] += profile_rank is not None and profile_rank <= k
            counts['verified_run'][str(k)] += run_rank is not None and run_rank <= k
        if not row.get('pass'):
            missed.append({'id': case['id'], 'expected_class': case['expected_class'],
                           'actual_class': (row.get('first_response') or {}).get('match_class'),
                           'profile_rank': profile_rank, 'verified_run_rank': run_rank})
    return {'duplicate_total': total, 'recall_counts': counts, 'missed_duplicates': missed}


def summarize(name, cases, results, identities=None, verified_runs=None):
    """Per-class score, confusion matrix, and false exact/equivalent counts for one pack."""
    per_class = {kind: {'passed': 0, 'total': 0} for kind in _CLASSES}
    confusion = {kind: {} for kind in _CLASSES}
    false_equivalent = false_exact = 0
    for case, row in zip(cases, results):
        expected = case['expected_class']
        payload = row.get('first_response')
        actual = payload.get('match_class') if isinstance(payload, dict) else None
        per_class[expected]['total'] += 1
        per_class[expected]['passed'] += bool(row.get('pass'))
        bucket = actual or 'error'
        confusion[expected][bucket] = confusion[expected].get(bucket, 0) + 1
        if actual == 'equivalent' and expected not in {'exact', 'equivalent'}:
            false_equivalent += 1
        if actual == 'exact' and expected not in {'exact', 'equivalent'}:
            false_exact += 1
    summary = {'pack': name, 'pack_sha256': PACKS[name][1], 'count': len(results),
               'passed': sum(bool(row.get('pass')) for row in results), 'per_class': per_class,
               'confusion': confusion, 'false_equivalent': false_equivalent, 'false_exact': false_exact,
               'results': results}
    if identities is not None and verified_runs is not None:
        summary['candidate_diagnostics'] = candidate_diagnostics(cases, results, identities, verified_runs)
    return summary


def check_floors(report, floors=None):
    """Return human-readable failures. An empty list means every recorded floor holds."""
    floors = load_floors() if floors is None else floors
    packs = report.get('packs') or {}
    failures = []
    frozen_floor = floors.get('frozen') or {}
    frozen = packs.get('frozen')
    if frozen is None:
        failures.append('frozen pack was not scored')
    else:
        passed = frozen.get('passed', -1)
        need = frozen_floor.get('min_passed', 64)
        if passed < need:
            failures.append(f'frozen passed {passed} < {need}')
        new_passed = ((frozen.get('per_class') or {}).get('new') or {}).get('passed', -1)
        new_need = frozen_floor.get('min_new_passed', 20)
        if new_passed < new_need:
            failures.append(f'frozen new {new_passed} < {new_need}')
        classes = frozen.get('per_class') or {}
        related = (classes.get('related') or {}).get('passed', 0)
        minimum = frozen_floor.get('min_related_passed', 0)
        if related < minimum:
            failures.append(f'frozen related {related} < {minimum}')
        # The host decides equivalence. The local engine must surface the
        # right verified evidence even when it classifies a hit as related.
        threshold = frozen_floor.get('min_verified_recall_at_3_percent')
        if threshold is not None:
            diag = frozen.get('candidate_diagnostics') or {}
            total = diag.get('duplicate_total')
            hits = (diag.get('recall_counts') or {}).get('verified_run', {}).get('3')
            expected = sum((classes.get(k) or {}).get('total', 0) for k in ('exact', 'equivalent'))
            if (type(total) is not int or type(hits) is not int or total != expected or
                    not 0 <= hits <= total or not total or hits * 100 < total * threshold):
                failures.append(f'frozen verified run recall at 3 {hits}/{total} below {threshold}% or incomplete')
    if packs.get('nearmiss') is None:
        failures.append('nearmiss pack was not scored')
    for name, limits in floors.items():
        for field in ('false_exact', 'false_equivalent'):
            cap = limits.get('max_' + field)
            if cap is None:
                continue
            got = (packs.get(name) or {}).get(field)
            if got is None or got > cap:
                failures.append(f'{name} {field} {got} exceeds {cap} or was not measured')
    for name, pack in packs.items():
        errors = sum('error' in row or row.get('first_response') is None for row in pack.get('results', []))
        if errors:
            failures.append(f'{name} had {errors} tool error(s)')
    if report.get('no_research_writes') is not True:
        failures.append('research state changed or was not checked')
    if (report.get('reproduction') or {}).get('pass') is not True:
        failures.append('reproduction check failed or was not run')
    return failures


def snapshot(state):
    """Capture research state bytes; no paths outside the temporary state are read."""
    return {str(p.relative_to(state)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(state.rglob('*')) if p.is_file() and not p.name.endswith(('-shm', '-wal'))}


async def _search_pack(session, cases, identities, verified_runs):
    results = []
    for case in cases:
        arguments = {'query': case['prompt']}
        try:
            response = await session.call_tool('jarvis_search_studies', arguments)
            payload = response.structured_content
            if response.is_error or not isinstance(payload, dict):
                raise ValueError(str(response.content))
            outcome = score(case, payload, identities, verified_runs)
            results.append({'id': case['id'], 'expected_class': case['expected_class'], 'first_response': payload,
                            'tool_history': [{'tool': 'jarvis_search_studies', 'arguments': arguments}], **outcome})
        except Exception as exc:
            results.append({'id': case['id'], 'expected_class': case['expected_class'], 'first_response': None,
                            'tool_history': [{'tool': 'jarvis_search_studies', 'arguments': arguments}],
                            'pass': False, 'error': str(exc)})
    return results


async def run(report_path, packs=None):
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client
    from tests.check_mcp import call
    from tests.outcome_fixtures import packet_registry, packet_studies
    selected = list(packs or ('frozen', 'nearmiss'))
    unknown = [name for name in selected if name not in PACKS]
    if unknown:
        raise ValueError('Unknown retrieval pack: ' + ', '.join(unknown))
    loaded = {name: load_pack(name) for name in selected}
    with tempfile.TemporaryDirectory(prefix='jarvis-retrieval-eval-') as tmp:
        root=Path(tmp); state=root/'state'; cwd=root/'cwd'; cwd.mkdir()
        manifest,_=packet_registry(root/'datasets')
        registry=json.loads(manifest.read_text(encoding='utf-8'))
        for key in ('gap_matched','gap_earnings','gap_zero','earnings','macro'):
            path=manifest.parent / (key+'.csv')
            rows=[{'date':date,'event_id':key+str(i),'cohort':'synthetic', 'return_before':'0',
                   'return_after':str(value),'sector_change':str(control)}
                  for i,(date,value,control) in enumerate([
                    ('2024-03-01',1.2,0.2),('2024-03-02',-0.5,-0.1),('2024-03-04',0.8,0.3),
                    ('2024-03-05',0.2,0.1),('2024-03-06',0.4,0.2),('2024-03-07',-0.3,0.0),('2024-03-08',0.6,0.1)])]
            with path.open('w',encoding='utf-8',newline='') as f:
                writer=csv.DictWriter(f,fieldnames=list(rows[0])); writer.writeheader(); writer.writerows(rows)
            registry[key]={'kind':'observations','path':path.name,'source':'Authorized generated synthetic '+key,
                           'version':'1','sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'evidence':'synthetic'}
        manifest.write_text(json.dumps(registry),encoding='utf-8')
        params=StdioServerParameters(command=sys.executable,args=['-B',str(ROOT/'server.py')],cwd=str(cwd),
            env={'JARVIS_STATE_DIR':str(state),'JARVIS_DATASETS_FILE':str(manifest),'PYTHONUTF8':'1'})
        async with stdio_client(params) as (reader,writer):
            async with ClientSession(reader,writer) as session:
                await session.initialize()
                await call(session,'jarvis_create_topic',{'topic_id':'retrieval-fixtures','name':'Retrieval fixtures',
                    'scope':'Authorized synthetic studies across equities and macro releases.'})
                matched={'kind':'matched_control','name':'matched peers','column':'sector_change'}
                specs={
                  'gap_matched':('Do overnight US equity gaps persist to the next close relative to matched controls?', 'US equities','all overnight gaps','next close',matched),
                  'gap_earnings':('Do earnings-only overnight US equity gaps persist to the next close relative to matched controls?', 'US equities','earnings-only overnight gaps','next close',matched),
                  'gap_zero':('Do overnight US equity gaps persist to the next close relative to zero?', 'US equities','all overnight gaps','next close',{'kind':'zero'}),
                  'earnings':('How do US stock returns react to earnings announcements versus matched firms?', 'US equities','earnings announcements','next close',matched),
                  'macro':('How do markets react to central bank interest-rate announcements?', 'US market','interest-rate announcement','next close',{'kind':'zero'})}
                identities={}; verified_runs={}
                example=await call(session,'jarvis_get_example',{'topic':'equity-events'})
                for key,(question,universe,event,window,benchmark) in specs.items():
                    topic_id='fixture-'+key.replace('_','-')
                    await call(session,'jarvis_create_topic',{'topic_id':topic_id,'name':key.replace('_',' '),
                        'scope':'Authorized synthetic '+event+' observations.', 'base_topic':'equity-events'})
                    request={**example['request'],'question':question,'universe':universe,
                             'event_definition':event,'window':window}
                    request['benchmark']=benchmark
                    request['analysis_method']={'module':'paired_event_change', 'before':'return_before',
                            'after':'return_after', 'benchmark':benchmark, 'measure':request['metric'],
                            'required_inputs':['event_id','cohort','return_before','return_after'] + ([] if key == 'gap_zero' else ['sector_change']),
                            'checks':['Check synthetic event coverage.'], 'method':'Compute after-minus-before return against the stated benchmark.'}
                    draft=await call(session,'jarvis_frame_brief',{'topic':topic_id,'operation_id':'fixture-'+key,'request':request})
                    if draft['output']['readiness'] != 'review': raise ValueError(str(draft))
                    decision=await call(session,'jarvis_approve_brief',{'draft_id':draft['run_id'],
                        'brief_sha256':draft['output']['brief_sha256'],'reviewer':'SYNTHETIC FIXTURE DECISION'})
                    order=await call(session,'jarvis_create_work_order',{'approval_id':decision['approval_id']})
                    await call(session,'jarvis_split_dataset',{'dataset_id':key,'date_column':'date','training_through':'2024-03-04'})
                    result=await call(session,'jarvis_run_study',{'order_id':order['run_id'],'dataset_id':key,'partition':'training'})
                    finding=(await call(session,'jarvis_recall',{'run_id':result['run_id']}))['findings'][0]
                    if finding['evidence_status'] != 'verified': raise ValueError('Fixture study is not verified: '+key)
                    identities[key]=finding['profile_id']; verified_runs[key]=result['run_id']
                    if key == 'gap_matched':
                        await call(session,'jarvis_freeze_training',{'training_run_id': result['run_id']})
                        holdout=await call(session,'jarvis_run_study',{'order_id':order['run_id'],'dataset_id':key,'partition':'holdout'})
                        hold_finding=(await call(session,'jarvis_recall',{'run_id':holdout['run_id']}))['findings'][0]
                        if hold_finding['evidence_status'] != 'verified':
                            raise ValueError('Holdout fixture is not verified: '+key)
                        verified_runs[key]=holdout['run_id']
                    if key == 'macro':
                        revised=await call(session,'jarvis_revise_profile',{
                            'profile_id': finding['profile_id'], 'expected_revision': finding['revision'],
                            'operation_id': 'fixture-macro-second-revision',
                            'changes': {'hypothesis': 'Same rate-decision design, recorded again so retrieval sees two revisions.'}})
                        if revised.get('revision') != finding['revision'] + 1:
                            raise ValueError('Macro fixture did not record a second revision')
                reports=await packet_studies(session, [('packet-v1', '2024-03-04')])
                finding=(await call(session,'jarvis_recall',{'run_id':reports[0]['run_id']}))['findings'][0]
                if finding['evidence_status'] != 'verified': raise ValueError('Packet study is not verified')
                identities['options_iv']=finding['profile_id']; verified_runs['options_iv']=reports[0]['run_id']
                before=snapshot(state)
                scored={}
                for name, cases in loaded.items():
                    scored[name]=summarize(name, cases, await _search_pack(session, cases, identities, verified_runs), identities, verified_runs)
                reproduce_args={'query':specs['gap_matched'][0], 'reproduce':True}
                reproduction = await session.call_tool('jarvis_search_studies', reproduce_args)
                reproduce_result = reproduction.structured_content if not reproduction.is_error else {'error':str(reproduction.content)}
                reproduction_check={'arguments':reproduce_args,'response':reproduce_result,
                    'pass':isinstance(reproduce_result,dict) and reproduce_result.get('match_class')=='reproduction'}
                after=snapshot(state)
    primary = scored.get('frozen') or next(iter(scored.values()))
    report={'pack_sha256':primary['pack_sha256'],'identities':identities,'verified_runs':verified_runs,
            'count':primary['count'],'passed':primary['passed'],'no_research_writes':before==after,
            'per_class':primary['per_class'],'confusion':primary['confusion'],
            'false_equivalent':primary['false_equivalent'],'false_exact':primary['false_exact'],
            'reproduction':reproduction_check,'results':primary['results'],'packs':scored}
    report_path=Path(report_path); report_path.parent.mkdir(parents=True,exist_ok=True)
    with report_path.open('x',encoding='utf-8') as f: json.dump(report,f,indent=2,ensure_ascii=False)
    return report


def _public_summary(report):
    shown={key: value for key, value in report.items() if key != 'results'}
    shown['packs']={name: {key: value for key, value in summary.items() if key != 'results'}
                    for name, summary in report.get('packs', {}).items()}
    return shown


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--report', required=True)
    parser.add_argument('--enforce-floors', action='store_true')
    parser.add_argument('--packs', default='frozen,nearmiss',
                        help='Comma-separated packs. The sealed heldout pack is scored only when named.')
    args=parser.parse_args()
    names=[item.strip() for item in args.packs.split(',') if item.strip()]
    result=asyncio.run(run(args.report, names))
    print(json.dumps(_public_summary(result), indent=2))
    if args.enforce_floors:
        failures=check_floors(result)
        if failures:
            print('\n'.join(failures), file=sys.stderr)
            raise SystemExit(1)
