"""Reversible, source-linked daily reflections; reflection never changes research authority."""
import json
import re
import sqlite3
from pathlib import Path

from kit.lesson_experiment import (
    SCOPED_CASE_CRITERION, SCOPED_CASE_DESCRIPTION, SCOPED_CASE_INSTRUCTION, SCOPED_CASE_SCOPE,
    maps_to_constituent_lesson, stable_lesson_id)
from kit.store import clean, digest, encode, now

_DB = 'reflection.sqlite3'
_QUESTIONS = (
    'What will matter in six months?', 'What was rediscovered?',
    'What did the researcher correct?', 'Which assumptions failed?',
    'What could have been checked earlier?', 'What deserves attention tomorrow?')
_NO_OBSERVATION = 'No grounded observation recorded.'
_MISMATCH = 'Operation ID was already used for a different review request.'
_MISSING_REVISION = 'Requested reflection revision was not found.'
_IMMUTABLE = 'Source {source_id} was already published with different content.'
_STABLE_LESSON_ID = stable_lesson_id()
_DROPPED = frozenset({
    'rows', 'by_event', 'ledger', 'marks', 'prior_session_reference', 'fitted_parameters'})
_PROVENANCE_KEYS = (
    'dataset_id', 'kind', 'source', 'version', 'sha256', 'evidence', 'partition_id',
    'partition_sha256', 'row_count', 'session_count', 'role', 'training_through')


def _read_db(path):
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=15)
    db.row_factory = sqlite3.Row
    return db


def _open(state):
    Path(state).mkdir(parents=True, exist_ok=True)
    # Autocommit so BEGIN IMMEDIATE is the only transaction and a mid-publish error rolls it back.
    db = sqlite3.connect(Path(state) / _DB, timeout=30, isolation_level=None)
    db.row_factory = sqlite3.Row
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
            scrubbed = _scrub_obj(json.loads(row['payload']))
            encoded = encode(scrubbed)
            if encoded != row['payload']:
                db.execute('UPDATE sources SET payload=? WHERE source_id=?', (encoded, row['source_id']))
                changed = True
    if _table(db, 'revisions'):
        for row in db.execute('SELECT revision, payload FROM revisions'):
            scrubbed = _scrub_obj(json.loads(row['payload']))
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
    paths = [('journal', root / 'journal.sqlite3'), ('daily', root / 'daily.sqlite3'),
             ('interpretation', root / 'interpretations.sqlite3')]
    for label, path in paths:
        if not path.exists():
            coverage[label] = 'not present'
            continue
        try:
            db = _read_db(path)
            try:
                db.execute('BEGIN')
                if label == 'journal':
                    if _table(db, 'runs'):
                        for row in db.execute("SELECT id,action,created,parent,status,input,output FROM runs WHERE status != 'running' ORDER BY created,id"):
                            result.append(_project_run(
                                'journal:run:' + row['id'], row['id'], row['created'], row['action'],
                                row['status'], row['parent'], json.loads(row['input']),
                                json.loads(row['output']) if row['output'] else None))
                    if _table(db, 'events'):
                        for row in db.execute('SELECT seq,at,run_id,kind,details FROM events ORDER BY seq'):
                            result.append({'source_id': f"journal:event:{row['seq']}", 'seq': row['seq'],
                                           'case_id': row['run_id'], 'at': row['at'], 'kind': row['kind'],
                                           'details': _scrub_obj(json.loads(row['details']))})
                elif label == 'daily' and _table(db, 'notes'):
                    for row in db.execute("SELECT seq,profile_id,kind,key,value,created FROM notes WHERE kind='correction' ORDER BY seq"):
                        result.append({'source_id': f"daily:note:{row['seq']}", 'seq': row['seq'],
                                       'case_id': row['profile_id'] or f"daily:note:{row['seq']}",
                                       'at': row['created'], 'kind': 'correction', 'profile_id': row['profile_id'],
                                       'key': row['key'], 'value': row['value']})
                elif label == 'interpretation' and _table(db, 'interpretations'):
                    for row in db.execute('SELECT seq,payload FROM interpretations ORDER BY seq'):
                        payload = _scrub_obj(json.loads(row['payload']))
                        result.append({'source_id': f"interpretation:{row['seq']}", 'seq': row['seq'],
                                       'case_id': payload.get('run_id'), 'at': payload.get('recorded_at'),
                                       'kind': 'interpretation', 'details': payload})
                coverage[label] = 'available'
            finally:
                db.close()
        except (sqlite3.Error, ValueError, TypeError, KeyError):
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
    return 'authorized records supplied'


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
        path = Path(state) / _DB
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
        return json.loads(row['payload']) if row else None
    finally:
        db.close()


def _stored_records(db):
    sources = {}
    if _table(db, 'sources'):
        for row in db.execute('SELECT source_id, payload FROM sources'):
            sources[row['source_id']] = json.loads(row['payload'])
    checkpoints = {}
    if _table(db, 'checkpoints'):
        checkpoints = {row['name']: row['seq'] for row in db.execute('SELECT name, seq FROM checkpoints')}
    lessons = []
    if _table(db, 'revisions'):
        row = db.execute('SELECT payload FROM revisions ORDER BY revision DESC LIMIT 1').fetchone()
        if row is not None:
            prior = json.loads(row['payload']).get('proposed_lessons') or []
            lessons = [item for item in prior if isinstance(item, dict)]
    return sources, checkpoints, lessons


