"""Durable, conservative projections of study records."""
import decimal
import hashlib
import json
import platform
import sqlite3
from collections import namedtuple
from contextlib import contextmanager
from pathlib import Path

from . import archive, gate, period_execution, plan, warm
from .store import Journal, clean, coded, digest, encode, loads, masked_values

_TAMPERED = "tampered"
_UNVERIFIABLE = "unverifiable"
_UNAVAILABLE = "unavailable"
_CODE_CHANGED = ("The installed code gives a different result, and this study has no archived copy of the code that produced "
                 "it. Its receipt still matches the stored evidence, so the code or the Python version has most likely changed.")
_CANNOT_TELL = ("The installed code gives a different result. This study has neither an archived copy of its code nor a "
                "settled receipt, so Jarvis cannot tell whether the code or the stored evidence changed.")
_POINTER = ("profile_id", "revision", "profile_sha256")
CONFLICT = "The study action or status conflicts with its recorded evidence. Restore the original record."


def _sources(db, run):
    """Verify source links and return a fingerprint of exactly the evidence used."""
    from . import approval, datasets, profiles
    if run.get("action") != "study":
        return "mismatch", None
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
        approval.require_carried(db, approved['output'])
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
        for link in ("training_run_id", "input_provenance"):
            if run["status"] == "ok" and (run["output"] or {}).get(link) != (run["input"] or {}).get(link):
                return 'mismatch', None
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
            if digest(loads(row['rows'])) != part['sha256']:
                return 'mismatch', None
            supplied = (run['input'] or {}).get('rows' if kind == 'observations' else kind)
            if supplied is not None and digest(supplied) != part['sha256']:
                return 'mismatch', None
            sources.extend([split, part])
        bound = archive.link(db, run['id'])
        if bound and bound['origin'] == 'study':
            # Studies without this link keep the fingerprint that their receipt already holds.
            sources.append({'method_archive': bound['closure_sha256']})
        return 'verified', digest(sources)
    except (ValueError, KeyError, TypeError, AttributeError, json.JSONDecodeError):
        return 'missing', None


def _index_matches(row, item, fingerprint, run):
    return (row['evidence_sha256'] == fingerprint and
            (row['snapshot'] == encode(item) or row['snapshot'] == encode({**item, 'coverage': _legacy_coverage(run)})))


def _facts(db, run):
    """The approved economics and the observation, independent of tracing, indexing or later replay."""
    path = []
    for action in ("study", "order", "approve", "framing"):
        if run["action"] != action or run["status"] != "ok":
            raise coded("evidence_incomplete", "The study no longer has its original approval chain.")
        path.append({key: run[key] for key in ("id", "parent", "action", "created", "factory", "input", "output")})
        if action != "framing":
            run = db.get(run["parent"])
    return digest({"contract": "jarvis-study/1", "records": path})


def witness(db, run_id):
    """Never backfill a witness from the result it is meant to verify. The register commits first.

    A crash can leave a look without a completed study. That look stays spent. No result leaves
    the engine if its commitment failed. A later index rebuild never writes these receipts.
    """
    from . import exposure
    run = db.get(run_id)
    if run["action"] != "study" or run["status"] != "ok" or not (run["input"] or {}).get("exposure"):
        return
    proof = _facts(db, run)
    if exposure.attest(db, run_id, proof) != "matched":
        raise coded("evidence_incomplete", "The exposure register could not retain this study receipt. Its look remains recorded. Reconnect the register before retrying.")
    db.db.execute("CREATE TABLE IF NOT EXISTS study_proofs (run_id TEXT PRIMARY KEY, facts TEXT NOT NULL)")
    db.db.execute("INSERT INTO study_proofs VALUES (?,?)", (run_id, proof))


def _original(db, run, *, independent=False):
    """An existing commitment must agree. Its absence in older records is not a verification."""
    if run["status"] != "ok" or run.get("action") != "study":
        return False
    local = None
    if db.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='study_proofs'").fetchone():
        local = db.db.execute("SELECT facts FROM study_proofs WHERE run_id=?", (run["id"],)).fetchone()
    if not local and not independent:
        return False
    proof = _facts(db, run)
    if local and local[0] != proof:
        raise coded("evidence_incomplete", "The study or its approved terms changed after it was recorded.")
    if independent:
        from . import exposure
        if exposure.anchor_missing(run["input"] or {}):
            raise coded("anchor_missing", exposure.REVIEW["anchor_missing"])
        other = exposure.attestation(db, run["id"], proof, current=True)
        if other in exposure.REVIEW:
            raise coded(other, exposure.REVIEW[other])
        if other == "changed":
            raise coded("evidence_incomplete", "This study conflicts with the original receipt in the exposure register.")
        if other == "missing" and local and exposure.local_original(db, run, proof):
            return True
        if local and other != "matched":
            raise coded("evidence_incomplete", "Reconnect the original exposure register to verify this study's receipt.")
        return other == "matched"
    return bool(local)


