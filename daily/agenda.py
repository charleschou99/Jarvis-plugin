"""Read-only agenda projection from saved profiles, journal runs, issues and reviews.

``items`` returns one dict per latest profile (a profile directory that still has
revision 1), sorted by ``profile_id``. That order is stable, not a ranking.
Nothing here is written, and runs are not limited to the newest 20.

Status is a fact about the latest revision only. An approval, pending review, or
requested change on another revision is evidence, not permission for this one.
Analysis-method readiness is intentionally not calculated.

Statuses
--------
unreadable
    The latest revision file cannot be read. An older file is not substituted.
saved
    No successful framing run matches this revision and hash.
clarify
    Stored framing output for this revision records readiness ``clarify``.
draft
    Stored framing runs for this revision disagree or omit readiness.
unsubmitted
    Stored framing readiness is ``review`` and no review is queued.
pending
    The queued review exactly matches the successful framing run for this
    revision and hash, and it is pending. Pending is not approval.
changes_requested
    That open review requested changes. The draft cannot be approved.
approved
    An approval run parents that framing run, ``approval.validate`` accepts its
    output for the exact brief, and the revision and hash match. A queue row
    for that draft, when one exists, must record the same approval. A CLI
    approval with no queue row still counts. A mismatched parent does not,
    and neither does any other revision.
review_conflict
    The records disagree. None of them is treated as approval.
"""
import json
import re
import sqlite3
from pathlib import Path

from kit import gate, warm
from kit.approval import review_request, validate
from kit.profiles import get_profile
from kit.store import MALFORMED, cause, digest, forgiving, loads


STATUSES = (
    "unreadable",
    "saved",
    "clarify",
    "draft",
    "unsubmitted",
    "pending",
    "changes_requested",
    "approved",
    "review_conflict",
)

_PROFILE_ID = re.compile(r'"profile_id"\s*:\s*"([^"]+)"')
_OPEN_REVIEW = {"pending", "changes_requested", "approved"}


_RUNS_SQL = "SELECT id, action, created, parent, status, input, output FROM runs ORDER BY created, id"
_EVENTS_SQL = ("SELECT seq, run_id, kind, details FROM events "
               "WHERE kind IN ('issue', 'resolution', 'human_review') ORDER BY seq")
_REVIEWS_SQL = "SELECT draft_id, request, prior_id, status, feedback, approval_id FROM reviews ORDER BY draft_id"


_ABSENT = object()


def _snapshot(path):
    """Bytes of a quiescent SQLite file, _ABSENT when there is no file, None when it cannot be reused safely."""
    if not path.is_file():
        return _ABSENT
    return warm.image(path)


def _snapshot_digest(raw):
    return b"absent" if raw is _ABSENT else warm.sha(raw)


def items(state: Path) -> list[dict]:
    """Project every latest profile. Missing state yields an empty list.

    The projection is a pure function of the journal and review files and of the saved
    profiles. Reuse a projection only for identical SQLite snapshots and validated profiles.
    """
    state = Path(state)
    if not state.exists():
        return []
    if not state.is_dir():
        raise ValueError("Expected a state directory.")
    journal, reviews_path = state / "journal.sqlite3", state / "reviews.sqlite3"
    cache = warm.enabled() and not gate.governed()  # The projection depends on who asks.
    jraw = _snapshot(journal) if cache else None
    rraw = _snapshot(reviews_path) if cache else None
    found_profiles = _profiles(state)
    key = None
    if jraw is not None and rraw is not None:
        key = warm.digest("items", _snapshot_digest(jraw), _snapshot_digest(rraw), found_profiles)
        saved = warm.get(key)
        if saved is not None:
            return saved
    runs = _runs(journal, jraw)
    events = _events(journal, jraw)
    reviews = _reviews(reviews_path, rraw)
    children = {}
    by_id = {}
    for run in runs:
        by_id[run["id"]] = run
        if run["parent"]:
            children.setdefault(run["parent"], []).append(run["id"])
    projected = [_project(found, by_id, children, events, reviews) for found in found_profiles]
    projected.sort(key=lambda item: item["profile_id"])
    if key is not None:
        warm.put(key, projected)
    return projected


