"""Durable, conservative projections of study records."""
import decimal
import hashlib
import json
import sqlite3
from pathlib import Path

from . import warm
from .store import Journal, clean, digest, encode, masked_values

_TAMPERED = "tampered"
_UNVERIFIABLE = "unverifiable"
_UNAVAILABLE = "unavailable"
_POINTER = ("profile_id", "revision", "profile_sha256")


def _sources(db, run):
    """Verify source links and return a fingerprint of exactly the evidence used."""
    from . import approval, datasets, profiles
    sources = [run]
    try:
        order = db.get(run['parent'])
        sources.append(order)
        approved = db.get(order['parent'])
        sources.append(approved)
        draft = db.get(approved['parent'])
        sources.append(draft)
        if (order['action'], approved['action'], draft['action']) != ('order', 'approve', 'framing') or any(x['status'] != 'ok' for x in (order, approved, draft)):
            return 'mismatch', None
        request = approval.review_request(draft['id'], draft['output'])
        approval.validate(request, approved['output'])
        brief = request['brief']
        if order['output'].get('approved') != brief or order['output'].get('brief_sha256') != request['brief_sha256']:
            return 'mismatch', None
        profile = (draft['input'] or {}).get('profile_snapshot')
        if brief.get('profile_sha256'):
            profiles.validate_profile(profile)
            if profile['profile_sha256'] != brief['profile_sha256']:
                return 'mismatch', None
            for source in (order, run):
                snapshot = (source['input'] or {}).get('profile_snapshot')
                if snapshot is not None and snapshot != profile:
                    return 'mismatch', None
        checks = [e['details'] for e in db.entries(run['id']) if e['kind'] == 'eval']
        if not checks:
            return 'missing', None
        if len(checks) != 1:
            return 'mismatch', None
        expected_check = {'criteria': run['action'] + '/v1', 'verdict': 'provisional_pass'}
        if run['status'] != 'ok':
            expected_check = {'criteria': run['action'] + '/v1', 'verdict': 'provisional_fail', 'failure': run.get('output')}
        if checks[0] != expected_check:
            return 'mismatch', None
        sources.append(checks[0])
        provenance = (run['output'] or {}).get('input_provenance') or (run['input'] or {}).get('input_provenance') or {}
        if run['status'] == 'ok' and not provenance:
            return 'missing', None
        for kind, item in provenance.items():
            split = datasets.split_record(db, item['dataset_id'])
            if not split:
                return 'missing', None
            part = split['partitions'][item['role']]
            partition_id = digest({'source': split['source'], 'rule': split['rule'], 'role': item['role'], 'sha256': part['sha256']})
            if partition_id != part['partition_id']:
                return 'mismatch', None
            expected = datasets.partition_provenance(split, item['role'])
            if item != expected:
                return 'mismatch', None
            row = db.db.execute('SELECT rows FROM dataset_partitions WHERE id=?', (part['partition_id'],)).fetchone()
            if row is None:
                return 'missing', None
            if digest(json.loads(row['rows'])) != part['sha256']:
                return 'mismatch', None
            supplied = (run['input'] or {}).get('rows' if kind == 'observations' else kind)
            if supplied is not None and digest(supplied) != part['sha256']:
                return 'mismatch', None
            sources.extend([split, part])
        return 'verified', digest(sources)
    except (ValueError, KeyError, TypeError, AttributeError, json.JSONDecodeError):
        return 'missing', None