def _conflicting_brief(index, order):
    if not index:
        return False
    cached = _json_object(index["snapshot"])
    return bool(cached and cached.get("evidence_sha256") == index["evidence_sha256"] and
                cached.get("brief_sha256") and cached["brief_sha256"] != order.get("brief_sha256"))


def require_receipt(db, run):
    """Check source and index against the same journal snapshot without running archived code to display a grade."""
    _require_pnl(db, run)
    row = db.db.execute("SELECT source_sha256, snapshot, evidence_sha256, outcome_index.run_id AS indexed FROM outcome_receipts "
                        "LEFT JOIN outcome_index USING (run_id) WHERE outcome_receipts.run_id=?", (run["id"],)).fetchone()
    witnessed = _original(db, run, independent=True)
    status, source = _sources(db, run)
    item, fingerprint = _project(db, run)
    item.pop('_pointers', None)
    # A missing derived row can be reconstructed in memory only with a second matching original.
    # An existing but conflicting row is evidence of a problem and still blocks confirmation.
    if not row or status != "verified" or not source or row["source_sha256"] != source or not (
            _index_matches(row, item, fingerprint, run) if row["indexed"] is not None else witnessed):
        raise coded("evidence_incomplete", "The study evidence does not match its original receipt.")
    return fingerprint


def intact(db, run):
    """Whether a result is still what was recorded, and None if nothing on record can tell. A result that was changed raises, whatever its grade is.

    A study from before the receipts has none, and one whose method was missing has a pending one. Then the index decides, and without it the calculation.
    """
    _require_pnl(db, run)
    held = {name: None for name in ("outcome_receipts", "outcome_index")}
    for name in held:
        if db.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone():
            held[name] = db.db.execute(f"SELECT * FROM {name} WHERE run_id=?", (run["id"],)).fetchone()
    receipt, index = held.values()
    witnessed = _original(db, run, independent=True)
    if _conflicting_brief(index, db.get(run["parent"])["output"]):
        raise coded("evidence_incomplete", "The terms of the approved study changed.")
    status, source = _sources(db, run)
    if receipt and receipt["source_sha256"] not in (_UNVERIFIABLE, _UNAVAILABLE):
        # A lost or damaged index entry says nothing: it is built from the study again. One whose own two copies of the digest agree does, if it holds another result.
        if (status, source) == ("verified", receipt["source_sha256"]) and not (index and f'"evidence_sha256":"{index["evidence_sha256"]}"' in str(index["snapshot"])
                                                                               and index["evidence_sha256"] != _project(db, run)[1]):
            return True
        raise coded("evidence_incomplete", "The study evidence does not match its original receipt.")
    changed = status == "mismatch"
    if index and not changed:
        item, fingerprint = _project(db, run)
        item.pop("_pointers", None)
        if _index_matches(index, item, fingerprint, run):
            return True
        changed = True
    if not changed and witnessed and status == "verified":
        return True
    if not changed:
        verdict = _recompute_verdict(db, run, archive.Archive(db), False).name
        changed = verdict == "differ"
    if changed:
        raise coded("evidence_incomplete", "The study evidence does not match its original record.")
    return True if verdict == "match" else None


def observation_dates(db, run):
    """Read the session dates defined by this study's saved observation split."""
    from . import datasets
    inp = run['input']
    if not isinstance(inp, dict):
        raise coded("evidence_incomplete", 'Incomplete observation input.')
    if ('rows' not in inp and run['status'] != 'ok' and not inp.get('input_provenance')
            and not (run['output'] or {}).get('input_provenance')):
        return []
    rows = inp['rows']
    obs = inp['input_provenance']['observations']
    split = datasets.split_record(db, obs['dataset_id'])
    if (not split or split['rule']['kind'] != 'chronological'
            or not isinstance(rows, list) or not rows):
        raise coded("evidence_incomplete", 'Incomplete observation split evidence.')
    part = split['partitions'][obs['role']]
    if (part['partition_id'] != obs['partition_id'] or digest(rows) != part['sha256']
            or part['partition_id'] != digest({'source': split['source'], 'rule': split['rule'],
                                              'role': obs['role'], 'sha256': part['sha256']})):
        raise coded("record_changed", 'Observation rows do not match the saved split.')
    column = split['rule']['date_column']
    return [datasets.session_date(row[column]).isoformat() for row in rows]


def _coverage(dates):
    return {'start': min(dates, default=None), 'end': max(dates, default=None)}


def _legacy_coverage(run):
    return _coverage([r['date'] for r in (run['input'] or {}).get('rows', []) if r.get('date')])