def _profiles(state):
    root = state / "profiles"
    if not root.is_dir():
        return []
    found = []
    for directory in root.iterdir():
        if not directory.is_dir() or not (directory / "1.json").is_file() or not gate.idea_open(directory.name):
            continue
        profile_id = directory.name
        numbers = sorted(int(path.stem) for path in directory.glob("*.json") if path.stem.isdecimal())
        history = []
        for number in numbers:
            try:
                history.append(get_profile(state, profile_id, number))
            except MALFORMED + (OSError, ValueError) as exc:
                history.append({"revision": number, "error": cause(exc)})
        try:
            current = get_profile(state, profile_id)
        except MALFORMED + (OSError, ValueError) as exc:
            current = None
            error = cause(exc)
        else:
            error = None
        found.append({"profile_id": profile_id, "profile": current, "history": history, "error": error})
    return found


def _connect(path, raw):
    gate.entered()
    """Query the exact snapshot behind the cache key, or read directly when uncached."""
    try:
        if raw is _ABSENT:
            return None
        if raw is not None:
            return warm.memory_database(raw)
        if not path.is_file():
            return None
        db = forgiving(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15))
        db.execute("PRAGMA query_only=ON")
        db.row_factory = sqlite3.Row
        return db
    except sqlite3.Error as exc:
        raise ValueError(f"{path.name} cannot be read.") from exc


def _rows(path, sql, raw):
    db = _connect(path, raw)
    if db is None:
        return []
    try:
        return [dict(row) for row in db.execute(sql)]
    except sqlite3.Error as exc:
        raise ValueError(f"{path.name} cannot be read.") from exc
    finally:
        db.close()


def _loads(text):
    if text is None:
        return None, False
    try:
        value = loads(text)
    except (ValueError, TypeError):
        return None, True
    if isinstance(value, dict):
        return value, False
    return None, True


def running_identities(path):
    """Profile identities of studies that are still running, from their saved work orders."""
    raw = warm.image(path) if warm.enabled() and not gate.governed() else None
    key = None
    if raw is not None:
        key = warm.digest("running", _snapshot_digest(raw), str(path))
        saved = warm.get(key)
        if saved is not None:
            return saved
    runs = _runs(path, raw)
    by_id = {run["id"]: run for run in runs}
    running = set()
    for run in runs:
        if run["action"] != "study" or run["status"] != "running":
            continue
        order = by_id.get(run.get("parent")) or {}
        if order.get("action") != "order" or order.get("status") != "ok":
            continue
        brief = ((order.get("output") or {}).get("approved") or {})
        identity = (brief.get("profile_id"), brief.get("revision"), brief.get("profile_sha256"))
        if all(value is not None for value in identity):
            running.add(identity)
    if key is not None:
        warm.put(key, running)
    return running


def _runs(path, raw=None):
    rows = gate.readable(_rows(path, _RUNS_SQL, raw), lambda row: [row["id"]])
    runs = []
    for row in rows:
        payload, bad_input = _loads(row["input"])
        output, bad_output = _loads(row["output"])
        if not isinstance(row["id"], str) or not row["id"]:
            continue  # Nothing can cite it, so it approves and shows nothing. Recall names it.
        words = {name: row[name] if isinstance(row[name], str) else None for name in ("action", "created", "parent", "status")}
        bad_input = bad_input or any(words[name] != row[name] for name in words)
        runs.append({
            "id": row["id"], "action": words["action"] or "unreadable", "created": words["created"] or "", "parent": words["parent"],
            "status": words["status"] or "unreadable", "input": payload, "output": output,
            "input_raw": row["input"] if bad_input else None,
            "output_raw": row["output"] if bad_output else None,
            "unreadable": bad_input or bad_output,
        })
    return runs


def _events(path, raw=None):
    rows = _rows(path, _EVENTS_SQL, raw)
    events = []
    for row in rows:
        try:
            details = loads(row["details"])
        except (ValueError, TypeError):
            details = None
        events.append({
            "seq": row["seq"], "run_id": row["run_id"], "kind": row["kind"],
            "details": details if isinstance(details, dict) else None,
        })
    return events