def observation_dates(db, run):
    """Read the session dates defined by this study's saved observation split."""
    from . import datasets
    inp = run['input']
    if not isinstance(inp, dict):
        raise ValueError('Incomplete observation input.')
    if ('rows' not in inp and run['status'] != 'ok' and not inp.get('input_provenance')
            and not (run['output'] or {}).get('input_provenance')):
        return []
    rows = inp['rows']
    obs = inp['input_provenance']['observations']
    split = datasets.split_record(db, obs['dataset_id'])
    if (not split or split['rule']['kind'] != 'chronological'
            or not isinstance(rows, list) or not rows):
        raise ValueError('Incomplete observation split evidence.')
    part = split['partitions'][obs['role']]
    if (part['partition_id'] != obs['partition_id'] or digest(rows) != part['sha256']
            or part['partition_id'] != digest({'source': split['source'], 'rule': split['rule'],
                                              'role': obs['role'], 'sha256': part['sha256']})):
        raise ValueError('Observation rows do not match the saved split.')
    column = split['rule']['date_column']
    return [datasets.session_date(row[column]).isoformat() for row in rows]


def _coverage(dates):
    return {'start': min(dates, default=None), 'end': max(dates, default=None)}


def _legacy_coverage(run):
    return _coverage([r['date'] for r in (run['input'] or {}).get('rows', []) if r.get('date')])


def _project(db, run):
    inp = run['input'] or {}
    output = run['output'] or {}
    profile = inp.get('profile_snapshot') or {}
    parent = None
    if run.get('parent'):
        try:
            parent = db.get(run['parent'])
        except ValueError:
            pass
    order = (parent or {}).get('output') or {}
    approval_run = None
    if parent and parent.get('parent'):
        try:
            approval_run = db.get(parent['parent'])
        except ValueError:
            pass
    if not profile:
        profile = ((parent or {}).get('input') or {}).get('profile_snapshot') or {}
    research = profile.get('research') or {}
    brief = order.get('approved') or {}
    provenance = output.get('input_provenance') or inp.get('input_provenance') or {}
    obs = provenance.get('observations') or {}
    checks = next((e['details'] for e in db.entries(run['id']) if e['kind'] == 'eval'), None)
    fingerprint = digest({'input': run['input'], 'output': run['output'], 'checks': checks})
    try:
        coverage = _coverage(observation_dates(db, run))
    except (ValueError, TypeError, AttributeError, KeyError):
        coverage = {'start': None, 'end': None}
    result = {
        'run_id': run['id'], 'created': run['created'], 'status': run['status'],
        'order_run_id': run.get('parent'),
        'approval_run_id': (parent or {}).get('parent'),
        'draft_run_id': (approval_run or {}).get('parent'),
        'brief_sha256': order.get('brief_sha256'), 'evidence_sha256': fingerprint,
        'question': brief.get('question', research.get('question', output.get('question'))),
        'hypothesis': brief.get('hypothesis', research.get('hypothesis')),
        'universe': brief.get('universe', research.get('universe')),
        'window': brief.get('window', research.get('window')),
        'benchmark': brief.get('benchmark', research.get('benchmark')),
        'metric': brief.get('metric', research.get('metric')),
        'dataset_id': obs.get('dataset_id') or (inp.get('arguments') or {}).get('dataset_id'),
        'partition': obs.get('role') or (inp.get('arguments') or {}).get('partition'),
        'result': output if run['status'] == 'ok' else None,
        'sample_size': output.get('n'), 'unit': output.get('unit', brief.get('unit')),
        'limitations': output.get('limitations'), 'revisit': 'Specify new evidence or a changed research design before revisiting.',
        'conclusion': 'inconclusive' if run['status'] == 'ok' else 'blocked',
        'input_provenance': provenance, 'method': brief.get('analysis_method'),
        'event_definition': brief.get('event_definition', research.get('event_definition')),
        'round_trip_cost': brief.get('round_trip_cost', research.get('round_trip_cost')),
        'validation_criteria': brief.get('validation_criteria', research.get('validation_criteria')),
        'partition_id': obs.get('partition_id'),
        'coverage': coverage,
        'source_run_id': run['id'], 'error': output.get('error') if run['status'] != 'ok' else None,
        '_order_sha256': digest(order) if parent else None,
    }
    pointers = []
    seen = set()
    parent_snapshot = ((parent or {}).get('input') or {}).get('profile_snapshot') if parent else None
    for source in (profile, brief, parent_snapshot):
        found = _pointer_from(source)
        identity = found.get('profile_id')
        if identity and identity not in seen:
            seen.add(identity)
            pointers.append(found)
    chosen = pointers[0] if pointers else {}
    result['profile_id'] = chosen.get('profile_id')
    result['revision'] = chosen.get('revision')
    result['profile_sha256'] = chosen.get('profile_sha256')
    result['_pointers'] = pointers
    return result, fingerprint