def _study_inputs(db, run):
    """Restore omitted arrays together from the same run, never from a dataset."""
    given = run["input"]
    arrays = ("rows", "ledger", "marks") if "pnl" in run["output"] else ("rows",)
    if all(given.get(key) is not None for key in arrays):
        return given
    saved = db.get(run["id"])["input"]
    # Only the graph's null placeholders may differ. Never repair a changed
    # charge, an empty attachment or conflicting provenance with a second copy.
    for key, value in given.items():
        if key in ("rows", "ledger", "marks") and value is None:
            continue
        if key not in saved or digest(value) != digest(saved[key]):
            raise coded("record_changed", "The shortened record differs from the saved run.")
    return saved


def _execution_status(db, run, order):
    result = run.get("output")
    inputs = run.get("input")
    if period_execution.requested(order) or period_execution.has_pnl(result, inputs) or isinstance(result, dict) and "by_instrument" in result:
        try:
            inputs = _study_inputs(db, run)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError, sqlite3.Error):
            return False
    if not isinstance(inputs, dict):
        return False if period_execution.requested(order) or period_execution.has_pnl(result, inputs) else None
    return period_execution.reader_status(order, inputs.get("rows"), result, inputs=inputs)


def _require_pnl(db, run):
    """An index can repeat the same unsupported P&L as its journal."""
    if run.get("status", "ok") == "ok" and period_execution.has_pnl(run.get("output"), run.get("input")):
        if _execution_status(db, run, db.get(run["parent"])["output"]) is False:
            raise coded("evidence_incomplete", period_execution.WITHHELD)


def inconsistent(run):
    """A failed study can report a failure. It cannot carry a completed result."""
    if run.get("action", "study") != "study":
        return True
    output = run.get("output")
    return (run.get("status", "ok") != "ok" and output is not None and
            (not isinstance(output, dict) or not isinstance(output.get("error"), str)
             or bool(output.keys() - {"error", "type", "code", "findings"})))


def readable(db, run):
    """The output of a finished study as a reader gets it: of a method with period costs the approved result comes first, see ``checks.period_result``."""
    from . import checks  # It imports this module.
    if inconsistent(run):
        return {"withheld": CONFLICT}
    if (isinstance(run.get("output"), dict) and "training_run_id" in run["output"] and
            (not isinstance(run.get("input"), dict) or run["output"]["training_run_id"] != run["input"].get("training_run_id"))):
        return {"withheld": "The training reference does not agree with the recorded inputs."}
    try:
        order = db.get(run["parent"])["output"]
    except (ValueError, KeyError, TypeError, AttributeError):
        order = {}
    if run.get("status", "ok") != "ok":
        return run["output"]
    status = _execution_status(db, run, order)
    if status is False:
        return {"withheld": period_execution.WITHHELD}
    if status:
        output = run["output"]
        return {**output, "limitations": [period_execution.NOTICE, *output.get("limitations", ())]}
    try:
        if checks.has_scheduled_costs(order) and not _schedule_agrees(db, run, order):
            return checks.set_aside(run["output"])
        if not plan.no_interval(order["approved"].get("analysis_method")):
            if checks.legacy_ledger_problem(order, run["output"]):
                return checks.set_aside(run["output"])
            return run["output"]
    except (ValueError, KeyError, TypeError, AttributeError):
        return run["output"]
    try:
        rows = run["input"].get("rows")  # The graph reads a study without its rows.
        return checks.period_result(order, db.get(run["id"])["input"]["rows"] if rows is None else rows, run["output"])
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        return checks.set_aside(run["output"]) if isinstance(run["output"], dict) else run["output"]


def _schedule_agrees(db, run, order):
    from . import checks
    try:
        inputs = _study_inputs(db, run)
        return checks.stored_costs_agree(order, inputs["rows"], run["output"], inputs=inputs) is True
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RecursionError, sqlite3.Error):
        return False


def left_open(db, run):
    """What the reader of a study has to know beside its record (``plan.shows``), or None. It is no part of ``_project``: that is compared with what is stored, and words of one version would
    make every other version call the study altered."""
    if inconsistent(run):
        return CONFLICT
    try:
        order = db.get(run["parent"])["output"]
    except (ValueError, KeyError, TypeError, AttributeError):
        order = {}
    try:
        said = plan.shows(order["approved"])
    except (ValueError, KeyError, TypeError, AttributeError):
        said = None
    if run.get("status", "ok") != "ok":
        return said
    status = _execution_status(db, run, order)
    if status is not None:
        notice = period_execution.NOTICE if status else period_execution.WITHHELD
        return " ".join(filter(None, (notice, said)))
    if not isinstance(order, dict) or not isinstance(order.get("approved"), dict):
        return said
    from . import checks  # It imports this module.
    if checks.has_scheduled_costs(order) and not _schedule_agrees(db, run, order):
        return " ".join(filter(None, (plan.COSTS_UNVERIFIED, "The charges do not match the approved schedule.", said)))
    if not plan.no_interval(order["approved"].get("analysis_method")):
        if checks.legacy_ledger_problem(order, run["output"]):
            return " ".join(filter(None, (plan.COSTS_UNVERIFIED, "The original charge schedule is missing and the old period ledger has an unexplained gap.", said)))
        return said
    try:
        inputs = _study_inputs(db, run)
        agree = checks.stored_costs_agree(order, inputs["rows"], run["output"], inputs=inputs)
    except (ValueError, KeyError, TypeError, AttributeError):
        agree = False
    return said if agree else " ".join(filter(None, (plan.COSTS_UNVERIFIED, said)))