def _reviews(path, raw=None):
    rows = _rows(path, _REVIEWS_SQL, raw)
    for number, row in enumerate(rows, 1):
        # A review without its draft may be a request for changes, so it stays in the way of an approval.
        row.update({name: value if isinstance(value, str) or value is None and name != "draft_id" else f"unreadable-review-{number}" if name == "draft_id" else "unreadable"
                    for name, value in row.items() if name != "request"})
    successors = {}
    for row in rows:
        if row["prior_id"]:
            successors.setdefault(row["prior_id"], []).append(row["draft_id"])
    parsed = []
    for row in rows:
        request, failed = _loads(row["request"])
        brief = request.get("brief") if isinstance(request, dict) and isinstance(request.get("brief"), dict) else None
        fingerprint = request.get("brief_sha256") if isinstance(request, dict) else None
        consistent = False
        if isinstance(brief, dict) and isinstance(fingerprint, str):
            try:
                consistent = digest(brief) == fingerprint
            except (TypeError, ValueError):
                consistent = False
        successor_ids = sorted(successors.get(row["draft_id"], []))
        stored = row["status"]
        parsed.append({
            "draft_id": row["draft_id"],
            "stored_status": stored,
            "status": "superseded" if successor_ids else stored,
            "feedback": row["feedback"],
            "approval_id": row["approval_id"],
            "prior_id": row["prior_id"],
            "successor_id": successor_ids[0] if len(successor_ids) == 1 else None,
            "successor_ids": successor_ids,
            "revision": brief.get("revision") if isinstance(brief, dict) else None,
            "profile_sha256": brief.get("profile_sha256") if isinstance(brief, dict) else None,
            "profile_id": brief.get("profile_id") if isinstance(brief, dict) else None,
            "brief_sha256": fingerprint if isinstance(fingerprint, str) else None,
            "unreadable": failed or not isinstance(request, dict),
            "consistent": consistent,
            "request": request if isinstance(request, dict) else None,
        })
    return parsed


def _objects(run):
    found = []
    payload = run["input"] or {}
    output = run["output"] or {}
    snapshot = payload.get("profile_snapshot")
    if isinstance(snapshot, dict):
        found.append(snapshot)
    if run["output"]:
        found.append(output)
        for key in ("brief", "approved"):
            if isinstance(output.get(key), dict):
                found.append(output[key])
    named = payload.get("profile")
    if isinstance(named, str) and "/" not in named and "\\" not in named:
        found.append({"profile_id": named})
    return found


def _ids(run):
    found = set()
    for obj in _objects(run):
        profile_id = obj.get("profile_id")
        if isinstance(profile_id, str):
            found.add(profile_id)
    if found:
        return found
    for raw in (run["input_raw"], run["output_raw"]):
        if isinstance(raw, str):
            found.update(_PROFILE_ID.findall(raw))
    return found


def _pairs(run):
    pairs = set()
    for obj in _objects(run):
        revision = obj.get("revision")
        fingerprint = obj.get("profile_sha256")
        if type(revision) is int and isinstance(fingerprint, str):
            pairs.add((revision, fingerprint))
    return pairs


def _link_runs(profile_id, runs, children, reviews):
    by_id = {run["id"]: run for run in runs}
    links = {}
    queue = []

    def add(run_id, kind):
        if run_id not in by_id or run_id in links:
            return
        links[run_id] = kind
        queue.append(run_id)

    for run in runs:
        if profile_id in _ids(run):
            add(run["id"], "record")
    for review in reviews:
        for run_id in (review["draft_id"], review["approval_id"]):
            cited = by_id.get(run_id)
            if cited is not None and _ids(cited) == {profile_id}:
                add(run_id, "record")
    while queue:
        run_id = queue.pop()
        run = by_id[run_id]
        parent_id = run["parent"]
        parent = by_id.get(parent_id)
        if parent is not None and parent_id not in links:
            refs = _ids(parent)
            if refs == {profile_id}:
                add(parent_id, "record")
            elif not refs:
                links[parent_id] = "context"
        for child_id in children.get(run_id, ()):
            child = by_id[child_id]
            refs = _ids(child)
            if refs <= {profile_id}:
                add(child_id, "record" if refs else "descendant")
    return links


