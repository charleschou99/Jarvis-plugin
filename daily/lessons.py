"""Scoped lesson review and scripted transfer evidence, separate from research approvals."""
import json
import sqlite3
from pathlib import Path
from kit import gate, identity, standing
from kit.lesson_experiment import (
    ADOPTION_EVIDENCE, SCOPED_CASE_ID, SCOPED_CASE_SCOPE, grade_scoped_attempt, maps_to_constituent_lesson,
    same_constituent_lesson, scoped_case)
from kit.store import digest, encode, forgiving, loads, now


def _proposals(state):
    from .reflection import proposals
    return gate.readable(proposals(state), gate.mentioned)


def _belongs(lesson_id, proposal):
    if lesson_id == proposal.get('lesson_id'):
        return True
    from .reflection import constituent_proposal
    return maps_to_constituent_lesson(lesson_id) and constituent_proposal(proposal)


def _same_request(saved, payload):
    if saved == payload:
        return True
    if not isinstance(saved, dict) or not isinstance(payload, dict):
        return False
    skip = {'proposal_sha256'}
    return ({key: value for key, value in saved.items() if key not in skip}
            == {key: value for key, value in payload.items() if key not in skip})


def _proposal(state, lesson_id):
    rows = []
    seen = set()
    for proposal in _proposals(state):
        if not _belongs(lesson_id, proposal) or proposal.get('lesson_id') in seen:
            continue
        seen.add(proposal['lesson_id'])
        rows.append(proposal)
    if len(rows) != 1:
        raise ValueError('Select an existing, uniquely sourced lesson proposal.')
    p = rows[0]
    if not all(isinstance(p.get(k), str) and p[k].strip() for k in ('lesson_id','scope','instruction','criterion')):
        raise ValueError('Proposal requires scope, instruction and criterion.')
    sources = p.get('sources')
    if not isinstance(sources, list) or len({s.get('source_id') for s in sources if isinstance(s,dict) and s.get('source_id')}) < 2 or len({s.get('case_id') for s in sources if isinstance(s,dict) and s.get('case_id')}) < 2:
        raise ValueError('Lesson requires two distinct cited source incidents and cases.')
    return p


def _open(state):
    identity.personal(state).mkdir(parents=True, exist_ok=True)
    gate.entered()
    db=forgiving(sqlite3.connect(identity.personal(state)/'lesson_decisions.sqlite3',timeout=30))
    db.row_factory=sqlite3.Row
    db.execute('PRAGMA secure_delete=ON')
    db.execute('CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY, operation_id TEXT UNIQUE NOT NULL, lesson_id TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL)')
    return db


def _events(state, lesson_id=None):
    path=identity.personal(state)/'lesson_decisions.sqlite3'
    if not path.is_file(): return []
    gate.entered()
    db=forgiving(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True))
    try:
        sql='SELECT seq,operation_id,lesson_id,kind,payload FROM events'
        rows=db.execute(sql+(' WHERE lesson_id=?' if lesson_id else '')+' ORDER BY seq', (lesson_id,) if lesson_id else ())
        return [{'seq':r[0],'operation_id':r[1],'lesson_id':r[2],'kind':r[3],**loads(r[4])} for r in rows]
    finally: db.close()


def _evidence_basis(events):
    harnesses = []
    for event in events:
        if event.get('kind') != 'attempt':
            continue
        request = event.get('request') if isinstance(event.get('request'), dict) else {}
        result = event.get('result') if isinstance(event.get('result'), dict) else {}
        label = request.get('harness') if isinstance(request.get('harness'), str) else result.get('harness')
        if isinstance(label, str) and label not in harnesses:
            harnesses.append(label)
    return {**ADOPTION_EVIDENCE, 'harnesses': harnesses}


def _state(proposal, events):
    status = 'proposed'
    history = []
    for event in events:
        history.append(event)
        kind = event.get('kind')
        if kind == 'approve': status = 'approved'
        elif kind == 'adopt': status = 'adopted'
        elif kind == 'challenge': status = 'challenged'
        elif kind == 'retire': status = 'retired'
        elif kind == 'supersede': status = 'superseded'
    result = {**proposal, 'status': status, 'proposal_sha256': digest(proposal), 'history': history}
    if status == 'adopted':
        result['evidence_basis'] = _evidence_basis(history)
    return result


