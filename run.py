# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Jarvis developer commands. Run python run.py --help."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from kit import lessons, profiles, trials
from kit.cli_output import write_json_result
from kit.engine import FACTORY, ROOT, TRIALS, evidence, operate
from kit.store import Journal, clean, encode, read
from kit.trace_tools import readback


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state", type=Path, default=ROOT / "var")
    p.add_argument("--profile", help="Research profile ID, revision JSON file, or legacy configuration file")
    p.add_argument("--topic", help="Topic ID for discovery or a new research idea")
    p.add_argument("--revision", type=int, help="Research profile revision")
    p.add_argument("--config", type=Path, default=ROOT / "factories.json")
    p.add_argument("--env-file", type=Path)
    p.add_argument("--trace", choices=("auto", "on", "off"), default="auto")
    sub = p.add_subparsers(dest="action", required=True)
    cmd = sub.add_parser("trial-prompt", help="Print a fixed synthetic task for the active harness")
    cmd.add_argument("factory", choices=tuple(TRIALS.values()))
    cmd.add_argument("--case", choices=("baseline", "holdout"), default="baseline")
    cmd.add_argument("--lesson", type=int, help="Apply the exact approved lesson in this journal")
    sub.add_parser("trial-results", help="List trial attempts and their latest human reviews")
    for action in TRIALS:
        cmd = sub.add_parser(action, help="Check and record a harness-authored trial answer")
        cmd.add_argument("answer", type=Path, help="JSON answer written by the harness")
        cmd.add_argument("--harness", required=True, choices=("codex", "claude-code", "cursor"))
        cmd.add_argument("--model", help="Model displayed in the harness, if known")
        cmd.add_argument("--prompt", help="Fingerprint of the issued prompt, required for holdouts and lessons")
    cmd = sub.add_parser("draft-lesson", help="Draft an instruction from a human-reviewed trial")
    cmd.add_argument("run")
    cmd.add_argument("--review", required=True, type=int, help="Human review event ID from show")
    cmd.add_argument("--instruction", required=True)
    cmd.add_argument("--criterion", required=True, help="What the reviewer should observe on a fresh case")
    cmd = sub.add_parser("show-lesson", help="Inspect lesson wording, source, criterion and decisions")
    cmd.add_argument("lesson_id", type=int)
    cmd = sub.add_parser("approve-lesson", help="Approve the exact lesson for a trial")
    cmd.add_argument("lesson_id", type=int)
    cmd.add_argument("--hash", required=True, help="Draft fingerprint from show-lesson")
    cmd.add_argument("--reviewer", required=True)
    cmd = sub.add_parser("adopt-lesson", help="Record a human decision after cross-harness transfer")
    cmd.add_argument("lesson_id", type=int)
    cmd.add_argument("--pair", nargs=2, metavar=("CONTROL_RUN", "LESSON_RUN"), required=True, action="append")
    cmd.add_argument("--reviewer", required=True)
    cmd.add_argument("--note", required=True, help="How the paired results met the prespecified criterion")
    cmd = sub.add_parser("discovery")
    cmd.add_argument("packet", type=Path)
    cmd.add_argument("--fixture", type=Path, help="Explicit offline replay for this exact packet")
    cmd = sub.add_parser("framing")
    cmd.add_argument("request", type=Path, nargs="?")
    cmd.add_argument("--operation-id", help="Reuse this ID when retrying the same study intake")
    cmd.add_argument("--from-run")
    cmd.add_argument("--candidate", choices=("lead", "alternative"))
    cmd.add_argument("--live", action="store_true",
                     help="Have the configured model independently review a complete brief before approval")
    cmd.add_argument("--distinct-from", action="append", default=argparse.SUPPRESS, help="Saved profile ID this idea is distinct from; name each profile the refusal lists")
    sub.add_parser("list-topics")
    cmd = sub.add_parser("create-topic")
    cmd.add_argument("definition", type=Path)
    sub.add_parser("list-profiles")
    sub.add_parser("get-profile")
    cmd = sub.add_parser("create-profile")
    cmd.add_argument("request", type=Path)
    cmd.add_argument("--operation-id", required=True)
    cmd.add_argument("--distinct-from", action="append", default=argparse.SUPPRESS, help="Saved profile ID this idea is distinct from; name each profile the refusal lists")
    cmd = sub.add_parser("revise-profile")
    cmd.add_argument("changes", type=Path)
    cmd.add_argument("--expected-revision", type=int, required=True)
    cmd.add_argument("--operation-id", required=True)
    cmd = sub.add_parser("approve")
    cmd.add_argument("parent")
    cmd.add_argument("--hash", required=True, help="Hash of the reviewed brief")
    cmd.add_argument("--reviewer", default="Researcher")
    cmd = sub.add_parser("approval-request", help="Display the exact stored brief for review")
    cmd.add_argument("draft_id")
    cmd.add_argument("-o", "--output", type=Path, help="Write UTF-8 JSON to this file")
    sub.add_parser("list-datasets", help="List server-resolved study snapshots")
    cmd = sub.add_parser("split-dataset", help="Record an immutable chronological or user-level split before analysis")
    cmd.add_argument("dataset_id")
    cmd.add_argument("--date-column")
    cmd.add_argument("--training-through")
    cmd.add_argument("--user-column")
    cmd.add_argument("--training-percent", type=int)
    cmd = sub.add_parser("freeze-training", help="Freeze the approved choices and inputs of a successful training run")
    cmd.add_argument("run")
    cmd = sub.add_parser("order")
    source = cmd.add_mutually_exclusive_group(required=True)
    source.add_argument("--approval", dest="parent")
    source.add_argument("--legacy-session", help="Current approved session in the original Jarvis framing workflow")
    cmd = sub.add_parser("study")
    cmd.add_argument("parent", help="Work order run ID")
    cmd.add_argument("data", type=Path, nargs="?", help="Unverified local CSV")
    cmd.add_argument("--dataset-id", help="Registered observation snapshot")
    cmd.add_argument("--ledger-dataset-id")
    cmd.add_argument("--marks-dataset-id")
    cmd.add_argument("--ledger", type=Path)
    cmd.add_argument("--marks", type=Path)
    cmd.add_argument("--partition", choices=("training", "holdout"), default="training")
    cmd.add_argument("--unverified-source", choices=("local_csv", "inline_mcp_rows"), help=argparse.SUPPRESS)
    cmd = sub.add_parser("engineering")
    cmd.add_argument("--repo", type=Path, required=True)
    cmd.add_argument("--ticket", required=True)
    cmd.add_argument("--file", action="append", required=True)
    cmd.add_argument("--check", required=True, type=json.loads, help="Trusted command as a JSON argument array")
    cmd = sub.add_parser("recipe-review", help="Verify and journal a generated recipe candidate for human review")
    cmd.add_argument("--recipe", required=True, help="Filename in recipes")
    cmd.add_argument("--dataset-id", required=True, help="Registered synthetic observation snapshot")
    cmd.add_argument("--file", action="append", default=[], help="Additional verification file in this patch")
    cmd.add_argument("--check", required=True, type=json.loads, help="Trusted verification command as a JSON array")
    cmd = sub.add_parser("show")
    cmd.add_argument("run")
    cmd.add_argument("--markdown", action="store_true")
    cmd = sub.add_parser("journal")
    cmd.add_argument("--run")
    cmd = sub.add_parser("verify-trace")
    cmd.add_argument("run")
    cmd = sub.add_parser("review")
    cmd.add_argument("run")
    cmd.add_argument("--hash", required=True, help="Evidence hash from show")
    cmd.add_argument("--decision", required=True, choices=("verify", "reject"))
    cmd.add_argument("--reviewer", required=True)
    cmd.add_argument("--note", required=True)
    cmd = sub.add_parser("issue")
    cmd.add_argument("run")
    for key in ("expected", "observed", "affected", "detector"):
        cmd.add_argument("--" + key, required=True)
    cmd = sub.add_parser("resolve")
    cmd.add_argument("issue", type=int, help="Journal event sequence number")
    for key in ("verified-by-run", "correction", "reviewer"):
        cmd.add_argument("--" + key, required=True)
    add_receipt_commands(sub)
    return p