def _discovery_ids(profile, runs):
    if not profile:
        return set()
    found = set()
    discovery = profile.get("discovery")
    if isinstance(discovery, dict) and isinstance(discovery.get("discovery_run"), str):
        found.add(discovery["discovery_run"])
    known = {run["id"] for run in runs}
    for run in runs:
        if profile["profile_id"] not in _ids(run):
            continue
        arguments = (run["input"] or {}).get("arguments")
        cited = arguments.get("from_run") if isinstance(arguments, dict) else None
        if isinstance(cited, str) and cited in known:
            found.add(cited)
    return found


def _history_rows(history):
    hashes = {entry["revision"]: entry["profile_sha256"] for entry in history if "profile_sha256" in entry}
    rows = []
    for entry in history:
        revision = entry["revision"]
        if "profile_sha256" not in entry:
            rows.append({
                "revision": revision, "profile_sha256": None, "previous_sha256": None,
                "link_ok": False, "error": entry.get("error"),
            })
            continue
        previous = entry.get("previous_sha256")
        if revision == 1:
            link_ok = previous is None
        else:
            link_ok = previous is not None and hashes.get(revision - 1) == previous
        rows.append({
            "revision": revision, "profile_sha256": entry["profile_sha256"],
            "previous_sha256": previous, "link_ok": link_ok,
        })
    return rows


def _matches(profile, revision, fingerprint):
    return (profile is not None and type(revision) is int and isinstance(fingerprint, str)
            and revision == profile["revision"] and fingerprint == profile["profile_sha256"])


def _run_view(run, link, profile):
    pairs = _pairs(run)
    conflict = len(pairs) > 1
    revision, fingerprint = next(iter(pairs)) if len(pairs) == 1 else (None, None)
    output = run["output"] or {}
    brief = output.get("brief") if isinstance(output.get("brief"), dict) else None
    questions = None
    readiness = None
    if run["action"] == "framing" and not conflict:
        readiness = output.get("readiness") if isinstance(output.get("readiness"), str) else None
        stored = brief.get("open_questions") if brief else None
        if isinstance(stored, list) and all(isinstance(item, str) for item in stored):
            questions = stored
    brief_sha = output.get("brief_sha256") if isinstance(output.get("brief_sha256"), str) else None
    return {
        "run_id": run["id"], "action": run["action"], "status": run["status"], "parent": run["parent"],
        "created": run["created"], "revision": revision, "profile_sha256": fingerprint,
        "brief_sha256": brief_sha, "recorded_readiness": readiness, "recorded_open_questions": questions,
        "matches_current": _matches(profile, revision, fingerprint) and not conflict and not run["unreadable"],
        "link": link, "unreadable": run["unreadable"] or conflict,
    }


def _framing_request(draft_id, runs_by_id):
    """The review request implied by a successful framing run, or None."""
    run = runs_by_id.get(draft_id)
    if run is None or run["action"] != "framing" or run["status"] != "ok" or run["unreadable"]:
        return None
    output = run["output"]
    if not isinstance(output, dict):
        return None
    try:
        return review_request(draft_id, output)
    except (TypeError, ValueError, KeyError):
        return None


def _queue_exact(review, runs_by_id):
    expected = _framing_request(review["draft_id"], runs_by_id)
    stored = review.get("request")
    if expected is None or not isinstance(stored, dict) or stored != expected:
        return False, None
    return True, expected


def _concerns_current(review, profile, runs_by_id):
    """True when a review record is about this revision, not an older one."""
    if review["matches_current"]:
        return True
    draft = runs_by_id.get(review["draft_id"])
    pairs = _pairs(draft) if draft is not None else set()
    if pairs:
        return any(_matches(profile, revision, fingerprint) for revision, fingerprint in pairs)
    revision = review.get("revision")
    fingerprint = review.get("profile_sha256")
    if type(revision) is not int or revision != profile["revision"]:
        return False
    return not isinstance(fingerprint, str) or fingerprint == profile["profile_sha256"]