def refused(db, run, *, check_training=True):
    """Why a stored result cannot count as met or missed, or None: it is not what its receipt recorded, or without a settled one its index entry, or its costs do not
    agree with its rows. A record that is missing says nothing against it. Nothing is calculated by the method for this."""
    try:
        if not intact(db, run):
            return "The original evidence is unavailable and this result cannot be independently reproduced."
        if check_training and (prior := (run.get("input") or {}).get("training_run_id")):
            training = db.get(prior)
            if training["parent"] != run["parent"] or not intact(db, training):
                return "This result depends on training evidence that cannot be verified."
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError, sqlite3.Error):
        return "The study or its training evidence does not match its original record."
    said = left_open(db, run)
    return plan.COSTS_UNVERIFIED if said and said.startswith(plan.COSTS_UNVERIFIED) else None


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
    # A changed report cannot supply identifiers for an otherwise withheld finding.
    obs = (inp.get('input_provenance') or {}).get('observations') or {}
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
    if inp.get("prerequisites"):
        result["has_prerequisites"] = True
    return result, fingerprint


class _CannotRecompute(ValueError):
    pass


def _json_object(raw):
    if not isinstance(raw, str) or not raw:
        return None
    try:
        value = loads(raw)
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
            if isinstance(source.get(key), int if key == "revision" else str) and key not in found:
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


def _ordered_method(db, run):
    """The work order of a study, its analysis method and the method's module name."""
    from .profiles import analysis_method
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
    return order, method, module


def archive_study(db, run_id, origin='study'):
    """Archive the code behind a completed study. A method that no brief approved has no hash to archive under."""
    run = db.get(run_id)
    if run['action'] != 'study' or run['status'] != 'ok':
        return False
    try:
        _order, method, module = _ordered_method(db, run)
    except _CannotRecompute:
        return False
    if not method.get('implementation_sha256'):
        return False
    archive.save(db, run_id, module, method['implementation_sha256'], origin)
    return True


Verdict = namedtuple("Verdict", "name reason runtime warning", defaults=(None, None, None))
_DIFFERS = "Stored output does not match recomputation from the stored inputs."


def _study_values(run, order):
    """The arguments of ``study.analyze`` for a stored study."""
    inp = run.get("input")
    if not isinstance(inp, dict) or not isinstance(inp.get("rows"), list):
        raise _CannotRecompute("The study input has no observation rows to recompute.")
    arguments = inp.get("arguments") if isinstance(inp.get("arguments"), dict) else {}
    provenance = inp.get("input_provenance") if isinstance(inp.get("input_provenance"), dict) else {}
    observations = provenance.get("observations") if isinstance(provenance.get("observations"), dict) else {}
    partition = arguments.get("partition") or observations.get("role") or "training"
    return {"order": order, "rows": inp["rows"], "ledger": inp.get("ledger"), "marks": inp.get("marks"),
            "prior_session_reference": inp.get("prior_session_reference"),
            "partition": partition, "fitted_parameters": inp.get("fitted_parameters"),
            # Code archived before specifications existed does not take this argument.
            **({"input_provenance": inp.get("input_provenance")} if "specification" in order["approved"] else {}),
            # Nor does code archived before the exposure register take this one.
            **({"report_overlap": True} if "exposure" in inp else {})}


def _reproduces(run, result):
    expected = dict(result)
    for key in ("input_provenance", "training_run_id", "exposure"):
        if key in run["input"]:
            expected[key] = run["input"][key]
    return isinstance(run.get("output"), dict) and clean(expected) == clean(run["output"])


def _installed_recipe(method, module):
    """The installed source of an ordered method, or None if it changed, is missing or may not run."""
    from . import methods
    approved = method.get("implementation_sha256")
    try:
        source = methods.source(module)
    except (FileNotFoundError, ValueError) as exc:
        if not approved:
            raise _CannotRecompute("The analysis method module is missing." if isinstance(exc, FileNotFoundError) else str(exc)) from exc
        return None
    except OSError as exc:
        raise _CannotRecompute("The analysis method module cannot be read.") from exc
    return source if not approved or hashlib.sha256(source).hexdigest() == approved else None


