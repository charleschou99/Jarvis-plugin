"""Reversible, source-linked daily reflections; reflection never changes research authority."""
import json
import re
import secrets
import sqlite3
from contextlib import suppress
from pathlib import Path

from kit import gate, identity, standing
from kit.lesson_experiment import (
    SCOPED_CASE_CRITERION, SCOPED_CASE_DESCRIPTION, SCOPED_CASE_INSTRUCTION, SCOPED_CASE_SCOPE,
    maps_to_constituent_lesson, stable_lesson_id)
from kit.store import MALFORMED, clean, digest, encode, forgiving, loads, now
from . import memory

_DB = 'reflection.sqlite3'
_QUESTIONS = (
    'What will matter in six months?', 'What was rediscovered?',
    'What did the researcher correct?', 'Which assumptions failed?',
    'What could have been checked earlier?', 'What deserves attention tomorrow?')
_NO_OBSERVATION = 'No grounded observation recorded.'
_MISMATCH = 'Operation ID was already used for a different review request.'
_MISSING_REVISION = 'Requested reflection revision was not found.'
_IMMUTABLE = ('Source {source_id} was already published with different content. The record changed after an earlier review, so no new review is written. '
              'Restore the state folder from a backup.')
_STABLE_LESSON_ID = stable_lesson_id()
_DROPPED = frozenset({
    'rows', 'by_event', 'ledger', 'marks', 'prior_session_reference', 'fitted_parameters',
    'row_differences', 'independent_answer'})
_PROVENANCE_KEYS = (
    'dataset_id', 'kind', 'source', 'version', 'sha256', 'evidence', 'partition_id',
    'partition_sha256', 'row_count', 'session_count', 'role', 'training_through')
_SUPPLIED = 'authorized records supplied'
FORGOTTEN = '[forgotten]'
HIDDEN = '[not shown in temporary mode]'
_DATE = re.compile(r'\d{4}-\d\d-\d\d(T[0-9:.+Z-]*)?')


def _read_db(path):
    gate.entered()
    db = forgiving(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=15))
    db.row_factory = sqlite3.Row
    return db


def _open(state):
    gate.entered()
    identity.personal(state).mkdir(parents=True, exist_ok=True)
    # Autocommit so BEGIN IMMEDIATE is the only transaction and a mid-publish error rolls it back.
    db = forgiving(sqlite3.connect(identity.personal(state) / _DB, timeout=30, isolation_level=None))
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA secure_delete=ON')
    db.executescript('''
        CREATE TABLE IF NOT EXISTS revisions (
            revision INTEGER PRIMARY KEY AUTOINCREMENT, operation_id TEXT UNIQUE NOT NULL,
            signature TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sources (
            source_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS checkpoints (
            name TEXT PRIMARY KEY, seq INTEGER NOT NULL);
    ''')
    return db


def _table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _label(value):
    if isinstance(value, str) or type(value) is int:
        return value
    return None


def _provenance_labels(inp, out):
    raw = None
    if isinstance(out, dict) and isinstance(out.get('input_provenance'), dict):
        raw = out['input_provenance']
    elif isinstance(inp, dict) and isinstance(inp.get('input_provenance'), dict):
        raw = inp['input_provenance']
    if not isinstance(raw, dict):
        return {}
    labels = {}
    for kind, item in raw.items():
        if not isinstance(kind, str) or not isinstance(item, dict):
            continue
        picked = {}
        for key in _PROVENANCE_KEYS:
            if key in item:
                value = _label(item[key])
                if value is not None:
                    picked[key] = value
        if picked:
            labels[kind] = picked
    return labels


def _dataset_labels(inp, provenance):
    observations = provenance.get('observations') if isinstance(provenance, dict) else None
    dataset_id = observations.get('dataset_id') if isinstance(observations, dict) else None
    partition = observations.get('role') if isinstance(observations, dict) else None
    arguments = inp.get('arguments') if isinstance(inp, dict) and isinstance(inp.get('arguments'), dict) else {}
    if not isinstance(dataset_id, str):
        candidate = arguments.get('dataset_id')
        dataset_id = candidate if isinstance(candidate, str) else None
    if not isinstance(partition, str):
        candidate = arguments.get('partition')
        partition = candidate if isinstance(candidate, str) else None
    return dataset_id, partition


def _profile_label(inp):
    if not isinstance(inp, dict):
        return None
    if isinstance(inp.get('profile_id'), str):
        return inp['profile_id']
    snapshot = inp.get('profile_snapshot')
    if isinstance(snapshot, dict) and isinstance(snapshot.get('profile_id'), str):
        return snapshot['profile_id']
    return None


def _counts(inp, out):
    counts = {}
    if isinstance(out, dict) and type(out.get('n')) is int:
        counts['sample_size'] = out['n']
    if isinstance(inp, dict):
        for key, name in (('rows', 'observations'), ('ledger', 'ledger'), ('marks', 'marks')):
            if isinstance(inp.get(key), list):
                counts[name] = len(inp[key])
    return counts


def _project_run(source_id, case_id, at, action, status, parent, inp, out):
    """Keep the review fields. Observation rows and per-event values stay in the journal."""
    raw_in = inp if isinstance(inp, dict) else {}
    if isinstance(out, dict):
        raw_out = out
    elif isinstance(out, str):
        raw_out = {'error': out}
    else:
        raw_out = None
    body = raw_out or {}
    error = body.get('error') if isinstance(body.get('error'), str) else None
    provenance = _provenance_labels(raw_in, body)
    dataset_id, partition = _dataset_labels(raw_in, provenance)
    projected = {
        'source_id': source_id,
        'case_id': case_id if isinstance(case_id, str) and case_id else source_id,
        'at': at, 'kind': 'run', 'action': action, 'status': status, 'parent': parent,
        'error': error, 'hashes': {'input': digest(raw_in), 'output': digest(raw_out)},
        'counts': _counts(raw_in, body), 'dataset_id': dataset_id, 'partition': partition,
        'provenance': provenance, 'profile_id': _profile_label(raw_in)}
    return {key: value for key, value in projected.items() if value is not None and value != {} and value != []}


