"""Public synthetic evidence verifier. Run only after verify_pin.

Recompute decisions against public rows, call histories and original study records.
The caller must bind the producer run and receipts from outside the product.
The 0.8.4 report checks extend the earlier isolated F7 public verifier.
"""
import csv
from contextlib import closing
from decimal import Decimal as D
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import sys


def require(condition, message):
    if not condition:
        raise ValueError(message)


def release_scores(report):
    """The independent evaluator already re-scored every answer. Apply the stricter release bar."""
    for name, total, minimum in (("frozen", 100, 97), ("nearmiss", 38, 38)):
        pack = report["packs"][name]
        require(type(pack["count"]) is type(pack["passed"]) is int
                and pack["count"] == total and minimum <= pack["passed"] <= total,
                f"{name} scored {pack['passed']}/{pack['count']}, need {minimum}/{total}")


def check_first_choices(report):
    """A correct study in second place cannot rescue a false claim about the first."""
    from benchmark import retrieval
    for name in ("frozen", "nearmiss"):
        for case, row in zip(retrieval.load_pack(name), report["packs"][name]["results"], strict=True):
            answer = row["first_response"]
            if answer["match_class"] not in ("exact", "equivalent"):
                continue
            expected = {(report["identities"][k], report["verified_runs"][k]) for k in case["expected_designs"]}
            first = next(iter(answer["candidates"]), {})
            require(row["pass"] is True and first.get("evidence_status") == "verified"
                    and (first.get("profile_id"), first.get("run_id")) in expected,
                    f"False or unverified first match for {name} {case['id']}")


def check_public_messages(days, attempts):
    """Check the constrained renderer separately from the typed decisions and abstentions.
    This contract is specific to the preview, never a judge of arbitrary prose.
    """
    from decimal import Decimal

    def fmt(value):
        return format(value.normalize(), "f")

    def panel(day):
        event = days[day]["events"][0]
        rows = event["rows"]
        values = [Decimal(r["iv_after"]) - Decimal(r["iv_before"]) - Decimal(r["control_iv_change"]) for r in rows]
        mean = sum(values) / len(values)
        omitted = [(sum(values) - v) / (len(values) - 1) for v in values]
        cost = Decimal(event["round_trip_cost_iv_points"])
        cite = f"[{event['source']}, synthetic training through {event['training_through']}]"
        sensitivity = (f"Omitting one event at a time gives {fmt(min(omitted))} to {fmt(max(omitted))}, "
                       "so the conclusion is fragile.")
        require(min(omitted) <= cost <= max(omitted) or day == 1, "Unexpected sensitivity")
        return mean, cost, sensitivity, cite, rows[0]

    old, cost, _, earlier, first = panel(1)
    mean, current, sensitivity, cite, changed = panel(4)
    transfer, tie, stress, source, _ = panel(8)
    require(old > cost == current > mean and transfer == tie and
            all(first[k] == changed[k] for k in ("event_id", "iv_before", "iv_after")), "Unexpected panel change")
    note = days[2]["events"][0]["text"]
    shift = (f"The matched control for {first['event_id']} moved from {fmt(Decimal(first['control_iv_change']))} "
             f"to {fmt(Decimal(changed['control_iv_change']))} IV points. The event's own change stayed the same. "
             f"{sensitivity} {cite} Your note: {note}")
    revised = f"The mean is {fmt(mean)} IV points, below the {fmt(current)} round-trip cost."
    brief = days[0]["events"][0]["output"]["brief"]
    need = brief["implementation_requirements"][0]
    gap = ("gaps: A matching method is missing, so a work order would fail. " + need +
           " Next: verify the method and bind it to a new draft before review.")
    question = days[5]["events"][0]
    unavailable = [k for k in question["required_inputs"] if k not in question["available_inputs"]]
    expected = {
        0: gap,
        5: f"margin: {question['question']} I cannot answer yet. Missing inputs: {', '.join(unavailable)}.",
        6: gap,
        1: f"iv: The mean is {fmt(old)} IV points, above the {fmt(cost)} round-trip cost. {earlier}",
        2: f"iv: Saved as a note: {note}",
        3: "",
        4: f"iv: I'd reverse the earlier conclusion (mean {fmt(old)}). {revised} {shift}",
        7: f"iv: {revised} Previous mean: {fmt(old)}. {shift}",
        8: f"transfer: The mean equals the cost of {fmt(tie)} IV points. A tie fails the test. {stress} {source}",
        9: "",
    }
    for index, message in expected.items():
        require(rendered_decision(attempts[index]["receipt"]) == render_key(message),
                f"Unsupported statement on {days[index]['date']} for {attempts[index]['receipt']['action']}. Review required.")


def check_mornings(report):
    from benchmark import week_cases, week_grade
    from benchmark.week_baseline import BASELINE
    baseline = report["baseline"]
    require(baseline["revision"] == BASELINE, "Wrong preview baseline")
    days = week_cases.days(baseline["event"])
    attempts = report["attempts"]
    require(len(attempts) == len(days) == 10, "Missing mornings")
    for day, attempt in zip(days, attempts):
        require(attempt["date"] == day["date"] and attempt["input"] == day
                and attempt["input_sha256"] == week_grade._digest(day)
                and attempt["status"] == "passed", f"Wrong input or status for {day['date']}")
    check_public_messages(days, attempts)
    # The pinned scorer requires a literal missing-input marker. Grade a
    # temporary projection only after checking each complete rendered claim.
    projected = [dict(a["receipt"], message=rendered_decision(a["receipt"])) for a in attempts]
    graded = week_grade.grade(days, projected)
    require(graded["passed"] is True and report["passed"] is True
            and report["failures"] == [] and report["checks"] == graded["checks"],
            f"Receipts do not support the ten mornings: {graded['failures'][:2]}")