def _installed_verdict(run, values):
    """Recompute with the installed code."""
    from .profiles import IMPLEMENTATION_CHANGED, NEEDS_IMPLEMENTATION
    from .study import analyze
    try:
        return Verdict("match", runtime="installed") if _reproduces(run, analyze(**values)) else Verdict("differ", _DIFFERS)
    except ValueError as exc:
        text = str(exc)
        if text in (IMPLEMENTATION_CHANGED, NEEDS_IMPLEMENTATION) or "installed analysis method" in text or getattr(exc, "code", None) == "method_not_loaded":
            return Verdict("unverifiable", text)
        return Verdict("differ", _DIFFERS)
    except OSError:
        return Verdict("unverifiable", "The analysis method module cannot be read.")
    except (KeyError, TypeError, AttributeError):
        return Verdict("differ", _DIFFERS)
    except Exception:
        # An installed recipe can raise its own exceptions. Do not roll back the
        # original completed calculation when the verification pass fails.
        return Verdict("unverifiable", "The analysis method could not complete verification.")


def _same_code(module, recipe, files):
    """Whether the running code is the code in an archive."""
    try:
        return archive.closure(module, recipe) == files
    except (OSError, SyntaxError):
        return False


def _recompute_verdict(db, run, stored, may_replay):
    """Judge a stored output by running its method again, first the installed code and then the archived code.

    The names are 'match', 'differ', 'unverifiable' when the check did not complete, 'unavailable' when the
    original method is gone, 'unexplained' when the installed code gives another result and no archive can
    tell why, 'waiting' when a replay still has to run, 'not_replayed' when ``may_replay`` kept archived
    code from running, and 'skip' for a run that is not a successful result.
    """
    if run.get("status") != "ok":
        output = run.get("output") or {}
        if isinstance(output, dict) and "mean_excess_change" in output:
            return Verdict("differ", "A finished result is stored with a status other than ok.")
        return Verdict("skip")
    warning = None
    try:
        order, method, module = _ordered_method(db, run)
        recipe, values = _installed_recipe(method, module), _study_values(run, order)
        bound = archive.link(db, run["id"])
        # Damage to the archive is reported even while the installed code still works.
        manifest, files = stored.open(bound["closure_sha256"]) if bound else (None, None)
        if recipe is not None:
            verdict = _installed_verdict(run, values)
            if verdict.name == "match":
                return verdict
            if not bound:
                return Verdict("unexplained") if verdict.name == "differ" else verdict
            if manifest["python"] == platform.python_version() and _same_code(module, recipe, files):
                return verdict
            warning = ("The installed code now gives a different result for this study." if verdict.reason == _DIFFERS
                       else "The installed code could not calculate this study.")
        elif not bound:
            raise archive.Unavailable("The installed analysis method changed or is missing, and no archived copy of the "
                                      "original method is available for this study.")
        # Never fall back to the installed method from here on.
        brief = order.get("approved") or {}
        approved = (brief.get("analysis_method") or method).get("implementation_sha256")
        if not approved == method["implementation_sha256"] == manifest["files"].get(manifest["recipe"]):
            raise archive.Altered("The archived method does not match the method in the approved brief.")
        if not may_replay:
            return Verdict("not_replayed")
        result, shared = stored.replay(bound["closure_sha256"], values)
        if shared and not _reproduces(run, result):
            # An earlier study in the same child may have left something behind. Accuse nobody on that basis.
            result, _ = stored.replay(bound["closure_sha256"], values, alone=True)
        if _reproduces(run, result):
            return Verdict("match", runtime="archived", warning=warning)
        reason = _DIFFERS
        if manifest["python"] != platform.python_version():
            reason += (f" The study ran on Python {manifest['python']} and this replay on {platform.python_version()}, "
                       "which can also differ.")
        return Verdict("differ", reason)
    except archive.Waiting:
        return Verdict("waiting")
    except archive.Altered as exc:
        return Verdict("differ", str(exc))
    except (_CannotRecompute, archive.ArchiveError) as exc:
        name = "unavailable" if isinstance(exc, archive.Unavailable) else "unverifiable"
        return Verdict(name, " ".join(filter(None, (warning, str(exc)))))
    except (ValueError, KeyError, TypeError, AttributeError, json.JSONDecodeError):
        return Verdict("differ", _DIFFERS)


@contextmanager
def resealed(db, run_id):
    """Move an intact receipt along with a change that the product itself makes to a finished run."""
    before = _sources(db, db.get(run_id))[1]
    yield
    db.db.execute('UPDATE outcome_receipts SET source_sha256=? WHERE run_id=? AND source_sha256=?',
                  (_sources(db, db.get(run_id))[1], run_id, before))