RECEIPT_SWITCH = "JARVIS_RECEIPTS"
CHANNEL = "command_line"  # every receipt command records what it does as arriving here
RECEIPT_ACTIONS = ("propose-dataset", "show-proposal", "approve-proposal", "read-partition", "freeze-exploration",
                   "propose-source", "show-source-proposal", "approve-source",
                   "record-computed", "record-sourced", "record-judgment", "list-claims", "regenerate-claim",
                   "recompute-packet", "submit-verifier", "recompute-status", "check-document", "build-document")


def add_receipt_commands(sub):
    """Claim-receipt commands. They run only when JARVIS_RECEIPTS is "1" or "true" (see receipt_command)."""
    cmd = sub.add_parser("propose-dataset", help="Snapshot a CSV and record a dataset proposal with integrity checks")
    cmd.add_argument("dataset_id")
    cmd.add_argument("--kind", required=True)
    cmd.add_argument("--source", required=True)
    cmd.add_argument("--version", required=True)
    cmd.add_argument("--path", type=Path, required=True, help="CSV file to snapshot")
    cmd.add_argument("--unique-key", action="append", default=[], metavar="COLUMNS",
                     help="Declared check: comma-separated columns that must be unique together (repeatable)")
    cmd.add_argument("--proposed-by")
    cmd = sub.add_parser("show-proposal", help="Show a dataset proposal with its checks, flags and notes")
    cmd.add_argument("proposal_id")
    cmd = sub.add_parser("approve-proposal", help="Approve the exact proposal; acknowledge every flag with a note")
    cmd.add_argument("proposal_id")
    cmd.add_argument("--hash", required=True, help="proposal_sha256 from show-proposal")
    cmd.add_argument("--reviewer", required=True)
    cmd.add_argument("--ack", action="append", default=[], metavar="FLAG_ID=NOTE",
                     help="Acknowledge one flag with a note (repeat for each flag)")
    cmd = sub.add_parser("read-partition", help="Read a recorded partition through the gate and journal the read")
    cmd.add_argument("dataset_id")
    cmd.add_argument("role", choices=("training", "holdout"))
    cmd.add_argument("--purpose", required=True)
    cmd.add_argument("-o", "--output", type=Path, help="Write the rows to this CSV file")
    cmd = sub.add_parser("freeze-exploration", help="Freeze exploration choices, which unlocks holdout reads")
    cmd.add_argument("dataset_id")
    cmd.add_argument("--choices", required=True, help="JSON object, or the path of a JSON file")
    cmd.add_argument("--frozen-by", required=True)
    cmd = sub.add_parser("record-computed", help="Run a script on journaled reads and record a computed claim")
    cmd.add_argument("claim_id")
    cmd.add_argument("--script", type=Path, required=True)
    cmd.add_argument("--input", action="append", default=[], required=True, metavar="NAME=READ_ID",
                     help="Script input name and the read id it consumes (repeatable)")
    cmd.add_argument("--definition", required=True)
    cmd.add_argument("--value-key")
    cmd.add_argument("--decimals", type=int)
    cmd.add_argument("--unit")
    cmd.add_argument("--tolerance", type=float, default=0)
    cmd = sub.add_parser("propose-source", help="Record a proposal for a saved outside source, with its checks")
    cmd.add_argument("capture", type=Path, help="Saved copy of the source")
    cmd.add_argument("--locator", required=True, help="Where the source came from")
    cmd.add_argument("--proposed-by")
    cmd = sub.add_parser("show-source-proposal", help="Show a saved-source proposal with its warnings and status")
    cmd.add_argument("proposal_id")
    cmd = sub.add_parser("approve-source", help="Approve the exact source proposal; answer every warning")
    cmd.add_argument("proposal_id")
    cmd.add_argument("--hash", required=True, help="proposal_sha256 from show-source-proposal")
    cmd.add_argument("--reviewer", required=True)
    cmd.add_argument("--ack", action="append", default=[], metavar="FLAG_ID=NOTE",
                     help="Answer one warning (repeat for each warning)")
    cmd = sub.add_parser("record-sourced", help="Record a sourced claim backed by an approved capture on disk")
    cmd.add_argument("claim_id")
    cmd.add_argument("--locator", required=True)
    cmd.add_argument("--excerpt", required=True)
    cmd.add_argument("--capture", type=Path, help="Saved copy of the source; omit for jarvis:split/DATASET_ID")
    cmd = sub.add_parser("record-judgment", help="Record a judgment claim")
    cmd.add_argument("claim_id")
    cmd.add_argument("--rationale", required=True)
    cmd.add_argument("--depends-on", action="append", default=[], metavar="CLAIM_ID")
    sub.add_parser("list-claims", help="List recorded claims with their current grades")
    cmd = sub.add_parser("regenerate-claim", help="Rerun a computed claim's pinned script on its pinned inputs")
    cmd.add_argument("claim_id")
    cmd = sub.add_parser("recompute-packet", help="Issue a packet for the second calculation of computed claims")
    cmd.add_argument("claim_ids", nargs="+", metavar="claim_id")
    cmd = sub.add_parser("submit-verifier", help="Run a verifier script for one claim of a packet")
    cmd.add_argument("packet_id")
    cmd.add_argument("claim_id")
    cmd.add_argument("script", type=Path)
    cmd.add_argument("--submitted-by", required=True)
    cmd = sub.add_parser("recompute-status", help="Show the second calculations sent for a claim and its state")
    cmd.add_argument("claim_id")
    for name, text in (("check-document", "Check a Markdown document against the claim ledger"),
                       ("build-document", "Build a document with its receipts, or refuse")):
        cmd = sub.add_parser(name, help=text)
        cmd.add_argument("document", type=Path)
        cmd.add_argument("--require", choices=("recorded", "regenerated", "recalculated", "signed"),
                         default="recalculated", help="Lowest grade a computed claim may have (default recalculated)")
        if name == "build-document":
            cmd.add_argument("-o", "--output", type=Path, required=True)


