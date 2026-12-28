"""Read-only evidence views: historical comparison, edge cases, and the offline page."""
import csv
import hashlib
import json
import os
import random
import re
import sqlite3
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from daily.memory import remember
from evidence_support import estimate, ready
from kit import approval, datasets, engine, interpretations, outcomes, profiles
from kit.store import Journal
from kit import views

os.environ.pop("JARVIS_EXPOSURE_FILE", None)  # The machine's own register must not be touched.

for _name in ("JARVIS_DATASETS_FILE", "JARVIS_STATE_DIR"):
    os.environ.pop(_name, None)  # never read this machine's own data

ROOT = Path(__file__).resolve().parents[1]
REVIEWER = "SYNTHETIC FIXTURE DECISION"
REVISIT = "Revisit only with new authorized evidence or a changed research design."


def _request():
    payload = json.loads((ROOT / "examples" / "index-request.json").read_text(encoding="utf-8"))
    payload["round_trip_cost"] = "0.30"
    payload["event_definition"] = "Synthetic one-month ATM index-option events"
    return payload


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _write_csv(path, rows):
    path = Path(path)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return path


def _entry(path, *, source, version):
    return {
        "kind": "observations",
        "path": Path(path).name,
        "source": source,
        "version": version,
        "sha256": _sha256(path),
        "evidence": "synthetic",
    }