def _receipt_for(verdict, status, source_hash):
    if verdict == "differ" or status == "mismatch":
        return _TAMPERED
    if verdict in ("unverifiable", "unavailable"):
        return _UNVERIFIABLE
    if verdict == "match" and status == "verified" and source_hash:
        return source_hash
    return source_hash or _UNAVAILABLE


def index_run(db, run_id):
    """Called inside the same transaction as completion; never replace original evidence.

    A receipt is written only after the stored output is recomputed from the stored
    inputs. A mismatch is recorded as tampered and is not replaced by a later rebuild.
    A study from before methods were archived gets its archive here, once the installed method reproduces it.
    """
    run = db.get(run_id)
    if run['action'] != 'study' or run['status'] == 'running':
        return False
    projection, fingerprint = _project(db, run)
    projection.pop('_pointers', None)
    status, source_hash = _sources(db, run)
    receipt = db.db.execute('SELECT source_sha256 FROM outcome_receipts WHERE run_id=?', (run_id,)).fetchone()
    held = receipt['source_sha256'] if receipt else _UNAVAILABLE
    row = db.db.execute('SELECT snapshot, evidence_sha256 FROM outcome_index WHERE run_id=?', (run_id,)).fetchone()
    indexed = row is not None and tuple(row) == (encode(projection), fingerprint)
    # Replay only for a pending receipt or a damaged index. The caller holds the write lock, so a replay that
    # has not run yet is left for ``rebuild``, which runs it between two transactions.
    may_replay = status == "verified" and (held in (_UNVERIFIABLE, _UNAVAILABLE) or (held == source_hash and not indexed))
    verdict, _reason, runtime, _warning = _recompute_verdict(db, run, archive.Archive(db), may_replay)
    if verdict == "waiting":
        return False
    if verdict == "unexplained":
        verdict = "unverifiable"
    if verdict == "differ":
        status = "mismatch"
    elif verdict in ("unverifiable", "unavailable") and status != "mismatch":
        status = verdict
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
        # The receipt stays as it was, so the link is marked as added later.
        if runtime == "installed" and not archive.link(db, run_id):
            archive_study(db, run_id, "backfill")
    return bool(cursor.rowcount)


def rebuild(state):
    db = Journal(state)
    db.replays, added = archive.Replays(), 0
    try:
        while True:
            with db.write():
                db.db.execute('BEGIN IMMEDIATE')
                ids = [row['id'] for row in db.db.execute("SELECT id FROM runs WHERE action='study' AND status!='running'")]
                new, unreadable = 0, []
                for rid in ids:
                    try:
                        new += index_run(db, rid)
                    except (ValueError, TypeError, AttributeError, KeyError):
                        unreadable.append(rid)
            added += new
            # The transaction is over, so other programs can write while the archived methods run.
            if not db.replays.run():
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


def _settle_training(db, run, stored):
    """Ask for the replay of the training run too. Validation checks it later, while it holds the journal."""
    try:
        training = db.get(run["input"]["training_run_id"])
        status, source_hash = _sources(db, training)
        receipt = db.db.execute("SELECT source_sha256 FROM outcome_receipts WHERE run_id=?", (training["id"],)).fetchone()
        if status == "verified" and receipt and receipt["source_sha256"] == source_hash:
            _recompute_verdict(db, training, stored, True)
    except (ValueError, KeyError, TypeError, AttributeError, sqlite3.Error):
        pass  # The training run gets its own verdict when it is checked.


def findings(state, *, profile_id=None, run_id=None, everything=False):
    """Judge every saved study against one snapshot of the journal, which is closed while archived code runs.

    A result that was withdrawn, or rests on something that was, is not evidence. With ``everything`` the verdicts come
    as they are, also those this request may not use. Only monitoring counts them.
    """
    from . import standing
    gate.cached()
    replays = archive.Replays()
    while True:
        result = _findings(state, profile_id, run_id, replays)
        if not replays.run():
            # A cached and a fresh verdict are both reused results, so each reader is asked about them here.
            if everything:
                return result + _nameless(state)
            return standing.overlay(state, gate.readable(result, lambda finding: [finding["run_id"]], studies=True), run_id)


def _nameless(state):
    """Studies without a readable ID, for whoever counts results that no longer verify."""
    if not (Path(state) / 'journal.sqlite3').is_file():
        return []
    conn = Journal.reader(state).db
    try:
        return [{'run_id': f'row-{number}', 'created': '', 'profile_id': None, 'evidence_status': 'unreadable', 'conclusion': 'inconclusive', 'result': None,
                 'sample_size': None, 'revisit': None} for (number,) in conn.execute("SELECT rowid FROM runs WHERE action='study' AND (typeof(id)<>'text' OR id='')")]
    finally:
        conn.close()