def _review_view(review, profile, runs_by_id):
    draft = runs_by_id.get(review["draft_id"])
    draft_ids = _ids(draft) if draft else set()
    conflict = bool(review["profile_id"] and draft_ids and draft_ids != {review["profile_id"]})
    exact, expected = _queue_exact(review, runs_by_id)
    brief = expected["brief"] if exact else None
    matches = (exact and isinstance(brief, dict) and not conflict
               and _matches(profile, brief.get("revision"), brief.get("profile_sha256")))
    return {
        "draft_id": review["draft_id"], "status": review["status"], "stored_status": review["stored_status"],
        "revision": review["revision"], "profile_sha256": review["profile_sha256"],
        "brief_sha256": review["brief_sha256"], "prior_id": review["prior_id"],
        "successor_id": review["successor_id"], "successor_ids": review["successor_ids"],
        "feedback": review["feedback"], "approval_id": review["approval_id"],
        "matches_current": matches,
        "unreadable": review["unreadable"], "consistent": review["consistent"], "identity_conflict": conflict,
        "_exact": exact,
    }


def _verified_approval(view, run, profile, reviews_by_draft, runs_by_id):
    if view["action"] != "approve" or view["status"] != "ok" or view["unreadable"]:
        return False
    parent_id = run.get("parent")
    output = run.get("output")
    if not isinstance(parent_id, str) or not parent_id or not isinstance(output, dict):
        return False
    # The parent is the draft. An output that names a different run is not approval.
    if output.get("draft_id") != parent_id:
        return False
    parent = runs_by_id.get(parent_id)
    if parent is None or parent["action"] != "framing" or parent["status"] != "ok" or parent["unreadable"]:
        return False
    if not isinstance(parent.get("output"), dict):
        return False
    try:
        request = review_request(parent_id, parent["output"])
        validate(request, output)
    except (TypeError, ValueError, KeyError):
        return False
    brief = request.get("brief")
    if not isinstance(brief, dict) or brief.get("profile_id") != profile["profile_id"]:
        return False
    if not _matches(profile, brief.get("revision"), brief.get("profile_sha256")):
        return False
    review = reviews_by_draft.get(parent_id)
    if review is None:
        return True
    return (review["status"] == "approved" and review["_exact"] and review["matches_current"]
            and review["approval_id"] == run["id"] and review["consistent"]
            and not review["unreadable"] and not review["identity_conflict"])


def _issue_rows(events, views):
    by_run = {view["run_id"]: view for view in views}
    # Same rule as kit.engine.show: a resolution closes an issue only on its own run.
    resolved = {}
    for event in events:
        details = event["details"] or {}
        issue = details.get("issue")
        key = (event["run_id"], issue)
        if event["kind"] == "resolution" and type(issue) is int and key not in resolved:
            resolved[key] = event
    rows = []
    for event in events:
        if event["kind"] != "issue" or event["run_id"] not in by_run:
            continue
        details = event["details"] or {}
        resolution = resolved.get((event["run_id"], event["seq"]))
        resolution_details = resolution["details"] if resolution else None
        rows.append({
            "event_id": event["seq"], "run_id": event["run_id"],
            "status": "resolved" if resolution else "open",
            "detector": details.get("detector") if isinstance(details.get("detector"), str) else None,
            "observed": details.get("observed") if isinstance(details.get("observed"), str) else None,
            "revision": by_run[event["run_id"]]["revision"],
            "resolution_event_id": resolution["seq"] if resolution else None,
            "verification_run": resolution_details.get("verification_run") if resolution_details else None,
        })
    return rows


def _human_rows(events, views):
    linked = {view["run_id"] for view in views}
    rows = []
    for event in events:
        if event["kind"] != "human_review" or event["run_id"] not in linked:
            continue
        decision = (event["details"] or {}).get("decision")
        rows.append({
            "event_id": event["seq"], "run_id": event["run_id"],
            "decision": decision if isinstance(decision, str) else None,
        })
    return rows


def _quote(text):
    return text if isinstance(text, str) and text.strip() else "(no feedback text recorded)"


