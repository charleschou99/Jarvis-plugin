"""Approval records tied to the exact reviewed draft and brief hash.

Since 0.8.1 a record carries ``evidence_rules: 2``: its holdout opens only after the checks of kit/readiness.py. A record without the
field is from before and keeps the rules it was made under. It also carries ``design_sha256``, the digest of what was decided: the brief
without what only names or describes the code that calculates it. When a method is installed or updated and that digest stays the same,
``carry`` moves the approval to the new draft. The time of the decision stays the one of the person, see ``approved_at``.
"""
from contextlib import closing
from pathlib import Path
import re
import sqlite3

from kit import plan, research
from kit.store import coded, digest


RULES = 2
# What an installed module says about itself. The settings beside them decide what is calculated, so they belong to the design.
IMPLEMENTATION = ("module", "id", "name", "method", "implementation_sha256")
# A new revision of the idea has these by itself. The described calculation follows from the brief and the installed code.
DERIVED = ("revision", "profile_sha256", "test_calculation")


def _design(brief):
    method = brief.get("analysis_method")
    return {name: {key: value for key, value in method.items() if key not in IMPLEMENTATION} if name == "analysis_method" and isinstance(method, dict) else part
            for name, part in brief.items() if name not in DERIVED}


def design_sha256(brief):
    """The digest of what a person decides about, whatever code calculates it."""
    return digest(_design(brief))


def review_request(draft_id, draft):
    fingerprint = draft["brief_sha256"]
    if not re.fullmatch(r"[0-9a-f]{32}", draft_id) or digest(draft["brief"]) != fingerprint:
        raise coded("record_changed", "The stored brief or its hash is invalid.")
    return {"draft_id": draft_id, "brief_sha256": fingerprint, "brief": draft["brief"],
            "readiness": draft["readiness"]}


def record(request, expected, reviewer, profile=None):
    decision = _decision(request, expected, reviewer, profile)
    plan.require_consistent(decision["brief"])
    return decision


def _decision(request, expected, reviewer, profile=None):
    checked = review_request(request["draft_id"], request)
    if not isinstance(reviewer, str) or not 1 <= len(reviewer.strip()) <= 100:
        raise coded("person_missing", "Enter a reviewer name of 1 to 100 characters.")
    return {**research.approve(checked, expected, reviewer, profile), "draft_id": checked["draft_id"], "evidence_rules": RULES,
            "design_sha256": design_sha256(checked["brief"])}


def before_09(stored):
    """Whether an approval is from before the evidence rules. One with a changed mark or one that cannot be read is not."""
    return isinstance(stored, dict) and "evidence_rules" not in stored


def validate(request, stored):
    if not isinstance(stored, dict):
        raise coded("not_approved", "An approval record is required.")
    # Verify the original decision without applying a new approval rule retroactively.
    expected = _decision(request, stored.get("brief_sha256"), stored.get("reviewer"))
    if "evidence_rules" not in stored:  # From before 0.8.1.
        expected = {key: value for key, value in expected.items() if key not in ("evidence_rules", "design_sha256")}
    elif "carried" in stored:
        expected["carried"] = stored["carried"]  # It names another record, which ``require_carried`` reads.
    # Retain historical certificates as journal evidence, without requiring keys.
    fields = {key: value for key, value in stored.items() if key != "certificate"}
    if fields != expected:
        raise coded("record_changed", "The stored approval differs from the exact reviewed draft.")
    return expected


def require_current_review(state, draft_id):
    path = Path(state).resolve() / "reviews.sqlite3"
    if not path.is_file():
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
        stale = db.execute(
            "SELECT 1 FROM reviews WHERE prior_id=? OR (draft_id=? AND status='changes_requested')",
            (draft_id, draft_id),
        ).fetchone()
    if stale:
        raise coded("draft_superseded", "This draft has requested changes or was superseded. Use the current revision.")


def _decided(db, approval_id):
    """The record of a person's own decision behind an approval: (run, output)."""
    run = db.get(approval_id)
    output = run["output"]
    if run["action"] != "approve" or run["status"] != "ok" or not isinstance(output, dict):
        raise coded("not_approved", "The carried approval names no recorded approval.")
    return run, output


def require_carried(db, stored):
    """A carried approval is exactly what a person decided earlier: the same design, person and time."""
    if "carried" not in stored:
        return
    carried = stored["carried"]
    if not isinstance(carried, dict) or set(carried) != {"approval_id", "approved_at", "recipe_review_id"}:
        raise coded("record_changed", "The carried approval is damaged.")
    run, output = _decided(db, carried["approval_id"])
    draft = db.get(run["parent"])
    validate(review_request(run["parent"], draft["output"]), output)
    if ("carried" in output or output.get("evidence_rules") != RULES or output["design_sha256"] != stored["design_sha256"]
            or output["reviewer"] != stored["reviewer"] or run["created"] != carried["approved_at"]):
        raise coded("record_changed", "The carried approval differs from the decision that it names.")