def _history(state, proposal):
    return [event for event in _events(state) if _belongs(event['lesson_id'], proposal)]


def list_lessons(state):
    from . import memory, reflection
    found = [_state(p, _history(state, p)) for p in _proposals(state)]
    reason = memory.private(state) if found else ''
    if not reason: return found
    def blank(value):
        if isinstance(value, dict): return {key: None if key == 'proposal_sha256' else reflection.HIDDEN if key in ('reviewer', 'note') and item is not None else blank(item) for key, item in value.items()}
        return [blank(item) for item in value] if isinstance(value, list) else value
    return [{**blank(reflection.without_personal(p)), 'personal_memory': reason} for p in found]


def forget_evidence(state, proposals):
    """Decisions hold a digest of the lesson with its quotes. It would let somebody test a guess of a forgotten text, so it goes too."""
    if not proposals or not (identity.personal(state)/'lesson_decisions.sqlite3').is_file(): return
    def blank(value):
        if isinstance(value, dict): return {key: None if key == 'proposal_sha256' else blank(item) for key, item in value.items()}
        return value
    db=_open(state)
    try:
        db.execute('BEGIN IMMEDIATE')
        for row in db.execute('SELECT seq,lesson_id,payload FROM events').fetchall():
            if any(_belongs(row['lesson_id'], p) for p in proposals):
                db.execute('UPDATE events SET payload=? WHERE seq=?', (encode(blank(loads(row['payload']))), row['seq']))
        db.commit()
    except BaseException:
        db.rollback(); raise
    finally: db.close()


def active(state, *, scope):
    if not isinstance(scope,str) or not scope.strip(): raise ValueError('Supply an exact scope.')
    return [p for p in list_lessons(state) if p['status']=='adopted' and p['scope']==scope]


def trial(state, *, lesson_id, arm):
    if arm not in ('control','lesson'): raise ValueError('Choose control or lesson.')
    p=_proposal(state,lesson_id)
    if p['scope'] != SCOPED_CASE_SCOPE: raise ValueError('No scripted transfer case is available for this scope.')
    if any(s.get('case_id') == SCOPED_CASE_ID for s in p['sources']): raise ValueError('Transfer case overlaps a source incident.')
    result={**scoped_case(),'arm':arm}
    if arm=='lesson': result['lesson']={'lesson_id':p['lesson_id'],'instruction':p['instruction'],'criterion':p['criterion']}
    return result


def _validate_op(value):
    if not isinstance(value,str) or not value.strip() or len(value)>200: raise ValueError('Supply a nonblank operation ID.')


def _append(state, operation_id, lesson_id, kind, payload, validate):
    _validate_op(operation_id)
    db=_open(state)
    try:
        db.execute('BEGIN IMMEDIATE')
        existing=db.execute('SELECT lesson_id,kind,payload FROM events WHERE operation_id=?',(operation_id,)).fetchone()
        if existing:
            saved=loads(existing['payload'])
            if (not same_constituent_lesson(existing['lesson_id'], lesson_id) or existing['kind'] != kind
                    or not _same_request(saved.get('request'), payload)):
                raise ValueError('Operation ID was already used for a different decision or attempt.')
            db.commit(); return saved['result']
        result=validate(db)
        db.execute('INSERT INTO events(operation_id,lesson_id,kind,payload) VALUES (?,?,?,?)',
            (operation_id,lesson_id,kind,encode({'request':payload,'result':result,'proposal_sha256':payload['proposal_sha256'],'at':now()})))
        db.commit(); return result
    except BaseException:
        db.rollback(); raise
    finally: db.close()


def _current(db, p):
    rows=db.execute('SELECT seq,operation_id,lesson_id,kind,payload FROM events ORDER BY seq')
    events=[]
    for r in rows:
        event={'seq':r['seq'],'operation_id':r['operation_id'],'lesson_id':r['lesson_id'],'kind':r['kind'],**loads(r['payload'])}
        if _belongs(event['lesson_id'], p):
            events.append(event)
    return _state(p,events)