def _withhold(item):
    """A report can repeat measurements and claims outside the result itself."""
    item.update(result=None, sample_size=None, conclusion="inconclusive", revisit=None,
                limitations=None, unit=None, input_provenance={}, error=None)
    item.pop("replay", None)
    if (item.get("shows") or "").startswith(period_execution.NOTICE):
        item["shows"] = period_execution.WITHHELD


def _check_register(db, records):
    """Re-read the current register even on a journal cache hit. Never cache this overlay.

    Older journals can have a look without an independent receipt. Keep them readable and
    distinguish an unregistered study from one whose own receipt is missing or disagrees.
    """
    from . import exposure
    observed = {}
    checks = [(item, item.pop("_receipt_check")) for item in records if "_receipt_check" in item]
    if not checks:
        return records
    try:
        path, _ = exposure._location(db)
        if path.is_file():
            with exposure._reading(path, db=db) as archive_db:
                if not archive_db.in_transaction:
                    archive_db.execute("BEGIN")
                for item, (proof, _) in checks:
                    look = exposure._key("look", item["run_id"])
                    if not archive_db.execute("SELECT 1 FROM looks WHERE look=?", (look,)).fetchone():
                        value = "unregistered"
                    else:
                        value = exposure._active_receipt(archive_db, db, item["run_id"], look, proof)
                    observed[item["run_id"]] = value
        else:
            observed = {item["run_id"]: "unregistered" for item, _ in checks}
    except (exposure.Unavailable, sqlite3.Error, OSError, TypeError, AttributeError):
        observed.clear()
    for item, (proof, required) in checks:
        seen = observed.get(item["run_id"], "unknown")
        result = item.get("result")
        look = result.get("exposure") if isinstance(result, dict) else None
        if isinstance(look, dict) and exposure.anchor_missing(result):
            seen = "anchor_missing"
        if (item.get("partition") in ("holdout", "confirmation") and isinstance(look, dict)
                and (look.get("checked_against") == "shared register" or seen in exposure.REVIEW or seen == "changed")):
            item["history_check"] = exposure.history_check(look, seen)
        original = (required and seen in ("missing", "unregistered") and
                    exposure.local_original(db, db.get(item["run_id"]), proof))
        if seen in exposure.REVIEW or seen == "changed" or required and seen != "matched" and not original:
            item.update(evidence_status="mismatch" if seen == "changed" else "unverifiable",
                        evidence_reason=exposure.REVIEW.get(seen, "The original receipt could not be verified. Reconnect the original register before relying on this study."))
            _withhold(item)
        if seen in ("unregistered", "unknown"):
            item["registration"] = {"status": seen, "note": "This look cannot be verified in the selected register. Reconcile the folder before claiming fresh data."}
    return records