def _pairs(items, flag):
    pairs = {}
    for item in items:
        name, found, value = item.partition("=")
        if not found or not name:
            raise ValueError(f"{flag} needs NAME=VALUE, got {item!r}.")
        pairs[name] = value
    return pairs


def _refusal(error):
    subject = f" subject={error.subject}" if error.subject else ""
    print(f"refused: {error.reason}{subject} - {clean(str(error))}", file=sys.stderr)
    for item in error.findings:
        print(f"  {item['reason']} subject={item['subject']} line={item['line']}", file=sys.stderr)
    return 1


def receipt_command(args):
    """Run one claim-receipt command; return its exit code. Whatever it records is recorded
    as arriving on the command line (``by`` and ``channel`` "command_line"), whatever name
    the command carries."""
    from kit.refusals import Refused
    if os.environ.get(RECEIPT_SWITCH, "").strip().lower() not in ("1", "true"):
        print(f"{args.action} is off. Set {RECEIPT_SWITCH}=1 to turn on claim receipts.", file=sys.stderr)
        return 1
    from kit import dataset_proposals, exploration, receipts, recompute, source_approvals
    state, action = args.state, args.action
    try:
        if action == "propose-dataset":
            checks = [{"check": "unique_key", "columns": [c.strip() for c in key.split(",")]} for key in args.unique_key]
            result = dataset_proposals.propose(state, dataset_id=args.dataset_id, kind=args.kind, source=args.source,
                                               version=args.version, path=args.path, checks=checks,
                                               proposed_by=args.proposed_by)
        elif action == "show-proposal":
            result = dataset_proposals.get_proposal(state, args.proposal_id)
        elif action == "approve-proposal":
            result = dataset_proposals.approve(state, args.proposal_id, args.hash, reviewer=args.reviewer,
                                               acknowledged_flags=_pairs(args.ack, "--ack"), channel=CHANNEL)
        elif action == "propose-source":
            result = source_approvals.propose(state, path=args.capture, locator=args.locator,
                                              proposed_by=args.proposed_by)
        elif action == "show-source-proposal":
            result = source_approvals.get_proposal(state, args.proposal_id)
        elif action == "approve-source":
            result = source_approvals.approve(state, args.proposal_id, args.hash, reviewer=args.reviewer,
                                              acknowledged_flags=_pairs(args.ack, "--ack"), channel=CHANNEL)
        elif action == "read-partition":
            result = exploration.read_partition(state, args.dataset_id, args.role, purpose=args.purpose)
            rows = result.pop("rows")
            if args.output:
                with open(args.output, "w", encoding="utf-8", newline="") as stream:
                    if rows:
                        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
                        writer.writeheader()
                        writer.writerows(rows)
                result["rows_file"] = str(args.output)
        elif action == "freeze-exploration":
            text = args.choices
            choices = json.loads(Path(text).read_text(encoding="utf-8")) if Path(text).is_file() else json.loads(text)
            result = exploration.freeze(state, args.dataset_id, choices=choices,
                                        frozen_by=f"command line (name given: {args.frozen_by})", channel=CHANNEL)
        elif action == "record-computed":
            inputs = {name: {"read_id": read} for name, read in _pairs(args.input, "--input").items()}
            result = receipts.record_computed(state, args.claim_id, script=args.script, inputs=inputs,
                                              definition=args.definition, value_key=args.value_key,
                                              decimals=args.decimals, unit=args.unit, tolerance=args.tolerance,
                                              channel=CHANNEL)
        elif action == "record-sourced":
            result = receipts.record_sourced(state, args.claim_id, locator=args.locator, excerpt=args.excerpt,
                                             capture=args.capture)
        elif action == "record-judgment":
            result = receipts.record_judgment(state, args.claim_id, rationale=args.rationale,
                                              depends_on=args.depends_on)
        elif action == "list-claims":
            result = {"claims": [receipts.standing(state, c["claim_id"]) for c in receipts.claims(state)]}
        elif action == "regenerate-claim":
            result = receipts.regenerate(state, args.claim_id)
        elif action == "recompute-packet":
            result = recompute.packet(state, args.claim_ids)
        elif action == "submit-verifier":
            result = recompute.submit(state, args.packet_id, args.claim_id, args.script,
                                      submitted_by=args.submitted_by, channel=CHANNEL)
        elif action == "recompute-status":
            result = recompute.status(state, args.claim_id)
        else:
            source = args.document.read_text(encoding="utf-8")
            if action == "check-document":
                checked = receipts.check_document(state, source, require=args.require)
                found = checked["findings"]
                if found:
                    print(f"{len(found)} finding(s):", file=sys.stderr)
                    for item in found:
                        print(f"  {item['reason']} subject={item['subject']} line={item['line']}", file=sys.stderr)
                    return 1
                result = {"findings": [], "standing": checked["standing"]}
            else:
                built = receipts.build_document(state, source, require=args.require)
                args.output.write_text(built["markdown"], encoding="utf-8", newline="\n")
                result = {"output_file": str(args.output), "claims": built["claims"], "standing": built["standing"],
                          "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
                          "output_sha256": hashlib.sha256(built["markdown"].encode("utf-8")).hexdigest()}
    except Refused as error:
        return _refusal(error)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def legacy_order(sid, desk):
    path = ROOT / "research/question-framing"
    if not path.is_dir():
        raise ValueError("Legacy session import requires the original Jarvis checkout.")
    import re
    if not re.fullmatch("[0-9a-f]{12}", sid):
        raise ValueError("Invalid framing session ID.")
    sys.path.insert(0, str(path))
    from workflow import Store, Workflow
    artifact = Workflow(Store(path / "var/sessions")).handoff(sid)
    b = artifact["brief"]
    return {"question": b["restated_question"], "approved": artifact, "brief_sha256": artifact["approval"]["brief_sha256"],
            "proposed_method": "Select an analysis method matching the exact approved metrics, window and benchmark.",
            "required_inputs": b["instruments"], "checks": [m["definition"] for m in b["metrics"]],
            "risk": desk["risk"], "deliverable": b["desired_output"], "approval_evidence": "legacy_planning_only",
            "data_decisions": ["Researcher must map and approve a compatible executable analysis method."]}