class _CannotRecompute(ValueError):
    pass


def _json_object(raw):
    if not isinstance(raw, str) or not raw:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _pointer_from(record):
    if not isinstance(record, dict):
        return {}
    found = {}

    def take(source):
        if not isinstance(source, dict):
            return
        for key in _POINTER:
            if source.get(key) is not None and key not in found:
                found[key] = source[key]

    take(record.get("profile_snapshot") if isinstance(record.get("profile_snapshot"), dict) else None)
    take(record)
    take(record.get("approved"))
    take(record.get("brief"))
    return found


def _recover_pointer(conn, run_id, index_row):
    """Profile identity for a study whose own record can no longer be read."""
    pointer = {"run_id": run_id, "created": "", "profile_id": None, "revision": None, "profile_sha256": None,
               "evidence_reason": "Study record is unreadable."}
    if index_row is not None:
        cached = _json_object(index_row["snapshot"])
        found = _pointer_from(cached)
        if cached and cached.get("created"):
            pointer["created"] = cached["created"]
        if found.get("profile_id"):
            pointer.update(found)
            pointer["evidence_reason"] = "Study record is unreadable. The profile pointer was recovered from the outcome index."
            return pointer
    current = run_id
    seen = set()
    for _ in range(8):
        if not current or current in seen:
            break
        seen.add(current)
        row = conn.execute("SELECT id, parent, created, input, output FROM runs WHERE id=?", (current,)).fetchone()
        if row is None:
            break
        if current == run_id and row["created"]:
            pointer["created"] = row["created"]
        for raw in (row["input"], row["output"]):
            found = _pointer_from(_json_object(raw))
            if found.get("profile_id"):
                pointer.update(found)
                pointer["evidence_reason"] = "Study record is unreadable. The profile pointer was recovered from the study chain."
                return pointer
        current = row["parent"]
    return pointer


def _expected_output(db, run):
    """Recompute the stored study output from its stored inputs and approved order."""
    from .profiles import IMPLEMENTATION_CHANGED, NEEDS_IMPLEMENTATION, analysis_method
    from .study import analyze
    parent_id = run.get("parent")
    if not parent_id:
        raise _CannotRecompute("The study has no work order to recompute against.")
    try:
        parent = db.get(parent_id)
    except (ValueError, json.JSONDecodeError):
        raise _CannotRecompute("The work order is unreadable.") from None
    if parent.get("action") != "order" or not isinstance(parent.get("output"), dict):
        raise _CannotRecompute("The study is not tied to a readable work order.")
    order = parent["output"]
    method = analysis_method(order)
    if not isinstance(method, dict):
        raise _CannotRecompute("The work order has no analysis method.")
    module = method.get("module")
    if module is None and method.get("id") == "paired-event-change":
        module = "paired_event_change"
    if not isinstance(module, str) or not module.isidentifier():
        raise _CannotRecompute("The analysis method module is missing.")
    path = Path(__file__).resolve().parents[1] / "recipes" / f"{module}.py"
    if not path.is_file():
        raise _CannotRecompute("The analysis method module is missing.")
    if method.get("implementation_sha256"):
        try:
            source = path.read_bytes().replace(b"\r\n", b"\n")
        except OSError as exc:
            raise _CannotRecompute("The analysis method module cannot be read.") from exc
        if hashlib.sha256(source).hexdigest() != method["implementation_sha256"]:
            raise _CannotRecompute(IMPLEMENTATION_CHANGED)
    inp = run.get("input")
    if not isinstance(inp, dict) or not isinstance(inp.get("rows"), list):
        raise _CannotRecompute("The study input has no observation rows to recompute.")
    arguments = inp.get("arguments") if isinstance(inp.get("arguments"), dict) else {}
    provenance = inp.get("input_provenance") if isinstance(inp.get("input_provenance"), dict) else {}
    observations = provenance.get("observations") if isinstance(provenance.get("observations"), dict) else {}
    partition = arguments.get("partition") or observations.get("role") or "training"
    try:
        result = analyze(order, inp["rows"], inp.get("ledger"), inp.get("marks"),
                         prior_session_reference=inp.get("prior_session_reference"),
                         partition=partition, fitted_parameters=inp.get("fitted_parameters"))
    except ValueError as exc:
        text = str(exc)
        if text in (IMPLEMENTATION_CHANGED, NEEDS_IMPLEMENTATION) or "installed analysis method" in text:
            raise _CannotRecompute(text) from exc
        raise
    except OSError as exc:
        raise _CannotRecompute("The analysis method module cannot be read.") from exc
    except (KeyError, TypeError, AttributeError):
        # Invalid stored inputs are handled as mismatches by _recompute_verdict.
        raise
    except Exception as exc:
        # An installed recipe can raise its own exceptions. Do not roll back the
        # original completed calculation when the verification pass fails.
        raise _CannotRecompute("The analysis method could not complete verification.") from exc
    expected = dict(result)
    for key in ("input_provenance", "training_run_id"):
        if key in inp:
            expected[key] = inp[key]
    return expected