def _unprojected_run(value):
    return (isinstance(value, dict) and value.get('kind') == 'run'
            and any(key in value for key in ('input', 'output', 'rows', 'by_event')))


def _project_stored_run(item):
    output = item.get('output')
    if output is None or isinstance(output, dict):
        stored_output = output
    elif isinstance(output, str):
        stored_output = {'error': output}
    else:
        stored_output = {}
    return _project_run(
        item.get('source_id'), item.get('case_id'), item.get('at'), item.get('action'),
        item.get('status'), item.get('parent'),
        item.get('input') if isinstance(item.get('input'), dict) else {}, stored_output)


def _scrub_obj(value):
    """Drop observation rows from a stored reflection value. Clean values stay as they are."""
    if isinstance(value, dict):
        if _unprojected_run(value):
            return _project_stored_run(value)
        changed = False
        cleaned = {}
        for key, item in value.items():
            if key in _DROPPED:
                changed = True
                continue
            scrubbed = _scrub_obj(item)
            if scrubbed is not item:
                changed = True
            cleaned[key] = scrubbed
        return cleaned if changed else value
    if isinstance(value, list):
        changed = False
        cleaned = []
        for item in value:
            scrubbed = _scrub_obj(item)
            if scrubbed is not item:
                changed = True
            cleaned.append(scrubbed)
        return cleaned if changed else value
    return value


def _persist_scrub(db):
    """Rewrite stored runs that still carry journal rows. Revision numbers stay put."""
    changed = False
    if _table(db, 'sources'):
        for row in db.execute('SELECT source_id, payload FROM sources'):
            scrubbed = _scrub_obj(loads(row['payload']))
            encoded = encode(scrubbed)
            if encoded != row['payload']:
                db.execute('UPDATE sources SET payload=? WHERE source_id=?', (encoded, row['source_id']))
                changed = True
    if _table(db, 'revisions'):
        for row in db.execute('SELECT revision, payload FROM revisions'):
            scrubbed = _scrub_obj(loads(row['payload']))
            encoded = encode(scrubbed)
            if encoded != row['payload']:
                db.execute('UPDATE revisions SET payload=? WHERE revision=?', (encoded, row['revision']))
                changed = True
    return changed


def _commit_scrub(db):
    db.execute('BEGIN IMMEDIATE')
    try:
        changed = _persist_scrub(db)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    # An UPDATE leaves the old row bytes in free pages. Compact only after a real scrub
    # so a raw read of the file cannot recover observation rows.
    if changed:
        db.execute('VACUUM')


def _sources(state):
    """Take independent read snapshots; never open unavailable sources for writing."""
    root = Path(state)
    result, coverage = [], {}
    paths = [('journal', root / 'journal.sqlite3'), ('daily', identity.personal(root) / 'daily.sqlite3'),
             ('interpretation', root / 'interpretations.sqlite3')]
    for label, path in paths:
        if not path.exists():
            coverage[label] = 'not present'
            continue
        try:
            db = _read_db(path)
            damaged = 0
            try:
                db.execute('BEGIN')

                def add(build, row):
                    """Leave out one record that cannot be read. The coverage counts it."""
                    nonlocal damaged
                    try:
                        item = build(row)
                        encode(item).encode()
                        if not isinstance(item.get('case_id'), str | None):
                            raise TypeError
                        result.append(item)
                    except MALFORMED:
                        damaged += 1
                if label == 'journal':
                    if _table(db, 'runs'):
                        for row in db.execute("SELECT id,action,created,parent,status,input,output FROM runs WHERE status != 'running' ORDER BY created,id"):
                            add(lambda row: _project_run(
                                'journal:run:' + row['id'], row['id'], row['created'], row['action'],
                                row['status'], row['parent'], loads(row['input']),
                                loads(row['output']) if row['output'] else None), row)
                    if _table(db, 'events'):
                        for row in db.execute('SELECT seq,at,run_id,kind,details FROM events ORDER BY seq'):
                            add(lambda row: {'source_id': f"journal:event:{row['seq']}", 'seq': row['seq'],
                                             'case_id': row['run_id'], 'at': row['at'], 'kind': row['kind'],
                                             'details': _scrub_obj(loads(row['details']))}, row)
                elif label == 'daily' and _table(db, 'notes'):
                    # A preference that was corrected keeps its kind, and what was said is a correction all the same.
                    also = " OR seq IN (SELECT seq FROM note_words WHERE kind='correction')" if _table(db, 'note_words') else ''
                    for row in db.execute(f"SELECT seq,profile_id,kind,key,value,created FROM notes WHERE kind='correction'{also} ORDER BY seq"):
                        add(lambda row: {'source_id': f"daily:note:{row['seq']}", 'seq': row['seq'],
                                         'case_id': row['profile_id'] or f"daily:note:{row['seq']}",
                                         'at': row['created'], 'kind': 'correction', 'profile_id': row['profile_id'],
                                         'key': row['key'], 'value': row['value']}, row)
                elif label == 'interpretation' and _table(db, 'interpretations'):
                    def interpretation(row):
                        payload = _scrub_obj(loads(row['payload']))
                        return {'source_id': f"interpretation:{row['seq']}", 'seq': row['seq'],
                                'case_id': payload.get('run_id'), 'at': payload.get('recorded_at'),
                                'kind': 'interpretation', 'details': payload}
                    for row in db.execute('SELECT seq,payload FROM interpretations ORDER BY seq'):
                        add(interpretation, row)
                coverage[label] = f'incomplete: {damaged} record{"" if damaged == 1 else "s"} cannot be read' if damaged else 'available'
            finally:
                db.close()
        except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            coverage[label] = 'unavailable or unreadable'
            result = [item for item in result if not item['source_id'].startswith(label + ':')]
    return result, coverage