def _matching_payload(db, operation_id, signature):
    if not _table(db, 'revisions'):
        return None
    row = db.execute('SELECT signature, payload FROM revisions WHERE operation_id=?', (operation_id,)).fetchone()
    if row is None:
        return None
    if row['signature'] != signature:
        raise ValueError(_MISMATCH)
    return json.loads(row['payload'])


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
    return json.loads(stored)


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
        current = {finding['run_id']: applied for finding, applied in resolved_findings(state)
                   if applied is not None}
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, AttributeError):
        # Even when the journal is unreadable, preserve the recorded history.
        current = {}
    reviewed = []
    for entry in entries:
        applied = current.get(entry.get('case_id'))
        if applied is None:
            status = 'unverifiable'
        elif applied == entry.get('details'):
            status = 'verified'
        else:
            status = 'historical'
        reviewed.append({**entry, 'verification_status': status})
    return reviewed


def _conflicts(interpretations, corrections):
    groups = {}
    for entry in interpretations:
        if not isinstance(entry.get('case_id'), str) or not entry['case_id']:
            continue
        data = entry.get('details') if isinstance(entry.get('details'), dict) else {}
        groups.setdefault(entry['case_id'], []).append({
            'source_id': entry['source_id'], 'at': entry.get('at'),
            'conclusion': data.get('conclusion'), 'rationale': data.get('rationale')})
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
    path = Path(state) / 'lesson_decisions.sqlite3'
    if not path.is_file():
        return False
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=15)
    try:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone() is None:
            return False
        return db.execute('SELECT 1 FROM events LIMIT 1').fetchone() is not None
    except sqlite3.Error:
        return False
    finally:
        db.close()


def review(state, *, operation_id, conversations=None):
    operation_id = _operation_id(operation_id)
    conv_inputs = _conversation_inputs(conversations)
    signature = _review_signature(conversations, conv_inputs)
    snapshot, coverage = _sources(state)
    coverage = dict(coverage)
    coverage['conversations'] = _conversation_coverage(conversations)
    db = _open(state)
    try:
        _commit_scrub(db)
        db.execute('BEGIN IMMEDIATE')
        try:
            saved = _matching_payload(db, operation_id, signature)
            if saved is not None:
                db.rollback()
                return _scrub_obj(saved)
            stored, prior_checkpoints, prior_lessons = _stored_records(db)
            sources, added = _merge_sources(stored, list(snapshot) + conv_inputs)
            checkpoints = _checkpoints(sources, prior_checkpoints)
            recovered = _missing_decided_proposals(state, prior_lessons, db)
            payload = _build(state, sources, added, coverage, checkpoints, list(prior_lessons) + recovered)
            payload['operation_id'] = operation_id
            payload['restored_from'] = None
            published = _publish_revision(db, operation_id, signature, payload, sources, checkpoints)
            db.commit()
            return published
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
        return _scrub_obj(payload)
    payload = _load_payload(state, None)
    return _scrub_obj(payload) if payload is not None else _empty_reflection()


def restore(state, *, operation_id, revision):
    operation_id = _operation_id(operation_id)
    revision = _require_revision(revision)
    if _db_file(state) is None:
        raise ValueError(_MISSING_REVISION)
    signature = digest({'restore_revision': revision})
    db = _open(state)
    try:
        _commit_scrub(db)
        db.execute('BEGIN IMMEDIATE')
        try:
            saved = _matching_payload(db, operation_id, signature)
            if saved is not None:
                db.rollback()
                return _scrub_obj(saved)
            row = db.execute('SELECT payload FROM revisions WHERE revision=?', (revision,)).fetchone()
            if row is None:
                raise ValueError(_MISSING_REVISION)
            new_revision = db.execute('SELECT COALESCE(MAX(revision), 0) + 1 FROM revisions').fetchone()[0]
            restored = _scrub_obj(clean({**_scrub_obj(json.loads(row['payload'])), 'revision': new_revision,
                                         'operation_id': operation_id, 'restored_from': revision,
                                         'restored_at': now()}))
            stored = encode(restored)
            db.execute(
                'INSERT INTO revisions(revision, operation_id, signature, payload) VALUES (?, ?, ?, ?)',
                (new_revision, operation_id, signature, stored))
            db.commit()
            return json.loads(stored)
        except BaseException:
            db.rollback()
            raise
    finally:
        db.close()


def _decided_ids(state):
    path = Path(state) / 'lesson_decisions.sqlite3'
    if not path.is_file():
        return set()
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
        payload = _scrub_obj(json.loads(row['payload']))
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
        current = [item for item in (_scrub_obj(json.loads(row['payload'])).get('proposed_lessons') or [])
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
        payload = json.loads(row['payload'])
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
    if source is None:
        return None
    return _change_summary(source, lessons)