def _recompute_verdict(db, run):
    """'match', 'differ', 'unverifiable', or 'skip' for a run that is not a successful result."""
    if run.get("status") != "ok":
        output = run.get("output") or {}
        if isinstance(output, dict) and "mean_excess_change" in output:
            return "differ", "A finished result is stored with a status other than ok."
        return "skip", None
    try:
        expected = _expected_output(db, run)
    except _CannotRecompute as exc:
        return "unverifiable", str(exc)
    except (ValueError, KeyError, TypeError, AttributeError, json.JSONDecodeError):
        return "differ", "Stored output does not match recomputation from the stored inputs."
    stored = run.get("output")
    if not isinstance(stored, dict) or clean(expected) != clean(stored):
        return "differ", "Stored output does not match recomputation from the stored inputs."
    return "match", None


def _receipt_for(verdict, status, source_hash):
    if verdict == "differ" or status == "mismatch":
        return _TAMPERED
    if verdict == "unverifiable":
        return _UNVERIFIABLE
    if verdict == "match" and status == "verified" and source_hash:
        return source_hash
    return source_hash or _UNAVAILABLE


def index_run(db, run_id):
    """Called inside the same transaction as completion; never replace original evidence.

    A receipt is written only after the stored output is recomputed from the stored
    inputs. A mismatch is recorded as tampered and is not replaced by a later rebuild.
    """
    run = db.get(run_id)
    if run['action'] != 'study' or run['status'] == 'running':
        return False
    projection, fingerprint = _project(db, run)
    projection.pop('_pointers', None)
    status, source_hash = _sources(db, run)
    verdict, _reason = _recompute_verdict(db, run)
    if verdict == "differ":
        status = "mismatch"
    elif verdict == "unverifiable" and status != "mismatch":
        status = "unverifiable"
    db.db.execute('INSERT OR IGNORE INTO outcome_receipts VALUES (?,?)', (run_id, _receipt_for(verdict, status, source_hash)))
    if status == "mismatch":
        db.db.execute(
            'UPDATE outcome_receipts SET source_sha256=? WHERE run_id=? AND source_sha256 IN (?,?)',
            (_TAMPERED, run_id, _UNVERIFIABLE, _UNAVAILABLE),
        )
    elif verdict in ("match", "skip") and status == "verified" and source_hash:
        # The pending index pins the study while its sources or method are unavailable.
        db.db.execute(
            'UPDATE outcome_receipts SET source_sha256=? WHERE run_id=? AND source_sha256 IN (?,?) '
            'AND EXISTS (SELECT 1 FROM outcome_index WHERE run_id=? AND evidence_sha256=?)',
            (source_hash, run_id, _UNVERIFIABLE, _UNAVAILABLE, run_id, fingerprint),
        )
    cursor = db.db.execute('INSERT OR IGNORE INTO outcome_index VALUES (?,?,?)',
                           (run_id, encode(projection), fingerprint))
    receipt = db.db.execute('SELECT source_sha256 FROM outcome_receipts WHERE run_id=?', (run_id,)).fetchone()
    if (receipt and verdict == "match" and status == "verified" and source_hash
            and receipt['source_sha256'] == source_hash):
        db.db.execute('UPDATE outcome_index SET snapshot=?, evidence_sha256=? WHERE run_id=?',
                      (encode(projection), fingerprint, run_id))
    return bool(cursor.rowcount)