def _conversation_inputs(conversations):
    if conversations is None:
        return []
    if not isinstance(conversations, list):
        raise ValueError('Conversations must be a list of authorized records.')
    found = []
    seen = set()
    for item in conversations:
        if not isinstance(item, dict) or set(item) != {'id', 'date', 'text'} or not all(isinstance(item[k], str) and item[k].strip() for k in item):
            raise ValueError('Each conversation needs nonblank id, date and text.')
        if item['id'] in seen:
            raise ValueError('Conversation IDs must be unique.')
        seen.add(item['id'])
        value = {'source_id': 'conversation:' + item['id'], 'case_id': 'conversation:' + item['id'],
                 'at': item['date'], 'kind': 'conversation', 'text': item['text']}
        if clean(value) != value:
            raise ValueError('Conversation records cannot contain configured secrets.')
        found.append(value)
    return found


def _operation_id(value):
    if not isinstance(value, str) or len(value) > 200 or not value.strip():
        raise ValueError('Supply a nonblank operation ID of at most 200 characters.')
    return value.strip()


def _require_revision(revision):
    if type(revision) is not int or revision < 1:
        raise ValueError('Supply a reflection revision of 1 or greater.')
    return revision


def _conversation_coverage(conversations):
    if conversations is None:
        return 'unavailable (journal-only coverage)'
    if not conversations:
        return 'authorized empty list supplied'
    return _SUPPLIED


def _review_signature(conversations, conv_inputs):
    return digest({'conversations': conv_inputs, 'supplied': conversations is not None})


def _empty_reflection():
    coverage = {
        'journal': 'not reviewed', 'daily': 'not reviewed', 'interpretation': 'not reviewed',
        'conversations': 'unavailable (journal-only coverage)'}
    return {
        'revision': None, 'restored_from': None, 'quiet': True, 'coverage': coverage,
        'checkpoints': {}, 'new_source_ids': [], 'questions': [], 'aliases': [], 'conflicts': [],
        'corrections': [], 'incidents': [], 'interpretations': [], 'proposed_lessons': [],
        'source_count': 0, 'conversation_coverage': coverage['conversations'],
        'summary': 'No daily research review recorded yet.'}


def _db_file(state):
    try:
        path = identity.personal(state) / _DB
    except TypeError:
        return None
    return path if path.is_file() else None


def _load_payload(state, revision):
    """Read one saved payload. Missing files stay missing."""
    path = _db_file(state)
    if path is None:
        return None
    db = _read_db(path)
    try:
        if not _table(db, 'revisions'):
            return None
        if revision is None:
            row = db.execute('SELECT payload FROM revisions ORDER BY revision DESC LIMIT 1').fetchone()
        else:
            row = db.execute('SELECT payload FROM revisions WHERE revision=?', (revision,)).fetchone()
        return loads(row['payload']) if row else None
    finally:
        db.close()


def _stored_records(db):
    sources = {}
    if _table(db, 'sources'):
        for row in db.execute('SELECT source_id, payload FROM sources'):
            sources[row['source_id']] = loads(row['payload'])
    checkpoints = {}
    if _table(db, 'checkpoints'):
        checkpoints = {row['name']: row['seq'] for row in db.execute('SELECT name, seq FROM checkpoints')}
    lessons = []
    if _table(db, 'revisions'):
        row = db.execute('SELECT payload FROM revisions ORDER BY revision DESC LIMIT 1').fetchone()
        if row is not None:
            prior = loads(row['payload']).get('proposed_lessons') or []
            lessons = [item for item in prior if isinstance(item, dict)]
    return sources, checkpoints, lessons


def _matching_payload(db, operation_id, signature, supplied=False):
    if not _table(db, 'revisions'):
        return None
    row = db.execute('SELECT signature, payload FROM revisions WHERE operation_id=?', (operation_id,)).fetchone()
    if row is None:
        return None
    # The digest of a request whose conversation was forgotten is gone too, so such a request is known by its ID only.
    if row['signature'] != signature and not (supplied and row['signature'] == FORGOTTEN):
        raise ValueError(_MISMATCH)
    return loads(row['payload'])


def _merge_sources(stored, current):
    """Keep every earlier source. Published content is immutable; a new id is added."""
    combined = dict(stored)
    added = []
    for item in current:
        cleaned = _scrub_obj(clean(item))
        source_id = cleaned['source_id']
        previous = combined.get(source_id)
        if previous is None:
            added.append(cleaned)
            combined[source_id] = cleaned
            continue
        if encode(previous) != encode(cleaned):
            raise ValueError(_IMMUTABLE.format(source_id=source_id))
    added.sort(key=lambda item: item['source_id'])
    ordered = [combined[key] for key in sorted(combined)]
    return ordered, added


def _checkpoints(sources, previous):
    checkpoints = {name: seq for name, seq in previous.items() if type(seq) is int}
    for item in sources:
        seq = item.get('seq')
        kind = item.get('kind')
        if type(seq) is int and isinstance(kind, str) and kind:
            checkpoints[kind] = max(checkpoints.get(kind, 0), seq)
    checkpoints['source_count'] = max(checkpoints.get('source_count', 0), len(sources))
    return {key: checkpoints[key] for key in sorted(checkpoints)}


def _save_checkpoints(db, checkpoints):
    for name, seq in checkpoints.items():
        db.execute(
            'INSERT INTO checkpoints(name, seq) VALUES (?, ?) '
            'ON CONFLICT(name) DO UPDATE SET seq=excluded.seq',
            (name, seq))


def _publish_revision(db, operation_id, signature, payload, sources, checkpoints):
    revision = db.execute('SELECT COALESCE(MAX(revision), 0) + 1 FROM revisions').fetchone()[0]
    payload = _scrub_obj(clean({**payload, 'revision': revision}))
    for item in sources:
        encoded = encode(_scrub_obj(item))
        db.execute(
            'INSERT INTO sources(source_id, payload) VALUES (?, ?) ON CONFLICT(source_id) DO NOTHING',
            (item['source_id'], encoded))
        row = db.execute('SELECT payload FROM sources WHERE source_id=?', (item['source_id'],)).fetchone()
        if row['payload'] != encoded:
            raise ValueError(_IMMUTABLE.format(source_id=item['source_id']))
    stored = encode(payload)
    db.execute(
        'INSERT INTO revisions(revision, operation_id, signature, payload) VALUES (?, ?, ?, ?)',
        (revision, operation_id, signature, stored))
    _save_checkpoints(db, checkpoints)
    return loads(stored)