def _packet_manifest(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    entries = {}
    for version in (1, 2):
        packet = json.loads(
            (ROOT / "tests" / "fixtures" / f"index-options-panel-v{version}.json").read_text(encoding="utf-8")
        )
        path = _write_csv(directory / f"panel-v{version}.csv", packet["rows"])
        entries[f"packet-v{version}"] = _entry(path, source=f"Authorized synthetic benchmark packet v{version}", version=str(version))
    manifest = directory / "datasets.json"
    manifest.write_text(json.dumps(entries), encoding="utf-8")
    return manifest


def _zero_manifest(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    rows = [
        {"date": "2024-04-01", "event_id": "z0", "cohort": "flat", "iv_before": "18", "iv_after": "18", "control_iv_change": "0"},
        {"date": "2024-04-02", "event_id": "z00", "cohort": "flat", "iv_before": "20.00", "iv_after": "20.10", "control_iv_change": "0.10"},
        {"date": "2024-04-08", "event_id": "zh", "cohort": "flat", "iv_before": "19", "iv_after": "19.40", "control_iv_change": "0.10"},
    ]
    path = _write_csv(directory / "panel-zero.csv", rows)
    manifest = directory / "datasets.json"
    manifest.write_text(json.dumps({
        "packet-zero": _entry(path, source="Authorized synthetic exact-zero panel", version="1"),
    }), encoding="utf-8")
    return manifest


def _files(state):
    found = {}
    for path in sorted(Path(state).rglob("*")):
        if path.is_file():
            found[path.relative_to(state).as_posix()] = _sha256(path)
    return found


def _study_count(state):
    with closing(sqlite3.connect(Path(state) / "journal.sqlite3")) as db:
        return db.execute("SELECT count(*) FROM runs WHERE action='study'").fetchone()[0]


def _fingerprint(state, run_id):
    db = Journal.reader(state)
    try:
        _checks, fingerprint = engine.evidence(db, db.get(run_id))
        return fingerprint
    finally:
        db.db.close()


def _iv_rows(prefix, controls, dates=None):
    dates = dates or ["2025-01-01", "2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08"]
    return [{
        "date": dates[index], "event_id": f"{prefix}{index}", "cohort": "c" + str(index % 2),
        "iv_before": "2", "iv_after": "3", "control_iv_change": control,
        "instrument": f"S{prefix}{index}", "event_type": "addition", "available_at": dates[index] + "T13:30:00Z",
    } for index, control in enumerate(controls)]


def _panel_manifest(directory, panels):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    entries = {}
    for name, rows in panels.items():
        path = _write_csv(directory / f"{name}.csv", rows)
        entries[name] = _entry(path, source="Authorized synthetic probe panel " + name, version="1")
    manifest = directory / "datasets.json"
    manifest.write_text(json.dumps(entries), encoding="utf-8")
    return manifest


def _spec_strings(value):
    found = []
    if isinstance(value, str):
        found.append(value)
    elif isinstance(value, dict):
        for item in value.values():
            found.extend(_spec_strings(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_spec_strings(item))
    return found


def _blank_decimal(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return Decimal(str(value))


def _random_rows(rng, count=6, cohorts=("alpha", "alpha", "beta"), allow_missing=True):
    dates = ["2025-01-01", "2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09"]
    rows = []
    for index in range(count):
        before = Decimal(rng.randint(-20, 20)) / Decimal(10)
        after = Decimal(rng.randint(-20, 20)) / Decimal(10)
        control = Decimal(rng.randint(-20, 20)) / Decimal(10)
        if index == 0:
            control = after - before
        elif index == 1 and count > 1:
            after = before - Decimal("1.5")
            control = Decimal("0")
        row = {
            "date": dates[index],
            "event_id": f"r{index}",
            "cohort": cohorts[index % len(cohorts)],
            "iv_before": str(before),
            "iv_after": str(after),
            "control_iv_change": str(control),
        }
        if allow_missing and index == count - 1:
            row["iv_before"] = ""
        rows.append(row)
    return rows


def _independent_panel(rows):
    """Paired-event arithmetic written for the test, not by calling the view."""
    events = []
    values = {}
    missed = {}
    order = []
    for row in rows:
        before = _blank_decimal(row.get("iv_before"))
        after = _blank_decimal(row.get("iv_after"))
        control = _blank_decimal(row.get("control_iv_change"))
        own = None if before is None or after is None else after - before
        excess = None if own is None or control is None else own - control
        cohort = row.get("cohort") or "unspecified"
        if cohort not in values:
            order.append(cohort)
            values[cohort] = []
            missed[cohort] = 0
        events.append({
            "event_id": row["event_id"],
            "excess": None if excess is None else str(excess),
            "own": None if own is None else str(own),
            "control": None if control is None else str(control),
            "before": None if before is None else str(before),
            "after": None if after is None else str(after),
            "cohort": cohort,
        })
        if excess is None:
            missed[cohort] += 1
        else:
            values[cohort].append(excess)
    eligible = [item for item in events if item["excess"] is not None]
    total = sum((Decimal(item["excess"]) for item in eligible), Decimal(0))
    count = len(eligible)
    mean = None if count == 0 else str(total / count)
    cohorts = []
    for name in order:
        group = values[name]
        cohorts.append({
            "cohort": name,
            "events": len(group),
            "mean": None if not group else str(sum(group, Decimal(0)) / len(group)),
            "missing": missed[name],
        })
    sensitivity = None
    if count >= 2:
        loos = {item["event_id"]: str((total - Decimal(item["excess"])) / (count - 1)) for item in eligible}
        sensitivity = {"full": str(total / count), "min": str(min(Decimal(item) for item in loos.values())),
                       "max": str(max(Decimal(item) for item in loos.values())), "loo": loos}
    allowed = set()

    def add(value):
        if value is None:
            return
        text = str(value)
        allowed.add(text)
        if text.startswith("+"):
            allowed.add(text[1:])
        elif not text.startswith("-"):
            allowed.add("+" + text)

    add(mean)
    add(count)
    add(sum(missed.values()))
    add("0.30")
    add(0)
    for item in events:
        for key in ("excess", "own", "control", "before", "after"):
            add(item[key])
    for row in cohorts:
        add(row["events"])
        add(row["mean"])
        add(row["missing"])
    if sensitivity:
        add(sensitivity["full"])
        add(sensitivity["min"])
        add(sensitivity["max"])
        for value in sensitivity["loo"].values():
            add(value)
    return {"mean": mean, "n": count, "events": {item["event_id"]: item for item in events},
            "cohorts": cohorts, "sensitivity": sensitivity, "allowed": allowed}


def _custom_record(run_id, rows, profile_id):
    return {
        "run_id": run_id,
        "profile_id": profile_id,
        "evidence_status": "verified",
        "evidence_sha256": "ab" * 32,
        "dataset_id": run_id,
        "partition": "training",
        "provenance": "synthetic",
        "unit": "IV points",
        "round_trip_cost": "0.30",
        "question": "Random paired panel",
        "rows": rows,
    }


def _assert_independent_numbers(test, view, expected_by_run):
    spec = view["view_spec"]
    shown = {row["run_id"]: row for row in spec["runs"]}
    for run_id, expected in expected_by_run.items():
        test.assertEqual(shown[run_id]["mean_excess_change"], expected["mean"])
        test.assertEqual(shown[run_id]["sample_size"], expected["n"])
        if spec.get("event_study"):
            events = next(run["events"] for run in spec["event_study"]["runs"] if run["run_id"] == run_id)
            for event in events:
                if event["event_id"] not in expected["events"]:
                    continue
                test.assertEqual(event["excess_change"], expected["events"][event["event_id"]]["excess"])
        if spec.get("cohort_breakdown"):
            cohorts = next(run["cohorts"] for run in spec["cohort_breakdown"]["runs"] if run["run_id"] == run_id)
            got = {row["cohort"]: row for row in cohorts}
            for row in expected["cohorts"]:
                test.assertEqual(got[row["cohort"]]["events"], row["events"])
                test.assertEqual(got[row["cohort"]]["mean_excess_change"], row["mean"])
        if expected["sensitivity"] and spec.get("sensitivity"):
            block = next(run for run in spec["sensitivity"]["runs"] if run["run_id"] == run_id)
            test.assertEqual(block["full_mean"], expected["sensitivity"]["full"])
            test.assertEqual(block["min_mean"], expected["sensitivity"]["min"])
            test.assertEqual(block["max_mean"], expected["sensitivity"]["max"])
    allowed = set()
    for expected in expected_by_run.values():
        allowed.update(expected["allowed"])
    for value in tuple(allowed):
        if re.fullmatch(r"[+-]?\d+\.\d{5,}", value):
            rounded = Decimal(value).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
            allowed.add(format(rounded, "f").rstrip("0").rstrip(".") if rounded else "0")
    identifiers = []
    for key in ("run_id", "dataset_id", "evidence_sha256", "event_id", "cohort", "question", "label"):
        identifiers.extend(_strings_for_key(spec, key))
    identifiers.sort(key=len, reverse=True)
    cleaned = view["text_fallback"]
    for value in identifiers:
        if value and not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", value):
            cleaned = re.sub(rf"(?<![\w]){re.escape(value)}(?![\w])", " ", cleaned)
    cleaned = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", cleaned)
    cleaned = re.sub(r"\b(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{32,}\b", " ", cleaned)
    test.assertNotRegex(cleaned, r"(?<![\w.])[+-]?\d+\.\d{5,}(?!\w)")
    for token in re.findall(r"(?<![\w.])[+-]?\d+(?:\.\d+)?(?!\w)", cleaned):
        test.assertTrue(
            token in allowed or (token.startswith("+") and token[1:] in allowed) or ("+" + token) in allowed,
            token,
        )


def _strings_for_key(value, key):
    found = []
    if isinstance(value, dict):
        for name, item in value.items():
            if name == key and isinstance(item, str):
                found.append(item)
            found.extend(_strings_for_key(item, key))
    elif isinstance(value, list):
        for item in value:
            found.extend(_strings_for_key(item, key))
    return found


class ViewTests(unittest.TestCase):
    def setUp(self):
        self._previous_registry = os.environ.get("JARVIS_DATASETS_FILE")
        self.addCleanup(self._restore_registry)

    def _restore_registry(self):
        if self._previous_registry is None:
            os.environ.pop("JARVIS_DATASETS_FILE", None)
        else:
            os.environ["JARVIS_DATASETS_FILE"] = self._previous_registry

    def _use_manifest(self, manifest):
        os.environ["JARVIS_DATASETS_FILE"] = str(Path(manifest).resolve())

    def _clear_manifest(self):
        os.environ.pop("JARVIS_DATASETS_FILE", None)

    def _ok(self, result):
        self.assertNotEqual(result.get("status"), "failed", result)
        return result

    def _approve(self, state, operation, request=None):
        request = _request() if request is None else request
        profile = profiles.create_profile(state, "index-options", request, operation)
        draft = self._ok(engine.operate(
            state, "framing", profile=profile["profile_id"], revision=profile["revision"],
            operation_id="frame-" + operation, request=request,
        ))
        self.assertEqual(draft["output"]["readiness"], "review", draft["output"].get("brief", {}).get("open_questions"))
        checked = approval.review_request(draft["run_id"], draft["output"])
        approved = self._ok(engine.operate(
            state, "approve", parent=draft["run_id"], hash=checked["brief_sha256"], reviewer=REVIEWER,
        ))
        order = self._ok(engine.operate(state, "order", parent=approved["run_id"]))
        return profile, order

    def _split(self, state, dataset_id, cutoff):
        return engine.operate(state, "split-dataset", dataset_id=dataset_id, training_through=cutoff)

    def test_v1_parked_idea_shows_the_changed_event(self):
        with TemporaryDirectory() as name:
            state = Path(name)
            self._use_manifest(_packet_manifest(state / "packets"))
            profile, order = self._approve(state, "packet-idea")
            reports = []
            for dataset_id in ("packet-v1", "packet-v2"):
                self._split(state, dataset_id, "2024-03-04")
                reports.append(self._ok(engine.operate(
                    state, "study", parent=order["run_id"], dataset_id=dataset_id, partition="training",
                )))
            self.assertEqual([item["output"]["mean_excess_change"] for item in reports], ["0.45", "0.15"])
            revised = outcomes.findings(state, run_id=reports[1]["run_id"])[0]
            interpretations.record(
                state, operation_id="park-unsupported", run_id=revised["run_id"],
                evidence_sha256=revised["evidence_sha256"], conclusion="unsupported",
                rationale="The revised training mean 0.15 IV points is below the 0.30 round-trip cost after event e1's control changed.",
                revisit=REVISIT,
            )
            remember(
                state, operation_id="pause-packet", kind="priority", key="priority", value="paused",
                profile_id=profile["profile_id"],
            )
            before_files = _files(state)
            before_count = _study_count(state)
            self._clear_manifest()
            view = views.build_view(state, profile_id=profile["profile_id"])
            switched = views.build_view(state, profile_id=profile["profile_id"], view="cohort_breakdown")
            self.assertEqual(_study_count(state), before_count)
            self.assertEqual(_files(state), before_files)
            with self.assertRaises(ValueError):
                views.build_view(state, profile_id=profile["profile_id"], view="pnl_drawdown")
            fingerprints = {}
            for report in reports:
                finding = outcomes.findings(state, run_id=report["run_id"])[0]
                fingerprints[report["run_id"]] = finding["evidence_sha256"]
                self.assertEqual(_fingerprint(state, report["run_id"]), finding["evidence_sha256"])
                self.assertEqual(finding["evidence_status"], "verified")

        self.assertEqual(view["selected_view"], "historical_comparison")
        self.assertFalse(view["preliminary"])
        self.assertEqual(view["available_views"], [
            "historical_comparison", "cohort_breakdown", "event_study", "sensitivity",
        ])
        self.assertEqual(view["provenance_badges"], ["synthetic", "training"])
        self.assertEqual(view["authority_note"], views.AUTHORITY_NOTE)
        self.assertTrue(view["reconciliation"]["verified"])
        self.assertEqual(view["reconciliation"]["discrepancies"], [])
        self.assertGreater(view["reconciliation"]["checked_values"], 0)
        spec = view["view_spec"]
        self.assertEqual(spec["research_status"], "unsupported")
        self.assertEqual(spec["approval_status"], "approved")
        self.assertNotEqual(spec["research_status"], spec["approval_status"])
        self.assertEqual(spec["priority"], "paused")
        self.assertEqual(spec["authority_note"], views.DISPLAY_NOTE)
        historical = spec["historical_comparison"]
        self.assertEqual(historical["original"]["dataset_id"], "packet-v1")
        self.assertEqual(historical["revised"]["dataset_id"], "packet-v2")
        self.assertEqual(historical["original_mean"], "0.45")
        self.assertEqual(historical["revised_mean"], "0.15")
        self.assertEqual(historical["round_trip_cost"], "0.30")
        self.assertEqual(historical["delta"], "-0.30")
        self.assertTrue(historical["original_clears_cost"])
        self.assertFalse(historical["revised_clears_cost"])
        self.assertEqual(historical["changed_event_ids"], ["e1"])
        self.assertEqual(historical["explained_share"], "1")
        self.assertEqual(historical["explained_label"], "100%")
        changed = [event for event in historical["events"] if event["changed"]]
        self.assertEqual([event["event_id"] for event in changed], ["e1"])
        event = changed[0]
        self.assertEqual(event["control_change"], {"original": "0.10", "revised": "1.30"})
        self.assertEqual(event["excess_change"], {"original": "0.60", "revised": "-0.60"})
        self.assertEqual(event["delta_control"], "+1.20")
        self.assertEqual(event["delta_excess"], "-1.20")
        self.assertEqual(event["impact_on_mean"], "-0.30")
        self.assertEqual(event["own_change"]["original"], "0.70")
        self.assertEqual(event["delta_own"], "0.00")
        shown = {item["dataset_id"]: item for item in view["runs"]}
        self.assertEqual(shown["packet-v1"]["run_id"], reports[0]["run_id"])
        self.assertEqual(shown["packet-v2"]["run_id"], reports[1]["run_id"])
        self.assertEqual(shown["packet-v1"]["evidence_sha256"], fingerprints[reports[0]["run_id"]])
        self.assertEqual(shown["packet-v2"]["evidence_sha256"], fingerprints[reports[1]["run_id"]])
        for token in (
            "0.45", "0.15", "0.30", "-0.30", "0.10", "1.30", "0.60", "-0.60", "+1.20", "-1.20",
            "100%", "synthetic", "training", "unsupported", "paused", REVISIT, reports[0]["run_id"],
            reports[1]["run_id"], fingerprints[reports[0]["run_id"]], fingerprints[reports[1]["run_id"]],
            views.AUTHORITY_NOTE, views.DISPLAY_NOTE,
        ):
            self.assertIn(token, view["openui_lang"])
            self.assertIn(token, view["text_fallback"])
        self.assertEqual(switched["selected_view"], "cohort_breakdown")
        self.assertEqual(switched["reconciliation"]["discrepancies"], [])

    def test_v2_negative_zero_and_pnl_reconcile(self):
        with TemporaryDirectory() as name:
            state = Path(name)
            self._use_manifest(_zero_manifest(state / "panels"))
            _profile, order = self._approve(state, "edge-idea")
            for dataset_id in ("synthetic-index-events", "synthetic-ledger", "synthetic-marks"):
                self._split(state, dataset_id, datasets.DEMO_CUTOFF)
            index = self._ok(engine.operate(
                state, "study", parent=order["run_id"], dataset_id="synthetic-index-events",
                ledger_dataset_id="synthetic-ledger", marks_dataset_id="synthetic-marks", partition="training",
            ))
            self._split(state, "packet-zero", "2024-04-02")
            zero = self._ok(engine.operate(
                state, "study", parent=order["run_id"], dataset_id="packet-zero", partition="training",
            ))
            self._clear_manifest()
            before = _study_count(state)
            view = views.build_view(state, profile_id=_profile["profile_id"])
            self.assertEqual(_study_count(state), before)

        self.assertEqual(index["output"]["mean_excess_change"], "-0.275")
        self.assertEqual(index["output"]["pnl"]["net"], "12")
        self.assertEqual(index["output"]["pnl"]["maximum_drawdown"], "22")
        self.assertEqual(zero["output"]["mean_excess_change"], "0.00")
        self.assertEqual(zero["output"]["by_event"]["z0"], "0")
        self.assertEqual(zero["output"]["by_event"]["z00"], "0.00")
        self.assertEqual(view["selected_view"], "historical_comparison")
        self.assertIn("pnl_drawdown", view["available_views"])
        self.assertEqual(view["provenance_badges"], ["synthetic", "training"])
        self.assertTrue(view["reconciliation"]["verified"])
        self.assertEqual(view["reconciliation"]["discrepancies"], [])
        spec = view["view_spec"]
        historical = spec["historical_comparison"]
        self.assertEqual(historical["original_mean"], "-0.275")
        self.assertEqual(historical["revised_mean"], "0.00")
        self.assertEqual(historical["delta"], "0.275")
        events = {
            event["event_id"]: event
            for run in spec["event_study"]["runs"]
            for event in run["events"]
        }
        self.assertEqual(events["weight-1"]["excess_change"], "-1.2")
        self.assertTrue(Decimal(events["weight-1"]["excess_change"]) < 0)
        self.assertEqual(events["z0"]["excess_change"], "0")
        self.assertEqual(events["z00"]["excess_change"], "0.00")
        index_cohorts = next(run for run in spec["cohort_breakdown"]["runs"] if run["dataset_id"] == "synthetic-index-events")
        publication = next(row for row in index_cohorts["cohorts"] if row["cohort"] == "publication")
        self.assertEqual(publication["mean_excess_change"], "-0.85")
        self.assertGreater(publication["events"], 0)
        pnl = spec["pnl_drawdown"]["runs"][0]
        self.assertEqual(pnl["dataset_id"], "synthetic-index-events")
        self.assertEqual(pnl["net"], "12")
        self.assertEqual(pnl["maximum_drawdown"], "22")
        self.assertEqual(pnl["currency"], "USD")
        self.assertEqual(
            [(phase["phase"], phase["start"], phase["end"], phase["net"]) for phase in pnl["phases"]],
            [
                ("gain", "2026-06-01", "2026-06-01", "10"),
                ("drawdown", "2026-06-02", "2026-06-02", "-22"),
                ("recovery", "2026-06-03", "2026-06-04", "24"),
            ],
        )
        self.assertEqual(
            [(point["date"], point["net"], point["equity"], point["drawdown"]) for point in pnl["series"]],
            [
                ("2026-06-01", "10", "10", "0"),
                ("2026-06-02", "-22", "-12", "22"),
                ("2026-06-03", "12", "0", "10"),
                ("2026-06-04", "12", "12", "0"),
            ],
        )
        self.assertEqual(pnl["phases"], index["output"]["pnl"]["phases"])
        for token in ("-0.275", "-1.2", "-0.85", "0.00", "\"0\"", "12", "22", "synthetic", "training"):
            self.assertIn(token, view["openui_lang"])
        self.assertIn("0", view["text_fallback"])
        self.assertIn("0.00", view["text_fallback"])

    def test_duplicate_missing_observations_and_invalid_ids_are_rejected(self):
        method = {"before": "before", "after": "after", "benchmark": {"kind": "zero"}}
        for rows in (
            [{"event_id": "same"}, {"event_id": " same "}],
            [{"event_id": []}],
            [{"event_id": 42}],
        ):
            with self.subTest(rows=rows), self.assertRaisesRegex(ValueError, "unique event_id"):
                views.measure(rows, method, strict=False)

    def test_evidence_numbers_keep_signs_and_ignore_identifiers_on_word_boundaries(self):
        spec = {"events": [{"event_id": name} for name in ("event-1", "event-12", "other", "other group")]}
        text = "## Runs\nevent-12 event-1 other group -0.30 +1.20 event-123 extra-1 999.99"
        self.assertEqual(views._numeric_tokens(text, spec), ["-0.30", "+1.20", "123", "1", "999.99"])

    def test_numbers_stored_with_an_exponent_are_drawn_as_plain_numbers(self):
        for stored, shown in (("0E-10", "0"), ("1E-10", "0"), ("-2.5E-7", "0"), ("1.23E+3", "1230"), ("+1E+1", "+10"), ("0.00", "0.00")):
            with self.subTest(stored=stored):
                self.assertEqual(views._metric(stored), shown)
        # An exponent is part of its number, so the check cannot read 0E-10 as 10 or miss 9E5.
        self.assertEqual(views._numeric_tokens("## Runs\n0E-10 9E5 -1.5e+3 10", {}), ["0E-10", "9E5", "-1.5e+3", "10"])

    def test_the_page_reads_an_exponent_as_a_number_too(self):
        # Without this the page draws the event as missing. The two patterns mean the same in both languages.
        page = (ROOT / "ui_assets/research_view.html").read_text(encoding="utf-8")
        patterns = [re.search(rf"function {name}\(value\).*?!/(\^.*?\$)/\.test", page, re.S)[1] for name in ("finite", "metric")]
        for pattern in patterns:
            for value in ("0E-10", "1E-10", "-2.5E-7", "1.23E+3", "0.123456"):
                with self.subTest(pattern=pattern, value=value):
                    self.assertRegex(value, pattern)
            for value in ("E-10", "1E", "1e2.5", "e1", "0E-10 "):
                with self.subTest(pattern=pattern, refused=value):
                    self.assertNotRegex(value, pattern)

    def test_an_event_with_an_exactly_zero_or_tiny_excess_is_drawn(self):
        for control, stored in (("1.2345678901", "0E-10"), ("1.2345678900", "1E-10")):
            with self.subTest(stored=stored), TemporaryDirectory() as name:
                state = Path(name)
                manifest = _packet_manifest(state / "panels")
                packet = json.loads((ROOT / "tests/fixtures/index-options-panel-v1.json").read_text(encoding="utf-8"))
                rows = [dict(row) for row in packet["rows"]]
                rows[0].update(iv_before="0", iv_after="1.2345678901", control_iv_change=control)
                entries = json.loads(manifest.read_text(encoding="utf-8"))
                entries["packet-v1"] = _entry(_write_csv(state / "panels/panel-v1.csv", rows), source="Synthetic zero day", version="1")
                manifest.write_text(json.dumps(entries), encoding="utf-8")
                self._use_manifest(manifest)
                _profile, order = self._approve(state, "zero-day")
                self._split(state, "packet-v1", max(row["date"] for row in rows[:-1]))
                run = self._ok(engine.operate(state, "study", parent=order["run_id"], dataset_id="packet-v1", partition="training"))
                self.assertEqual(run["output"]["by_event"][rows[0]["event_id"]], stored)
                view = views.build_view(state, run_ids=[run["run_id"]])
                self.assertTrue(view["reconciliation"]["verified"])
                self.assertNotIn(stored, view["text_fallback"])

    def test_v2_custom_missing_and_empty_horizon(self):
        record = {
            "run_id": "custom-edge",
            "evidence_status": "verified",
            "evidence_sha256": "e" * 64,
            "dataset_id": "edge",
            "partition": "training",
            "provenance": "synthetic",
            "unit": "IV points",
            "round_trip_cost": "0.30",
            "revision": 1,
            "rows": [
                {"event_id": "neg", "date": "2024-01-02", "cohort": "publication", "before": "20", "after": "19", "control_change": "0.20"},
                {"event_id": "z0", "date": "2024-01-03", "cohort": "publication", "before": "18", "after": "18", "control_change": "0"},
                {"event_id": "z00", "date": "2024-01-04", "cohort": "publication", "before": "20.00", "after": "20.10", "control_change": "0.10"},
                {"event_id": "miss", "date": "2024-01-05", "cohort": "publication", "before": None, "after": "21", "control_change": "0.10"},
            ],
        }
        view = views.build_custom_spec([record], horizons=[{
            "cohort": "t+5", "events": 0, "mean_excess_change": None, "status": "zero_eligible_events",
        }])
        self.assertEqual(view["selected_view"], "cohort_breakdown")
        self.assertFalse(view["reconciliation"]["verified"])
        self.assertFalse(view["reconciliation"]["independent"])
        self.assertFalse(view["reconciliation"]["recomputed_from_stored_rows"])
        self.assertIn("not independent", view["reconciliation"]["reason"])
        self.assertEqual(view["reconciliation"]["discrepancies"], [])
        events = {event["event_id"]: event for event in view["view_spec"]["event_study"]["runs"][0]["events"]}
        self.assertEqual(events["neg"]["excess_change"], "-1.20")
        self.assertTrue(Decimal(events["neg"]["excess_change"]) < 0)
        self.assertEqual(events["z0"]["excess_change"], "0")
        self.assertEqual(events["z00"]["excess_change"], "0.00")
        self.assertIsNone(events["miss"]["before"])
        self.assertIsNone(events["miss"]["excess_change"])
        self.assertTrue(events["miss"]["missing"])
        self.assertNotEqual(events["miss"]["excess_change"], "0")
        self.assertEqual(events["miss"]["control_change"], "0.10")
        self.assertEqual(view["runs"][0]["mean_excess_change"], "-0.40")
        horizon = next(row for row in view["view_spec"]["cohort_breakdown"]["runs"][0]["cohorts"] if row["cohort"] == "t+5")
        self.assertEqual(horizon["events"], 0)
        self.assertIsNone(horizon["mean_excess_change"])
        self.assertEqual(horizon["status"], "zero_eligible_events")
        self.assertEqual(horizon["label"], "0 eligible events — no mean")
        publication = next(row for row in view["view_spec"]["cohort_breakdown"]["runs"][0]["cohorts"] if row["cohort"] == "publication")
        self.assertEqual(publication["events"], 3)
        self.assertEqual(publication["missing_count"], 1)
        self.assertEqual(publication["mean_excess_change"], "-0.40")
        self.assertIn("Missing / N/A", view["text_fallback"])
        self.assertIn("0 eligible events — no mean", view["text_fallback"])
        self.assertIn("null", view["openui_lang"])
        self.assertNotIn('"excess_change": "0"', json.dumps(events["miss"]))

    def test_v2_untested_idea_card(self):
        with TemporaryDirectory() as name:
            state = Path(name)
            profile = profiles.create_profile(state, "index-options", _request(), "untested-idea")
            before = _files(state)
            view = views.build_view(state, profile_id=profile["profile_id"])
            self.assertEqual(_files(state), before)
        card = view["view_spec"]["idea_card"]
        self.assertEqual(view["selected_view"], "idea_card")
        self.assertTrue(view["preliminary"])
        self.assertTrue(card["preliminary"])
        self.assertEqual(card["headline"], views.PRELIMINARY_HEADLINE)
        self.assertEqual(card["revision"], 1)
        self.assertEqual(card["profile_id"], profile["profile_id"])
        self.assertEqual(card["question"], profile["research"]["question"])
        self.assertEqual(card["research_status"], "untested")
        self.assertEqual(card["approval_status"], "saved")
        self.assertNotEqual(card["research_status"], card["approval_status"])
        self.assertIn("No verified study run. This card is not a measured result.", card["limitations"])
        self.assertTrue(card["revisit"])
        self.assertIn(views.PRELIMINARY_HEADLINE, view["text_fallback"])
        self.assertIn(views.PRELIMINARY_HEADLINE, view["openui_lang"])
        self.assertTrue(view["reconciliation"]["verified"])
        self.assertEqual(view["runs"], [])

    def test_v2_tampered_and_custom_unverified_are_not_plotted(self):
        with TemporaryDirectory() as name:
            state = Path(name)
            _profile, order = self._approve(state, "tamper-idea")
            self._split(state, "synthetic-index-events", datasets.DEMO_CUTOFF)
            report = self._ok(engine.operate(
                state, "study", parent=order["run_id"], dataset_id="synthetic-index-events", partition="training",
            ))
            self.assertEqual(report["output"]["mean_excess_change"], "-0.275")
            journal = Journal(state)
            try:
                journal.db.execute("DELETE FROM events WHERE run_id=? AND kind='eval'", (report["run_id"],))
                journal.db.commit()
            finally:
                journal.db.close()
            before = _study_count(state)
            view = views.build_view(state, profile_id=_profile["profile_id"])
            self.assertEqual(_study_count(state), before)
        self.assertEqual(view["runs"][0]["evidence_status"], "missing")
        self.assertNotEqual(view["runs"][0]["evidence_status"], "verified")
        self.assertFalse(view["runs"][0]["plotted"])
        self.assertIsNone(view["runs"][0]["mean_excess_change"])
        self.assertIsNone(view["view_spec"]["cohort_breakdown"])
        self.assertIsNone(view["view_spec"]["event_study"])
        self.assertIsNone(view["view_spec"]["pnl_drawdown"])
        self.assertTrue(view["preliminary"])
        self.assertTrue(any("not plotted" in warning for warning in view["warnings"]))
        blob = json.dumps(view["view_spec"]) + view["text_fallback"] + view["openui_lang"]
        self.assertNotIn("-0.275", blob)
        self.assertIn("missing", view["text_fallback"])
        hidden = views.build_custom_spec([{
            "run_id": "broken",
            "evidence_status": "mismatch",
            "evidence_sha256": "a" * 64,
            "dataset_id": "broken",
            "partition": "training",
            "provenance": "synthetic",
            "unit": "IV points",
            "rows": [{"event_id": "e", "date": "2024-01-01", "cohort": "c", "before": "1", "after": "10.875", "control_change": "0"}],
        }])
        self.assertEqual(hidden["runs"][0]["evidence_status"], "mismatch")
        self.assertIsNone(hidden["runs"][0]["mean_excess_change"])
        self.assertIsNone(hidden["view_spec"]["event_study"])
        self.assertTrue(hidden["warnings"])
        hidden_blob = json.dumps(hidden["view_spec"]) + hidden["text_fallback"] + hidden["openui_lang"]
        self.assertNotIn("9.875", hidden_blob)

    def test_missing_requested_run_is_explicit(self):
        with TemporaryDirectory() as name:
            state = Path(name)
            self._use_manifest(_packet_manifest(state / "packets"))
            profile, order = self._approve(state, "missing-run-idea")
            self._split(state, "packet-v1", "2024-03-04")
            report = self._ok(engine.operate(
                state, "study", parent=order["run_id"], dataset_id="packet-v1", partition="training",
            ))
            self._clear_manifest()
            view = views.build_view(state, profile_id=profile["profile_id"], run_ids=[report["run_id"], "not-a-run"])
        self.assertEqual(view["runs"][1]["run_id"], "not-a-run")
        self.assertEqual(view["runs"][1]["evidence_status"], "missing")
        self.assertIsNone(view["runs"][1]["mean_excess_change"])
        self.assertFalse(view["runs"][1]["plotted"])
        self.assertTrue(any("not-a-run" in warning and "missing" in warning for warning in view["warnings"]))
        self.assertNotIn("not-a-run", json.dumps(view["view_spec"]["historical_comparison"]))
        self.assertTrue(view["reconciliation"]["verified"])

    def test_invalid_view_does_not_write(self):
        with TemporaryDirectory() as name:
            state = Path(name)
            before = _files(state)
            with self.assertRaises(ValueError):
                views.build_view(state, view="lattice")
            self.assertEqual(_files(state), before)
        with self.assertRaises(ValueError):
            views.build_view(state, run_ids="packet-v1")
        with self.assertRaises(ValueError):
            views.build_custom_spec([], view="not-a-view")

    def test_html_has_openui_and_mcp_app_bridge(self):
        html = views.view_html()
        self.assertIn("ui/initialize", html)
        self.assertIn("ui/notifications/tool-result", html)
        self.assertIn("ui/notifications/size-changed", html)
        self.assertIn("function parseOpenUI", html)
        self.assertIn('role="tablist"', html)
        self.assertIn("ArrowLeft", html)
        self.assertIn("ArrowRight", html)
        self.assertIn("Home", html)
        self.assertIn("End", html)
        self.assertIn("jarvis_get_run", html)
        self.assertIn("renderJarvisView", html)
        self.assertIn("__JARVIS_VIEW__", html)
        self.assertIn("jarvis:render", html)
        self.assertIn("ResizeObserver", html)
        self.assertIn("HistoricalComparison", html)
        self.assertIn("0 eligible events", html)
        self.assertNotIn('<script src="http', html)
        self.assertNotIn("<script src='http", html)
        self.assertNotIn('<link href="http', html)
        self.assertNotIn("<link href='http", html)
        self.assertNotIn("https://", html)
        source = (ROOT / "kit" / "views.py").read_text(encoding="utf-8")
        self.assertNotIn("benchmark/", source)
        self.assertNotIn("colleague/", source)
        self.assertNotIn("import colleague", source)
        self.assertNotIn("from colleague", source)
        self.assertEqual(views.VIEW_RESOURCE_URI, "ui://jarvis/research-view.html")
        self.assertEqual(views.VIEW_MIME_TYPE, "text/html;profile=mcp-app")
        self.assertIn("auto", views.VIEW_KINDS)
        self.assertIn("historical_comparison", views.VIEW_KINDS)

    def test_historical_comparison_requires_matching_nonempty_units(self):
        original = {"run_id": "first", "profile_id": "idea", "partition": "training",
                    "unit": "IV points", "round_trip_cost": "0.30", "rows": _iv_rows("e", ["0.1", "0.2"])}
        for unit in ("basis points", None, ""):
            with self.subTest(unit=unit):
                revised = {**original, "run_id": "second", "unit": unit, "rows": _iv_rows("e", ["0.3", "0.7"])}
                view = views.build_custom_spec([original, revised])
                self.assertNotIn("historical_comparison", view["available_views"])
                self.assertIsNone(view["view_spec"]["historical_comparison"])
                self.assertIsNone(view["view_spec"]["round_trip_cost"])
                self.assertIsNone(view["view_spec"]["unit"])
                self.assertIn("different or missing units", view["text_fallback"])
                self.assertNotIn("Original mean", view["text_fallback"])
                self.assertTrue(all(run["plotted"] for run in view["runs"]))
                with self.assertRaisesRegex(ValueError, "not available"):
                    views.build_custom_spec([original, revised], view="historical_comparison")

    def test_narrative_preserves_one_run_in_any_requested_order(self):
        with TemporaryDirectory() as name:
            state = Path(name)
            self._use_manifest(_packet_manifest(state / "packets"))
            _, order = self._approve(state, "single-source")
            ids = []
            for dataset in ("packet-v1", "packet-v2"):
                self._split(state, dataset, "2024-03-04")
                ids.append(self._ok(engine.operate(state, "study", parent=order["run_id"], dataset_id=dataset))["run_id"])
            interpretations.record(state, operation_id="first-reading", run_id=ids[0],
                                   evidence_sha256=_fingerprint(state, ids[0]), conclusion="unsupported",
                                   rationale="Only the initial estimate cleared costs.", revisit="Check for a revised panel.")
            for selected in (ids, ids[::-1]):
                view = views.build_view(state, run_ids=selected)
                spec = view["view_spec"]
                self.assertEqual(spec["conclusion"], "inconclusive")
                self.assertIsNone(spec["rationale"])
                self.assertNotIn("Only the initial estimate", view["text_fallback"])
                self.assertNotEqual(spec["revisit"], "Check for a revised panel.")
                self.assertEqual([item["run_id"] for item in view["runs"]], selected)
            first = views.build_view(state, run_ids=ids[:1])["view_spec"]
            self.assertEqual(first["research_status"], "unsupported")
            self.assertEqual(first["conclusion"], "unsupported")
            self.assertEqual(first["rationale"], "Only the initial estimate cleared costs.")
            self.assertEqual(first["revisit"], "Check for a revised panel.")

    def test_e2_training_and_holdout_are_a_partition_pair(self):
        with TemporaryDirectory() as name:
            state = Path(name)
            self._use_manifest(_panel_manifest(state / "panels", {"panel": _iv_rows("e", ["0.2", "0.3", "0.3", "0.1", "0.4", "0.2"])}))
            profile, order = self._approve(state, "partition-pair", {**_request(), "evidence_plan": estimate()})
            self._split(state, "panel", "2025-01-03")
            training = self._ok(engine.operate(state, "study", parent=order["run_id"], dataset_id="panel"))
            self._ok(engine.operate(state, "freeze-training", run=training["run_id"], **ready(state, training["run_id"])))
            holdout = self._ok(engine.operate(
                state, "study", parent=order["run_id"], dataset_id="panel", partition="holdout",
            ))
            self._clear_manifest()
            before = _files(state)
            view = views.build_view(state, profile_id=profile["profile_id"])
            self.assertEqual(_files(state), before)

        self.assertNotEqual(view["selected_view"], "historical_comparison")
        self.assertIsNone(view["view_spec"]["historical_comparison"])
        pair = view["view_spec"]["partition_pair"]
        self.assertIsNotNone(pair)
        item = pair["pairs"][0]
        self.assertEqual(item["profile_id"], profile["profile_id"])
        self.assertEqual([row["run_id"] for row in item["training"]], [training["run_id"]])
        self.assertEqual([row["run_id"] for row in item["holdout"]], [holdout["run_id"]])
        self.assertEqual(item["training"][0]["partition"], "training")
        self.assertEqual(item["holdout"][0]["partition"], "holdout")
        self.assertEqual(item["training"][0]["mean_excess_change"], training["output"]["mean_excess_change"])
        self.assertEqual(item["holdout"][0]["mean_excess_change"], holdout["output"]["mean_excess_change"])
        text = view["text_fallback"]
        self.assertIn("## Training and holdout", text)
        self.assertIn("Training partition", text)
        self.assertIn("Holdout partition", text)
        self.assertNotIn("Original mean", text)
        self.assertNotIn("Revised mean", text)
        self.assertNotIn("Original clears", text)
        self.assertNotIn("Revised clears", text)
        self.assertNotRegex(text, r"\bNone\b")
        self.assertIn("synthetic", text)
        self.assertIn("training", text)
        self.assertIn("holdout", text)

    def test_v1_different_ideas_are_not_differenced(self):
        with TemporaryDirectory() as name:
            state = Path(name)
            controls = ["0.2", "0.3", "0.3", "0.1", "0.4", "0.2"]
            self._use_manifest(_panel_manifest(state / "panels", {
                "alpha": _iv_rows("a", controls),
                "beta": _iv_rows("b", ["0.9", "0.9", "0.9", "0.1", "0.4", "0.2"]),
            }))
            request_a = _request()
            request_a["question"] = "Idea A: does implied volatility rise around weight announcements?"
            request_a["hypothesis"] = "Implied volatility rises around weight announcements."
            request_b = _request()
            request_b["question"] = "Idea B: does implied volatility fall after index deletions?"
            request_b["hypothesis"] = "Implied volatility falls after index deletions."
            request_b["round_trip_cost"] = "0.10"
            profile_a, order_a = self._approve(state, "idea-a", request_a)
            profile_b, order_b = self._approve(state, "idea-b", request_b)
            self._split(state, "alpha", "2025-01-03")
            self._split(state, "beta", "2025-01-03")
            run_a = self._ok(engine.operate(state, "study", parent=order_a["run_id"], dataset_id="alpha"))
            run_b = self._ok(engine.operate(state, "study", parent=order_b["run_id"], dataset_id="beta"))
            self._clear_manifest()
            view = views.build_view(state, run_ids=[run_a["run_id"], run_b["run_id"]])

        self.assertIsNone(view["view_spec"]["historical_comparison"])
        self.assertIsNone(view["view_spec"]["question"])
        warning = " ".join(view["warnings"])
        self.assertIn(request_a["question"], warning)
        self.assertIn(request_b["question"], warning)
        self.assertIn(profile_a["profile_id"], warning)
        self.assertIn(profile_b["profile_id"], warning)
        self.assertIn("not differenced", warning)
        shown = {row["run_id"]: row for row in view["runs"]}
        self.assertEqual(shown[run_a["run_id"]]["mean_excess_change"], run_a["output"]["mean_excess_change"])
        self.assertEqual(shown[run_b["run_id"]]["mean_excess_change"], run_b["output"]["mean_excess_change"])
        self.assertNotIn("Original mean", view["text_fallback"])
        self.assertNotIn("Revised mean", view["text_fallback"])
        self.assertNotRegex(view["text_fallback"], r"\bNone\b")

    def test_v2_added_event_does_not_print_none(self):
        with TemporaryDirectory() as name:
            state = Path(name)
            dates = ["2025-01-01", "2025-01-02", "2025-01-03", "2025-01-03", "2025-01-07", "2025-01-08", "2025-01-09"]
            self._use_manifest(_panel_manifest(state / "panels", {
                "alpha": _iv_rows("a", ["0.2", "0.3", "0.3", "0.1", "0.4", "0.2"]),
                "alpha4": _iv_rows("a", ["0.2", "0.3", "0.3", "0.6", "0.4", "0.2", "0.1"], dates=dates),
            }))
            profile, order = self._approve(state, "added-event")
            self._split(state, "alpha", "2025-01-03")
            self._split(state, "alpha4", "2025-01-03")
            first = self._ok(engine.operate(state, "study", parent=order["run_id"], dataset_id="alpha"))
            second = self._ok(engine.operate(state, "study", parent=order["run_id"], dataset_id="alpha4"))
            self._clear_manifest()
            view = views.build_view(state, run_ids=[first["run_id"], second["run_id"]])

        historical = view["view_spec"]["historical_comparison"]
        self.assertIsNotNone(historical)
        self.assertEqual(historical["original"]["profile_id"], profile["profile_id"])
        self.assertEqual(historical["revised"]["profile_id"], profile["profile_id"])
        self.assertEqual(historical["original"]["partition"], "training")
        self.assertEqual(historical["revised"]["partition"], "training")
        self.assertNotEqual(historical["original"]["sample_size"], historical["revised"]["sample_size"])
        text = view["text_fallback"]
        self.assertNotRegex(text, r"\b(None|null|nan|NaN)\b")
        self.assertNotIn("delta_control None", text)
        self.assertNotIn("delta_excess None", text)
        self.assertNotIn("Impact on the mean None", text)
        self.assertTrue("missing" in text.casefold() or "Missing / N/A" in text)
        for blob in _spec_strings(view["view_spec"]):
            self.assertNotRegex(blob, r"\b(None|null|nan|NaN)\b")

    def test_more_than_two_runs_names_the_compared_pair(self):
        with TemporaryDirectory() as name:
            state = Path(name)
            panels = {
                "p1": _iv_rows("a", ["0.2", "0.3", "0.3", "0.1", "0.4", "0.2"]),
                "p2": _iv_rows("b", ["0.4", "0.4", "0.4", "0.1", "0.4", "0.2"]),
                "p3": _iv_rows("c", ["0.5", "0.5", "0.5", "0.1", "0.4", "0.2"]),
            }
            self._use_manifest(_panel_manifest(state / "panels", panels))
            profile, order = self._approve(state, "three-runs")
            reports = []
            for dataset_id in ("p1", "p2", "p3"):
                self._split(state, dataset_id, "2025-01-03")
                reports.append(self._ok(engine.operate(
                    state, "study", parent=order["run_id"], dataset_id=dataset_id, partition="training",
                )))
            self._clear_manifest()
            view = views.build_view(state, profile_id=profile["profile_id"])

        historical = view["view_spec"]["historical_comparison"]
        self.assertEqual(view["selected_view"], "historical_comparison")
        self.assertEqual(historical["compared_run_ids"], [reports[0]["run_id"], reports[2]["run_id"]])
        self.assertEqual(historical["other_run_ids"], [reports[1]["run_id"]])
        self.assertIn(reports[0]["run_id"], historical["comparison_note"])
        self.assertIn(reports[2]["run_id"], historical["comparison_note"])
        self.assertIn("other run", historical["comparison_note"])
        self.assertIn(historical["comparison_note"], view["text_fallback"])
        self.assertNotRegex(view["text_fallback"], r"\bNone\b")

    def test_one_bad_run_does_not_abort_the_view(self):
        with TemporaryDirectory() as name:
            state = Path(name)
            self._use_manifest(_panel_manifest(state / "panels", {
                "good": _iv_rows("g", ["0.2", "0.3", "0.3", "0.1", "0.4", "0.2"]),
                "also": _iv_rows("h", ["0.4", "0.4", "0.4", "0.1", "0.4", "0.2"]),
            }))
            profile, order = self._approve(state, "mixed-runs")
            self._split(state, "good", "2025-01-03")
            self._split(state, "also", "2025-01-03")
            good = self._ok(engine.operate(state, "study", parent=order["run_id"], dataset_id="good"))
            bad = self._ok(engine.operate(state, "study", parent=order["run_id"], dataset_id="also"))
            stale = json.loads(json.dumps(outcomes.findings(state, profile_id=profile["profile_id"])))
            with closing(sqlite3.connect(state / "journal.sqlite3")) as db:
                raw = json.loads(db.execute("SELECT output FROM runs WHERE id=?", (bad["run_id"],)).fetchone()[0])
                raw["mean_excess_change"] = "9.99"
                db.execute("UPDATE runs SET output=? WHERE id=?", (json.dumps(raw), bad["run_id"]))
                db.commit()
            self._clear_manifest()
            view = views.build_view(state, profile_id=profile["profile_id"])
            warnings = []
            models = views._models_from_findings(state, stale, warnings)
            self._clear_manifest()
            with closing(sqlite3.connect(state / "journal.sqlite3")) as db:
                payload = json.loads(db.execute("SELECT input FROM runs WHERE id=?", (bad["run_id"],)).fetchone()[0])
                payload["rows"][0]["iv_before"] = "not-a-number"
                db.execute("UPDATE runs SET input=? WHERE id=?", (json.dumps(payload), bad["run_id"]))
                db.commit()
            guarded = views._assemble(
                views._models_from_findings(state, stale, []),
                view="auto", profile=None, status=None, priority=None, warnings=[], stored_rows=True,
            )

        shown = {row["run_id"]: row for row in view["runs"]}
        self.assertIn(good["run_id"], shown)
        self.assertIn(bad["run_id"], shown)
        self.assertTrue(shown[good["run_id"]]["plotted"])
        self.assertEqual(shown[good["run_id"]]["mean_excess_change"], good["output"]["mean_excess_change"])
        self.assertFalse(shown[bad["run_id"]]["plotted"])
        self.assertIsNone(shown[bad["run_id"]]["mean_excess_change"])
        self.assertNotEqual(shown[bad["run_id"]]["evidence_status"], "verified")
        self.assertIn(bad["run_id"], " ".join(view["warnings"]))
        self.assertNotIn("9.99", view["text_fallback"])
        self.assertIn("0.7333", view["text_fallback"])
        self.assertNotIn(good["output"]["mean_excess_change"], view["text_fallback"])
        self.assertEqual(sum(model["plot"] for model in models), 2)
        guarded_runs = {row["run_id"]: row for row in guarded["runs"]}
        self.assertTrue(guarded_runs[good["run_id"]]["plotted"])
        self.assertFalse(guarded_runs[bad["run_id"]]["plotted"])
        self.assertIsNone(guarded_runs[bad["run_id"]]["mean_excess_change"])
        self.assertNotIn("9.99", guarded["text_fallback"])
        self.assertNotRegex(guarded["text_fallback"], r"\bNone\b")

    def test_seeded_view_numbers_match_an_independent_decimal(self):
        rng = random.Random(20261217)
        rows = _random_rows(rng)
        single = [_random_rows(rng, count=1, cohorts=("solo",))[0]]
        record = _custom_record("random-main", rows, "profile-main")
        alone = _custom_record("random-one", single, "profile-one")
        view = views.build_custom_spec(
            [record, alone],
            horizons=[{"cohort": "t+5", "events": 0, "mean_excess_change": None, "status": "zero_eligible_events"}],
        )
        self.assertFalse(view["reconciliation"]["independent"])
        self.assertIn("not independent", view["reconciliation"]["reason"])
        _assert_independent_numbers(self, view, {
            "random-main": _independent_panel(rows),
            "random-one": _independent_panel(single),
        })
        self.assertNotRegex(view["text_fallback"], r"\b(None|null|nan|NaN)\b")
        for blob in _spec_strings(view["view_spec"]):
            self.assertNotRegex(blob, r"\b(None|null|nan|NaN)\b")
        self.assertIn("Missing / N/A", view["text_fallback"])
        self.assertIn("0 eligible events", view["text_fallback"])
        with TemporaryDirectory() as name:
            state = Path(name)
            complete = [row for row in _random_rows(random.Random(20261218), count=4, cohorts=("alpha", "alpha", "beta", "beta"), allow_missing=False)]
            self._use_manifest(_panel_manifest(state / "panels", {"drawn": complete}))
            _profile, order = self._approve(state, "drawn-panel")
            self._split(state, "drawn", "2025-01-03")
            report = self._ok(engine.operate(state, "study", parent=order["run_id"], dataset_id="drawn", partition="training"))
            self._clear_manifest()
            journal = views.build_view(state, run_ids=[report["run_id"]])
        training_rows = [row for row in complete if row["date"] <= "2025-01-03"]
        expected = _independent_panel(training_rows)
        self.assertEqual(report["output"]["mean_excess_change"], expected["mean"])
        self.assertTrue(journal["reconciliation"]["verified"])
        self.assertTrue(journal["reconciliation"]["recomputed_from_stored_rows"])
        self.assertTrue(journal["reconciliation"]["independent"])
        _assert_independent_numbers(self, journal, {report["run_id"]: expected})
        self.assertNotRegex(journal["text_fallback"], r"\b(None|null|nan|NaN)\b")