def record_attempt(state, *, operation_id, lesson_id, harness, arm, case_id, answer):
    p=_proposal(state,lesson_id); trial(state,lesson_id=lesson_id,arm=arm)
    if case_id != SCOPED_CASE_ID: raise ValueError('Use the displayed synthetic transfer case.')
    if not isinstance(harness,str) or not harness.strip(): raise ValueError('Name the scripted harness.')
    evaluation=grade_scoped_attempt(answer)
    payload={'proposal_sha256':digest(p),'harness':harness.strip(),'arm':arm,'case_id':case_id,'answer':answer}
    def validate(db):
        current=_current(db,p)
        if current['status'] != 'approved': raise ValueError('Human approval is required before transfer attempts.')
        for e in current['history']:
            req=e.get('request') or {}
            if e['kind']=='attempt' and (req.get('harness'),req.get('arm'),req.get('case_id'))==(harness.strip(),arm,case_id):
                raise ValueError('The first attempt for this harness and arm is already recorded.')
        return {'attempt_id':operation_id,'lesson_id':p['lesson_id'],'harness':harness.strip(),'arm':arm,
                'case_id':case_id,'evaluation':evaluation,'evidence':'synthetic scripted trace'}
    return _append(state,operation_id,p['lesson_id'],'attempt',payload,validate)


def review(state, *, operation_id, lesson_id, reviewer, decision, note, supersedes=None):
    p=_proposal(state,lesson_id)
    if decision not in ('approve','adopt','challenge','retire','supersede'): raise ValueError('Unknown lesson decision.')
    if not all(isinstance(x,str) and x.strip() for x in (reviewer,note)): raise ValueError('Supply reviewer and review note.')
    payload={'proposal_sha256':digest(p),'reviewer':reviewer.strip(),'note':note.strip(),'supersedes':supersedes}
    if decision in ('approve','adopt','supersede'): standing.require_sources(state,p['sources'])
    def validate(db):
        current=_current(db,p); status=current['status']
        if decision=='approve' and status not in ('proposed','challenged'): raise ValueError('Approve a proposed or challenged lesson.')
        basis=None
        if decision=='adopt':
            if status!='approved': raise ValueError('Adoption requires explicit human approval.')
            attempts={}
            # The first approval authorizes the one recorded attempt per harness and arm.
            # Re-approval must keep that evidence; a second first attempt is rejected.
            approvals=[e['seq'] for e in current['history'] if e['kind']=='approve']
            if not approvals: raise ValueError('Adoption requires explicit human approval.')
            approval_seq=min(approvals)
            for e in current['history']:
                if e['kind']=='attempt' and e['seq']>approval_seq:
                    r=e['result']; attempts[(r['harness'],r['arm'])]=r
            eligible=[]
            for harness in {k[0] for k in attempts}:
                control=attempts.get((harness,'control')); treatment=attempts.get((harness,'lesson'))
                if control and treatment and control['case_id']==treatment['case_id']==SCOPED_CASE_ID:
                    c,t=control['evaluation'],treatment['evaluation']
                    if c['preserved_checks'] and not c['criterion_met'] and t['passed']:
                        eligible.append(harness)
            if len(eligible)<2: raise ValueError('Adoption needs positive first-attempt transfer with preserved checks on the same unseen synthetic case in two scripted harnesses.')
            basis=_evidence_basis(current['history'])
        if decision=='challenge' and status not in ('approved','adopted'): raise ValueError('Challenge an approved or adopted lesson.')
        if decision=='retire' and status not in ('approved','adopted','challenged'): raise ValueError('Retire an active or challenged lesson.')
        replacement_id=supersedes
        if decision=='supersede':
            if status not in ('approved','adopted','challenged') or not supersedes: raise ValueError('Provide a different adopted replacement lesson.')
            replacement=_proposal(state,supersedes)
            if replacement['lesson_id']==p['lesson_id']: raise ValueError('Provide a different adopted replacement lesson.')
            if replacement['scope']!=p['scope'] or _current(db,replacement)['status']!='adopted': raise ValueError('Replacement must be adopted in the same scope.')
            replacement_id=replacement['lesson_id']
        result={'lesson_id':p['lesson_id'],'decision':decision,'reviewer':reviewer.strip(),'note':note.strip(),
                'replacement_lesson_id':replacement_id,'proposal_sha256':digest(p)}
        if basis is not None:
            result['evidence_basis']=basis
        return result
    return _append(state,operation_id,p['lesson_id'],decision,payload,validate)
