"""Practise an incident and the recovery from it, only in disposable copies with made-up data.

    python -B release/drill.py --bundle clients/claude/jarvis.mcpb --sha256 DIGEST [--limits FILE]

It installs the bundle with exactly this digest, lets a build with a planted fault take its place, and checks that the
fault is detected, traced and blocked. Then it restores the approved bundle and checks what must have survived. It never
opens your journal, registry or policy, and it falls back to no other bundle. Every step reports its seconds. With
--limits they are compared with "drill" in a file like the one JARVIS_LIMITS_FILE names. Without, no limit is claimed.
"""
import argparse
from collections import Counter
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
import unittest
from zipfile import BadZipFile, ZipFile
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "behavior_tests")]
import blind_reference  # noqa: E402
from holdout_fixtures import dump, known  # noqa: E402
from policy_support import ANA, BEN, CUTOFF, OPEN_DATA, FundCase  # noqa: E402
from spec_support import specified  # noqa: E402

RECIPE = "recipes/paired_event_change.py"
# The same mistake in the method and in the engine's own trace, as one author would make it.
FAULT = ((RECIPE, "excess[event] = change - benchmark", "excess[event] = change + benchmark"),
         (RECIPE, "!= sum(changes) - sum(benchmarks)", "!= sum(changes) + sum(benchmarks)"),
         ("kit/specification.py", "excess = change - compared", "excess = change + compared"))
# Runs inside one installed copy, so every answer comes from the code of that copy.
DRIVER = """
import json, sqlite3, sys
sys.path.insert(0, ".")
from kit import blind, engine, gate, monitoring, outcomes, readiness, standing
state, action, values = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
calls = {"standing": lambda: standing.listed(state), "incident": lambda: standing.open_incident(state, **values), "preflight": lambda: monitoring.preflight(state, **values),
         "monitor": lambda: monitoring.report(state), "record-alerts": lambda: monitoring.record_alerts(state), "blind-packet": lambda: blind.packet(state, **values),
         "blind-compare": lambda: blind.compare(state, values), "attach-log": lambda: readiness.attach_log(state, **values), "check-study": lambda: readiness.check(state, **values), "journal": lambda: {item["run_id"]: item["evidence_status"] for item in outcomes.findings(state)}}
try:
    result = gate.run(state, "cli:" + action, calls.get(action) or (lambda: engine.operate(state, action, session=gate.current(), **values)),
                      study=values if action == "study" else None)
except (ValueError, OSError, sqlite3.Error) as exc:
    sys.exit(str(exc))
if isinstance(result, dict) and result.get("status") == "failed":
    sys.exit(result["output"]["error"])
print(json.dumps(result))
"""


class Unusable(ValueError):
    """The bundle cannot be used. The message is all a person needs."""


def plant(folder):
    """Change the method in one copy, as if the wrong version had passed its review."""
    def recipe():
        return hashlib.sha256((folder / RECIPE).read_bytes()).hexdigest().encode()

    reviewed = recipe()
    for name, old, new in FAULT:
        text = (folder / name).read_bytes().decode("utf-8")
        if text.count(old) != 1:
            raise ValueError(f"{name} has changed. Update the fault that this drill plants.")
        (folder / name).write_bytes(text.replace(old, new).encode("utf-8"))
    for name in ("recipes/catalog.json", "kit/calculations.py"):
        (folder / name).write_bytes((folder / name).read_bytes().replace(reviewed, recipe()))


def install(bundle, digest, folder):
    """Unpack exactly the bundle with this digest. Another file is refused, and nothing takes its place."""
    try:
        found = hashlib.sha256(Path(bundle).read_bytes()).hexdigest()
    except OSError as exc:
        raise Unusable(f"{bundle} cannot be read ({exc.strerror or exc}). Nothing was restored. Find the approved bundle.") from None
    if found != digest:
        raise Unusable(f"{bundle} has the digest {found} and not {digest}. Nothing was restored. Find the approved bundle.")
    try:
        with ZipFile(bundle) as archive:
            archive.extractall(folder)
    except (BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError, OSError) as exc:
        raise Unusable(f"{bundle} has the given digest and cannot be unpacked ({exc}). Nothing was restored. Find an undamaged copy and its digest.") from None
    missing = [name for name in ("server.py", "kit/engine.py", RECIPE) if not (folder / name).is_file()]
    if missing:
        raise Unusable(f"{bundle} has the given digest and is no Jarvis bundle: it has no {', '.join(missing)}. Nothing was restored. Find the approved bundle.")
    return folder