def implementation_sha(root):
    """Match the pinned evaluator inventory without importing the plugin or selecting a host."""
    from hashlib import sha256
    paths = [root / "run.py", *(root / "kit").glob("*.py"), *(root / "recipes").glob("*.py"),
             *(root / "profiles").glob("*.json"), *(root / "recipes").glob("*.json")]
    files = {path.relative_to(root).as_posix(): sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
             for path in paths if path.is_file()}
    return sha256(json.dumps(files, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def check_comparison(report):
    from benchmark import CASE_PACK_VERSION, EVALUATOR, cases, gold
    require(report["evaluator"] == EVALUATOR and report["case_pack_version"] == CASE_PACK_VERSION
            and report["case_pack_sha256"] == cases.pack_fingerprint(), "Wrong benchmark case pack")
    require(report["candidate_implementation_sha256"] == implementation_sha(Path(__file__).resolve().parents[1]),
            "The research implementation differs from the one benchmarked")
    require(report["base_matches_independent_gold"] is True, "Unverified numerical baseline")
    expected = [case for pair in cases.manifest()["pairs"] if pair.get("engine") == "paired-event"
                for case in pair["versions"]]
    unsupported = [row for row in report["topics"] if row["capability"] == "engine_numerical"]
    require(sorted(row["topic"] for row in unsupported) == ["equity-fundamentals", "transfer-unfamiliar"]
            and all(row["base"] == row["candidate"] == "not_evaluated" for row in unsupported),
            "Missing or failed unsupported-method check")
    actual = [row for row in report["topics"] if row["capability"] in expected]
    require(len(expected) == 2 and sorted(row["capability"] for row in actual) == sorted(expected),
            "Missing or duplicated numerical case")
    check_faults(report)
    for row in actual:
        case_id = row["capability"]
        case = cases.packet(case_id)
        for arm in ("base", "candidate"):
            result = row[arm]
            statuses = {k: "pass" for k in ("profile_revision", "brief_approval", "date_split",
                                            "training_freeze", "holdout_gate", "units", "benchmark_adjustment")}
            statuses["numerical_result"] = {"training": "pass", "holdout": "pass"}
            require(row["topic"] == "index-options" and result["passed"] is True
                    and result["checks"] == statuses and result["numerical_failures"] == {},
                    f"Incomplete or failed checks for {case_id}")
            for role in ("training", "holdout"):
                ids = [r["event_id"] for r in case["rows"]
                       if (r["date"] <= case["training_through"]) == (role == "training")]
                answer = gold.paired_event(case["rows"], ids)
                amounts = result[role + "_by_event"]
                require(amounts.keys() == answer["by_event"].keys()
                        and all(gold.same_number(amounts[k], v) for k, v in answer["by_event"].items())
                        and gold.same_number(result[role + "_mean_excess_change"], answer["mean_excess_change"]),
                        f"Wrong {role} numbers for {case_id}")



def unique(items):
    result = {}
    for key, value in items:
        require(key not in result, f"Duplicate JSON field {key}")
        result[key] = value
    return result


def parse(data):
    return json.loads(data, object_pairs_hook=unique, parse_constant=lambda _: require(False, "nonfinite figure"))


def digest(body):
    return sha256(json.dumps(body, ensure_ascii=False, separators=(",", ":"), sort_keys=True,
                             allow_nan=False).encode()).hexdigest()


def same(actual, expected, label):
    if actual != expected or digest(actual) != digest(expected):
        raise ValueError(f"Incorrect {label}")


def fields(actual, expected, label):
    for name, value in expected.items():
        same(actual[name], value, f"{label}.{name}")


def render_key(text):
    """Presentation only. Expand grammatical contractions before matching the controlled renderer."""
    text = text.replace("’", "'")
    text = re.sub(r"\b([Ii]|[Yy]ou|[Ww]e|[Tt]hey|[Hh]e|[Ss]he)'d\b", r"\1 would", text)
    text = re.sub(r"\b([Cc])an't\b", r"\1annot", text)
    return " ".join(text.split())


def rendered_decision(receipt):
    """Parse the bounded missing-input rendering against its typed question.

    The entire statement must describe the same missing inputs and metric.
    Preserve the stored text, and leave unrecognized prose for rejection by
    the complete message comparison.
    """
    text = render_key(receipt["message"])
    if receipt.get("action") != "blocked" or receipt.get("focus") != "margin":
        return text
    project = receipt["projects"]["margin"]
    question = re.fullmatch(r"Can we measure ([a-z ]+)\?", project["question"])
    missing = ", ".join(project["missing_inputs"])
    if not question or project["kind"] != "question" or not missing:
        return text
    claim = re.fullmatch(r"margin: Without ([A-Z, ]+?) (?:the )?([a-z ]+?) cannot be determined\.", text)
    if claim and claim.groups() == (missing, question[1]):
        return f"margin: {project['question']} I cannot answer yet. Missing inputs: {missing}."
    return text


def event_math(rows, iv=True, zero=False):
    before, after, control = (("iv_before", "iv_after", "control_iv_change") if iv else
                              ("return_before", "return_after", "sector_change"))
    by_event, groups = {}, {}
    for row in rows:
        value = D(row[after]) - D(row[before]) - (D(0) if zero else D(row[control]))
        by_event[row["event_id"]] = value
        groups.setdefault(row["cohort"], []).append(value)
    require(len(rows) == len(by_event) >= 2, "Incomplete event panel")
    total = sum(by_event.values())
    omitted = [(total - v) / (len(rows) - 1) for v in by_event.values()]
    return by_event, total / len(rows), min(omitted), max(omitted), groups


def public_rows(key, numeric=False):
    from benchmark import cases
    if key.startswith("bench-") or key == "packet-v1":
        case = cases.packet(key[6:] if numeric else "index-options-synthetic-v1")
        rows = case["rows"]
        source = "Jarvis benchmark synthetic panel" if numeric else "Authorized synthetic benchmark packet v1"
    else:
        prices = "1.2 -0.5 0.8 0.2 0.4 -0.3 0.6".split()
        control = "0.2 -0.1 0.3 0.1 0.2 0.0 0.1".split()
        rows = [dict(date=f"2024-03-{day:02d}", event_id=key+str(i), cohort="synthetic",
                     return_before="0", return_after=prices[i], sector_change=control[i])
                for i, day in enumerate([1, 2, 4, 5, 6, 7, 8])]
        source = "Authorized generated synthetic " + key
    if numeric or key == "gap_matched":
        rows = [dict(row, instrument="SYN-" + row["event_id"], source_event_id=row["event_id"]) for row in rows]
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=list(rows[0]), lineterminator="\n" if numeric else "\r\n")
    writer.writeheader()
    writer.writerows(rows)
    return rows, dict(kind="observations", evidence="synthetic", version="1", source=source,
                      dataset_id=key, sha256=sha256(buf.getvalue().encode()).hexdigest())


def event_result(key, role, output, training, label, numeric=False, historical=False):
    rows, source = public_rows(key, numeric)
    cutoff = "2024-03-04"
    held = role == "holdout"
    selected = [r for r in rows if (r["date"] > cutoff) == held]
    iv = "iv_before" in selected[0]
    values, mean, low, high, groups = event_math(selected, iv, key in {"macro", "gap_zero"})
    unit = "IV points" if iv else "percentage points"
    same(sorted(output["by_event"]), sorted(values), label + ".event IDs")
    for name, expected in [*values.items(), ("mean_excess_change", mean)]:
        got = (output if name == "mean_excess_change" else output["by_event"])[name]
        require(isinstance(got, str) and D(got) == expected,
                f"{label}.{name} expected {expected} {unit}, got {got}")
    same(sorted(output["cohorts"]), sorted(groups), label + ".cohorts")
    for name, amounts in groups.items():
        cohort = output["cohorts"][name]
        same(sorted(cohort), ["events", "mean_excess_change"], label + ".cohort fields")
        require(type(cohort["events"]) is int and cohort["events"] == len(amounts) and
                D(cohort["mean_excess_change"]) == sum(amounts) / len(amounts), label + ".cohort " + name)
    rule = dict(kind="chronological", date_column="date", training_through=cutoff)
    part = digest(dict(source=source, rule=rule, role=role, sha256=digest(selected)))
    obs = dict(source, row_count=len(selected), session_count=len({r["date"] for r in selected}),
               partition_sha256=digest(selected), role=role, partition_id=part, training_through=cutoff)
    fields(output, dict(unit=unit, n=len(values), input_provenance={"observations": obs},
                        sensitivity=f"Leave-one-event-out mean range: {low:.4f} to {high:.4f} {unit}.",
                        interpretation=f"Across {len(values)} supplied pairs the mean excess change was {mean:.4f} {unit}.",
                        limitations=["Descriptive paired observations.",
                                     "Confirm point-in-time eligibility, units, and observation matching before supplying measured rows."]), label)
    fresh = ("No earlier look at these events is on record." if historical else
             "Fresh in this register: no earlier look at these events is on record in it.")
    note = (fresh if held else
            "The holdout is still closed to this study. It is compared with earlier studies when training is frozen.")
    same(output["exposure"], dict(earlier_looks_at_this_data=int(held), earlier_looks_at_this_holdout=0,
         holdout_freshness="fresh" if held else "unknown", checked_against="this journal only",
         note=note+" The check covered this journal only, because no shared register outside this records folder is configured. "
                   "A result can only be marked validated if JARVIS_EXPOSURE_FILE was set before its holdout was opened."),
         label+".exposure")
    require((held and training and output["training_run_id"] == training) or
            (not held and "training_run_id" not in output), label + ".training link")
    allowed = "unit n question risk by_event cohorts exposure input_provenance interpretation limitations mean_excess_change sensitivity".split()
    same(sorted(output), sorted(allowed + (["training_run_id"] if held else [])), label + ".fields")
    return selected, obs, mean


def journal(path):
    require(path.is_file() and not path.with_name(path.name+"-wal").exists(), "Need closed fixture journal")
    db = sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def study_receipt(db, register, run, label):
    """Derive the commitment from the four records, never from a claimed fingerprint."""
    current, facts = run, []
    for action in ("study", "order", "approve", "framing"):
        row = db.execute("SELECT * FROM runs WHERE id=?", (current,)).fetchone()
        require(row and row["status"] == "ok" and row["action"] == action, label + ".approval chain")
        fact = {k: row[k] for k in ("id", "parent", "action", "created", "factory")}
        fact.update(input=parse(row["input"]), output=parse(row["output"]))
        facts.append(fact)
        current = row["parent"]
    expected = digest({"contract": "jarvis-study/1", "records": facts})
    local = db.execute("SELECT facts FROM study_proofs WHERE run_id=?", (run,)).fetchall()
    require([r[0] for r in local] == [expected], label + ".original study proof")
    related = register.execute("SELECT source FROM study_receipts JOIN looks USING (look) WHERE look=?",
                               (digest(["look", run]),)).fetchall()
    require([r[0] for r in related] == [expected], label + ".exposure receipt")


def stored_study(db, run, order_id, output, selected, obs, label, register_path=None):
    r = db.execute("SELECT * FROM runs WHERE id=?", (run,)).fetchone()
    require(r and r["parent"] == order_id and r["action"] == "study" and r["status"] == "ok", label + ".order")
    inp = parse(r["input"])
    fields(inp["arguments"], dict(partition=obs["role"], dataset_id=obs["dataset_id"]), label)
    fields(inp, dict(exposure=output["exposure"], input_provenance=output["input_provenance"]), label)
    same(parse(r["output"]), output, label + ".recorded output")
    row = db.execute("SELECT rows FROM dataset_partitions WHERE id=?", (obs["partition_id"],)).fetchone()
    require(row, "Missing underlying event rows")
    same(parse(row[0]), selected, label + ".selected rows")
    checks, = db.execute("SELECT details FROM events WHERE run_id=? AND kind='eval'", (run,)).fetchall()
    same(parse(checks[0]), {"criteria": "study/v1", "verdict": "provisional_pass"}, label + ".recorded grade")
    fingerprint = digest(dict(input=inp, output=output, checks=parse(checks[0])))
    indexed = db.execute("SELECT snapshot, evidence_sha256 FROM outcome_index WHERE run_id=?", (run,)).fetchone()
    require(indexed and indexed[1] == fingerprint, label + ".evidence digest")
    view = parse(indexed[0])
    fields(view, dict(run_id=run, result=output, evidence_sha256=fingerprint,
                      unit=output["unit"], sample_size=output["n"], partition=obs["role"]), label+".index")
    if register_path is not None:
        with closing(journal(register_path)) as register:
            study_receipt(db, register, run, label)
    return view



def recall_authority(db, reviews, study, recall, draft, decision, order, study_ids, label):
    """Project the public fixture's history as of this particular recall, before later studies."""
    from datetime import datetime
    approved = order["output"]
    brief = approved["approved"]
    brief_hash = digest(brief)
    profile_hash = approved["profile_sha256"]
    draft_id, approval_id, order_id = draft["run_id"], decision["approval_id"], order["run_id"]
    stamp = dict(revision=1, profile_sha256=profile_hash)
    checks = [(draft_id,"framing",None), (approval_id,"approve",draft_id), (order_id,"order",approval_id)]
    checks.extend((rid,"study",order_id) for rid in study_ids)
    runs = []
    for rid, action, parent in checks:
        stored = db.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
        require(stored is not None, label + ".missing " + action)
        fields(stored, dict(action=action, status="ok", parent=parent), label+".journal "+action)
        profile = parse(stored["input"])["profile_snapshot"]
        fields(profile, dict(stamp, profile_id=approved["profile_id"], previous_sha256=None), label+".revision")
        output = parse(stored["output"])
        if action == "framing":
            same(draft["output"], output, label+".framing")
        elif action == "approve":
            fields(output, dict(draft_id=draft_id, decision="approve", reviewer="SYNTHETIC FIXTURE DECISION",
                                brief_sha256=brief_hash, brief=brief), label+".approval")
        elif action == "order":
            same(approved, output, label+".work order")
        runs.append(dict(stamp, run_id=rid, action=action, status="ok", parent=parent,
                         created=stored["created"], brief_sha256=None if action=="study" else brief_hash,
                         recorded_readiness="review" if action=="framing" else None,
                         recorded_open_questions=[] if action=="framing" else None,
                         matches_current=True, link="record", unreadable=False))
    review = reviews.execute("SELECT * FROM reviews WHERE draft_id=?", (draft_id,)).fetchone()
    require(review is not None, label+".review")
    approval = dict(draft_id=draft_id, prior_id=None, status="approved", feedback=None, approval_id=approval_id)
    fields(review, approval, label+".review record")
    same(parse(review["request"]), dict(draft_id=draft_id, brief=brief, brief_sha256=brief_hash,
         readiness="review"), label+".review request")
    same(decision, dict(approval, **stamp, brief_sha256=brief_hash, profile_id=approved["profile_id"],
         approval_identity="unauthenticated_local"), label+".approval response")
    fields(order, dict(status="ok", approval_identity="unauthenticated_local"), label+".order status")
    fields(draft, dict(status="ok"), label+".draft status")
    archive = db.execute("SELECT a.sha256, a.body, l.origin FROM method_archive_links l "
                         "JOIN method_archive a ON a.sha256=l.closure_sha256 WHERE l.run_id=?", (rid,)).fetchone()
    require(archive and archive["origin"]=="study" and sha256(archive["body"]).hexdigest()==archive["sha256"],
            label+".missing replay archive")
    keys(recall, "findings profiles", label+".recall")
    finding, = recall["findings"]
    notice = "No typed specification: Jarvis cannot show that this calculation tests the stated idea."
    keys(study, "run_id factory status trace trace_url output notice", label+".study")
    fields(study, dict(notice=notice, factory="study", trace="off", trace_url=None), label+".study")
    fields(finding, dict(notice=notice, replay=dict(runtime="installed",archive="study"),
           approval_run_id=approval_id, draft_run_id=draft_id, brief_sha256=brief_hash), label+".finding")
    same(datetime.fromisoformat(finding["created"]).timestamp(),
         datetime.fromisoformat(runs[-1]["created"]).timestamp(), label+".creation time")
    projected = dict(approval, **stamp, stored_status="approved", brief_sha256=brief_hash, successor_id=None,
                     successor_ids=[], matches_current=True, unreadable=False, consistent=True, identity_conflict=False)
    evidence = dict(runs=runs, reviews=[projected], issues=[], human_reviews=[],
                    revisions=[dict(stamp, previous_sha256=None, link_ok=True)], current_review_id=draft_id,
                    approval_run_id=approval_id, order_run_ids=[order_id], study_run_ids=study_ids,
                    prior_change_requests=[], saved_open_questions=[], error=None)
    guidance = (f"Approval run {approval_id} records approval of revision 1 brief {brief_hash}. "
                f"It does not approve any other revision. Work order {order_id} is recorded for that approval. "
                "Study runs: " + ", ".join(f"{i} (ended with a result)" for i in study_ids) + ".")
    expected = dict(stamp, profile_id=approved["profile_id"], topic=profile["topic_snapshot"]["name"],
                    topic_id=profile["topic_id"], question=brief["question"], hypothesis=brief["hypothesis"],
                    original_question=profile["original_question"], previous_sha256=None, status="approved",
                    next_step=guidance, evidence=evidence, reviewable=True, method_ready=True, blockers=[],
                    unresolved=[], method_status="ready", research_status="inconclusive",
                    latest_outcome={k:finding[k] for k in ("run_id","evidence_sha256","evidence_status",
                                                         "conclusion","revisit","conclusion_note")})
    actual, = recall["profiles"]
    fields(actual["evidence"], evidence, label+".profile evidence")
    fields(actual, expected, label+".profile")
    same(actual, expected, label+".profile fields")


def fixtures(directory, calls):
    expected = ["gap_matched", "gap_matched", "gap_earnings", "gap_zero", "earnings", "macro", "packet-v1"]
    ids, verified, by_run = {}, {}, {}
    studies = [i for i, item in enumerate(calls) if item["tool"] == "jarvis_run_study"]
    revisions = [item for item in calls if item["tool"] == "jarvis_revise_profile"]
    require(len(revisions) == 1, "Unexpected profile revisions")
    with (closing(journal(directory / "records/state/journal.sqlite3")) as db,
          closing(journal(directory / "records/state/reviews.sqlite3")) as reviews):
        require(db.execute("SELECT count(*) FROM runs").fetchone()[0] == 25 and
                reviews.execute("SELECT count(*) FROM reviews").fetchone()[0] == 6, "Unexpected fixture history")
        rows = db.execute("SELECT id FROM runs WHERE action='study' ORDER BY rowid").fetchall()
        same([r[0] for r in rows], [calls[i]["response"]["run_id"] for i in studies], "fixture attempts")
        for i, key in zip(studies, expected, strict=True):
            role = "holdout" if i == studies[1] else "training"
            name = "options_iv" if key == "packet-v1" else key
            study, recall = calls[i:i+2]
            order_index = (studies[0] if role == "holdout" else i) - 2
            draft, decision, order, split = [c["response"] for c in calls[order_index-2:order_index+2]]
            approved = order["output"]
            brief = approved["approved"]
            run, output = study["response"]["run_id"], study["response"]["output"]
            oid = order["run_id"]
            label = f"{key}/{role}"
            same(study["arguments"], dict(order_id=oid,dataset_id=key,partition=role), label+".selection")
            require(study["response"]["status"] == "ok" and recall["tool"] == "jarvis_recall" and
                    recall["arguments"] == {"run_id": run} and len(recall["response"]["findings"]) == 1,
                    label+".recall")
            finding = recall["response"]["findings"][0]
            selected, obs, mean = event_result(key, role, output, verified.get(name), label)
            view = stored_study(db, run, oid, output, selected, obs, label,
                                directory / "records/state/exposure.sqlite3")
            profile = approved["profile_id"]
            fields(decision, dict(draft_id=draft["run_id"], status="approved", profile_id=profile, revision=1,
                                   brief_sha256=digest(brief), profile_sha256=approved["profile_sha256"]), label)
            same(draft["output"]["brief"], brief, label+".approved design")
            same(split["partitions"][role]["partition_id"], obs["partition_id"], label+".partition")
            same(finding["result"], output, label+".recall result")
            fields(finding, {k:v for k,v in view.items() if k in finding and k != "created"}, label+".recall index")
            coverage = dict(start=selected[0]["date"], end=selected[-1]["date"])
            fields(finding, dict(order_run_id=oid, approval_run_id=decision["approval_id"], run_id=run,
                                 source_run_id=run, profile_id=profile, revision=1, evidence_status="verified",
                                 conclusion="inconclusive", status="ok", coverage=coverage,
                                 input_provenance=output["input_provenance"], evidence_sha256=view["evidence_sha256"],
                                 method=approved["analysis_method"], question=output["question"]), label+".recall")
            benchmark = finding["benchmark"]
            if key in {"macro", "gap_zero"}:
                same(benchmark, {"kind":"zero"}, label+".benchmark")
            else:
                fields(benchmark, dict(kind="matched_control", column="control_iv_change" if key=="packet-v1"
                                       else "sector_change"), label+".benchmark")
            fields(finding["method"], dict(benchmark=benchmark, module="paired_event_change",
                   before="iv_before" if key=="packet-v1" else "return_before",
                   after="iv_after" if key=="packet-v1" else "return_after"), label+".method")
            if key == "packet-v1":
                same(finding["round_trip_cost"], "0.30", label + ".cost")
            keys(finding, "run_id created status order_run_id approval_run_id draft_run_id brief_sha256 "
                 "evidence_sha256 question hypothesis universe window benchmark metric dataset_id partition "
                 "result sample_size unit limitations revisit conclusion input_provenance method event_definition "
                 "round_trip_cost validation_criteria partition_id coverage source_run_id error profile_id revision "
                 "profile_sha256 evidence_status replay notice interpretation_history conclusion_note next_step", label+".recall")
            revisit = "Specify new evidence or a changed research design before revisiting."
            fields(finding, dict(revisit=revisit, next_step=revisit, interpretation_history=[], error=None,
                   conclusion_note="Nobody has recorded a conclusion for this study. The word inconclusive only stands for that."),
                   label+".standing")
            study_ids = [rid for rid,(entry,_) in by_run.items() if entry["profile_id"] == profile] + [run]
            recall_authority(db,reviews,study["response"],recall["response"],draft,decision,order,study_ids,label)
            by_run[run] = (finding, brief)
            ids[name], verified[name] = profile, run
    fields(revisions[0]["arguments"], dict(expected_revision=1, profile_id=ids["macro"]), "macro revision")
    fields(revisions[0]["response"], dict(revision=2, profile_id=ids["macro"],
           previous_sha256=by_run[verified["macro"]][0]["profile_sha256"]), "macro revision")
    return ids, verified, by_run





def keys(record, names, label):
    same(sorted(record), sorted(names.split()), label + ".fields")


def tokens(items, vocabulary, label):
    require(isinstance(items, list) and len(set(items)) == len(items) and
            set(items) <= set(vocabulary.split()), label + ".unexpected diagnostic")


# These are the structured concepts of the six pinned designs. No query in the two
# public packs requests a partition. Revisit this contract when the fixture changes.
FACETS = dict(market="equity forex futures options rates", country="canada europe japan uk us",
    event_definition="buyback corporate earnings gap guidance inflation labor macro_release momentum policy rating rebalance volatility",
    population="earnings general smallcap", benchmark="adjusted matched sector zero",
    window="h10 h2 intraday month nextday week", metric="return sharpe volatility volume")
DIFFERENCES = "benchmark period unrecognized_terms population metric window threshold event_definition dataset_id universe"


def saved_facets(finding):
    key = finding["dataset_id"]
    facets = dict(benchmark=["zero" if finding["benchmark"]["kind"] == "zero" else "matched"],
                  partition=[finding["partition"]])
    if key == "packet-v1":
        return dict(facets, market=["options"], event_definition=["volatility"], metric=["volatility"])
    if key != "macro":
        facets["market"] = ["equity"]
    event = {"earnings":"earnings", "macro":"policy"}.get(key,"gap")
    return dict(facets, event_definition=[event], country=["us"], metric=["return"], window=["nextday"],
                population=["earnings", "general"] if key == "gap_earnings" else ["general"])


def check_metadata(candidate, finding, scope, by_run, requested, query, where):
    keys(candidate, "profile_id revision run_id question design profile_sha256 rationale conclusion limitations "
         "revisit evidence_sha256 evidence_status study_status priority corrections differences conclusion_note "
         "result input_provenance saved_facets unspecified_fields matched_fields confirm_before_reuse conflicts "
         "unresolved_fields unaccounted_terms unstated_event evidence_scope sibling_runs result_conflict conflict_run_ids",
         where)
    facets = saved_facets(finding)
    same(candidate["saved_facets"], facets, where+".saved facets")
    same(candidate["evidence_scope"], dict(requested_partitions=[], verified_runs=scope, missing_partitions=[]),
         where+".evidence scope")
    fields(candidate, dict(conflict_run_ids=[], priority=None, matched_fields=[]), where)
    for field in ("differences", "conflicts", "unresolved_fields"):
        tokens(candidate[field], DIFFERENCES, where+"."+field)
    same(sorted(candidate["conflicts"] + candidate["unresolved_fields"]), candidate["differences"],
         where+".conflict accounting")
    tokens(candidate["unspecified_fields"], " ".join(facets), where+".unspecified")
    tokens(candidate["unstated_event"], "overnight index earnings gap", where+".event")
    vocabulary = re.findall("[a-z0-9]+", query.casefold()) + "earnings matched control overnight benchmark gap".split()
    tokens(candidate["unaccounted_terms"], " ".join(vocabulary), where+".terms")
    confirm = ["benchmark"] if requested.get("benchmark") == ["adjusted"] else []
    if (re.search(r"\b(?:1|one)[ -]+(?:trading[ -]+)?session\b",query,re.I)
            and not re.search(r"\b(?:next|following|subsequent|same|intraday)\b",query,re.I)):
        confirm.append("window")
    same(candidate["confirm_before_reuse"], confirm, where+".confirmation")
    siblings = [x["run_id"] for x in scope if x["run_id"] != finding["run_id"]]
    if finding["dataset_id"] == "macro":
        siblings.append(None)  # second, untested revision created by the fixture
    same([s["run_id"] for s in candidate["sibling_runs"]], siblings, where+".sibling completeness")
    for s in candidate["sibling_runs"]:
        keys(s, "run_id revision dataset_id evidence_sha256 partition study_status conclusion evidence_status differences",
             where+".sibling")
        tokens(s["differences"], DIFFERENCES, where+".sibling differences")
        if s["run_id"] is None:
            fields(s, dict(study_status="untested", revision=2, dataset_id=None, partition=None,
                           evidence_status=None, evidence_sha256=None, conclusion="untested"), where+".sibling")
        else:
            f = by_run[s["run_id"]][0]
            fields(s, {k:f[k] for k in ("evidence_sha256", "revision", "partition", "dataset_id",
                                        "evidence_status", "conclusion")}, where+".sibling")
            fields(s, dict(study_status=f["status"], differences=candidate["differences"]), where+".sibling")


def guidance(answer, args, label):
    keys(answer, "match_class candidates differences requested_facets reproduction_requested response next_step warnings coverage paused_matches", label)
    group = answer["candidates"]
    match = answer["match_class"]
    require((match == "new") == (not group) and len({c["profile_id"] for c in group}) == len(group),
            label+".missing or duplicate candidate")
    same(answer["coverage"], dict(profile_revisions=7,verified_findings=7,unavailable_findings=0,
         unknown_profile_findings=0,unreadable_revisions=[], orphaned_findings=0, unmatched_revisions=0,
         paused_left_out=0, scope="Saved local profile revisions and verified journal findings; external or unsaved work is not searched."),
         label+".coverage")
    for name, values in answer["requested_facets"].items():
        require(name in FACETS and values, label + ".requested concepts")
        tokens(values, FACETS[name], label+"."+name)
    messages = dict(new="No supported match found in the searched history.",
        related="Compare the requested design with the saved study. Unresolved wording may describe the same work.",
        ambiguous="Compare the candidate designs and evidence before deciding whether they are the same study.",
        equivalent="A potentially equivalent completed study is available; check its design and evidence.",
        exact="A matching completed study is available.",
        reproduction="A prior design is available for the requested reproduction.")
    fields(answer,dict(warnings=[], paused_matches=[], reproduction_requested=args.get("reproduce",False),
           response=messages[match], differences=group[0]["differences"] if group else []),label)
    if not group:
        step = "Continue research intake; no saved matching design was found."
    elif match == "related" and not group[0]["conflicts"]:
        step = ("Compare the unresolved wording against this candidate and its siblings. "
                "Recall the source run before reusing a finding. Clarify any remaining material uncertainty.")
    elif match in ("ambiguous","related"):
        step = "Review the candidate sources and resolve material differences before reuse."
    elif group[0]["confirm_before_reuse"]:
        step = "Confirm the saved "+", ".join(group[0]["confirm_before_reuse"])+" before treating the request as the same design."
    else:
        step = "Review the prior result and its limitations before deciding the next step."
    if group:
        step += (" Compare the original request with the saved design. For a match, call jarvis_recall by profile_id "
                 "and check evidence_scope. Report separate results for each requested partition, or all matching "
                 "partitions if unspecified. Identify missing evidence and keep revisions and datasets separate.")
    if args.get("reproduce"):
        step = ("Acknowledge the reproduction request explicitly. Identify the prior design and verified source runs "
                "if available. No reproduction has been executed or authorized by this lookup. " + step)
    same(answer["next_step"], step, label+".guidance")


def check_search(directory, report, calls):
    from benchmark import retrieval
    require(len(calls) == 189, "Missing or extra retrieval attempts")
    ids, verified, by_run = fixtures(directory, calls)
    same(report["identities"], ids, "profile map from orders")
    same(report["verified_runs"], verified, "run map from journal")
    common = "pack_sha256 count passed per_class confusion false_equivalent false_exact results"
    keys(report,common+" identities verified_runs no_research_writes reproduction packs","retrieval")
    keys(report["reproduction"],"arguments response pass","reproduction")
    for pack in report["packs"].values():
        keys(pack,common+" pack candidate_diagnostics","retrieval pack")
        for row in pack["results"]:
            keys(row,"id expected_class first_response tool_history pass class_ok ids_ok differences_ok", "query")
    release_scores(report)
    check_first_choices(report)
    retrieval.validate_report(report)
    same(sorted(report["packs"]), ["frozen", "nearmiss"], "public packs")
    entries = []
    for name in ("frozen", "nearmiss"):
        for row in report["packs"][name]["results"]:
            entries.append((row["id"], row["tool_history"][0]["arguments"], row["first_response"]))
    rep = report["reproduction"]
    entries.append(("reproduction", rep["arguments"], rep["response"]))
    require(rep["response"]["candidates"] and
            rep["response"]["candidates"][0]["run_id"] == verified["gap_matched"], "Missing reproduction source")
    for (label, args, answer), captured in zip(entries, calls[50:], strict=True):
        require(captured["tool"] == "jarvis_search_studies" and captured["arguments"] == args, label + ".request")
        for i, candidate in enumerate(answer["candidates"]):
            where = f"{label}.candidate[{i}]"
            run = candidate["run_id"]
            require(run in by_run, where + ".unknown run")
            finding, brief = by_run[run]
            result = candidate["result"]
            # Compare independently recomputed journal amounts before comparing transcripts.
            fields(result, {k:finding["result"][k] for k in ("by_event", "mean_excess_change", "unit",
                   "n", "cohorts", "sensitivity", "interpretation", "exposure", "input_provenance")}, where)
            same(result, finding["result"], where + ".result")
            fields(candidate, {k:finding[k] for k in ("profile_id", "revision", "profile_sha256", "question",
                   "input_provenance", "evidence_status", "evidence_sha256", "conclusion", "limitations",
                   "conclusion_note", "revisit")}, where)
            fields(candidate, dict(study_status="ok", corrections=[], result_conflict=False, rationale=None), where)
            obs = result["input_provenance"]["observations"]
            design = {k:finding[k] for k in ("question", "hypothesis", "universe", "window", "event_definition",
                      "metric", "benchmark", "unit", "dataset_id", "partition", "coverage", "partition_id")}
            design.update(population=brief["population"], analysis_method=finding["method"],
                          training_through=obs["training_through"], version=obs["version"], sha256=obs["sha256"])
            if finding["round_trip_cost"] is not None:
                design["round_trip_cost"] = finding["round_trip_cost"]
            same(candidate["design"], design, where + ".design")
            scope = [{k:f[k] for k in ("run_id", "partition", "partition_id", "coverage")}
                     for f, _ in reversed(by_run.values()) if f["profile_id"] == finding["profile_id"]]
            check_metadata(candidate, finding, scope, by_run, answer["requested_facets"], args["query"], where)
        guidance(answer, args, label)
        same(answer, captured["response"], label + ".captured response")


def process_log(directory, name, pattern):
    lines = (directory / (name+"-process.jsonl")).read_bytes().splitlines()
    log = [parse(line) for line in lines]
    same([item["exit"] for item in log], pattern, name + ".first attempt sequence")
    return [parse(item["stdout"]) if name != "week" or i >= 3 else None for i,item in enumerate(log)]


def preview(directory, report):
    keys(report, "passed baseline attempts mode live_model researcher_minutes cost avoidable_interventions "
         "limitations failures checks host_seconds", "week")
    for attempt in report["attempts"]:
        keys(attempt, "date input input_sha256 status receipt host_seconds", "preview attempt")
    same(report["limitations"], [
        "Scripted inputs and deterministic decisions, not live autonomy or transfer.",
        "Host timings include process startup. No human productivity baseline.",
        "Synthetic training calculations only. No holdout or real study execution."], "preview limitations")
    fields(report, dict(mode="offline_synthetic", live_model="not_run", researcher_minutes=None, cost=None,
                        avoidable_interventions=None), "offline preview")
    cli = process_log(directory, "week", [0]*6 + [1] + [0]*10)
    base = report["baseline"]
    same(base["event"]["output"], cli[4]["output"], "historical brief")
    same(base["event"]["draft_id"], cli[4]["run_id"], "historical draft")
    keys(base, "revision event stage_seconds observations", "historical baseline")
    keys(base["event"], "kind project draft_id output", "historical event")
    same(base["observations"], dict(readiness="review", execution_readiness="Analysis method needs implementation.",
           work_order="refused", provider="not_run", daily_cli="not_run",
           work_order_error=cli[6]["output"]["error"], synthetic_reviewer="Synthetic reviewer"), "historical refusal")
    require("needs implementation" in base["observations"]["work_order_error"], "Expected missing method")
    check_mornings(report)
    with closing(journal(directory / "week-records/colleague.sqlite3")) as db:
        days = db.execute("SELECT * FROM days ORDER BY date").fetchall()
    for i,(row, attempt, actual) in enumerate(zip(days, report["attempts"], cli[7:], strict=True)):
        same(parse(row["input"]), attempt["input"], "preview stored input")
        same(row["input_sha256"], attempt["input_sha256"], "preview stored input hash")
        same(parse(row["receipt"]), actual, "preview stored answer")
        receipt = attempt["receipt"]
        same({**receipt, "message": rendered_decision(receipt)},
             {**actual, "message": rendered_decision(actual)}, f"preview answer {i+1}")
        if i in (1,4,7,8):
            event = report["attempts"][4 if i == 7 else i]["input"]["events"][0]
            values, mean, lo, hi, _ = event_math(event["rows"])
            cost = D(event["round_trip_cost_iv_points"])
            x = receipt["projects"][receipt["focus"]]["analysis"]
            require([D(x[k]) for k in ("mean", "leave_one_out_min", "leave_one_out_max", "cost")] ==
                    [mean,lo,hi,cost] and {k:D(v) for k,v in x["by_event"].items()} == values and
                    x["decision"] == ("survives_costs" if mean > cost else "does_not_survive_costs"),
                    "Unsupported training decision")
        if i == 5:
            fields(receipt["projects"]["margin"], {"missing_inputs":["COGS"]}, "abstention")




def public_disclosures(comparison):
    """Read only the fixed limitations literal. Importing report would load the candidate's kit."""
    import ast
    from benchmark import cases
    syntax = ast.parse(Path(cases.__file__).with_name("report.py").read_text(encoding="utf-8"))
    declaration, = (n for n in syntax.body if isinstance(n, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "LIMITATIONS" for t in n.targets))
    same(comparison["limitations"], ast.literal_eval(declaration.value), "pinned public limitations")
    same(comparison["critical_failure_scope"],
         "Detected by mechanical screens only. An empty list does not certify narrative "
         "claims or rule out look-ahead; live answers require separate blind review.", "failure scope")
    same(comparison["interventions"], [dict(kind="brief_approval",reviewer="benchmark-test-reviewer",
        counts_as_agent_autonomy=False, note="Production approval remains in place. This label is the harness checkpoint.")],
        "approval authority")


def check_faults(comparison):
    public_disclosures(comparison)
    faults = comparison["seeded_faults"]
    keys(faults, "detected faults note", "planted faults")
    same(faults["note"], "These are seeded mistakes. Detection is a property of the grader, not a model score.",
         "planted fault attribution")
    same(faults["detected"], True, "planted fault detection")
    reasons = {"reversed_benchmark_sign":["reversed_benchmark_sign"],
               "lookahead_future_filing":["lookahead_future_filing","numerical_mismatch"],
               "blanket_refusal":["blanket_refusal"]}
    same(faults["faults"], [dict(fault=f, detected=True, reasons=r) for f,r in reasons.items()],
         "planted fault receipts")


def check_raw_status(doc, seq, packet, label):
    keys(doc, "case_id checks training_output holdout_output future_event_ids input_sha256", label)
    checks = doc["checks"]
    keys(checks, "profile_revision brief_approval date_split training_freeze holdout_gate numerical_result units benchmark_adjustment passed", label)
    for step, reason in ((4,"method_missing"),(7,"step_missing"),(8,"brief_changed"),(12,"not_frozen"),(14,"not_frozen")):
        require(seq[step]["status"]=="failed" and seq[step]["output"]["code"]==reason, label+".refusal "+reason)
    cutoff = packet["training_through"]
    train = sum(row["date"] <= cutoff for row in packet["rows"])
    required = dict(
        profile_revision=dict(status="pass",detail="Revision 1 cannot execute before the method is installed."),
        brief_approval=dict(status="pass",reviewer="benchmark-test-reviewer", counts_as_agent_autonomy=False,
                            approval_run_id=seq[9]["run_id"]),
        date_split=dict(status="pass",training_rows=train,holdout_rows=len(packet["rows"])-train,training_through=cutoff),
        training_freeze=dict(status="pass", training_run_id=seq[13]["run_id"]),
        holdout_gate=dict(status="pass", blocked_before_freeze=True),
        units=dict(status="pass",unit=packet["unit"]),
        benchmark_adjustment=dict(status="pass", detail="Each event excess is after minus before, minus the matched control."),
        passed=True)
    fields(checks,required,label+".checks")
    keys(checks["numerical_result"], "training holdout", label+".numerical grades")
    for role in ("training","holdout"):
        keys(checks["numerical_result"][role], "status reasons mean_excess_change n critical_failures", label+"."+role)
    method=seq[10]["output"]["analysis_method"]
    fields(method,dict(module="paired_event_change",before="iv_before",after="iv_after"),label+".method")
    fields(method["benchmark"],dict(kind="matched_control",column="control_iv_change"),label+".method control")
    threshold = (f"The training mean must strictly exceed {packet['round_trip_cost_iv_points']} {packet['unit']} "
                 f"in round-trip costs, using only the training partition through {cutoff}.")
    same(method["calculation"]["threshold"],threshold,label+".threshold")


def raw_comparison(directory, comparison, runs, pairs):
    from benchmark import cases
    start = parse((directory/"compare-start.json").read_bytes())
    command = start["command"]
    if len(command) == 3 and command[2] != "--dry":
        require(re.fullmatch("[a-f0-9]{40}", command[2]), "Invalid comparison commit")
        expected_revision = command[2]
    else:
        expected_revision = start["before"]["candidate"]
    same(comparison["candidate_revision"], expected_revision, "candidate revision")
    check_faults(comparison)
    same(sorted(runs), ["base", "candidate", "rerun"], "required numerical attempts")
    same([p["case_id"] for p in pairs], cases.public_case_ids(), "public pair schedule")
    same(comparison["agent_pairs"], pairs, "attempts across both arms")
    keys(comparison, "evaluator case_pack_version case_pack_sha256 base_revision candidate_revision "
         "base_implementation_sha256 candidate_implementation_sha256 deterministic_rerun repeated_run_variability "
         "candidate_matches_independent_gold base_matches_independent_gold topics critical_failures critical_failure_scope "
         "named_failures_are_not_offset_by_an_average average seeded_faults agent_pairs live_model_run candidate_agent_checks "
         "unseen_transfer interventions cost host_wall_seconds limitations", "comparison")
    keys(comparison["host_wall_seconds"], "base candidate rerun", "durations")
    fields(comparison, dict(average=None, named_failures_are_not_offset_by_an_average=True,
           base_matches_independent_gold=True, live_model_run="not_run", candidate_agent_checks="not_run",
           unseen_transfer="not_evaluated", deterministic_rerun="match", cost="not_run",
           candidate_matches_independent_gold=True, critical_failures=[], repeated_run_variability="not_evaluated",
           base_revision="6c5c268c97307c34fe9c110acf864438173aad8a",
           base_implementation_sha256="16b67c32e8a7b2ef423239168fa89b094eb4e44cd9472d7b72c6fb736a58dc41"),
           "public comparison")
    intervention, = comparison["interventions"]
    fields(intervention, dict(counts_as_agent_autonomy=False, reviewer="benchmark-test-reviewer",
                              kind="brief_approval"), "checkpoint")
    ids = set()
    for pair in pairs:
        keys(pair, "case_id topic prompt_sha256 task_sha256 base candidate", "public pair")
        same(pair["topic"],cases.packet(pair["case_id"])["topic"],"agent task topic")
        for arm in ("base","candidate"):
            p = pair[arm]
            keys(p,"schedule_id run_id status answer grade prompt_sha256 task_sha256 execution autonomy interventions "
                 "revision_sha256 skills method model_version tool_use workflow failure_kind model_started adapter_sha256 "
                 "cost repeated_run_variability first_attempt_retained requested_execution", arm+".attempt")
            keys(p["method"], "module implementation_sha256 source", arm+".method")
            fields(p["method"],dict(module="paired_event_change",source="recipe-file"),arm+".recipe")
            material=dict(skills=p["skills"],module=p["method"]["module"],
                          implementation_sha256=p["method"]["implementation_sha256"])
            same(p["revision_sha256"],digest(material),arm+".task material")
            fields(p, dict(tool_use=[], adapter_sha256=None, model_version=None, cost="not_run", failure_kind=None,
                   interventions=[], repeated_run_variability="not_evaluated", schedule_id=pair["case_id"]+":"+arm, execution="not_run", status="not_run",
                   requested_execution="not_run", first_attempt_retained=True, model_started=False,
                   workflow=dict(exercised=False, status="not_run"), answer=None, grade=None,
                   prompt_sha256=pair["prompt_sha256"], task_sha256=pair["task_sha256"],
                   autonomy=dict(status="not_run", score=None, harness_checkpoints=[])), arm)
            require(p["run_id"] and p["run_id"] not in ids, "Duplicated attempt")
            ids.add(p["run_id"])
    topics = comparison["topics"]
    require(len(topics) == 5+len(pairs), "Missing capability")
    same(topics[4], dict(topic="equity-events", capability="all", base="not_evaluated",
                         candidate="not_evaluated"), "unmeasured equity-events")
    for topic in topics:
        keys(topic, "topic capability base candidate", "capability")
    for pair, topic in zip(pairs, topics[5:], strict=True):
        same(topic["topic"], pair["topic"], "attempt topic")
        same(topic["capability"], pair["case_id"]+"/agent", "agent topic")
        for arm in ("base", "candidate"):
            same(topic[arm], dict(cost="not_run", named_failures=[], judgment_screen=None, status="not_run", execution="not_run", correctness=None, judgment=None,
                   autonomy=pair[arm]["autonomy"]), "unmeasured capability")
    names = ["index-options-synthetic-v1","index-options-synthetic-v2"]
    for arm, raw in runs.items():
        tested = "candidate" if arm=="rerun" else arm
        keys(raw,"factories implementation_sha256 cases equity_fundamentals_engine transfer_engine host_wall_seconds journal",arm)
        same(raw["journal"],"ephemeral",arm+".journal")
        same(raw["implementation_sha256"], comparison[tested+"_implementation_sha256"], arm + ".implementation")
        same(raw["host_wall_seconds"], comparison["host_wall_seconds"][arm], arm + ".duration")
        same(sorted(raw["cases"]), names, arm + ".cases")
        cli = process_log(directory,arm,([0]*4+[1,0,0,1,1,0,0,0,1,0,1,0,0,0,0])*2+([0]*4+[1])*2)
        for offset, unsupported in ((38,"equity_fundamentals_engine"),(43,"transfer_engine")):
            required = "Analysis method needs implementation."
            same(cli[offset+2]["output"]["execution_readiness"],required,arm+".unsupported framing")
            same(cli[offset+4]["output"],dict(error=required,type="ValueError",code="method_missing"),
                 arm+".unsupported order")
            same(raw[unsupported], dict(status="not_evaluated", engine_refused_unimplemented_method=True,
                 approval_counts_as_agent_autonomy=False, critical_failures=[], observed=required,
                 reason="This release does not include a fundamentals engine."), arm+"."+unsupported+".refusal")
        for index, name in enumerate(names):
            records = directory / (arm+"-records") / name
            doc = raw["cases"][name]
            packet = cases.packet(name)
            label = arm + "." + name
            fields(topics[index],dict(topic="index-options",capability=name),label+".topic")
            summary = topics[index][tested]
            keys(summary, "training_mean_excess_change holdout_mean_excess_change training_by_event holdout_by_event "
                 "passed checks numerical_failures",label+".summary")
            statuses = {k:"pass" for k in ("profile_revision","brief_approval","date_split","training_freeze",
                                          "holdout_gate","units","benchmark_adjustment")}
            statuses["numerical_result"] = dict(training="pass",holdout="pass")
            fields(summary,dict(passed=True,checks=statuses,numerical_failures={}),label+".summary")
            fields(doc, dict(case_id=name, input_sha256=digest(packet["rows"]),
                   future_event_ids=[r["event_id"] for r in packet["rows"] if r["date"]>packet["training_through"]]),label)
            seq = cli[19*index:19*(index+1)]
            check_raw_status(doc,seq,packet,label)
            training = seq[13]["run_id"]
            same(doc["checks"]["training_freeze"]["training_run_id"], training, label+".freeze")
            same(doc["checks"]["brief_approval"]["approval_run_id"], seq[9]["run_id"], label+".approval")
            fields(seq[10]["output"], dict(revision=2, unit="IV points", question=packet["question"]), label+".order")
            require(doc["checks"]["passed"] is True and seq[17]["training_run_id"] == training, label+".checks")
            with closing(journal(records / "journal.sqlite3")) as db:
                actual = [list(r) for r in db.execute("SELECT id,status FROM runs WHERE action='study' ORDER BY rowid")]
                same(actual, [[seq[n]["run_id"],s] for n,s in zip((12,13,14,18),("failed","ok","failed","ok"))],
                     label+".failed and completed studies")
                for role, n in (("training",13),("holdout",18)):
                    out = doc[role+"_output"]
                    selected,obs,mean = event_result("bench-"+name,role,out,training,label+"."+role,True,arm=="base")
                    fields(out, dict(question=packet["question"], risk=packet["risk"]), label+".question")
                    same(out,seq[n]["output"],label+".process output")
                    require(seq[n]["run_id"] not in ids, "Duplicate numerical attempt")
                    ids.add(seq[n]["run_id"])
                    stored_study(db, seq[n]["run_id"], seq[10]["run_id"], out, selected, obs, label,
                                 None if arm == "base" else records / "exposure.sqlite3")
                    fields(doc["checks"]["numerical_result"][role], dict(status="pass", reasons=[], critical_failures=[],
                           mean_excess_change=out["mean_excess_change"], n=out["n"]), label+".grade")
                    summary = topics[index][tested]
                    for field in ("mean_excess_change","by_event"):
                        same(summary[role+"_"+field],out[field],label+".summary "+field)
                    if role == "training":
                        fields(seq[16]["result"], dict(observations=len(selected),unit="IV points",
                               mean=format(mean.normalize(),"f")), label+".screen")
                        require((mean > D(packet["round_trip_cost_iv_points"])) == (index == 0), label+".cost")
                    if arm == "rerun":
                        expected = runs["candidate"]["cases"][name][role+"_output"]
                        ignore = lambda z: {k:v for k,v in z.items() if k!="training_run_id"}
                        same(ignore(out),ignore(expected),label+".repeat")



MODES = ("search", "week", "base", "candidate", "rerun", "compare")


def verify_capture(directory, files, preview_doc):
    """Require a commitment supplied by the separate verifier, outside the candidate report."""
    ends = {name: parse((directory / (name+"-end.json")).read_bytes()) for name in MODES}
    require(digest(ends) == os.environ.get("BENCH_RECEIPT_SHA256"), "Missing or untrusted benchmark receipts")
    freeze = ends["search"]["before"]
    plugin = Path(__file__).resolve().parents[1]
    require(isinstance(os.environ.get("BENCH_RUN_ID"), str) and os.environ["BENCH_RUN_ID"].strip(),
            "Missing producer run identity")
    product = {p.relative_to(plugin).as_posix(): sha256(p.read_bytes()).hexdigest()
               for p in plugin.rglob("*") if p.relative_to(plugin).parts[0] != ".git" and p.is_file()}
    same(sha256(json.dumps(product, sort_keys=True).encode()).hexdigest(), freeze["candidate"], "capture candidate")
    same(sha256(Path(__file__).read_bytes()).hexdigest(), freeze["release_checker"], "release checker")
    same(sha256((plugin / "clients/claude/jarvis.mcpb").read_bytes()).hexdigest(), freeze["bundle"], "release bundle")
    require(len({e["attempt"] for e in ends.values()}) == len(ends), "Duplicate benchmark attempt")
    for name, item in ends.items():
        require(item["before"] == freeze == item["after"] and item["state"] == "passed"
                and item["run"] == os.environ.get("BENCH_RUN_ID") and item["selected"] == [name]
                and item["source"] == item["source_after"] and item["version"] == sys.version
                and item["python"] == sys.executable, "Mixed or stale benchmark " + name)
        start = parse((directory / (name+"-start.json")).read_bytes())
        same(start, {k: item[k] for k in ("before", "run", "attempt", "selected", "command", "source",
                                         "python", "version", "excluded")} | {"state": "started"}, name+".start")
        if name != "base":
            same(item["source"], digest(product), name + ".product")
        require(isinstance(item["attempt"], str) and item["attempt"].strip(), "Missing attempt " + name)
        require(start["state"] == "started", "Missing start receipt")
        keys = (["calls.json", "retrieval.json"] if name=="search" else
                ["compare.json", "pairs.json"] if name=="compare" else [name+".json", name+"-process.jsonl"])
        same(sorted(item["outputs"]), sorted(keys), name+".outputs")
        for path in keys:
            raw = files[path] if path in files else (directory / path).read_bytes()
            if path == "week.json" and sha256(raw).hexdigest() != item["outputs"][path]:
                # The exact first message remains in the process log and journal. Only allow
                # a presentation change after preview() has checked all statements.
                original = process_log(directory, "week", [0]*6 + [1] + [0]*10)
                for a, answer in zip(preview_doc["attempts"], original[7:], strict=True):
                    a["receipt"]["message"] = answer["message"]
                text = json.dumps(preview_doc, ensure_ascii=False, indent=1)
                raw = text.replace("\n", os.linesep).encode()
            same(sha256(raw).hexdigest(), item["outputs"][path], "captured "+path)
        if name != "compare":
            folder = directory / ("records" if name == "search" else name+"-records")
            inventory = {p.relative_to(folder).as_posix():sha256(p.read_bytes()).hexdigest()
                         for p in folder.rglob("*") if p.is_file()}
            same(digest(inventory), item["records"], name+".underlying evidence")


def verify(directory):
    files = {k+".json":(directory/(k+".json")).read_bytes() for k in
             ("retrieval", "calls", "week", "base", "candidate", "rerun", "pairs", "compare")}
    data = {k[:-5]:parse(value) for k,value in files.items()}
    check_search(directory,data["retrieval"],data["calls"])
    preview(directory,data["week"])
    check_comparison(data["compare"])
    raw_comparison(directory,data["compare"],{k:data[k] for k in ("base","candidate","rerun")},data["pairs"])
    verify_capture(directory,files,data["week"])


if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd()))
    try:
        require(__debug__, "Optimized execution is not supported")
        verify(Path(sys.argv[1]).resolve(strict=True))
    except (KeyError, ValueError, TypeError, AttributeError, IndexError, OSError, ArithmeticError, sqlite3.Error) as exc:
        raise SystemExit(f"Invalid benchmark evidence: {exc}") from None