def constituent_proposal(lesson):
    return (isinstance(lesson, dict) and lesson.get('scope') == SCOPED_CASE_SCOPE
            and lesson.get('instruction') == SCOPED_CASE_INSTRUCTION
            and lesson.get('criterion') == SCOPED_CASE_CRITERION)


def _constituent_lesson(lesson):
    if not isinstance(lesson, dict):
        return False
    if maps_to_constituent_lesson(lesson.get('lesson_id')):
        return True
    return constituent_proposal(lesson)


def _union_sources(left, right):
    merged = {}
    for item in list(left or []) + list(right or []):
        if not isinstance(item, dict) or not isinstance(item.get('source_id'), str):
            continue
        merged.setdefault(item['source_id'], item)
    return [merged[key] for key in sorted(merged)]


def _canon_lesson(lesson):
    if not isinstance(lesson, dict):
        return None
    if _constituent_lesson(lesson):
        return {
            'lesson_id': _STABLE_LESSON_ID, 'scope': SCOPED_CASE_SCOPE,
            'scope_description': SCOPED_CASE_DESCRIPTION, 'instruction': SCOPED_CASE_INSTRUCTION,
            'criterion': SCOPED_CASE_CRITERION, 'sources': _union_sources(lesson.get('sources'), []),
            'status': 'proposed'}
    if not all(isinstance(lesson.get(key), str) and lesson[key].strip()
               for key in ('lesson_id', 'scope', 'instruction', 'criterion')):
        return None
    canon = {
        'lesson_id': lesson['lesson_id'], 'scope': lesson['scope'],
        'instruction': lesson['instruction'], 'criterion': lesson['criterion'],
        'sources': _union_sources(lesson.get('sources'), []), 'status': 'proposed'}
    if isinstance(lesson.get('scope_description'), str):
        canon['scope_description'] = lesson['scope_description']
    return canon


def _canonical_proposals(lessons):
    grouped = {}
    for lesson in lessons:
        canon = _canon_lesson(lesson)
        if canon is None:
            continue
        current = grouped.get(canon['lesson_id'])
        if current is None:
            grouped[canon['lesson_id']] = canon
        else:
            current['sources'] = _union_sources(current['sources'], canon['sources'])
    return [grouped[key] for key in sorted(grouped)]


def _proposals(sources):
    cases = {}
    for item in sources:
        if item['kind'] not in ('issue', 'correction', 'conversation') and not (item['kind'] == 'run' and item.get('status') == 'failed'):
            continue
        text = encode(item.get('details') or item.get('value') or item.get('text') or item.get('error') or item.get('output') or '')
        if re.search(r'\bconstituents?\b', text, re.I) and re.search(r'\b(?:history|historical|point.in.time|membership|constituent data)\b', text, re.I) and re.search(r'\b(?:missing|unavailable|absent|not available|lack(?:ing|ed)?|no historical)\b', text, re.I):
            cases.setdefault(item['case_id'], {'source_id': item['source_id'], 'case_id': item['case_id'],
                                               'at': item.get('at'), 'excerpt': text[:500]})
    if len(cases) < 2:
        return []
    selected = sorted(cases.values(), key=lambda x: x['source_id'])
    return [{'lesson_id': _STABLE_LESSON_ID, 'scope': SCOPED_CASE_SCOPE,
             'scope_description': SCOPED_CASE_DESCRIPTION, 'instruction': SCOPED_CASE_INSTRUCTION,
             'criterion': SCOPED_CASE_CRITERION, 'sources': selected, 'status': 'proposed'}]


def _cited_source_ids(lesson):
    found = []
    for source in lesson.get('sources') or []:
        if isinstance(source, dict) and isinstance(source.get('source_id'), str):
            found.append(source['source_id'])
    return found


def _merge_proposals(current, prior, source_ids):
    """One lesson per identity. New incidents extend its evidence instead of forking an id."""
    chosen = []
    for lesson in _canonical_proposals(list(current) + list(prior)):
        cited = _cited_source_ids(lesson)
        if len(cited) < 2 or any(source_id not in source_ids for source_id in cited):
            continue
        chosen.append(lesson)
    return chosen


def _research_history(state, sources):
    """Collect aliases and repeated work from the same snapshot of profile history."""
    aliases = []
    ids = []
    by_action = {}
    encoded_runs = None
    for item in sources:
        if item.get('kind') == 'run' and item.get('action'):
            by_action.setdefault(item['action'], []).append(item['source_id'])
    for action in sorted(by_action):
        found = by_action[action]
        if len(found) > 1:
            ids.extend(found)
    from daily.agenda import _profiles
    for item in _profiles(Path(state)):
        history = [profile for profile in item['history'] if isinstance(profile, dict) and 'error' not in profile]
        questions = []
        for profile in history:
            research = profile.get('research') if isinstance(profile.get('research'), dict) else {}
            for value in (profile.get('original_question'), research.get('question')):
                if isinstance(value, str) and value and value not in questions:
                    questions.append(value)
        profile_id = item['profile_id']
        if len(questions) > 1:
            aliases.append({'profile_id': profile_id, 'questions': questions})
        if len(history) > 1 or len(questions) > 1:
            if encoded_runs is None:
                encoded_runs = [(item['source_id'], encode(item)) for item in sources if item.get('kind') == 'run']
            ids.extend(source_id for source_id, text in encoded_runs if profile_id in text)
    return aliases, ids