def rebuild(state):
    db = Journal(state)
    try:
        with db.write():
            db.db.execute('BEGIN IMMEDIATE')
            ids = [row['id'] for row in db.db.execute("SELECT id FROM runs WHERE action='study' AND status!='running'")]
            added, unreadable = 0, []
            for rid in ids:
                try:
                    added += index_run(db, rid)
                except (ValueError, TypeError, AttributeError, KeyError):
                    unreadable.append(rid)
        return {'indexed': added, 'total': len(ids), 'unreadable': unreadable}
    finally:
        db.db.close()


def _verification_key(raw, profile_id, run_id):
    """Only the shipped, deterministic recipe implementations are eligible."""
    from . import calculations, study
    shipped = set(calculations.BUILT_INS) | {
        ("software_ab", "90516d6884ef07f9f09204bb655d687b96bf5f102b3ef47eb88ce66414398b6c")
    }
    roots = {Path(__file__).resolve().parents[1], Path(study.ROOT)}
    try:
        for module, expected in shipped:
            for root in roots:
                source = (root / "recipes" / f"{module}.py").read_bytes().replace(b"\r\n", b"\n")
                if hashlib.sha256(source).hexdigest() != expected:
                    return None, set()
    except OSError:
        return None, set()
    ctx = decimal.getcontext().copy()
    ctx.clear_flags()
    return warm.digest("findings", warm.sha(raw), profile_id, run_id, masked_values(), repr(ctx)), shipped