def markdown(value, depth=0):
    if isinstance(value, dict):
        lines = []
        for key, field in value.items():
            name = key.replace("_", " ").capitalize()
            if isinstance(field, (dict, list)):
                lines.extend(["", "#" * min(depth + 2, 6) + " " + name, "", markdown(field, depth+1)])
            else:
                lines.append(f"- **{name}** · {field}")
        return "\n".join(lines)
    if isinstance(value, list):
        return "\n".join(markdown(item, depth) if isinstance(item, dict) else "- " + str(item) for item in value)
    return str(value)


def inspect_run(args, db):
    if args.action == "trial-results":
        rows = db.db.execute("SELECT id FROM runs WHERE action IN (?, ?) ORDER BY created, id", tuple(TRIALS))
        attempts = []
        for row in rows:
            run = db.get(row["id"])
            inputs = run["input"]
            arguments = inputs["arguments"]
            events = list(db.entries(run["id"]))
            reviews = [e["details"] for e in events if e["kind"] == "human_review"]
            verdict = next((e["details"]["verdict"] for e in events if e["kind"] == "eval"), None)
            task = inputs.get("case", {})
            attempts.append({"run_id": run["id"], "created": run["created"], "case": run["factory"],
                             "case_id": task.get("case"), "case_sha256": task.get("case_sha256"),
                             "prompt_sha256": task.get("prompt_sha256", task.get("case_sha256")),
                             "lesson_id": task.get("lesson", {}).get("lesson_id"),
                             "harness": arguments["harness"], "model": arguments.get("model"),
                             "verdict": verdict, "human_review": reviews[-1] if reviews else None,
                             "trace": run["telemetry"]["status"], "url": run["telemetry"].get("url")})
        print(json.dumps(attempts, ensure_ascii=False, indent=2))
        return 0
    if args.action == "journal":
        for item in db.entries(args.run):
            print(encode(item))
        return 0
    if args.action == "resolve":
        issue = db.db.execute("SELECT * FROM events WHERE seq=? AND kind='issue'", (args.issue,)).fetchone()
        checked = db.get(args.verified_by_run)
        if not issue or checked["status"] != "ok":
            raise ValueError("Reference the issue and a successful verification run.")
        original = db.get(issue["run_id"])
        if json.loads(issue["details"]).get("stage") == "trace":
            if checked["telemetry"]["status"] != "verified":
                raise ValueError("Verify trace delivery before resolving a telemetry issue.")
        elif checked["id"] == original["id"] or checked["parent"] != original["parent"]:
            raise ValueError("Use a separate corrected run with the same upstream handoff.")
        if (original["factory"], original["action"]) != (checked["factory"], checked["action"]):
            raise ValueError("Correction evidence must come from the same factory operation.")
        if not args.correction.strip() or not args.reviewer.strip():
            raise ValueError("Provide the correction and reviewer.")
        db.event(original["id"], "resolution", {"issue":args.issue, "verification_run":checked["id"],
                 "correction":args.correction, "reviewer":args.reviewer})
        return 0
    stored = db.get(args.run)
    checks, fingerprint = evidence(db, stored)
    if args.action == "draft-lesson":
        lesson = lessons.draft(db, stored, args.review, fingerprint, args.instruction, args.criterion)
        print(json.dumps(lesson, ensure_ascii=False, indent=2))
        return 0
    if args.action == "issue":
        details = {k:getattr(args,k) for k in ("detector","expected","observed","affected")}
        if not all(v.strip() for v in details.values()):
            raise ValueError("Complete the issue evidence.")
        print(db.event(args.run,"issue", {**details,"stage":stored["action"],"status":"open"}))
        return 0
    if args.action == "review":
        if not checks or args.hash != fingerprint or not args.note.strip() or not args.reviewer.strip():
            raise ValueError("Review the current evidence hash and supply a reviewer and note.")
        db.event(args.run, "human_review", {"hash":fingerprint, "decision":args.decision,
                 "reviewer":args.reviewer, "note":args.note})
        return 0
    if args.action == "verify-trace":
        try:
            verified = readback(stored, checks, args.state / "npm-cache")
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            db.event(args.run, "trace_readback", {"status": "error", "message": str(exc)})
            raise
        new_status = "verified" if verified else "submitted_unverified"
        stored["telemetry"]["status"] = new_status
        with db.db:
            db.db.execute("UPDATE runs SET telemetry=? WHERE id=?", (encode(stored["telemetry"]), args.run))
        db.event(args.run, "trace_readback", {"status":new_status})
        print(encode({"run_id":args.run, "factory":stored["factory"], "status":new_status, "url":stored["telemetry"]["url"]}))
        return 0 if verified else 1
    raise ValueError("Unknown inspection command.")