def _review_interpretations(state, sources):
    """Keep the original source immutable and assess its standing at publication time."""
    from kit.interpretations import resolved_findings
    entries = [item for item in sources if item.get('kind') == 'interpretation']
    if not entries:
        return []
    try:
        resolved = list(resolved_findings(state))
        current = {finding['run_id']: applied for finding, applied in resolved if applied is not None}
        counted = {finding['run_id']: finding['attempts_note'] for finding, _ in resolved if 'attempts_note' in finding}
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, AttributeError):
        # Even when the journal is unreadable, preserve the recorded history.
        current, counted = {}, {}
    reviewed = []
    for entry in entries:
        applied = current.get(entry.get('case_id'))
        if applied is None:
            status = 'unverifiable'
        elif applied == entry.get('details'):
            status = 'verified'
        else:
            status = 'historical'
        reviewed.append({**entry, 'verification_status': status,
                         **({'attempts_note': counted[entry['case_id']]} if entry.get('case_id') in counted else {})})
    return reviewed


def _conflicts(interpretations, corrections):
    groups = {}
    for entry in interpretations:
        if not isinstance(entry.get('case_id'), str) or not entry['case_id']:
            continue
        data = entry.get('details') if isinstance(entry.get('details'), dict) else {}
        groups.setdefault(entry['case_id'], []).append({
            'source_id': entry['source_id'], 'at': entry.get('at'),
            'conclusion': data.get('conclusion'), 'rationale': data.get('rationale'),
            **({'attempts_note': entry['attempts_note']} if 'attempts_note' in entry else {})})
    found = []
    for run_id in sorted(groups):
        entries = sorted(groups[run_id], key=lambda item: item['source_id'])
        conclusions = {entry['conclusion'] for entry in entries if entry['conclusion']}
        if len(conclusions) > 1:
            found.append({'kind': 'interpretation_conflict', 'run_id': run_id, 'sources': entries})
    grouped = {}
    for item in corrections:
        key = item.get('key')
        if not isinstance(key, str):
            continue
        profile_id = item.get('profile_id') or 'global'
        grouped.setdefault((profile_id, key), []).append(item)
    for profile_id, key in sorted(grouped, key=lambda item: (str(item[0]), item[1])):
        rows = grouped[(profile_id, key)]
        if len({row.get('value') for row in rows}) < 2:
            continue
        rows = sorted(rows, key=lambda row: (row.get('seq') if type(row.get('seq')) is int else 0, row['source_id']))
        found.append({'kind': 'correction_conflict', 'profile_id': profile_id, 'key': key, 'sources': rows})
    return found


def _source_ids(items):
    return [item['source_id'] for item in items if isinstance(item, dict) and item.get('source_id')]


def _conflict_ids(conflicts):
    found = []
    for conflict in conflicts:
        found.extend(_source_ids(conflict.get('sources') or []))
    return found


def _lesson_ids(proposals):
    found = []
    for proposal in proposals:
        found.extend(_cited_source_ids(proposal))
    return found


def _question(text, source_ids, sentence):
    linked = sorted(set(source_ids))
    return {'question': text, 'source_ids': linked,
            'observation': sentence if linked else _NO_OBSERVATION}


def _build(state, sources, added, coverage, checkpoints, prior_lessons=None):
    corrections = [item for item in sources if item.get('kind') == 'correction']
    incidents = [item for item in sources if item.get('kind') in ('issue', 'resolution')
                 or (item.get('kind') == 'run' and item.get('status') == 'failed')]
    interpretations = _review_interpretations(state, sources)
    conflicts = _conflicts(interpretations, corrections)
    proposals = _merge_proposals(_proposals(sources), prior_lessons or [],
                                 {item['source_id'] for item in sources})
    added_ids = {item['source_id'] for item in added}
    verified = [item for item in interpretations if item['verification_status'] == 'verified'
                and item['details']['conclusion'] != 'inconclusive']
    unsupported = [item for item in verified if item['details']['conclusion'] == 'unsupported']
    failed = [item for item in sources if item.get('kind') == 'run' and item.get('status') == 'failed']
    issues = [item for item in sources if item.get('kind') == 'issue']
    conflict_ids = _conflict_ids(conflicts)
    lesson_ids = _lesson_ids(proposals)
    quiet = not added
    attention = [] if quiet else conflict_ids + lesson_ids + [item['source_id'] for item in incidents if item['source_id'] in added_ids]
    aliases, rediscovered = _research_history(state, sources)
    questions = [
        _question(_QUESTIONS[0], _source_ids(verified) + conflict_ids + lesson_ids,
                  'Current findings, recorded conflicts, or proposed lessons are linked below.'),
        _question(_QUESTIONS[1], rediscovered,
                  'Repeated or restated research is linked below.'),
        _question(_QUESTIONS[2], _source_ids(corrections),
                  'Researcher corrections are linked below.'),
        _question(_QUESTIONS[3], _source_ids(failed) + _source_ids(issues) + _source_ids(unsupported),
                  'Failed runs, issues, or unsupported interpretations are linked below.'),
        _question(_QUESTIONS[4], lesson_ids,
                  'Proposed lesson sources are linked below.'),
        _question(_QUESTIONS[5], attention,
                  'Unresolved conflicts, proposed lessons, or recent incidents are linked below.'),
    ]
    return {'created_at': now(), 'coverage': coverage, 'checkpoints': checkpoints,
            'new_source_ids': [item['source_id'] for item in added], 'quiet': quiet,
            'questions': questions, 'aliases': aliases, 'conflicts': conflicts,
            'corrections': corrections, 'incidents': incidents, 'interpretations': interpretations,
            'proposed_lessons': proposals, 'source_count': len(sources),
            'conversation_coverage': coverage['conversations'],
            'summary': ('No new recorded research activity.' if quiet else f"Reviewed {len(added)} new source records.")}


def _lesson_events(state):
    path = identity.personal(state) / 'lesson_decisions.sqlite3'
    if not path.is_file():
        return False
    gate.entered()
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=15)
    try:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone() is None:
            return False
        return db.execute('SELECT 1 FROM events LIMIT 1').fetchone() is not None
    except sqlite3.Error:
        return False
    finally:
        db.close()