class Drill(FundCase):
    """The made-up fund of the tests, whose commands run in whichever copy is installed."""
    bundle = digest = None

    def runTest(self):
        self.steps, self.subjects, self.problem = [], {}, None
        try:
            self.practise()
        except Unusable as exc:
            self.problem = str(exc)
        finally:
            self.clock = None

    def step(self, name, **facts):
        moment = time.perf_counter()
        self.steps.append({"step": name, "seconds": round(moment - self.clock, 3), **facts})
        self.clock = moment

    def cli(self, action, values=None):
        done = subprocess.run([sys.executable, "-B", "-c", DRIVER, str(self.state), action, json.dumps(values or {})], cwd=self.tree,
                              env=os.environ, capture_output=True, text=True, encoding="utf-8")
        return done.returncode, done.stdout or done.stderr

    def approve_build(self, digest):
        self.policy["approved_build"] = digest
        self.install()

    def ordered(self, idea, earlier=0):
        """Declare all relevant earlier attempts, including distinct questions on the same design."""
        request = json.loads((ROOT / "examples/index-request.json").read_text(encoding="utf-8"))
        request.update(hypothesis=f"The {idea} idea predicts a change.", question=f"What does the {idea} idea show?",
                       validation_criteria={"min_sample_size": 1, "mean_excess_above": "0.1"}, round_trip_cost="0.10")
        request = specified(request, CUTOFF)
        request["evidence_plan"]["attempts_elsewhere"]["count"] = earlier
        draft = self.ok("framing", {"request": request, "operation_id": "draft-" + idea, "topic": "index-options"})
        approved = self.ok("approve", {"parent": draft["run_id"], "hash": draft["output"]["brief_sha256"], "reviewer": "x"})
        return self.ok("order", {"parent": approved["run_id"]})["run_id"]

    def studied(self, order, name="fomc"):
        study = {"parent": order, "dataset_id": name, "partition": "training"}
        self.subjects[order] = study, self.wanted(self.cli("study", study)[1])
        self.decide(self.subjects[order][1])
        return self.ok("study", study)

    def freeze(self, run):
        """Open the holdout of a training run as a person does: a second calculation, a statement about earlier work, the check with its warnings, the signature."""
        self.assertEqual(self.checked(run), "agreed")
        self.ok("attach-log", {"training_run_id": run["run_id"], "nothing_to_add": True, "person": "Ana"})
        found = self.ok("check-study", {"training_run_id": run["run_id"]})
        self.assertEqual(found["blockers"], [])
        # Ana plays the person who reads each warning and accepts it.
        self.signed("freeze-training", {"run": run["run_id"], "readiness_sha256": found["readiness_sha256"], "person": "Ana", "accepted_warnings": sorted({item["code"] for item in found["warnings"]})})

    def opened(self, order):
        """A holdout study on the frozen choices, with its signed decisions. Returns whether the holdout was new."""
        study = {"parent": order, "dataset_id": "final", "partition": "holdout"}
        return self.signed("study", study)["output"]["exposure"]["holdout_freshness"]

    def signed(self, action, values, *, refused_for=None):
        """Run a command and have signed what it asks for. A decision holds once, so a repeat needs new ones."""
        subjects = self.subjects.setdefault((action, json.dumps(values)), [])
        for subject in subjects:
            self.decide(subject)
        for _ in range(3):
            code, text = self.cli(action, values)
            if "Reason code: authorisation_required." not in text:
                break
            subjects.append(self.wanted(text))
            self.decide(subjects[-1])
        if refused_for is not None:
            self.assertEqual(code, 1, text)
            self.assertIn(refused_for, text)
            return
        self.assertEqual(code, 0, text)
        return json.loads(text)

    def refused(self, order):
        """What a study with a fresh signed decision is told. A signature does not outweigh a withdrawal or a wrong build."""
        study, subject = self.subjects[order]
        self.decide(subject)
        code, text = self.cli("study", study)
        self.assertEqual(code, 1)
        self.assertIn("This study was not started", text)
        return text

    def checked(self, run):
        """What an independent calculation says about a result."""
        answer = blind_reference.answer(self.ok("blind-packet", {"run_id": run["run_id"]}))
        return self.ok("blind-compare", answer)["outcome"]

    def snapshot(self):
        """Check the current commit separately from the rows that must survive."""
        register = self.root / "register" / "shared.sqlite3"
        state, shared = dump(self.state), dump(register.parent)
        head = shared["shared.sqlite3:history_head"]
        self.assertEqual(len(head), 1)
        token, revision = head[0]
        self.assertRegex(token, r"^[0-9a-f]{64}\Z")
        self.assertRegex(revision, r"^[0-9a-f]{32}\Z")
        looks = shared["shared.sqlite3:looks"]
        self.assertTrue(looks)
        self.assertEqual(sorted(row[0] for row in looks), list(range(1, len(looks) + 1)))
        seq, look, _, _, part, _ = max(looks)
        # dump also exposes the configured register as exposure.sqlite3 in both folders.
        for tables, prefix in ((state, "exposure.sqlite3:"), (shared, "exposure.sqlite3:"), (shared, "shared.sqlite3:")):
            self.assertEqual(tables.pop(prefix + "history_head"), head)
            self.assertEqual(tables[prefix + "register_identity"], [[token]])
            self.assertEqual(tables[prefix + "checkpoint_writer"], [])
            self.assertCountEqual(tables[prefix + "looks"], looks)
        latest = register.name + ".latest"
        for suffix, table, expected in (
                (".checkpoint", "last_commit", (1, token, seq, look, part, latest, revision)),
                (".latest", "history_head", (token, revision))):
            path = register.with_name(register.name + suffix)
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                self.assertEqual(db.execute(f"SELECT * FROM {table}").fetchall(), [expected], path.name)
        return (state, shared), revision

    def check_progress(self, before, after):
        old_tables, previous = before
        new_tables, current = after
        self.assertNotEqual(current, previous, "New reservations did not advance the commit")
        for old, new in zip(old_tables, new_tables, strict=True):
            for name, rows in old.items():
                if not name.endswith(":sqlite_sequence"):
                    missing = Counter(map(tuple, rows)) - Counter(map(tuple, new[name]))
                    self.assertFalse(missing, f"{name} lost or changed a row")
        key = "shared.sqlite3:looks"
        self.assertGreater(len(new_tables[1][key]), len(old_tables[1][key]))
        key = "journal.sqlite3:attempts"
        attempts = len(old_tables[0][key]), len(new_tables[0][key])
        self.assertGreater(attempts[1], attempts[0])
        return attempts

    def practise(self):
        self.clock = time.perf_counter()
        approved = self.tree = install(self.bundle, self.digest, self.root / "approved")
        self.register("other", known("CCC"), OPEN_DATA, "internal")
        self.register("final", known("DDD"), OPEN_DATA, "internal")
        for name in ("fomc", "other", "final"):
            self.ok("split-dataset", {"dataset_id": name, "training_through": CUTOFF, "date_column": "date"})
        first = self.ordered("first")
        good_build = self.ok("preflight", {"order_id": first, "names": ["fomc"]})["running_build"]
        self.approve_build(good_build)
        good = self.studied(first)
        self.assertEqual(self.checked(good), "agreed")
        frozen = self.ordered("frozen", earlier=1)
        self.freeze(self.studied(frozen, "final"))
        self.assertEqual(self.opened(frozen), "fresh")
        proposal = {"order_id": frozen, "names": ["final"], "partition": "holdout"}
        look = self.ok("preflight", proposal)["checks"]["holdout"]["reason"]
        self.assertIn("was used 1 time(s) before", look)
        self.assertNotEqual(self.opened(frozen), "fresh")
        self.revoke(who=BEN)
        self.step("install the approved bundle and work with it", bundle_sha256=self.digest, build=good_build,
                  exploratory_repeat=look)

        faulty = self.root / "faulty"
        shutil.copytree(approved, faulty)
        plant(faulty)
        self.tree = faulty
        found = self.ok("preflight", {"order_id": first, "names": ["fomc"]})
        self.assertFalse(found["may_start"])
        bad_build = found["running_build"]
        self.step("plant a fault: the running build is not the approved one", build=bad_build, blocked=found["checks"]["approved_build"]["reason"])

        self.approve_build(bad_build)  # Somebody approves the wrong build, so only its results can give it away.
        failing = self.ordered("second")
        bad = self.studied(failing)
        self.assertNotEqual(bad["output"]["mean_excess_change"], good["output"]["mean_excess_change"])
        self.assertEqual(self.checked(bad), "disagreed")
        alerts = self.root / "alerts"
        alerts.mkdir()
        (self.root / "limits.json").write_text(json.dumps({"schema": "jarvis-limits/1", "window_days": 1, "tell": ["head of research", "portfolio manager"], "metrics": {
            "blind_disagreements": {"limit": 0, "owner": "head of research", "response": "Open an incident for the build."}}}), encoding="utf-8")
        os.environ.update(JARVIS_LIMITS_FILE=str(self.root / "limits.json"), JARVIS_ALERT_DIR=str(alerts))
        self.assertEqual(self.ok("record-alerts")["failed"], [])
        self.assertEqual(len(list(alerts.iterdir())), 1)
        self.step("detect: an independent calculation disagrees and an alert is written", result=bad["output"]["mean_excess_change"],
                  expected=good["output"]["mean_excess_change"])

        incident = self.ok("incident", {"kind": "build", "subject": bad_build, "reason": "The benchmark is added and not subtracted.", "by": "x"})
        self.assertEqual([entry["run_id"] for entry in incident["affected"]["runs"]], [bad["run_id"]])
        # The faulty build may not replay what another build calculated. That is no suspension.
        shown = self.ok("journal")
        self.assertEqual([name for name, state in shown.items() if state == "suspended"], [bad["run_id"]])
        self.assertIn("withdrawn or suspended", self.refused(failing))
        self.step("trace and block: only the result of the faulty build is suspended", affected=[bad["run_id"]], tell=incident["people_to_tell"])

        self.approve_build(good_build)
        self.tree = approved
        other = self.studied(self.ordered("unrelated"), "other")
        self.assertEqual(self.checked(other), "agreed")
        self.step("unrelated work goes on in the approved build while the incident is open", run=other["run_id"])

        before = self.snapshot()
        self.tree = install(self.bundle, self.digest, self.root / "restored")
        restored = self.ok("preflight", {"order_id": first, "names": ["fomc"]})
        self.assertEqual((restored["running_build"], restored["may_start"]), (good_build, True))
        self.step("restore the approved bundle by its digest", build=restored["running_build"])

        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        shown = self.ok("journal")
        self.assertEqual([shown[run["run_id"]] == "verified" for run in (good, other, bad)], [True, True, False])
        self.assertIn("standing", self.ok("show", {"run": bad["run_id"]}))
        self.step("the journal opens, old results verify and the faulty one is still not in good standing")

        self.tree = faulty
        self.assertIn("approves", self.refused(failing))
        self.tree = self.root / "restored"
        again = self.studied(self.ordered("third"))
        self.assertEqual((again["output"]["mean_excess_change"], self.checked(again)), (good["output"]["mean_excess_change"], "agreed"))
        self.step("the faulty build is refused and the same question gives the right result", result=again["output"]["mean_excess_change"])

        # Restoring the build must retain the earlier looks. Additional
        # attempts now make that same plan ineligible even for a repeat.
        previous = self.snapshot()
        stale = self.ok("preflight", proposal)["checks"]["holdout"]
        self.assertEqual(stale["status"], "failed")
        self.assertIn("3 earlier attempts", stale["reason"])
        self.assertIn("plan states 1", stale["reason"])
        self.signed("study", {"parent": frozen, "dataset_id": "final", "partition": "holdout"},
                    refused_for="3 earlier attempts")
        self.assertEqual(self.snapshot()[0][1]["shared.sqlite3:looks"], previous[0][1]["shared.sqlite3:looks"])
        self.step("the stale plan cannot open data after additional attempts", check=stale["reason"])

        with self.as_user(BEN):
            self.assertIn("Reason code: grant_missing.", self.cli("show", {"run": good["run_id"]})[1])
        self.assertEqual(os.environ["JARVIS_PRINCIPAL"], ANA)
        attempts = self.check_progress(before, self.snapshot())
        self.step("the revoked grant stays revoked, and no attempt or look at data was lost", attempts_before=attempts[0], attempts_after=attempts[1])