def main(argv=None):
    args = parser().parse_args(argv)
    db = None
    try:
        if args.action in RECEIPT_ACTIONS:
            return receipt_command(args)
        if args.action in ("list-topics", "create-topic", "list-profiles", "get-profile", "create-profile", "revise-profile"):
            if args.action == "list-topics":
                result = profiles.list_topics(args.state)
            elif args.action == "create-topic":
                result = profiles.create_topic(args.state, **read(args.definition))
            elif args.action == "list-profiles":
                result = {"profiles": profiles.list_profiles(args.state, args.topic)}
            elif args.action == "get-profile":
                result = profiles.get_profile(args.state, args.profile, args.revision)
            elif args.action == "create-profile":
                request = read(args.request)
                topic = args.topic or profiles.select_default_topic(args.state, request)
                result = profiles.create_profile(args.state, topic, request, args.operation_id,
                                                 distinct_from=getattr(args, "distinct_from", None))
                related = profiles.related_candidates(args.state, result)
                if related:
                    result = {**result, "related_candidates": related}
            else:
                result = profiles.revise_profile(args.state, args.profile, read(args.changes), args.expected_revision, args.operation_id)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.action == "list-datasets":
            print(json.dumps(operate(**vars(args)), indent=2))
            return 0
        path = args.env_file or ROOT / ".env"
        needs_env = args.env_file or args.action == "verify-trace" or (
            args.action in FACTORY and (args.trace != "off" or getattr(args, "live", False)
            or (args.action == "discovery" and not args.fixture)))
        if needs_env and (args.env_file or path.is_file()):
            from dotenv import load_dotenv
            if not path.is_file():
                raise ValueError("Environment file unavailable.")
            load_dotenv(path, override=False, interpolate=False)
        if args.action in FACTORY or args.action in ("split-dataset", "freeze-training", "approval-request", "show"):
            if args.profile and Path(args.profile).is_file():
                args.profile = Path(args.profile)
            if getattr(args, "legacy_session", None):
                args.legacy_order = legacy_order
            result = operate(**vars(args))
            if args.action == "approval-request":
                write_json_result(result, args.output)
            elif args.action == "show" and args.markdown:
                print(markdown(result))
            else:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            return int(args.action in FACTORY and result["status"] != "ok")
        db = Journal(args.state)
        if args.action == "trial-prompt":
            lesson = lessons.get_lesson(db, args.lesson) if args.lesson is not None else None
            if lesson and not lesson["approval"]:
                raise ValueError("A person must approve the draft before it can be used in a trial.")
            task = trials.case_prompt(args.factory, args.case, lesson)
            print(db.save_prompt(args.factory, task))
            return 0
        if args.action in ("show-lesson", "approve-lesson", "adopt-lesson"):
            result = lessons.get_lesson(db, args.lesson_id) if args.action == "show-lesson" else lessons.decide(db, args)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        return inspect_run(args, db)
    except (ImportError, OSError, ValueError, KeyError, TypeError, csv.Error, subprocess.TimeoutExpired, sqlite3.Error) as exc:
        print(clean(str(exc)), file=sys.stderr)
        return 1
    finally:
        if db:
            db.db.close()


if __name__ == "__main__":
    raise SystemExit(main())