def _for_reader(state, value):
    """A saved review as this request may see it, or a refusal."""
    from kit import attempts, revisions
    shown = gate.stored(attempts.shown(state, _scrub_obj(value)))
    changes = {}
    latest = {item.get("case_id"): item for item in shown.get("interpretations", ())}
    for entry in shown.get("interpretations", ()):
        details = entry.get("details") or {}
        if details.get("conclusion") in revisions.POSITIVE and (rid := entry.get("case_id")):
            if details["conclusion"] == "validated":
                entry["verification_scope"] = "This review records the decision as of that day. Use jarvis_recall for current support in the selected history."
            if latest[rid] is not entry:
                # The conflict record needs both dated readings. An older opinion
                # is never today's recommendation, even if its numbers still check.
                entry["verification_status"] = "historical"
                entry["superseded_by"] = latest[rid].get("source_id")
                continue
            if change := revisions.support(state, rid, saved=details["conclusion"]):
                changes[rid] = change
                entry["when_saved"] = {"verification_status": entry.get("verification_status"), "conclusion": details["conclusion"]}
                entry["verification_status"] = "historical"
                entry["support"] = change
                entry["details"] = {**details, "rationale": change["reason"], "revisit": change["next_step"]}
                if change["status"] == "suspended":
                    entry["details"].update(conclusion="inconclusive")
                    entry["details"].pop("grade", None)
    if changes:
        shown["current_support"] = changes
        shown["summary"] = "Historical review. Check the revised supporting evidence before acting on these conclusions."
    reason = memory.private(state)
    return {**without_personal(shown), 'personal_memory': reason} if reason else shown


# ---------------------------------------------------------------- the person's words in a review, which can be hidden and forgotten

def _blank(value, rename, text):
    """Replace the words of the sources that rename knows, wherever a saved value repeats them."""
    if isinstance(value, dict):
        source_id = value.get('source_id')
        new = rename(source_id) if isinstance(source_id, str) else None
        if new is not None:
            found = {key: text if key in ('key', 'value', 'text', 'excerpt', 'details') and item is not None else item for key, item in value.items()}
            found['source_id'] = new
            if value.get('case_id') == source_id:
                found['case_id'] = new
            if 'at' in value and not _DATE.fullmatch(str(value['at'])):
                found['at'] = None
            return {**found, 'forgotten': True} if text == FORGOTTEN else found
        found = {key: _blank(item, rename, text) for key, item in value.items()}
        if value.get('kind') == 'correction_conflict' and any(rename(item) is not None for item in _source_ids(value.get('sources') or [])):
            found['key'] = text
        return found
    if isinstance(value, list):
        return [_blank(item, rename, text) for item in value]
    return (rename(value) or value) if isinstance(value, str) else value


def without_personal(value):
    def rename(source_id):
        if source_id.startswith('conversation:'):
            return 'conversation:hidden-' + digest(source_id)[:8]
        return source_id if source_id.startswith('daily:note:') else None
    return _blank(value, rename, HIDDEN)


def _conversation_marks(db):
    db.execute('CREATE TABLE IF NOT EXISTS conversation_marks (source_id TEXT PRIMARY KEY, salt TEXT NOT NULL, created TEXT)')
    db.execute('CREATE TABLE IF NOT EXISTS forgotten_now (version TEXT PRIMARY KEY)')


def _conversations(db):
    """{item ID: (item, source ID)}. A conversation gets its random value when it is first listed. One that cannot be read has only an ID and a version."""
    if not _table(db, 'sources'):
        return {}
    rows = {}
    for row in db.execute("SELECT source_id, payload FROM sources WHERE source_id LIKE 'conversation:%'"):
        try:
            item = loads(row['payload'])
            sound = memory.readable(item.get('text')) and memory.readable(item.get('at'), row['source_id'], or_none=True)
        except MALFORMED:
            item, sound = {}, False
        if not item.get('forgotten'):
            rows[row['source_id']] = item if sound else None
    marks = {row['source_id']: row for row in db.execute('SELECT * FROM conversation_marks')} if _table(db, 'conversation_marks') else {}
    new = rows.keys() - marks.keys()
    if new:
        own = not db.in_transaction
        if own:
            db.execute('BEGIN IMMEDIATE')
        _conversation_marks(db)
        first = {}
        for row in db.execute('SELECT payload FROM revisions ORDER BY revision') if _table(db, 'revisions') else ():
            with suppress(*MALFORMED):  # Then it is not known when the conversation came.
                payload = loads(row['payload'])
                for source_id in payload.get('new_source_ids') or ():
                    first.setdefault(source_id, payload.get('created_at'))
        db.executemany('INSERT OR IGNORE INTO conversation_marks SELECT source_id, ?, ? FROM sources WHERE source_id=?',
                       [(secrets.token_hex(16), first.get(source_id), source_id) for source_id in sorted(new)])
        if own:
            db.execute('COMMIT')
        marks = {row['source_id']: row for row in db.execute('SELECT * FROM conversation_marks')}
    found = {}
    for source_id, item in rows.items():
        if source_id not in marks:  # Forgotten between the two reads.
            continue
        salt, created = marks[source_id]['salt'], marks[source_id]['created']
        if item is None or not memory.readable(salt) or not memory.readable(created, or_none=True):
            item_id = 'review:' + digest(['cannot be read', source_id])[:32]
            found[item_id] = {'item_id': item_id, 'version': memory.damaged_version(source_id, salt)}, source_id
            continue
        item_id, chat = 'review:' + digest([salt, 'item'])[:32], source_id.removeprefix('conversation:')
        found[item_id] = {
            'item_id': item_id, 'version': digest([salt, 'version']), 'kind': 'conversation', 'key': chat, 'value': item.get('text'), 'about': [],
            'relation': None, 'start': None, 'end': None, 'status': 'active', 'said_by': 'model', 'confirmed_by_person': False, 'confirmed_at_host': False,
            'reported_by': {'client': None, 'model': None}, 'source': {'chat': chat, 'date': item.get('at')}, 'created_at': created, 'updated_at': created, 'earlier': 0}, source_id
    return found