def _findings(state, profile_id, run_id, replays):
    path = Path(state) / 'journal.sqlite3'
    if not path.exists():
        return []
    # Read-only access is important: recall must not initialize or modify history.
    key = db = None
    raw = warm.image(path) if warm.enabled() else None
    if raw is not None:
        key, shipped = _verification_key(raw, profile_id, run_id)
        if key is not None:
            if gate.governed():
                key = warm.digest(key, "archived code allowed" if gate.replay_allowed() else "archived code refused")
            try:
                db = Journal.reader(state, snapshot=raw)
            except sqlite3.Error:
                key = db = None
            else:
                cached = warm.get(key)
                if cached is not None:
                    try:
                        return _check_register(db, cached)
                    finally:
                        db.db.close()
    if db is None:
        db = Journal.reader(state)
    conn = db.db
    db.replays = replays
    stored = archive.Archive(db)
    try:
        conn.execute('BEGIN')
        has_index = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='outcome_index'").fetchone()
        where = ' WHERE run_id=?' if run_id else ''
        saved = {row['run_id']: row for row in conn.execute('SELECT * FROM outcome_index' + where, (run_id,) if run_id else ())} if has_index else {}
        query = "SELECT id FROM runs WHERE action='study' AND (status!='running' OR output IS NOT NULL)" + (' AND id=?' if run_id else '')
        runs = {row['id']: row for row in conn.execute(query, (run_id,) if run_id else ())}
        # A study without an ID can be named by nobody. Only monitoring counts it, as one that does not verify.
        nameless = [name for name in runs if not isinstance(name, str) or not name]
        saved = {name: row for name, row in saved.items() if isinstance(name, str) and name}
        for name in nameless:
            del runs[name]
        has_receipts = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='outcome_receipts'").fetchone()
        records = []
        for rid in saved.keys() | runs.keys():
            row = saved.get(rid)
            reason = runtime = warning = None
            pointers, said = [], None
            try:
                if rid not in runs:
                    cached = loads(row['snapshot'])
                    # Recover the pointer only. Never present a cached result as evidence.
                    item = {key: cached.get(key) if isinstance(cached.get(key), int if key == 'revision' else str) else None for key in _POINTER}
                    status = 'missing'
                    reason = 'The study run is missing from the journal.'
                else:
                    try:
                        run = db.get(rid)
                    except (ValueError, json.JSONDecodeError):
                        raise _CannotRecompute('Study record is unreadable.') from None
                    item, fingerprint = _project(db, run)
                    pointers, said = item.pop('_pointers', []), left_open(db, run)
                    status, source_hash = _sources(db, run)
                    receipt = conn.execute('SELECT source_sha256 FROM outcome_receipts WHERE run_id=?',
                                           (rid,)).fetchone() if has_receipts else None
                    anchored = status == 'verified' and bool(receipt) and receipt['source_sha256'] == source_hash
                    if run_id:
                        _settle_training(db, run, stored)
                    verdict, reason, runtime, warning = _recompute_verdict(db, run, stored, anchored)
                    pending = not receipt or receipt['source_sha256'] in (_UNVERIFIABLE, _UNAVAILABLE)
                    edited = row is not None and fingerprint != row['evidence_sha256']
                    if verdict == 'unexplained':
                        verdict, reason = ('unavailable', _CODE_CHANGED) if anchored else ('unverifiable', _CANNOT_TELL)
                    if verdict == 'differ':
                        status = 'mismatch'
                    elif verdict in ('unverifiable', 'unavailable', 'waiting'):
                        # Altered evidence is the more serious finding, whether or not the method could run.
                        if status == 'mismatch':
                            reason = 'The stored study chain does not match its sources.'
                        elif status == 'verified' and not anchored and not pending:
                            status = 'mismatch'
                            reason = 'The outcome receipt does not match the stored sources.'
                        elif edited:
                            status = 'mismatch'
                            reason = 'The outcome index does not match the stored study.'
                        else:
                            status = verdict
                    elif verdict == 'not_replayed' and status == 'verified' and pending and not edited:
                        status = 'unindexed'
                    elif status == 'verified':
                        if receipt and source_hash != receipt['source_sha256']:
                            status = 'mismatch'
                            reason = 'The outcome receipt does not match the stored sources.'
                        elif not row or not receipt:
                            status = 'unindexed'
                            reason = None
                        elif not _index_matches(row, item, fingerprint, run):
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
            item['created'] = item['created'] if isinstance(item.get('created'), str) else ''
            item.setdefault('profile_id', None)
            item.pop('_order_sha256', None)
            item.pop('_pointers', None)
            item.pop('evidence_reason', None)
            # A custom recipe can depend on external state. Never reuse its verdict,
            # a transient failure, or a result whose implementation is unbound.
            # A study that did not finish ok is never recomputed, so its verified
            # record depends on the journal alone and does not stop reuse.
            if key is not None:
                if status != 'verified' or runtime == 'archived':
                    key = None
                elif item.get('status') == 'ok':
                    from .profiles import analysis_method
                    method = analysis_method(db.get(item['order_run_id'])['output']) or {}
                    if (method.get('module'), method.get('implementation_sha256')) not in shipped:
                        key = None
            if status == 'verified' and item.get('status') == 'ok':
                try:
                    local = _original(db, run)
                    if (run["input"] or {}).get("exposure") or local:
                        item["_receipt_check"] = (_facts(db, run), local)
                except (ValueError, sqlite3.Error, KeyError, TypeError, AttributeError):
                    status, reason = 'mismatch', 'The result or approved terms do not match the original study commitment.'
            if status == 'verified' and said and said.startswith(plan.COSTS_UNVERIFIED):
                # A faithful replay can reproduce a wrong published mean. Do not reuse it as verified evidence.
                status, reason = 'unverifiable', said
            if status == 'verified' and item.get('result') is not None:
                item['result'] = readable(db, run)
                if isinstance(item['result'], dict) and item['result'].get('limitations') is not None:
                    item['limitations'] = item['result']['limitations']
            item['evidence_status'] = status
            if said:
                item['shows'] = said
            if status == 'verified' and runtime:
                # Which code reproduced the result. An archived method says nothing about the installed one.
                bound = archive.link(db, rid)
                item['replay'] = {'runtime': runtime, 'archive': bound['origin'] if bound else None}
                if warning:
                    item['replay']['warning'] = warning
            if reason and status != 'verified':
                item['evidence_reason'] = reason
            if status != 'verified':
                _withhold(item)
            identities = {item.get('profile_id')}
            identities.update(pointer.get('profile_id') for pointer in pointers)
            if row is not None:
                cached = _json_object(row['snapshot'])
                if cached and cached.get('profile_id') and isinstance(cached['profile_id'], str):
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
        return _check_register(db, result)
    finally:
        conn.close()