def _issue_sentence(issues):
    open_issues = [issue for issue in issues if issue["status"] == "open"]
    shown = open_issues[:8]
    if not shown:
        return ""
    parts = []
    for issue in shown:
        observed = issue["observed"]
        if isinstance(observed, str) and len(observed) > 500:
            observed = observed[:500] + "..."
        detail = f": {observed}" if observed else ""
        parts.append(f"Open issue {issue['event_id']} on run {issue['run_id']}{detail}")
    hidden = len(open_issues) - len(shown)
    sentence = ". ".join(parts) + "."
    if hidden:
        sentence += f" {hidden} more open issues are listed in evidence."
    return sentence


def _history_sentence(rows):
    broken = [row for row in rows if row.get("profile_sha256") and not row["link_ok"]]
    return " ".join(
        f"Revision {row['revision']} previous_sha256 does not match the preceding revision file."
        for row in broken
    )


def _other_review_sentence(reviews, revision):
    others = [review for review in reviews if review["status"] != "superseded" and not review["matches_current"]
              and not review["unreadable"]]
    sentences = []
    for review in others[:3]:
        if review["status"] == "changes_requested":
            sentences.append(
                f"Review {review['draft_id']} requested changes on revision {review['revision']}: "
                f"{_quote(review['feedback'])} Draft {review['draft_id']} cannot be approved."
            )
        elif review["status"] == "pending":
            sentences.append(
                f"Review {review['draft_id']} is still pending for revision {review['revision']} "
                f"and is not a review of revision {revision}. Pending review is not approval."
            )
        elif review["status"] == "approved":
            recorded = f" (approval run {review['approval_id']})" if review.get("approval_id") else ""
            sentences.append(
                f"Review {review['draft_id']} records approval of revision {review['revision']} only{recorded} "
                f"and does not approve revision {revision}."
            )
    return " ".join(sentences)


def _chain_feedback(review, by_draft):
    sentences = []
    seen = set()
    prior = review.get("prior_id")
    while prior and prior not in seen:
        seen.add(prior)
        row = by_draft.get(prior)
        if row is None:
            break
        if row.get("feedback"):
            sentences.append(
                f"It follows review {row['draft_id']} on revision {row['revision']}, which requested changes: "
                f"{_quote(row['feedback'])} That draft cannot be approved."
            )
        prior = row.get("prior_id")
    return " ".join(sentences)


def _framing_views(views):
    return [view for view in views if view["action"] == "framing" and view["status"] == "ok" and view["matches_current"]]