def conversation_items(state):
    return [item for item in _all_conversations(state) if 'kind' in item]


def broken_conversations(state):
    """{ID: version} of the conversations that cannot be read."""
    return {item['item_id']: item['version'] for item in _all_conversations(state) if 'kind' not in item}


def _all_conversations(state):
    path = _db_file(state)
    if path is None:
        if (identity.personal(state) / _DB).exists():
            raise ValueError('Refusing to open reflection.sqlite3.')
        return []
    db = memory.existing(path)
    db.row_factory = sqlite3.Row
    try:
        return [item for item, _ in _conversations(db).values()]
    finally:
        db.close()


def forget(state, notes, item_id=None, version=None):
    """Erase the words of forgotten notes, given by number, and of one conversation from every saved review.

    Returns the lessons that quoted something forgotten. Doing it again changes nothing.
    """
    if _db_file(state) is None:
        return []
    db = _open(state)
    try:
        db.execute('BEGIN IMMEDIATE')
        try:
            _conversation_marks(db)
            targets, gone = {f'daily:note:{seq}': f'daily:note:{seq}' for seq in notes}, None
            if item_id is not None and not db.execute('SELECT 1 FROM forgotten_now WHERE version=?', (version,)).fetchone():
                found = _conversations(db).get(item_id)
                if found is None:
                    raise memory.MemoryProblem('unknown_item', 'No such item exists now.')
                if found[0]['version'] != version:
                    raise memory.MemoryProblem('changed', 'The item changed since it was read. Read it again before you decide.')
                gone = found[1]
                targets[gone] = 'conversation:forgotten-' + secrets.token_hex(8)
                db.execute('INSERT INTO forgotten_now VALUES (?)', (version,))
                db.execute('DELETE FROM conversation_marks WHERE source_id=?', (gone,))
            for row in db.execute('SELECT source_id, payload FROM sources').fetchall():
                if row['source_id'] in targets:
                    try:
                        payload = loads(row['payload'])
                        payload = payload if isinstance(payload, dict) else {}
                    except MALFORMED:
                        payload = {}
                    encoded = encode(_blank({**payload, 'source_id': row['source_id']}, targets.get, FORGOTTEN))
                    if encoded != row['payload']:
                        db.execute('UPDATE sources SET source_id=?, payload=? WHERE source_id=?', (targets[row['source_id']], encoded, row['source_id']))
            quoting, since = [], False
            for row in db.execute('SELECT revision, signature, payload FROM revisions ORDER BY revision').fetchall():
                before = loads(row['payload'])
                payload = _blank(before, targets.get, FORGOTTEN)
                since = since or gone is not None and payload != before
                # The digest of the request would let somebody test a guess of a short text.
                signature = FORGOTTEN if since and before.get('conversation_coverage') == _SUPPLIED and before.get('restored_from') is None else row['signature']
                encoded = encode(payload)
                if (encoded, signature) != (row['payload'], row['signature']):
                    db.execute('UPDATE revisions SET payload=?, signature=? WHERE revision=?', (encoded, signature, row['revision']))
                quoting += [lesson for lesson in payload.get('proposed_lessons') or () if isinstance(lesson, dict)
                            and any(isinstance(item, dict) and item.get('forgotten') for item in lesson.get('sources') or ())]
            db.commit()
            return _canonical_proposals(quoting)
        except BaseException:
            db.rollback()
            raise
    finally:
        db.close()


def _still_there(state, snapshot):
    """Leave out a note that was forgotten after the snapshot was taken. Under the write lock: a note that goes later is erased from this review too."""
    path = identity.personal(state) / 'daily.sqlite3'
    named = [item for item in snapshot if item['source_id'].startswith('daily:note:')]
    if not named:
        return snapshot
    db = _read_db(path)
    try:
        present = {row[0] for row in db.execute('SELECT seq FROM notes')}
    finally:
        db.close()
    gone = {item['source_id'] for item in named if item['seq'] not in present}
    return [item for item in snapshot if item['source_id'] not in gone]


def close_marks(state, unfinished):
    """Drop the marks of conversations that are erased everywhere by now."""
    if _db_file(state) is not None:
        db = _open(state)
        try:
            _conversation_marks(db)
            db.execute(f"DELETE FROM forgotten_now WHERE version NOT IN ({','.join('?' * len(unfinished))})", unfinished)
        finally:
            db.close()


def _settle(state):
    if not gate.configured():
        from graph import personal
        personal.settle(state)


def review(state, *, operation_id, conversations=None):
    operation_id = _operation_id(operation_id)
    conv_inputs = _conversation_inputs(conversations)
    if conv_inputs and memory.settings(state)['mode'] == 'temporary':
        raise memory.MemoryProblem('mode_refuses', 'Temporary mode saves no conversations. Review without them, or let the person choose another mode.')
    _settle(state)
    signature = _review_signature(conversations, conv_inputs)
    snapshot, coverage = _sources(state)
    coverage = dict(coverage)
    coverage['conversations'] = _conversation_coverage(conversations)
    db = _open(state)
    try:
        _commit_scrub(db)
        db.execute('BEGIN IMMEDIATE')
        try:
            saved = _matching_payload(db, operation_id, signature, bool(conv_inputs))
            if saved is not None:
                db.rollback()
                return standing.marked(state, _for_reader(state, saved))
            snapshot = _still_there(state, snapshot)
            stored, prior_checkpoints, prior_lessons = _stored_records(db)
            sources, added = _merge_sources(stored, list(snapshot) + conv_inputs)
            checkpoints = _checkpoints(sources, prior_checkpoints)
            recovered = _missing_decided_proposals(state, prior_lessons, db)
            payload = _build(state, sources, added, coverage, checkpoints, list(prior_lessons) + recovered)
            payload['operation_id'] = operation_id
            payload['restored_from'] = None
            published = _for_reader(state, _publish_revision(db, operation_id, signature, payload, sources, checkpoints))
            db.commit()
            return standing.marked(state, published)
        except BaseException:
            db.rollback()
            raise
    finally:
        db.close()