def findings(state, *, profile_id=None, run_id=None):
    path = Path(state) / 'journal.sqlite3'
    if not path.exists():
        return []
    # Read-only access is important: recall must not initialize or modify history.
    key = db = None
    raw = warm.image(path) if warm.enabled() else None
    if raw is not None:
        key, shipped = _verification_key(raw, profile_id, run_id)
        if key is not None:
            cached = warm.get(key)
            if cached is not None:
                return cached
            try:
                db = Journal.reader(state, snapshot=raw)
            except sqlite3.Error:
                key = db = None
    if db is None:
        db = Journal.reader(state)
    conn = db.db
    try:
        conn.execute('BEGIN')
        has_index = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='outcome_index'").fetchone()
        where = ' WHERE run_id=?' if run_id else ''
        saved = {row['run_id']: row for row in conn.execute('SELECT * FROM outcome_index' + where, (run_id,) if run_id else ())} if has_index else {}
        query = "SELECT id FROM runs WHERE action='study' AND (status!='running' OR output IS NOT NULL)" + (' AND id=?' if run_id else '')
        runs = {row['id']: row for row in conn.execute(query, (run_id,) if run_id else ())}
        has_receipts = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='outcome_receipts'").fetchone()
        records = []
        for rid in saved.keys() | runs.keys():
            row = saved.get(rid)
            reason = None
            pointers = []
            try:
                if rid not in runs:
                    cached = json.loads(row['snapshot'])
                    # Recover the pointer only. Never present a cached result as evidence.
                    item = {key: cached.get(key) for key in ('profile_id', 'revision', 'profile_sha256')}
                    status = 'missing'
                    reason = 'The study run is missing from the journal.'
                else:
                    try:
                        run = db.get(rid)
                    except (ValueError, json.JSONDecodeError):
                        raise _CannotRecompute('Study record is unreadable.') from None
                    item, fingerprint = _project(db, run)
                    pointers = item.pop('_pointers', [])
                    status, source_hash = _sources(db, run)
                    verdict, reason = _recompute_verdict(db, run)
                    if verdict == 'differ':
                        status = 'mismatch'
                    elif verdict == 'unverifiable':
                        status = 'unverifiable'
                    elif status == 'verified':
                        receipt = conn.execute('SELECT source_sha256 FROM outcome_receipts WHERE run_id=?',
                                               (rid,)).fetchone() if has_receipts else None
                        if receipt and source_hash != receipt['source_sha256']:
                            status = 'mismatch'
                            reason = 'The outcome receipt does not match the stored sources.'
                        elif not row or not receipt:
                            status = 'unindexed'
                            reason = None
                        elif (fingerprint != row['evidence_sha256']
                              or (encode(item) != row['snapshot']
                                  and encode({**item, 'coverage': _legacy_coverage(run)}) != row['snapshot'])):
                            status = 'mismatch'
                            reason = 'The outcome index does not match the stored study.'
                        else:
                            reason = None
                    else:
                        if status == 'mismatch':
                            reason = 'The stored study chain does not match its sources.'
                        elif status == 'missing':
                            reason = 'Source evidence for this study is missing.'
                        else:
                            reason = None
            except _CannotRecompute:
                item = _recover_pointer(conn, rid, row)
                reason = item.pop('evidence_reason', None)
                status = 'unreadable'
            except (ValueError, TypeError, AttributeError, KeyError, json.JSONDecodeError):
                item = _recover_pointer(conn, rid, row)
                reason = item.pop('evidence_reason', None)
                status = 'unreadable'
            item['run_id'] = rid
            item.setdefault('created', '')
            item.setdefault('profile_id', None)
            item.pop('_order_sha256', None)
            item.pop('_pointers', None)
            item.pop('evidence_reason', None)
            # A custom recipe can depend on external state. Never reuse its verdict,
            # a transient failure, or a result whose implementation is unbound.
            # A study that did not finish ok is never recomputed, so its verified
            # record depends on the journal alone and does not stop reuse.
            if key is not None:
                if status != 'verified':
                    key = None
                elif item.get('status') == 'ok':
                    from .profiles import analysis_method
                    method = analysis_method(db.get(item['order_run_id'])['output']) or {}
                    if (method.get('module'), method.get('implementation_sha256')) not in shipped:
                        key = None
            item['evidence_status'] = status
            if reason and status != 'verified':
                item['evidence_reason'] = reason
            if status != 'verified':
                item['conclusion'] = 'inconclusive'
                item['result'] = None
                item['sample_size'] = None
                item['revisit'] = None
            identities = {item.get('profile_id')}
            identities.update(pointer.get('profile_id') for pointer in pointers)
            if row is not None:
                cached = _json_object(row['snapshot'])
                if cached and cached.get('profile_id'):
                    identities.add(cached['profile_id'])
            identities.discard(None)
            if profile_id is not None and profile_id not in identities:
                continue
            if profile_id is not None and item.get('profile_id') != profile_id:
                item['profile_id'] = profile_id
                match = next((pointer for pointer in pointers if pointer.get('profile_id') == profile_id), None)
                if match:
                    item['revision'] = match.get('revision')
                    item['profile_sha256'] = match.get('profile_sha256')
            if run_id is None or rid == run_id:
                records.append(item)
        result = sorted(records, key=lambda x: (x['created'], x['run_id']), reverse=True)
        if key is not None:
            warm.put(key, result)
        return result
    finally:
        conn.close()