def _workflow(profile, views, reviews, accepted, runs_by_id):
    revision = profile["revision"]
    by_draft = {review["draft_id"]: review for review in reviews}
    current = [review for review in reviews if review["matches_current"] and review["status"] != "superseded"]
    problems = []
    for review in reviews:
        if review["status"] == "superseded" or not _concerns_current(review, profile, runs_by_id):
            continue
        if review["unreadable"]:
            problems.append(f"review {review['draft_id']} cannot be read")
        elif not review["consistent"] and review["brief_sha256"]:
            problems.append(f"review {review['draft_id']} hash does not match its brief")
        elif not review["_exact"]:
            problems.append(f"review {review['draft_id']} does not match its framing run")
        elif review["identity_conflict"]:
            problems.append(f"review {review['draft_id']} does not match its draft run")
    if len(current) > 1:
        problems.append("more than one open review matches this revision")
    if len(accepted) > 1:
        problems.append("more than one approval run matches this revision")
    review = current[0] if len(current) == 1 else None
    if review and review["status"] not in _OPEN_REVIEW:
        problems.append(f"review {review['draft_id']} has status {review['status']}")
    if review and review["status"] in ("pending", "changes_requested") and accepted:
        problems.append("an approval run disagrees with the open review")
    if review and review["status"] == "approved" and accepted != [review["approval_id"]]:
        problems.append(f"review {review['draft_id']} is approved without a matching approval run")
    if problems:
        detail = "; ".join(problems)
        return "review_conflict", (
            f"Review records for revision {revision} disagree: {detail}. "
            "Do not treat any of them as approval."
        ), None

    chain = _chain_feedback(review, by_draft) if review else ""
    if review and review["status"] == "changes_requested":
        text = (
            f"Save a new profile revision that addresses review {review['draft_id']} on revision {revision}: "
            f"{_quote(review['feedback'])} Then frame a new brief. Draft {review['draft_id']} cannot be approved."
        )
        return "changes_requested", " ".join(part for part in (text, chain) if part), review["draft_id"]
    if review and review["status"] == "pending":
        text = (
            f"Ask the researcher to approve or request changes on draft {review['draft_id']} "
            f"for revision {revision}, brief {review['brief_sha256']}. Pending review is not approval."
        )
        return "pending", " ".join(part for part in (text, chain) if part), review["draft_id"]
    if accepted:
        return "approved", _approved_sentence(profile, accepted[0], views, review), review["draft_id"] if review else None

    framed = _framing_views(views)
    hashes = {view["brief_sha256"] for view in framed}
    readiness = {view["recorded_readiness"] for view in framed}
    if len(framed) > 1 and (len(hashes) != 1 or len(readiness) != 1):
        named = ", ".join(view["run_id"] for view in framed)
        return "draft", (
            f"Stored drafts {named} for revision {revision} disagree. "
            "Do not submit one of them until the researcher identifies the current draft."
        ), None
    if len(readiness) == 1 and "clarify" in readiness:
        questions = framed[0]["recorded_open_questions"] or []
        listed = "; ".join(questions) if questions else "the stored draft does not list them"
        return "clarify", (
            f"Draft {framed[0]['run_id']} records open questions for revision {revision}: {listed}. "
            "Resolve those questions on the profile before review."
        ), None
    if len(readiness) == 1 and "review" in readiness:
        named = ", ".join(view["run_id"] for view in framed)
        fingerprint = framed[0]["brief_sha256"]
        return "unsubmitted", (
            f"Draft {named} records brief {fingerprint} for revision {revision} and is not in the review queue. "
            "Submitting it is not approval."
        ), None
    if framed:
        named = ", ".join(view["run_id"] for view in framed)
        return "draft", (
            f"Draft {named} for revision {revision} has no stored review readiness. "
            "Do not treat it as ready for review."
        ), None
    failed = [view for view in views if view["action"] == "framing" and view["status"] == "failed"
              and (view["matches_current"] or view["revision"] is None)]
    if failed:
        named = ", ".join(view["run_id"] for view in failed)
        return "saved", (
            f"Framing run {named} failed. No successful draft is recorded for revision {revision}. "
            "Frame a new brief before review."
        ), None
    return "saved", f"Revision {revision} has no framed brief. Frame a brief before review.", None


def _approved_sentence(profile, approval_id, views, review):
    orders = [view["run_id"] for view in views if view["action"] == "order" and view["status"] == "ok"
              and view["parent"] == approval_id and view["matches_current"]]
    studies = [view for view in views if view["action"] == "study" and view["parent"] in orders]
    text = (
        f"Approval run {approval_id} records approval of revision {profile['revision']} "
        f"brief {_brief_hash(views, approval_id)}. It does not approve any other revision."
    )
    if review and review.get("feedback"):
        text += f" Earlier feedback on this review was: {_quote(review['feedback'])}"
    if orders:
        text += " Work order " + ", ".join(orders) + " is recorded for that approval."
        if studies:
            rendered = ", ".join(f"{view['run_id']} ({'ended with a result' if view['status'] == 'ok' else view['status']})" for view in studies)
            text += f" Study runs: {rendered}."
        else:
            text += gate.limited(*gate.NO_RUN)
    else:
        text += " No work order is recorded for that approval."
    return text


def _brief_hash(views, run_id):
    for view in views:
        if view["run_id"] == run_id and view["brief_sha256"]:
            return view["brief_sha256"]
    return "(hash not recorded)"