def practise(bundle, digest, limits=None):
    """Run the drill. Returns its report. A step that fails is the last one listed."""
    case = Drill()
    case.bundle, case.digest = Path(bundle).resolve(), digest
    result = unittest.TestResult()
    try:
        case.run(result)
    finally:
        unittest.case.doModuleCleanups()
    problems = [case.problem] if getattr(case, "problem", None) else [text for _, text in (*result.errors, *result.failures)]
    steps, limits = getattr(case, "steps", []), limits or {}
    for step in steps:
        if step["step"] in limits:
            step.update(limit=limits[step["step"]], within=step["seconds"] <= float(limits[step["step"]]))
    late = [step["step"] for step in steps if step.get("within") is False]
    unused = sorted(set(limits) - {step["step"] for step in steps})
    return {"passed": not problems and not late and not unused, "steps": steps, "total_seconds": round(sum(step["seconds"] for step in steps), 3),
            "limits": "compared where given" if limits else "not set", **({"too_slow": late} if late else {}),
            **({"limits_without_a_step": unused} if unused else {}), **({"problem": problems[0]} if problems else {})}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--sha256", required=True, help="Digest of the approved bundle, from the release record and not from the file itself")
    parser.add_argument("--limits", type=Path)
    args = parser.parse_args(argv)
    limits = json.loads(args.limits.read_text(encoding="utf-8")).get("drill") if args.limits else None
    report = practise(args.bundle, args.sha256, limits)
    print(json.dumps(report, indent=2))
    return int(not report["passed"])


if __name__ == "__main__":
    sys.exit(main())