def get_reflection(state, *, revision=None):
    if revision is not None:
        revision = _require_revision(revision)
        payload = _load_payload(state, revision)
        if payload is None:
            raise ValueError(_MISSING_REVISION)
        return standing.marked(state, _for_reader(state, payload))
    payload = _load_payload(state, None)
    return standing.marked(state, _for_reader(state, payload)) if payload is not None else _empty_reflection()


def restore(state, *, operation_id, revision):
    operation_id = _operation_id(operation_id)
    revision = _require_revision(revision)
    if _db_file(state) is None:
        raise ValueError(_MISSING_REVISION)
    signature = digest({'restore_revision': revision})
    _settle(state)
    db = _open(state)
    try:
        _commit_scrub(db)
        db.execute('BEGIN IMMEDIATE')
        try:
            saved = _matching_payload(db, operation_id, signature)
            if saved is not None:
                db.rollback()
                return standing.marked(state, _for_reader(state, saved))
            row = db.execute('SELECT payload FROM revisions WHERE revision=?', (revision,)).fetchone()
            if row is None:
                raise ValueError(_MISSING_REVISION)
            new_revision = db.execute('SELECT COALESCE(MAX(revision), 0) + 1 FROM revisions').fetchone()[0]
            restored = _scrub_obj(clean({**_scrub_obj(loads(row['payload'])), 'revision': new_revision,
                                         'operation_id': operation_id, 'restored_from': revision,
                                         'restored_at': now()}))
            shown = _for_reader(state, restored)
            db.execute(
                'INSERT INTO revisions(revision, operation_id, signature, payload) VALUES (?, ?, ?, ?)',
                (new_revision, operation_id, signature, encode(restored)))
            db.commit()
            return standing.marked(state, loads(encode(shown)))
        except BaseException:
            db.rollback()
            raise
    finally:
        db.close()


def _decided_ids(state):
    path = identity.personal(state) / 'lesson_decisions.sqlite3'
    if not path.is_file():
        return set()
    gate.entered()
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=15)
    try:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone() is None:
            return set()
        return {row[0] for row in db.execute('SELECT DISTINCT lesson_id FROM events')}
    except sqlite3.Error:
        return set()
    finally:
        db.close()


def _template_covered(lessons):
    return any(_constituent_lesson(item) for item in lessons if isinstance(item, dict))


def _history_proposals(db, needed):
    if not needed or not _table(db, 'revisions'):
        return []
    found = []
    want_template = any(maps_to_constituent_lesson(item) for item in needed)
    for row in db.execute('SELECT payload FROM revisions ORDER BY revision'):
        payload = _scrub_obj(loads(row['payload']))
        for lesson in payload.get('proposed_lessons') or []:
            if not isinstance(lesson, dict):
                continue
            lesson_id = lesson.get('lesson_id')
            if lesson_id in needed or (want_template and maps_to_constituent_lesson(lesson_id)):
                found.append(lesson)
    return found


def _missing_decided_proposals(state, current, db):
    """Decision-backed lessons stay visible when the current narrative predates them."""
    decided = _decided_ids(state)
    if not decided:
        return []
    present = {item.get('lesson_id') for item in current if isinstance(item, dict)}
    covered = _template_covered(current)
    needed = set()
    for lesson_id in decided:
        if maps_to_constituent_lesson(lesson_id):
            if not covered:
                needed.add(lesson_id)
        elif lesson_id not in present:
            needed.add(lesson_id)
    return _history_proposals(db, needed)


def proposals(state):
    path = _db_file(state)
    if path is None:
        return []
    db = _read_db(path)
    try:
        if not _table(db, 'revisions'):
            return []
        row = db.execute('SELECT payload FROM revisions ORDER BY revision DESC LIMIT 1').fetchone()
        if row is None:
            return []
        current = [item for item in (_scrub_obj(loads(row['payload'])).get('proposed_lessons') or [])
                   if isinstance(item, dict)]
        extra = _missing_decided_proposals(state, current, db)
    finally:
        db.close()
    return _canonical_proposals(current + extra)


def _change_summary(source, lessons):
    return {
        'revision': source['revision'],
        'restored_from': source.get('restored_from'),
        'summary': source['summary'],
        'new_sources': len(source.get('new_source_ids') or []),
        'conflicts': len(source.get('conflicts') or []),
        'proposed_lessons': [item['lesson_id'] for item in source.get('proposed_lessons') or []
                             if isinstance(item, dict) and item.get('lesson_id')],
        'lesson_statuses': {item['lesson_id']: item['status'] for item in lessons},
        'lesson_evidence': {item['lesson_id']: item['evidence_basis'] for item in lessons
                            if item.get('status') == 'adopted' and item.get('evidence_basis')},
        'conversation_coverage': source.get('conversation_coverage'),
    }


def latest_change(state):
    """Stable briefing key: latest material revision, plus current lesson statuses.

    Quiet reviews are not material. A restoration is material because restored_from
    is set. With no material revision, lesson decisions fall back to the latest
    payload and keep that revision as the stable key.
    """
    path = _db_file(state)
    if path is None:
        return None
    db = _read_db(path)
    try:
        if not _table(db, 'revisions'):
            return None
        rows = db.execute('SELECT payload FROM revisions ORDER BY revision DESC').fetchall()
    finally:
        db.close()
    latest = None
    material = None
    for row in rows:
        payload = loads(row['payload'])
        if latest is None:
            latest = payload
        if material is None and (not payload.get('quiet') or payload.get('restored_from') is not None):
            material = payload
            break
    from .lessons import list_lessons
    lessons = list_lessons(state)
    has_decisions = _lesson_events(state) or any(item.get('history') for item in lessons)
    if material is None and not has_decisions:
        return None
    source = material if material is not None else latest
    if source is None or not gate.readable([source], gate.mentioned):
        return None
    return _change_summary(source, lessons)