def _evidence(profile, history, views, reviews, issues, humans, approval_id, review_id):
    orders = []
    studies = []
    if approval_id:
        orders = [view["run_id"] for view in views if view["action"] == "order" and view["status"] == "ok"
                  and view["parent"] == approval_id and view["matches_current"]]
        studies = [view["run_id"] for view in views if view["action"] == "study" and view["parent"] in orders]
    prior = [
        {"draft_id": review["draft_id"], "revision": review["revision"], "feedback": review["feedback"]}
        for review in reviews
        if review["status"] == "changes_requested" and not review["matches_current"] and review.get("feedback")
    ]
    saved = []
    if profile:
        stored = profile["research"].get("open_questions")
        if isinstance(stored, list) and all(isinstance(item, str) for item in stored):
            saved = stored
    reviews = [{key: value for key, value in review.items() if not key.startswith("_")} for review in reviews]
    return {
        "runs": views,
        "reviews": reviews,
        "issues": issues,
        "human_reviews": humans,
        "revisions": history,
        "current_review_id": review_id,
        "approval_run_id": approval_id,
        "order_run_ids": orders,
        "study_run_ids": studies,
        "prior_change_requests": prior,
        "saved_open_questions": saved,
        "error": None,
    }


def _sort_views(views):
    views.sort(key=lambda view: (view["created"] or "", view["run_id"]))
    return views


def _project(found, runs_by_id, children, events, reviews):
    profile_id = found["profile_id"]
    profile = found["profile"]
    owned = []
    for review in reviews:
        if review["profile_id"] == profile_id:
            owned.append(review)
        elif not review["profile_id"]:
            draft = runs_by_id.get(review["draft_id"])
            if draft is not None and profile_id in _ids(draft):
                owned.append(review)
    links = _link_runs(profile_id, list(runs_by_id.values()), children, owned)
    for run_id in _discovery_ids(profile, list(runs_by_id.values())):
        cited = runs_by_id.get(run_id)
        if cited is not None and run_id not in links and not _ids(cited):
            links[run_id] = "context"
    views = _sort_views([_run_view(runs_by_id[run_id], kind, profile) for run_id, kind in links.items()])
    review_views = [_review_view(review, profile, runs_by_id) for review in owned]
    review_views.sort(key=lambda review: (review["revision"] is None, review["revision"] or 0, review["draft_id"]))
    by_draft = {review["draft_id"]: review for review in review_views}
    accepted = [view["run_id"] for view in views if profile and _verified_approval(
        view, runs_by_id[view["run_id"]], profile, by_draft, runs_by_id)]
    issues = _issue_rows(events, views)
    humans = _human_rows(events, views)
    history = _history_rows(found["history"])
    if profile is None:
        evidence = _evidence(None, history, views, review_views, issues, humans, None, None)
        evidence["error"] = found["error"]
        step = (
            f"Profile {profile_id} cannot be read ({found['error']}). "
            "Do not substitute another profile or revision."
        )
        extra = " ".join(part for part in (_history_sentence(history), _issue_sentence(issues)) if part)
        return _blank(profile_id, step + (" " + extra if extra else ""), "unreadable", evidence)
    status, step, review_id = _workflow(profile, views, review_views, accepted, runs_by_id)
    approval_id = accepted[0] if status == "approved" else None
    evidence = _evidence(profile, history, views, review_views, issues, humans, approval_id, review_id)
    extra = " ".join(part for part in (
        _other_review_sentence(review_views, profile["revision"]),
        _history_sentence(history),
        _issue_sentence(issues),
    ) if part)
    if extra:
        step = f"{step} {extra}"
    topic_snapshot = profile.get("topic_snapshot") if isinstance(profile.get("topic_snapshot"), dict) else {}
    topic = topic_snapshot.get("name") if isinstance(topic_snapshot.get("name"), str) and topic_snapshot.get("name").strip() else profile.get("topic_id")
    research = profile.get("research") if isinstance(profile.get("research"), dict) else {}
    return {
        "profile_id": profile_id,
        "revision": profile["revision"],
        "profile_sha256": profile["profile_sha256"],
        "topic": topic,
        "topic_id": profile.get("topic_id"),
        "question": research.get("question"),
        "hypothesis": research.get("hypothesis"),
        "original_question": profile.get("original_question"),
        "previous_sha256": profile.get("previous_sha256"),
        "status": status,
        "next_step": step,
        "evidence": evidence,
    }


def _blank(profile_id, step, status, evidence):
    return {
        "profile_id": profile_id,
        "revision": None,
        "profile_sha256": None,
        "topic": None,
        "topic_id": None,
        "question": None,
        "hypothesis": None,
        "original_question": None,
        "previous_sha256": None,
        "status": status,
        "next_step": step,
        "evidence": evidence,
    }