def approved_at(db, approval_id):
    """When a person approved the design. A carried approval keeps the time of the decision it comes from."""
    run, output = _decided(db, approval_id)
    require_carried(db, output)
    return output["carried"]["approved_at"] if "carried" in output else run["created"]


def _review(db, brief):
    """The ID of the recipe review that verified exactly this method for this idea, or None."""
    for (run_id,) in db.db.execute("SELECT id FROM runs WHERE action='recipe-review' AND status='ok' ORDER BY rowid DESC").fetchall():
        try:
            output = db.get(run_id)["output"]
            if output["profile_id"] == brief["profile_id"] and output["analysis_method"] == brief["analysis_method"] and output["checks"] == "passed":
                return run_id
        except (ValueError, KeyError, TypeError):
            continue
    return None


def _changed(before, now, within=""):
    """The names of what differs, with the settings of the method one by one."""
    found = []
    for name in sorted({*before, *now}):
        first, second = before.get(name), now.get(name)
        if first != second or (name in before) != (name in now):
            found += _changed(first, second, name + ".") if name == "analysis_method" and isinstance(first, dict) and isinstance(second, dict) else [within + name]
    return found


def difference(approved, brief):
    """The names of what differs between two designs, whatever code calculates them. [] for the same design."""
    return _changed(_design(approved), _design(brief))


CHANGED_FIX = ("Go back to the approved design, or approve {this} as a design of its own. A design changed after a result was seen is another attempt and has to be counted.")


def carry(state, db, request, expected, approval_id, profile):
    """Move an approval to a draft that differs in nothing but the installed code. No person decides again, so everything has to be shown.

    A refusal names every reason at once. A changed design stands first, because it needs a person whatever else is repaired.
    """
    checked, again = review_request(request["draft_id"], request), "Approve this draft instead."
    run, output = _decided(db, approval_id)
    if "carried" in output:
        run, output = _decided(db, output["carried"]["approval_id"])
    validate(review_request(run["parent"], db.get(run["parent"])["output"]), output)
    review = _review(db, checked["brief"])
    if reasons := list(_against_carrying(state, db, run, output, checked["brief"], profile, review, again)):
        raise _refused(reasons, again)
    return {**record(checked, expected, output["reviewer"], profile), "carried": {"approval_id": run["id"], "approved_at": run["created"], "recipe_review_id": review}}


def _against_carrying(state, db, run, output, brief, profile, review, again):
    """(code, words, evidence or None) for every reason. What only a carried approval needs is no reason beside a changed design: that one needs a person anyway."""
    from . import profiles, scope, standing
    if changed := difference(output["brief"], brief):
        yield "changed_design", f"The design is not the approved one. Changed: {', '.join(changed)}. {again}", {"changed": changed, "approved": output.get("design_sha256") or design_sha256(output["brief"]), "run": design_sha256(brief)}
    if output.get("evidence_rules") != RULES:
        yield "earlier_rules", f"The earlier approval was recorded before the evidence rules of 0.8.1, so it cannot be carried over. {again}", None
    try:
        standing.require(state, run["id"], db=db)
    except ValueError as problem:
        if getattr(problem, "code", None) != "not_in_good_standing":
            raise
        yield problem.code, str(problem), None
    if not changed and "specification" not in brief:
        yield "specification_missing", f"The approved brief has no typed specification, so nobody can show that new code calculates what was approved. {again}", None
    if (readiness := profiles.execution_readiness(profile["research"]) if isinstance(profile, dict) else profiles.NEEDS_IMPLEMENTATION) != "ready":
        yield profiles.readiness_code(readiness), f"The approval cannot be carried over yet. {readiness}", None
    elif not (able := scope.capabilities(brief["analysis_method"]["module"]))["grades"]:
        yield "method_cannot_confirm", f"The approval cannot be carried over. {able['why']}", None
    elif not changed and review is None:
        yield "method_not_verified", "No recipe review has verified this method for this idea. Run prepare-recipe with exactly this method first, or approve this draft.", None


def _refused(reasons, again):
    """One refusal with every reason. A single reason other than a change keeps its words and has no findings."""
    from . import checks
    if len(reasons) == 1 and reasons[0][2] is None:
        return coded(*reasons[0][:2])
    findings = [checks._finding(code, checks.BLOCKER, words.removesuffix(" " + again), CHANGED_FIX.format(this="this draft") if evidence else "Repair this, or approve the draft as a design of its own.", **(evidence or {}))
                for code, words, evidence in reasons]
    return coded(reasons[0][0], " ".join([*(words.removesuffix(" " + again) for _, words, _ in reasons), again]), findings)
