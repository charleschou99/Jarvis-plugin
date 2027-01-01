"""The research records as one graph of nodes and edges, made again from the stored records for every answer.

It reads saved records without running archived or private methods. For a portfolio with
period costs it also checks the saved inputs against the bundled calculation. A match
still means ``recorded``. ``jarvis_recall`` is the separate study replay.

What never comes in: rows of a dataset, a number of a holdout or of a study that was given out for an independent calculation, the later
periods of a search, the reason of a withdrawal, what a reviewer objected, and words from chats, corrections and daily reviews. A lesson from a daily review shows its words only if they are Jarvis's own.
The words of a lesson from a trial are withheld. The reasons in a conclusion or a request for changes are withheld when they are about such a study, or were written about its idea later:
they can quote the result. In doubt they are withheld.
Known limit: ideas, briefs, objectives and hypotheses are shown as written, and the error of a failed training study can name a trade or a day.

One damaged record becomes a node with the state ``damaged`` or a line in ``missing``. It never hides another one.
"""
from contextlib import closing, suppress
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from daily import lessons, memory, reflection
from graph.query import INVENTED
from kit import archive, blind, datasets, gate, identity, interpretations, objections, outcomes, period_execution, plan, profiles, scope, standing
from kit.store import Journal, digest, encode, loads
from lab import report, service
from lab.engine import Evaluator, Job, Lab


WORST = ("damaged", "withdrawn", "suspended", "not_in_good_standing")
OUTCOMES = ("ok", "failed", "interrupted", "running", "refused")
ENDED = {"running": "running", "failed": "failed", "stopped": "interrupted", "finished": "ok", "exhausted": "ok"}  # A job that waits or is open has no outcome yet.
PAIRS = 200  # Contradictions of one revision that are drawn pair by pair. Above this only the newest study of each side is compared.
OUTSIDE = ("subject", "measure", "method", "topic_subject", "topic_history_only", "topic_undeclared")  # The refusals of kit/scope.py that mean: not finance.
STANCE = {"promising": 1, "validated": 1, "unsupported": -1}
UNCOUNTED = "The register of attempts cannot be read, so what was tried before this study is unknown."
CLOSED = "No number is shown here. jarvis_recall opens the record. Whoever has seen a holdout result and then changes the idea has used that holdout up."
APART = "Its numbers were not compared with other studies."
UNUSED = ("mechanism", "falsifier", "assumptions", "acceptance", "splits")  # Parts of a brief that change no number on given rows.
WITHHELD = "The reasons are not shown here, because they can repeat a held-out result. jarvis_recall opens the record."
REVIEWED = {"open": "A reviewer objected, and a person still has to decide about it.", "objection_accepted": "A person agreed with an objection of a reviewer, so this design cannot go on as it is.",
            "answered": "Every objection of a reviewer was answered. That approves nothing."}
UNREADABLE = "This record cannot be read or does not fit its stored hashes. Do not rely on it."
PLAIN = {"idea": "An idea is a question, not evidence.", "decision": "A decision about a brief says nothing about its result.",
         "conclusion": "A conclusion is somebody's reading of a study. The study is the evidence.", "lesson": "A lesson is about how to work, not about a market.",
         "dataset": "Data is not a result.", "method": "A method is not a result.", "market": "A market is not a result.", "job": "A search is not a result. Its experiments are exploratory.",
         "experiment": "An experiment is exploratory: one of many tries on synthetic research days.",
         "study_experiment": "An experiment is exploratory: one of many tries on the research periods of one dataset.", "formula": "A formula is not a result."}


def project(state, *, python=None, data=None):
    """``python`` and ``data`` replace the host's settings for the research jobs, which only tell whether a job is outdated."""
    if gate.configured():
        return {"nodes": {}, "edges": {}, "missing": ["The graph is switched off while an access policy is configured."]}
    return _Projection(Path(state), python, data).made()


def text(value, limit=None):
    """Any stored value as text that can be sent on."""
    value = value if isinstance(value, str) else "" if value is None else str(value)
    value = value.encode("utf-8", "replace").decode("utf-8").strip()
    return value if limit is None or len(value) <= limit else value[:limit - 1] + "…"


def short(value):
    return digest(value)[:32]


def calls(tool, **arguments):
    return {"tool": tool, "arguments": arguments}


def said(who, name=None, by=None):
    by = by if isinstance(by, dict) else {}
    return {"said_by": who, "name": text(name, 100) or None, "client": by.get("client"), "model": by.get("model")}


def number(name, value, unit=None):
    """One entry of ``numbers``, or None if the value is no finite number."""
    with suppress(ValueError, TypeError, OverflowError):
        found = report.number(value if type(value) is int else float(value)) if not isinstance(value, bool) else None
        return None if found is None else {"name": text(name, 100), "value": value if type(value) is int else found, "unit": text(unit, 60) or None}


def headline(output):
    """The main numbers of a study result."""
    unit, rates = output.get("unit"), output.get("fill_rates")
    found = [number("sample_size", output.get("n"), "observations"), *(number(name, output.get(name), unit) for name in ("mean_excess_change", "mean_excess"))]
    for metric in output["metrics"][:8] if isinstance(output.get("metrics"), list) else ():
        if isinstance(metric, dict):
            found.append(number(metric.get("key"), metric.get("value"), metric.get("unit")))
    for horizon, rate in rates.items() if isinstance(rates, dict) else ():
        if isinstance(rate, dict):
            found.append(number(f"fill_rate_{horizon}", rate.get("rate"), unit))
    return list({one["name"]: one for one in found if one}.values())


def main_result(output):
    """(name, value) of the one number that a study is about, or None if its result does not say which one that is."""
    found = [(name, output[name]) for name in ("mean_excess_change", "mean_excess") if output.get(name) is not None][:1]
    metrics = output["metrics"] if isinstance(output.get("metrics"), list) else ()
    found = found or [(metric.get("key"), metric.get("value")) for metric in metrics if isinstance(metric, dict) and metric.get("unit") == output.get("unit")]
    with suppress(ArithmeticError, ValueError, TypeError):
        (name, value), = found
        value = Decimal(str(value))
        return (text(name, 100), value) if value.is_finite() else None


def threshold(brief):
    """(kind, value) of the acceptance rule of a brief, or None."""
    with suppress(ArithmeticError, ValueError, TypeError, AttributeError, KeyError):
        rule = (brief.get("specification") or {}).get("acceptance") or {}
        if rule.get("kind") not in ("mean_above", "mean_at_least"):
            rule = {"kind": "mean_above", "value": (brief.get("validation_criteria") or {})["mean_excess_above"]}
        return rule["kind"], Decimal(str(rule["value"]))
    return None


def connect(path):
    """Open a database so that not even a side file is written."""
    with open(path, "rb") as source:
        head = source.read(20)
    way = "?mode=ro"
    if head[18:20] == b"\x02\x02":  # Write-ahead logging, which Jarvis never sets. Even a reader would make files.
        log = Path(f"{path}-wal")
        if log.is_file() and log.stat().st_size:
            raise sqlite3.OperationalError("unfinished write-ahead log")
        way += "&immutable=1"
    db = sqlite3.connect(path.resolve().as_uri() + way, uri=True, timeout=15)
    db.row_factory = sqlite3.Row
    db.text_factory = lambda raw: raw.decode("utf-8", "replace")  # A damaged letter damages its record, not the whole answer.
    return db


class Records(Journal):
    """One snapshot of the journal. ``outcomes`` reads through it, so what many studies share is read and hashed once."""

    def __init__(self, path):
        self.timeout = self.deadline = self.replays = None
        self.db = connect(path)
        try:
            self.db.execute("BEGIN")
            self.tables = {row[0] for row in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        except BaseException:
            self.db.close()
            raise
        self.known, self.sealed, self.parts, self.spans, self.events, self.broken = {}, {}, {}, {}, {}, set()
        self.archive = archive.Archive(self)
        # Later events are outside the study receipt. Even those whose words
        # are never projected must be readable before showing the study.
        self.damaged_events = {row[0] for row in self.rows("events", "SELECT DISTINCT run_id FROM events WHERE "
                                                         "CASE WHEN json_valid(details) THEN json_type(details) != 'object' ELSE 1 END")}
        for row in self.rows("events", "SELECT seq, at, run_id, kind, details FROM events WHERE kind IN ('eval','blind_packet','blind_comparison','blind_resolution','review_objections','review_resolution') ORDER BY seq"):
            self.events.setdefault(row["run_id"], []).append(row)
        self.receipts = dict(map(tuple, self.rows("outcome_receipts", "SELECT run_id, source_sha256 FROM outcome_receipts")))
        self.index = {row["run_id"]: row for row in self.rows("outcome_index", "SELECT * FROM outcome_index")}
        self.links = dict(map(tuple, self.rows("method_archive_links", "SELECT run_id, closure_sha256 FROM method_archive_links WHERE origin='study'")))

    def rows(self, table, query):
        """An older journal has fewer tables. A damaged file gives what it still can."""
        found = []
        try:
            for row in self.db.execute(query) if table in self.tables else ():
                found.append(row)
        except sqlite3.DatabaseError:
            self.broken.add(table)
        return found

    def get(self, run_id):
        if run_id not in self.known:
            run = super().get(run_id)
            if run["action"] == "study":
                return run
            self.known[run_id] = run
        return self.known[run_id]

    def entries(self, run_id=None):
        for row in self.events.get(run_id, ()):
            yield {"seq": row["seq"], "at": row["at"], "kind": row["kind"], "details": loads(row["details"])}

    def uncounted(self):
        """The studies whose place in the register of attempts is unknown, because it cannot be read. ``jarvis_recall`` stops there too."""
        if "attempts" not in self.tables:
            return set()
        covered = {row[0] for row in self.rows("attempts", "SELECT id FROM attempts WHERE source='study'")}
        ended = {row[0]: row[1] for row in self.rows("attempt_events", "SELECT attempt, details FROM attempt_events WHERE kind='ended' ORDER BY seq")}
        try:
            if not {"attempt_events", "attempt_keys"} <= self.tables or self.broken & {"attempts", "attempt_events"}:
                raise ValueError
            self.db.execute("SELECT count(key), count(attempt) FROM attempt_keys").fetchone()
            for details in ended.values():
                loads(details)["ending"]
        except (sqlite3.Error, ValueError, KeyError, TypeError):
            return covered if "attempts" not in self.broken else {row[0] for row in self.rows("runs", "SELECT id FROM runs WHERE action='study'")}
        return set()

    def text_of(self, run_id):
        """A record behind a study as the receipt hashes it."""
        if run_id not in self.sealed:
            self.sealed[run_id] = encode(self.get(run_id))
        return self.sealed[run_id]

    def part(self, name, role):
        """(split, partition, stored rows as text) if the rows are exactly those that the split pinned."""
        if (name, role) not in self.parts:
            split = datasets.split_record(self, name)
            part = split["partitions"][role]
            row = self.db.execute("SELECT rows FROM dataset_partitions WHERE id=?", (part["partition_id"],)).fetchone()
            if sha256(row["rows"].encode()).hexdigest() != part["sha256"]:
                raise ValueError
            self.parts[name, role] = encode(split), encode(part), row["rows"]
        return self.parts[name, role]

    def span(self, provenance):
        """The dates of a partition, as ``outcomes`` puts them into the index."""
        key = provenance["dataset_id"], provenance["role"]
        if key not in self.spans:
            run = {"status": "ok", "output": None, "input": {"rows": loads(self.part(*key)[2]), "input_provenance": {"observations": provenance}}}
            try:
                self.spans[key] = outcomes._coverage(outcomes.observation_dates(self, run))
            except (ValueError, TypeError, AttributeError, KeyError):
                self.spans[key] = {"start": None, "end": None}
        return self.spans[key]

    def quickly(self, row):
        """(finding, run without its rows) if the stored text of a study is, byte for byte, what its receipt and index hold. Otherwise None.

        ``outcomes`` hashes the parsed record written out again. The same text is composed here from the stored pieces. If its hash is
        the one of the receipt, it is the text that passed every check when the receipt was made. Anything else goes the long way.
        """
        with suppress(ValueError, TypeError, AttributeError, KeyError, IndexError):
            run_id, held, index = row["id"], self.receipts[row["id"]], self.index[row["id"]]
            check, = [event["details"] for event in self.events[run_id] if event["kind"] == "eval"]
            order = self.get(row["parent"])
            approved = self.get(order["parent"])
            if row["status"] == "running" or [self.get(name)["action"] for name in (order["id"], approved["id"], approved["parent"])] != ["order", "approve", "framing"]:
                return None
            raw = {name: row[name] or "null" for name in ("input", "output", "telemetry")}
            output, light = loads(raw["output"]), raw["input"]
            if "input_provenance" in output:
                provenance = output["input_provenance"]
                for kind, item in provenance.items():
                    name = "rows" if kind == "observations" else kind
                    light = light.replace(f'"{name}":' + self.part(item["dataset_id"], item["role"])[2], f'"{name}":null', 1)
            given = loads(light)
            provenance = output.get("input_provenance") or given.get("input_provenance") or {}
            if any(given.get(name) is not None for name in ("rows", "ledger", "marks")):
                return None
            pieces = [text for item in provenance.values() for text in self.part(item["dataset_id"], item["role"])[:2]]
            run = "{" + ",".join(f'"{name}":{raw[name] if name in raw else encode(row[name])}' for name in sorted(row.keys())) + "}"
            sources = [run, *map(self.text_of, (order["id"], approved["id"], approved["parent"])), check, *pieces]
            if run_id in self.links:
                sources.append(encode({"method_archive": self.links[run_id]}))
            fingerprint = sha256(f'{{"checks":{check},"input":{raw["input"]},"output":{raw["output"]}}}'.encode()).hexdigest()
            if sha256(f"[{','.join(sources)}]".encode()).hexdigest() != held or fingerprint != index["evidence_sha256"]:
                return None
            run = {**dict(row), "input": given, "output": output, "telemetry": None}
            finding, _ = outcomes._project(self, run)
            finding.pop("_pointers")
            finding["evidence_sha256"] = fingerprint
            if "rows" in given and "observations" in (given.get("input_provenance") or {}):
                finding["coverage"] = self.span(given["input_provenance"]["observations"])
            return (finding, run) if encode(finding) == index["snapshot"] else None

    def judged(self, row):
        """(evidence, whether it is damaged, finding, run, reason) of a study by its stored hashes, as ``outcomes`` judges it before it calculates."""
        if row["id"] in self.damaged_events:
            raise ValueError("A journal event cannot be read.")
        if found := self.quickly(row):
            return ("recorded", False, *found, None)
        run = {**dict(row), **{name: loads(row[name]) if row[name] else None for name in ("input", "output", "telemetry")}}
        if not isinstance(run["input"], dict) or not isinstance(run["output"], dict | None):
            raise ValueError
        finding, fingerprint = outcomes._project(self, run)
        finding.pop("_pointers")
        if run["status"] == "running":
            return "none", False, finding, run, "It has no result: it is still running, or its process ended early."
        status, sources = outcomes._sources(self, run)
        held, index = self.receipts.get(run["id"]), self.index.get(run["id"])
        hashed = held not in (None, outcomes._UNVERIFIABLE, outcomes._UNAVAILABLE)
        same = index is not None and fingerprint == index["evidence_sha256"] and index["snapshot"] in (
            encode(finding), encode({**finding, "coverage": self.older_span(run)}))
        if (status == "mismatch" or status == "verified" and hashed and held != sources or index is not None and not same
                or run["status"] != "ok" and "mean_excess_change" in (run["output"] or {})):
            return "unverified", True, finding, run, UNREADABLE
        if status != "verified":
            return "unverified", False, finding, run, "Source evidence for this study is missing, so its hashes cannot be checked."
        if not hashed or index is None:
            return "unverified", False, finding, run, "No settled receipt exists for this study, so its hashes cannot be checked. jarvis_rebuild_memory can make one."
        return "recorded", False, finding, run, None

    @staticmethod
    def older_span(run):
        with suppress(ValueError, TypeError, AttributeError, KeyError):
            return outcomes._legacy_coverage(run)


class _Projection:
    def __init__(self, state, python, data):
        self.state, self.python, self.data = state, python, data
        self.nodes, self.edges, self.missing, self.unsure = {}, {}, [], set()
        self.lost_conclusions = 0  # Those that nobody can match to a study any more.
        self.records = self.held = None
        self.studies, self.methods, self.markets, self.revisions = {}, {}, {}, {}
        self.briefs, self.absent, self.uncounted = {}, {}, set()

    def made(self):
        self.journal()
        try:
            for part in (self.all_studies, self.decisions, self.requests, self.ideas, self.conclusions, self.compared, self.all_datasets, self.all_methods,
                         self.lessons, self.drafted_lessons, self.jobs, self.all_markets):
                try:
                    part()
                except Exception:  # Whatever a damaged file holds, the other parts are still shown.
                    self.miss(f"Something in the {part.__name__.replace('_', ' ').removeprefix('all ')} cannot be read, so some of them may be missing.")
        finally:
            if self.records:
                self.records.db.close()
        there = {name: edge for name, edge in self.edges.items() if edge["start"] in self.nodes and edge["end"] in self.nodes}
        if away := len(self.edges) - len(there):
            self.miss(f"{report.several(away, 'link')} to a record that is not here {'is' if away == 1 else 'are'} left out.")
        self.edges = there
        for edge in self.edges.values():
            states = {self.nodes[edge[end]]["state"] for end in ("start", "end")}
            edge["state"] = next((name for name in WORST if name in states), "current")
            if edge["relation"] == "concluded":
                opinion = self.nodes[edge["end"]]
                if edge["state"] == "current" and opinion["state"] in ("outdated", "superseded"):
                    edge["state"] = opinion["state"]
                if edge["state"] != "current":
                    edge["detail"] = opinion.get("why_not") or "This is a historical interpretation."
            if edge["relation"] == "tested_by":
                now, then = self.revisions.get(edge["start"]), self.studies.get(edge["end"].partition(":")[2], {}).get("revision")
                if None not in (now, then) and now != then:
                    edge["state"] = "outdated"  # The study node says whether the study itself still stands.
        if self.records and self.records.broken:
            self.miss("Part of the journal file is damaged, so some of its records are missing here.")
        return {"nodes": self.nodes, "edges": self.edges, "missing": self.missing, **({"unsure": sorted(self.unsure)} if self.unsure else {}), **({"lost_conclusions": self.lost_conclusions} if self.lost_conclusions else {})}

    # ------------------------------------------------ building

    def miss(self, line):
        if line not in self.missing:
            self.missing.append(line)

    def node(self, kind, key, label, words="", *, at=None, market=None, state="current", evidence="none", supports=False, why=None, numbers=None, source, by=None, role=None, outcome=None, blind_check=None):
        name = f"{kind}:{text(key)}"
        self.nodes[name] = {"id": name, "kind": kind, "label": text(label, 300) or name, "text": text(words), "at": at if isinstance(at, str) else None, "market": market or None, "state": state,
                            "evidence": "unverified" if state == "damaged" else evidence, "supports_conclusions": supports and state == "current",
                            "why_not": None if supports and state == "current" else why or (UNREADABLE if state == "damaged" else PLAIN.get(kind)),
                            "numbers": numbers or None, "source": source, "by": by, "role": role, "outcome": None if state == "damaged" else outcome,
                            "blind_check": None if state == "damaged" else blind_check}
        return name

    def damaged(self, kind, key, label, source, **more):
        return self.node(kind, key, label, UNREADABLE, state="damaged", source=source, **more)

    def edge(self, start, relation, end, source, *, at=None, basis="record", by=None, detail=None):
        name = "edge:" + short([start, relation, end, source])
        self.edges[name] = {"id": name, "start": start, "end": end, "relation": relation, "basis": basis, "at": at if isinstance(at, str) else None, "state": "current",
                            "source": source, "by": by, "detail": text(detail) or None}

    # ------------------------------------------------ the journal and what was withdrawn

    def journal(self):
        path = self.state / "journal.sqlite3"
        if not path.is_file():
            return
        try:
            self.records = Records(path)
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return self.miss("The journal cannot be read now, so studies, decisions and datasets are missing here, and nothing shown can count as support. It may be in use, cut off while it was written, or damaged.")
        try:
            self.held = standing.Standing(self.state, self.records)
            self.held.every()
        except Exception:
            self.held = None
            return self.miss("The list of withdrawals cannot be read. Until it can, nothing counts as support.")
        if self.held.unmarked:
            self.miss("The exposure register cannot be read, so it is unknown whether withdrawals are missing from this journal.")
        if self.held.lost:
            self.miss(self.held.why)

    def stands(self, look):
        """(state, why) of a record by today's standing, or None. ``look`` asks ``Standing`` and gives its note or nothing."""
        unknown = "not_in_good_standing", "Whether this record was withdrawn cannot be read now, so it does not count as support."
        if self.held is None:
            return unknown if self.records else None
        try:
            noted = (look(self.held) or {}).get("standing")
        except Exception:
            return unknown
        if not noted:
            return None
        causes = "; ".join(f"{cause['kind']} {cause['subject']} is {cause['state']} (item {cause['item_id']})" for cause in noted.get("causes", ()))
        return noted["state"], text(noted["note"] + (f" Cause: {causes}." if causes else ""))

    def of_run(self, *run_ids):
        """The worst standing of these runs."""
        found = [noted for name in run_ids if (noted := self.stands(lambda held: held.notes(name)))]
        return min(found, key=lambda noted: WORST.index(noted[0])) if found else None

    # ------------------------------------------------ studies

    def all_studies(self):
        if not self.records:
            return
        seen, self.uncounted = set(), self.records.uncounted()
        if self.uncounted:
            self.miss(UNCOUNTED.replace("this study", "the studies in it"))
        for run_id, at in self.records.rows("runs", "SELECT id, created FROM runs WHERE action='study'"):
            if not isinstance(run_id, str) or not run_id:
                self.miss("A study without an ID is in the journal. It cannot be shown.")
                continue
            seen.add(run_id)
            try:
                self.study(self.records.db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            except Exception:
                self.lost_study(run_id, at, "The record of this study cannot be read.")
        if not all(isinstance(run_id, str) and run_id for run_id in self.records.index):
            self.miss("An entry of the study index has no ID. It cannot be shown.")
        for run_id in sorted(name for name in self.records.index.keys() - seen if isinstance(name, str) and name):
            self.lost_study(run_id, None, "The study run is missing from the journal.")
        frozen = {}
        for row in self.records.rows("dataset_freezes", "SELECT dataset_id, receipt FROM dataset_freezes"):
            with suppress(ValueError, KeyError, TypeError):
                receipt = loads(row["receipt"])
                frozen[row["dataset_id"], receipt["order_id"]] = receipt["training_run_id"]
        for run_id, study in list(self.studies.items()):
            training = study["training"] or (next((frozen[name, study["order"]] for name in study["datasets"] if (name, study["order"]) in frozen), None) if study["closed"] else None)
            if isinstance(training, str) and training != run_id:
                if training not in self.studies:
                    self.lost_study(training, None, "The study run is missing from the journal.")
                self.edge(f"study:{run_id}", "holdout_of", f"study:{training}", calls("jarvis_recall", run_id=run_id), at=study["at"])
        for kind, count in self.absent.items():
            self.miss(f"The {kind} of {'a study' if count == 1 else f'{count} studies'} is not in the journal or cannot be read.")
        self.hide_repeats()

    def hide_repeats(self):
        """Withhold what would tell the result of a holdout or of a study that was given out.

        A holdout is protected by its rows alone. Were its numbers compared with others, the choice of what is withheld would tell them."""
        issued = {run_id for run_id, events in self.records.events.items() if any(event["kind"].startswith("blind_") for event in events)}
        closed = set().union(*(study["rows"] for study in self.studies.values() if study["closed"]))
        methods, results, ideas, data, everything = set(), set(), set(), set(), "events" in self.records.broken
        for run_id in issued:
            study = self.studies.get(run_id)
            if study and study["evidence"] == "recorded" and study["rows"] and (study["closed"] or study["alike"] and study["numbers"]):
                if not study["rows"] & closed:  # On the rows of a holdout its numbers can be those of the holdout.
                    methods.add(study["alike"])
                    results.add(self.all_numbers(study))
                continue
            # It cannot be compared, so whatever shares its idea or data may repeat it. If neither is known, that is every study.
            held = self.indexed(run_id)
            ideas |= {held.get("profile_id"), study and study["idea"]} - {None}
            data |= {held.get("dataset_id"), *(study["datasets"] if study else ())} - {None}
            everything = everything or not (held.get("profile_id") or study and study["idea"])
        for run_id, study in self.studies.items():
            if not study["private"] and (everything or study["rows"] & closed or study["alike"] in methods or study["numbers"] and self.all_numbers(study) in results or study["idea"] in ideas or set(study["datasets"]) & data):
                study["private"] = True
                node = self.nodes[f"study:{run_id}"]
                node.update(numbers=None, text=f"{node['text']}\nIts result is withheld, because it may repeat a holdout or a study that was given out for an independent calculation. {APART} {CLOSED}")

    @staticmethod
    def all_numbers(study):
        return encode(sorted([entry["name"], entry["value"]] for entry in study["numbers"]))

    def held_rows(self, run_id):
        """The rows of a holdout by the index. They stay protected when its record is damaged."""
        with suppress(Exception):
            return {item["partition_sha256"] for item in loads(self.records.index[run_id]["snapshot"])["input_provenance"].values() if item.get("role") != "training"}
        return set()

    def indexed(self, run_id):
        """What the index says about a study whose own record may be damaged. Never its result."""
        with suppress(ValueError, KeyError, TypeError, AttributeError):
            held = loads(self.records.index[run_id]["snapshot"])
            return {name: held[name] for name in ("profile_id", "dataset_id") if isinstance(held.get(name), str)}
        return {}

    def brief(self, order_id):
        """(hash, acceptance rule, hash of method and settings) of the brief that a study ran under. A hash is None if there is none."""
        if order_id not in self.briefs:
            self.briefs[order_id] = None, None, None
            with suppress(ValueError, KeyError, TypeError, AttributeError):
                brief = self.records.get(order_id)["output"]["approved"]
                self.briefs[order_id] = digest(brief), threshold(brief), None
                settings = {name: part for name, part in (brief.get("specification") or {}).items() if name not in UNUSED}
                self.briefs[order_id] = *self.briefs[order_id][:2], digest([brief["analysis_method"], brief.get("round_trip_cost"), settings])
        return self.briefs[order_id]

    def chain(self, name):
        """Count what is missing between a study and its question, so that it does not vanish silently."""
        for action, words in (("order", "order"), ("approve", "approval"), ("framing", "draft")):
            try:
                run = self.records.get(name)
                if run["action"] != action:
                    raise ValueError
                name = run["parent"]
            except (ValueError, TypeError, KeyError, AttributeError):
                self.absent[words] = self.absent.get(words, 0) + 1
                return

    def lost_study(self, run_id, at, label):
        idea, revision = None, None
        with suppress(Exception):
            pointer = outcomes._recover_pointer(self.records.db, run_id, self.records.index.get(run_id))
            idea, revision, at = pointer["profile_id"], pointer["revision"], at or pointer["created"] or None
        rows = self.held_rows(run_id)
        name = self.damaged("study", run_id, label, calls("jarvis_recall", run_id=run_id), at=at)
        self.studies[run_id] = {"id": run_id, "at": at, "idea": idea if isinstance(idea, str) else None, "revision": revision, "snapshot": None, "partition": None, "closed": True, "private": True,
                                "ok": False, "evidence": "unverified", "fingerprint": None, "numbers": [], "result": None, "training": None, "order": None, "datasets": [], "rows": rows, "main": None, "same": None, "alike": None, "threshold": None}
        self.owned(name, self.studies[run_id])

    def owned(self, name, study):
        if study["idea"]:
            self.edge(f"idea:{study['idea']}", "tested_by", name, calls("jarvis_recall", run_id=study["id"]), at=study["at"], detail=f"Revision {study['revision']}" if study["revision"] else None)

    def study(self, row):
        evidence, broken, finding, run, reason = self.records.judged(row)
        run_id, given, output = run["id"], run["input"], run["output"] or {}
        source = calls("jarvis_recall", run_id=run_id)
        arguments = given.get("arguments") if isinstance(given.get("arguments"), dict) else {}
        provenance = finding["input_provenance"] if isinstance(finding["input_provenance"], dict) else {}
        roles = {item.get("role") for item in provenance.values() if isinstance(item, dict)} | {arguments.get("partition")} - {None}
        if evidence != "recorded":
            # Keep a conflicting role restrictive, but never label a dataset
            # with an identifier copied from a discredited output.
            provenance = given.get("input_provenance") or {}
            roles.update(item.get("role") for item in provenance.values() if isinstance(item, dict))
        training = output.get("training_run_id") or given.get("training_run_id")
        # Anything that is not surely training counts as held out.
        closed = roles != {"training"} or bool(training)
        try:
            compared = blind.status(self.records, run_id)
            private = closed or bool(compared) or any(event["kind"] == "blind_packet" for event in self.records.events.get(run_id, ()))
        except Exception:
            compared, private = {"state": "unreadable"}, True
        try:
            reviewed = (objections.status(self.records, run_id) or {}).get("state")
        except Exception:
            reviewed = "unreadable"
        ok = run["status"] == "ok"
        public = outcomes.readable(self.records, run)
        numbers = headline(public) if ok and evidence == "recorded" else []
        named = [*(item.get("dataset_id") for item in provenance.values() if isinstance(item, dict)), *(arguments.get(name) for name in ("dataset_id", "ledger_dataset_id", "marks_dataset_id"))]
        idea = finding["profile_id"] if isinstance(finding["profile_id"], str) else None
        study = {"id": run_id, "at": run["created"], "idea": idea, "revision": finding["revision"], "snapshot": given.get("profile_snapshot"), "partition": finding["partition"], "closed": closed,
                 "private": private, "ok": ok, "evidence": evidence, "fingerprint": finding["evidence_sha256"], "numbers": numbers, "training": training, "order": run["parent"],
                 # What a new calculation has to give again, as in ``outcomes._reproduces``.
                 "result": digest({key: value for key, value in output.items() if key not in ("input_provenance", "exposure", "training_run_id")}) if ok and evidence == "recorded" else None,
                 "datasets": list(dict.fromkeys(name for name in named if isinstance(name, str)))}
        pinned = {kind: item["partition_sha256"] for kind, item in provenance.items() if isinstance(item, dict) and isinstance(item.get("partition_sha256"), str)}
        settings, rule, method = self.brief(run["parent"])
        study.update(rows=set(pinned.values()) | (self.held_rows(run_id) if broken else set()), main=main_result(public) if numbers else None, threshold=rule,
                     **{name: digest([part, pinned, given.get("fitted_parameters")]) if part and pinned and len(pinned) == len(provenance) else None for name, part in (("same", settings), ("alike", method))})
        self.chain(run["parent"])
        # The label says it too: conclusions, gaps, chains and the page show nothing else of a study.
        invented = any(isinstance(item, dict) and item.get("evidence") == "synthetic" for item in provenance.values())
        lines = [INVENTED if invented else None, f"Hypothesis: {text(finding['hypothesis'])}" if finding["hypothesis"] else None, f"Measure: {text(finding['metric'])}" if finding["metric"] else None,
                 f"Revision {finding['revision']} of the idea." if finding["revision"] else None]
        study["shows"] = outcomes.left_open(self.records, run)
        unverified = bool(study["shows"]) and study["shows"].startswith(plan.COSTS_UNVERIFIED)
        if isinstance(public, dict) and "withheld" in public:
            evidence, reason = "unverified", reason or public["withheld"]
        if unverified:  # First, where no limit of length cuts it off, and it takes the numbers away.
            lines.insert(0, plan.COSTS_UNVERIFIED)
            evidence, reason = "unverified", reason or plan.COSTS_UNVERIFIED
            lines.append(study["shows"][len(plan.COSTS_UNVERIFIED):].strip())
        elif (study["shows"] or "").startswith(period_execution.NOTICE):
            # Compact graph answers keep the numbers and only the first 500
            # characters. Keep both fixed notices ahead of the hypothesis.
            lines.insert(1, period_execution.NOTICE)
            lines.append(study["shows"][len(period_execution.NOTICE):].strip())
        else:
            lines.append(study["shows"])
        if run["status"] == "failed":
            lines.append("It failed. The error is in the record." if closed or evidence != "recorded" else f"It failed: {text(output.get('error'), 500) or 'no reason was recorded'}")
            reason = reason or "This study failed, so it says nothing about the idea."
        elif not ok:
            reason = reason or "This study has no result."
        elif closed:
            lines.append(f"A holdout result exists. {APART} {CLOSED}")
        elif private:
            lines.append(f"This study was given out for an independent calculation. {APART} {CLOSED}")
        decided = {"agreed": "An independent calculation agreed.", "disagreed": "An independent calculation disagreed and nobody has decided about it.",
                   "accept_primary": "An independent calculation disagreed. A person decided that the recorded result stands.",
                   "reject_primary": "An independent calculation disagreed. A person decided that the recorded result is wrong."}
        if compared:
            lines.append(decided.get(compared["state"], "Whether an independent calculation agreed cannot be read."))
            if compared["state"] not in ("agreed", "accept_primary"):
                reason = reason or lines[-1]
        if reviewed:  # Only where the review stands. The objections and what their checks gave are in the record.
            lines.append(REVIEWED.get(reviewed, "Whether a reviewer's objections were answered cannot be read."))
            if reviewed != "answered":
                reason = reason or lines[-1]
        if (closure := self.records.links.get(run_id)) and not broken:
            try:
                manifest, _ = self.records.archive.open(closure)  # Compares hashes. It runs nothing.
                wanted = finding["method"].get("implementation_sha256") if isinstance(finding["method"], dict) else None
                if wanted and manifest["files"].get(manifest["recipe"]) != wanted:
                    raise archive.Altered
            except archive.Altered:
                evidence, broken, reason = "unverified", True, "The stored copy of its method was altered. Do not rely on it."
            except (archive.ArchiveError, ValueError, KeyError, TypeError, AttributeError):
                evidence, reason = "unverified", reason or "The stored copy of its method is missing or cannot be read."
        if run_id in self.uncounted and evidence == "recorded":
            evidence, reason = "unverified", reason or UNCOUNTED
        study["evidence"] = evidence
        noted = self.of_run(run_id)
        if not noted and self.held:
            with suppress(Exception):
                lines.append(self.held.shared_rows(run_id).get("shared_rows"))
        state, why = ("damaged", reason or UNREADABLE) if broken else noted or ("current", reason)
        kind = "Training study" if not closed else {("holdout",): "Holdout study", ("confirmation",): "Confirmation study"}.get(tuple(roles), "Study")
        usable = ok and evidence == "recorded"
        name = self.node("study", run_id, f"{kind}{' (invented data)' if invented else ''}: {text(finding['question'], 200) or run_id}", "\n".join(filter(None, lines)), at=run["created"], state=state, evidence=evidence,
                         supports=usable and not reason, why=why, numbers=numbers if usable and not private and not broken else None, source=source, by=said("jarvis"),
                         role="training" if not closed else "holdout" if kind != "Study" else None, outcome=run["status"] if run["status"] in OUTCOMES else None,
                         blind_check=(compared["state"] if compared["state"] in decided else "unreadable") if compared else None)
        self.studies[run_id] = study
        self.owned(name, study)
        for dataset in study["datasets"]:
            self.edge(name, "uses_data", f"dataset:{dataset}", source, at=run["created"], detail=f"{study['partition']} part" if isinstance(study["partition"], str) else None)
        method = finding["method"] if isinstance(finding["method"], dict) else {}
        if module := self.method(method, source):
            self.edge(name, "uses_method", module, source, at=run["created"], detail=f"Version {text(method.get('implementation_sha256'))}" if method.get("implementation_sha256") else None)
        if isinstance(finding["approval_run_id"], str):
            self.edge(name, "decided_by", f"decision:{finding['approval_run_id']}", source, at=run["created"], detail="The brief that this study ran under.")

    # ------------------------------------------------ people's decisions about briefs

    def decisions(self):
        for run_id, at, status in self.records.rows("runs", "SELECT id, created, status FROM runs WHERE action='approve'") if self.records else ():
            if not isinstance(run_id, str) or not run_id:
                self.miss("An approval without an ID is in the journal. It cannot be shown.")
                continue
            source = calls("jarvis_get_run", run_id=run_id)
            if status != "ok":
                continue  # An approval that was refused decided nothing.
            try:
                made = self.records.get(run_id)["output"]
                brief = made["brief"]
                if digest(brief) != made["brief_sha256"] or made["decision"] != "approve":
                    raise ValueError
                # An approval that moved to new code for the same design keeps its person and time. Nobody decided a second time.
                carried = "carried" in made
                label, words = ("Approval carried over", "The approval was carried over to new code for the same design") if carried else ("Approved", "The brief was approved")
                self.decision(run_id, brief, label, f"{words}: {text(brief.get('question'))}", at, source, said("person", made.get("reviewer")))
            except Exception:
                self.damaged("decision", run_id, "An approval that cannot be read", source, at=at)

    def decision(self, run_id, brief, label, words, at, source, by, state="current", why=None):
        state, why = self.of_run(run_id) or (state, why)
        name = self.node("decision", run_id, f"{label}: {text(brief.get('question'), 200)}", words, at=at, state=state, why=why, source=source, by=by)
        if isinstance(idea := brief.get("profile_id"), str):
            self.edge(f"idea:{idea}", "decided_by", name, source, at=at, by=by, detail=f"Revision {brief.get('revision')}")

    def requests(self):
        """Changes that a reviewer asked for. They are kept beside the journal, under the ID of the draft."""
        path = self.state / "reviews.sqlite3"
        if not path.is_file():
            return
        with closing(connect(path)) as db:
            rows = db.execute("SELECT draft_id, request, feedback, (SELECT count(*) FROM reviews later WHERE later.prior_id=reviews.draft_id) AS followed FROM reviews WHERE status='changes_requested'").fetchall()
        opened = self.opened()
        for row in rows:
            if not isinstance(row["draft_id"], str) or not row["draft_id"]:
                self.miss("A request for changes without the ID of its draft is in the review queue. It cannot be shown.")
                continue
            source, at = calls("jarvis_review_status", draft_id=row["draft_id"]), None
            try:
                with suppress(ValueError, AttributeError, KeyError, TypeError, sqlite3.Error):
                    at = self.records.get(row["draft_id"])["created"]
                state, why = ("superseded", "A later draft followed this request.") if row["followed"] else ("current", None)
                brief = loads(row["request"])["brief"]
                # The queue holds no time, so any withheld study of the idea counts.
                words = row["feedback"] if self.records and isinstance(idea := brief.get("profile_id"), str) and idea not in opened else WITHHELD
                self.decision(row["draft_id"], brief, "Changes requested", words, at, source, said("person"), state, why)
            except Exception:
                self.damaged("decision", row["draft_id"], "A request for changes that cannot be read", source, at=at)

    # ------------------------------------------------ ideas, markets and methods

    def ideas(self):
        paused, root = set(), self.state / "profiles"
        try:
            paused = memory.paused_profile_ids(self.state)
        except Exception:
            self.miss("Which ideas are paused cannot be read now.")
        folders = [folder for folder in sorted(root.iterdir()) if folder.is_dir() and any(path.stem.isdecimal() for path in folder.glob("*.json"))] if root.is_dir() else []
        try:
            self.unsure = {f"idea:{name}" for name in memory.unsure_ideas(self.state, {folder.name for folder in folders})}
        except Exception:
            self.unsure = {f"idea:{folder.name}" for folder in folders}
        if self.unsure:
            named = sorted(self.unsure)
            self.miss(f"A note about priority cannot be read or names an idea that is not here, so whether the person paused {', '.join(named[:5])}{f' or {len(named) - 5} others' if len(named) > 5 else ''} is unknown. "
                      "Ask the person and save the priority again.")
        for folder in folders:
            try:
                self.idea(folder, paused)
            except Exception:
                self.damaged("idea", folder.name, "An idea whose file cannot be read", calls("jarvis_get_profile", profile_id=folder.name))
        for study in self.studies.values():
            if study["idea"] and f"idea:{study['idea']}" not in self.nodes:
                snapshot = study["snapshot"] if isinstance(study["snapshot"], dict) else {}
                self.damaged("idea", study["idea"], snapshot.get("original_question") or "An idea whose file is missing", calls("jarvis_recall", profile_id=study["idea"]), at=study["at"])

    def idea(self, folder, paused):
        profile = profiles.get_profile(self.state, folder.name)
        research, topic, discovery = profile["research"], profile["topic_snapshot"], profile.get("discovery") or {}
        saved = datetime.fromtimestamp((folder / f"{profile['revision']}.json").stat().st_mtime, timezone.utc).isoformat()
        self.revisions[f"idea:{folder.name}"] = profile["revision"]
        market, refused = None, False
        try:
            profiles.check_scope(self.state, profile)
        except scope.ScopeError as exc:
            refused = exc.code in OUTSIDE
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            pass
        with suppress(ValueError, OSError, KeyError, TypeError, AttributeError):
            market = list(scope.asset_classes(research["market"]) if research.get("market") else profiles.assets_for(self.state, profile["topic_id"], topic))
        source = calls("jarvis_get_profile", profile_id=folder.name)
        state, why = self.stands(lambda held: held.idea(folder.name, profile)) or (("paused", "The person paused this idea.") if folder.name in paused else ("current", None))
        lines = [f"Hypothesis: {text(research.get('hypothesis'))}" if research.get("hypothesis") else None, f"Universe: {text(research.get('universe'))}" if research.get("universe") else None,
                 f"Measure: {text(research.get('metric'))}" if research.get("metric") else None, f"Topic {text(topic.get('name'))}, revision {profile['revision']}.",
                 "Jarvis refuses new work on this idea today, because it is outside finance." if refused else None]
        name = self.node("idea", folder.name, profile["original_question"], "\n".join(filter(None, lines)), at=saved, market=market, state=state, why=why, source=source,
                         by=said("model" if discovery else "unknown"), outcome="refused" if refused else None)
        for slug in market or ():
            self.in_market(name, slug, source, saved)
        if module := self.method(research.get("analysis_method"), source):
            self.edge(name, "uses_method", module, source, at=saved, detail="The method that the idea names now.")

    def in_market(self, name, slug, source, at):
        self.markets.setdefault(slug, []).append(at)
        self.edge(name, "in_market", f"market:{slug}", source, at=at)

    def all_markets(self):
        for slug, times in self.markets.items():
            self.node("market", slug, slug, "", at=max(filter(None, times), default=None), market=[slug], source=calls("jarvis_list_topics"))
        for study in self.studies.values():
            # A study is in the market of its idea.
            if idea := self.nodes.get(f"idea:{study['idea']}"):
                self.nodes[f"study:{study['id']}"]["market"] = idea["market"]

    def method(self, method, source):
        """Remember a method that a record names. Returns the ID of its node."""
        module = scope.module_name(method) if isinstance(method, dict) else None
        if not isinstance(module, str) or not module.isidentifier():
            return None
        names, versions, _ = self.methods.setdefault(f"method:{module}", ([], set(), source))
        names.append(method.get("name"))
        versions.add(method.get("implementation_sha256"))
        return f"method:{module}"

    def all_methods(self):
        for name, (names, versions, source) in self.methods.items():
            module, installed = name.partition(":")[2], {}
            with suppress(Exception):
                installed = profiles.implementation({"module": module}) or {}
            wanted = {"module": module, "implementation_sha256": installed.get("implementation_sha256")}
            noted = self.stands(lambda held: {"standing": held.note(items)} if (items := held.method(wanted)) else {})
            withdrawn = {item["subject"] for item in self.held.items if item["kind"] == "method"} & (versions - {None}) if self.held else set()
            state, why = noted or ("current", None)
            self.node("method", module, next((value for value in names if value), module), " ".join(filter(None, [
                text(installed.get("method")), None if installed else "It is not installed now.", f"Withdrawn versions: {', '.join(sorted(withdrawn))}." if withdrawn else None])), state=state, why=why, source=source)

    # ------------------------------------------------ datasets: their description, never a row

    def all_datasets(self):
        found = {}
        for row in self.records.rows("dataset_splits", "SELECT dataset_id, record FROM dataset_splits") if self.records else ():
            try:
                found[row["dataset_id"]] = loads(row["record"])
                found[row["dataset_id"]]["source"]["sha256"], found[row["dataset_id"]]["rule"]["kind"]
            except (ValueError, KeyError, TypeError):
                found[row["dataset_id"]] = False
        for name in [*(name for study in self.studies.values() for name in study["datasets"]), *(item["subject"] for item in (self.held.items if self.held else ()) if item["kind"] == "dataset")]:
            found.setdefault(name, None)
        for name, split in found.items():
            source = calls("jarvis_list_datasets")
            if split is False:
                self.damaged("dataset", name, name, source)
                continue
            origin, rule = (split["source"], split["rule"]) if split else ({}, {})
            hashes = [origin["sha256"]] if split else []
            noted = self.stands(lambda held: {"standing": held.note(items)} if (items := held.data([name], hashes)) or held.lost else {})
            state, why = noted or ("current", None)
            lines = [f"{text(origin.get('source'))}, version {text(origin.get('version'))}, {text(origin.get('evidence') or 'evidence not stated')}." if split else "No split is recorded for this data.",
                     f"Training through {text(rule.get('training_through'))}." if rule.get("training_through") else None]
            with suppress(Exception):
                lines.append(self.held.shared_rows(names=[name]).get("shared_rows") if self.held and not noted else None)
            self.node("dataset", name, name, " ".join(filter(None, lines)), at=split.get("created") if split else None, state=state, why=why, source=source)

    # ------------------------------------------------ conclusions

    def opened(self):
        """{idea: when its first study with a withheld result began}. Words written later can repeat what it showed."""
        found = {}
        for study in self.studies.values():
            if study["private"]:
                key = study["idea"] or study["order"]
                found[key] = min(study["at"] or "", found.get(key, study["at"] or ""))
        return found

    def withheld(self, run_id, at, opened):
        """Whether words about this run can repeat a withheld result."""
        study = self.studies.get(run_id)
        return not study or study["private"] or at >= opened.get(study["idea"] or study["order"], "~")

    def conclusions(self):
        from kit import revisions
        path = self.state / "interpretations.sqlite3"
        if not path.is_file():
            return
        with closing(connect(path)) as db:
            rows = db.execute("SELECT seq, operation_id, payload FROM interpretations ORDER BY seq").fetchall()
        if rows and not self.records:
            self.miss("There are conclusions but no readable journal, so the studies behind them cannot be checked.")
        opened, latest, last = self.opened(), {}, 0
        for row in rows:
            key = short(row["operation_id"])
            made, named = interpretations._formed(row["payload"])
            gone, last = row["seq"] - last - 1, row["seq"]
            self.lost_conclusions += gone + (made is None and named is None)
            for made, named in ([(None, None)] if gone else []) + [(made, named)]:
                if made is not None:
                    continue
                # As in jarvis_recall: what cannot be read may have ended the conclusion before it.
                for run_id, (before, word) in list(latest.items()):
                    if named in (None, run_id):
                        if self.nodes[before]["state"] == "current":
                            self.nodes[before].update(state="outdated", why_not="A later conclusion cannot be read, so this one is not used. Record it again.")
                        if word != "superseded":
                            del latest[run_id]
            try:
                run_id, study, at = made["run_id"], self.studies.get(made["run_id"]), made["recorded_at"]
                word, source = made["conclusion"], calls("jarvis_recall", run_id=run_id)
                if word not in interpretations._CONCLUSIONS:
                    raise ValueError
                fits = bool(study) and study["evidence"] == "recorded" and study["fingerprint"] == made["evidence_sha256"]
                hidden = WITHHELD if fits else "The reasons are withheld because the original evidence cannot be verified."
                words = f"Verdict: {word}, recorded on {text(at)[:10]}. {hidden}" if not fits or self.withheld(run_id, at, opened) else "\n".join([text(made["rationale"]), f"Look again: {text(made['revisit'])}"])
                if isinstance(made.get("grade"), dict):
                    words += f"\nGrade: {text(made['grade'].get('grade'), 40)}."
                words = "\n".join(filter(None, [words, study and study["shows"]]))
                question = self.nodes[f"study:{run_id}"]["label"] if study else f"study {run_id}"
                state, why = self.of_run(run_id) or (("current", None) if fits else ("outdated", "The study is not here, or it holds other evidence than this conclusion was written for."))
                title = "Recorded validation" if word == "validated" else word
                name = self.node("conclusion", key, f"{title}: {question}", words, at=at, state=state, evidence="recorded" if fits else "unverified", why=why, source=source, by=said("unknown"))
                self.edge(f"study:{run_id}", "concluded", name, source, at=at, detail=word)
                if fits and word == "validated":
                    node = self.nodes[name]
                    node.update(evidence="unverified", why_not=node["why_not"] if state != "current" else "This is a recorded verdict. jarvis_recall checks it against the selected history only.")
                if fits:
                    before = latest.get(run_id)
                    if before and self.nodes[before[0]]["state"] == "current":
                        self.nodes[before[0]].update(state="superseded", why_not="A later conclusion about the same study replaced it.")
                    latest[run_id] = name, word
            except Exception:
                self.damaged("conclusion", key, "A conclusion that cannot be read", calls("jarvis_recall"))
        if self.lost_conclusions:
            self.miss(f"{self.lost_conclusions} recorded conclusion{'s are' if self.lost_conclusions > 1 else ' is'} gone or cannot be read, and nobody can tell which study {'they were' if self.lost_conclusions > 1 else 'it was'} about. "
                      "So no conclusion from before is used. Record the conclusions concerned again.")
        for run_id, (name, word) in latest.items():
            if (word not in ("superseded", "unsupported") and self.nodes[name]["state"] == "current"
                    and self.nodes[f"study:{run_id}"]["state"] == "current" and (change := revisions.support(self.state, run_id))):
                self.nodes[name].update(text=text(change["reason"]))
                if change["status"] == "suspended":
                    self.nodes[name].update(label="Reassessment required: " + self.nodes[f"study:{run_id}"]["label"],
                                            state="outdated", supports_conclusions=False, why_not=change["reason"])
                    self.nodes[f"study:{run_id}"].update(supports_conclusions=False, why_not=change["reason"])
                    word = "inconclusive"
            self.studies[run_id]["conclusion"] = word
            node = self.nodes[f"study:{run_id}"]
            if word == "superseded" and node["state"] == "current":
                node.update(state="superseded", supports_conclusions=False, why_not="Its latest conclusion says that it was superseded.")

    # ------------------------------------------------ what repeats and what contradicts

    def compared(self):
        """Join repeats, and studies in good standing that contradict each other. Another number alone is no contradiction.

        A withheld result is compared with nothing: a link, or a link that is missing, would tell something about it."""
        earlier, groups = {}, {}
        for study in sorted((study for study in self.studies.values() if study["result"] and study["evidence"] == "recorded" and study["idea"]), key=self.when):
            name, same = f"study:{study['id']}", (study["idea"], study["revision"], study["same"], study["result"])
            if self.nodes[name]["state"] == "damaged":
                continue
            if study["same"] and not study["private"]:
                if same in earlier:
                    self.edge(name, "repeats", f"study:{earlier[same]}", calls("jarvis_recall", run_id=study["id"]), at=study["at"], basis="computed", detail="The same revision on the same rows gave the same result.")
                earlier[same] = study["id"]
            if self.nodes[name]["state"] == "current":
                groups.setdefault((study["idea"], study["revision"]), []).append(study)
        for (_, revision), found in groups.items():
            sides, results = {}, {}
            for study in found:
                sides.setdefault(self.side(study), []).append(study)
                if study["same"] and not study["private"]:
                    results.setdefault(study["same"], {}).setdefault(study["result"], []).append(study)
            sides = list(sides.values())
            opposed = [(one, other) for place, one in enumerate(sides) for other in sides[place + 1:] if self.difference(one[0], other[0], again=False)]
            again = [list(kinds.values()) for kinds in results.values() if len(kinds) > 1]
            count = sum(len(one) * len(other) for one, other in opposed) + sum((sum(map(len, kinds)) ** 2 - sum(len(kind) ** 2 for kind in kinds)) // 2 for kinds in again)
            if count > PAIRS:
                self.miss(f"The studies of one idea contradict each other in {count} pairs. Only the newest study of each side is compared.")
                opposed = [(one[-1:], other[-1:]) for one, other in opposed]
                again = [[kind[-1:] for kind in sorted(kinds, key=lambda kind: self.when(kind[-1]))[-10:]] for kinds in again]
            for one, other in (*opposed, *((one, other) for kinds in again for place, one in enumerate(kinds) for other in kinds[place + 1:])):
                for first, second in (sorted((first, second), key=self.when) for first in one for second in other):
                    self.edge(f"study:{second['id']}", "contradicts", f"study:{first['id']}", calls("jarvis_view_evidence", run_ids=[first["id"], second["id"]]), at=second["at"], basis="computed",
                              detail=f"Same idea, revision {revision}. {' '.join(self.difference(first, second))}")

    @staticmethod
    def when(study):
        return study["at"] or "", study["id"]

    @staticmethod
    def side(study):
        """All that decides whether two studies oppose each other: (stance of the conclusion, name, sign, threshold and side of the main result).

        The result counts only if everybody may see it."""
        stance = STANCE.get(study.get("conclusion"))
        if study["private"] or not study["main"]:
            return stance, None, None, None, None
        name, value = study["main"]
        rule = study["threshold"]
        return stance, name, (value > 0) - (value < 0), rule, rule and (value > rule[1] or rule[0] == "mean_at_least" and value == rule[1])

    def difference(self, one, other, again=True):
        """The sentences that say how two studies of one revision contradict each other. For a withheld result they never say which way it points."""
        lines, (stance, name, sign, rule, met), (stance_, name_, sign_, rule_, met_) = [], self.side(one), self.side(other)
        if stance and stance_ and stance != stance_:
            lines.append("Their conclusions oppose each other" + ("." if one["private"] or other["private"] else f": {one['conclusion']} and {other['conclusion']}."))
        if name and name == name_:
            values = f"{name} {one['main'][1]} and {other['main'][1]}"
            if sign * sign_ < 0:
                lines.append(f"The main result has a different sign: {values}.")
            elif rule and rule == rule_ and met != met_:
                lines.append(f"The main results lie on different sides of {rule[1]}, the threshold in both briefs: {values}.")
        if lines and one["datasets"] and other["datasets"] and set(one["datasets"]) != set(other["datasets"]):
            lines.append(f"Their dataset IDs differ: {', '.join(one['datasets'])} and {', '.join(other['datasets'])}.")
        if again and not one["private"] and not other["private"] and one["same"] and one["same"] == other["same"] and one["result"] != other["result"]:
            lines.append("The same rows with the same method and settings gave different results, so this calculation is not repeatable.")
        return lines

    # ------------------------------------------------ lessons

    def lessons(self):
        """Lessons of this owner's daily reviews. The reviews quote chats and corrections, so only the lesson itself and its study runs are shown."""
        folder = identity.personal(self.state)
        path = folder / "reflection.sqlite3"
        if not path.is_file():
            return
        try:
            found = reflection.proposals(self.state)
        except Exception:
            found = []
            with closing(connect(path)) as db:
                for row in db.execute("SELECT payload FROM revisions ORDER BY revision DESC"):
                    with suppress(ValueError, AttributeError, TypeError, KeyError):
                        found = reflection._canonical_proposals(loads(row["payload"]).get("proposed_lessons") or [])
                        break
            self.miss("A daily review cannot be read. Its lessons come from an earlier one, or are missing.")
        try:
            events = lessons._events(self.state)
        except Exception:
            events = None
            self.miss("The decisions about lessons cannot be read, so their state is unknown.")
        for lesson in found:
            try:
                self.lesson(lesson, events)
            except Exception:
                self.damaged("lesson", lesson["lesson_id"], "A lesson that cannot be read", calls("jarvis_list_lessons"))

    def lesson(self, lesson, events):
        source, name = calls("jarvis_list_lessons"), f"lesson:{text(lesson['lesson_id'])}"
        status = lessons._state(lesson, [event for event in events if lessons._belongs(event["lesson_id"], lesson)])["status"] if events is not None else None
        runs, others = [], 0
        for item in lesson["sources"]:
            origin = str(item.get("source_id"))
            if origin.startswith("journal:") and isinstance(item.get("case_id"), str):
                runs.append(item["case_id"])
            else:
                others += 1
        state, why = ("damaged", "The decisions about this lesson cannot be read.") if status is None else self.of_run(*runs) or {
            "superseded": ("superseded", "Another lesson replaced it."), "retired": ("outdated", "A person retired this lesson.")}.get(status, ("current", None))
        # Its words are shown only if they are the fixed ones of this program. Any others can come from a chat.
        own = reflection.constituent_proposal(lesson)
        words = f"{text(lesson['instruction'])} Check: {text(lesson['criterion'])}" if own else "The words of this lesson can come from a chat or review, so they are not shown here."
        studies = [run_id for run_id in dict.fromkeys(runs) if run_id in self.studies]
        rest = others + len(set(runs)) - len(studies)
        lines = [words, f"Status: {status or 'unknown'}.", f"{rest} more source{'s' if rest != 1 else ''} are not shown here: chats, corrections or runs that are no study." if rest else None]
        self.node("lesson", lesson["lesson_id"], text(lesson["scope"]) if own else "A lesson from a daily review", " ".join(filter(None, lines)),
                  at=max((item["at"] for item in lesson["sources"] if isinstance(item.get("at"), str)), default=None), state=state, why=why, source=source, by=said("jarvis" if own else "unknown"))
        for run_id in studies:
            self.edge(name, "learned_from", f"study:{run_id}", source)

    def drafted_lessons(self):
        """Lessons that a person drafted from a trial at the command line. Their words can quote its answer, so they are not shown."""
        if not self.records:
            return
        decided = {}
        for row in self.records.rows("events", "SELECT kind, details FROM events WHERE kind IN ('lesson_approval','lesson_adoption') ORDER BY seq"):
            with suppress(ValueError, KeyError, TypeError):
                decided[loads(row["details"])["lesson_id"]] = "adopted" if row["kind"] == "lesson_adoption" else "approved"
        for row in self.records.rows("events", "SELECT seq, at, run_id, details FROM events WHERE kind='lesson_draft'"):
            source, key = calls("jarvis_get_run", run_id=row["run_id"]), str(row["seq"])
            try:
                loads(row["details"])["instruction"]
                state, why = self.of_run(row["run_id"]) or ("current", None)
                self.node("lesson", key, "A lesson from a trial", f"Its words can quote a result, so they are not shown here. Status: {decided.get(key, 'proposed')}.", at=row["at"], state=state, why=why, source=source, by=said("person"))
            except Exception:
                self.damaged("lesson", key, "A lesson that cannot be read", source, at=row["at"])

    # ------------------------------------------------ research jobs

    def jobs(self):
        evaluator = Evaluator()
        evaluator.data, evaluator.python = Path(self.data) if self.data else evaluator.data, str(self.python) if self.python else evaluator.python
        try:
            lab = Lab(self.state, evaluator)
        except identity.IdentityError:
            return self.miss("The host's settings do not name a usable owner or workspace, so research jobs are missing here.")
        try:
            found, broken = lab.jobs()
        except Exception:  # One of them holds something that no reader expects. Read each by itself.
            found, broken = [], []
            for path, _, job_id in lab.folders():
                try:
                    job = Job(path, read=lambda call: call())
                    if job.id:
                        (found if job.id == job_id else broken).append(job if job.id == job_id else job_id)
                except Exception:
                    broken.append(job_id)
        for job_id in broken:
            self.damaged("job", job_id, "A research job whose record cannot be read", calls("jarvis_research_status", job_id=job_id))
        if broken:
            self.miss("A research job cannot be read, so its attempts and formulas are missing here.")
        running = alive = False
        current = lab.current() if found else None
        with suppress(Exception):
            running = any(entry["attempt"] not in job.results() for job in found for entry in job.of("attempt")) and lab.busy()
            alive = any(job.background for job in found) and lab.worker_alive()
        tried, repeated = {}, []
        for job in found:
            try:
                self.job(service.view(job, running=running, current=current, alive=alive), job.today(current), tried, repeated)
            except Exception:
                self.damaged("job", job.id, "A research job whose record cannot be read", calls("jarvis_research_status", job_id=job.id))
        for formula, tries in tried.items():
            tries.sort()
            key, source = short(formula), calls("jarvis_compare_experiments", evidence_ids=[evidence for _, evidence, _ in tries[-20:]])
            self.node("formula", key, formula, f"Tried {report.several(len(tries), 'time')}.", at=tries[-1][0], source=source)
            for place, (at, evidence, inputs) in enumerate(tries):
                source = calls("jarvis_research_status", job_id=evidence.partition("/")[0])
                self.edge(f"experiment:{evidence}", "uses_formula", f"formula:{key}", source, at=at)
                if place:
                    self.edge(f"experiment:{evidence}", "repeats", f"experiment:{tries[place - 1][1]}", source, at=at, basis="computed",
                              detail="The same formula on the same data and calculation." if inputs == tries[place - 1][2] else "The same formula on other data or with another calculation.")
        for start, end, source, item in repeated:
            self.edge(start, "repeats", end, source, at=item["proposed_at"], by=said("unknown", by=item["by"]), detail="Proposed again. It already had a result, so it was not calculated.")

    def job(self, job, current, tried, repeated):
        job_id, source = job["job_id"], calls("jarvis_research_status", job_id=job["job_id"])
        inputs = job["evidence"]["inputs"]
        old = current is not None and current != inputs
        state, why = ("paused", "This search is paused.") if job["status"] == "paused" else ("outdated", "The research data or its calculation changed since this search started.") if old else ("current", None)
        study = job.get("study")
        # The name of a dataset is no statement about a market.
        market = [] if study else sorted(scope.named(text((job["plan"] or {}).get("data"))) & {"crypto"})
        plain = PLAIN["study_experiment" if study else "experiment"]
        refused = [item for item in job["uncounted_proposals"] if item["kind"] == "refused"]
        lines = [f"Status: {job['status']}. {job['attempts']['used']} of {job['attempts']['limit']} attempts used." + (" Synthetic data." if job["synthetic"] else ""), text(job["ended_because"]),
                 *(f"Refused: {text(item['text'], 200)} ({text(item['reason'], 200)})" for item in refused)]
        by = said("unknown", by=job["started_by"])
        experiments = [(item, report.measured(item)) for item in job["experiments"]]
        name = self.node("job", job_id, job["objective"], "\n".join(filter(None, lines)), at=job["created_at"], market=market, state=state, why=why, source=source, by=by, outcome=ENDED.get(job["status"]))
        for slug in market:
            self.in_market(name, slug, source, job["created_at"])
        if study:
            self.edge(name, "uses_data", f"dataset:{text(study['dataset_id'])}", source, at=job["created_at"], detail="training part")
            # Rows that are a holdout elsewhere show no number here either.
            hidden = not self.records or any(inputs.get("training_rows") in one["rows"] for one in self.studies.values() if one["closed"])
        for item, found in experiments:
            numbers = [number(key, value, unit) for key, value, unit in ((("mean", found.get("mean"), found.get("unit")), ("t_stat", found["t_stat"], None), ("t_lowest", found.get("t_lowest"), None),
                       ("sharpe", found["sharpe"]["strategy"], None), ("periods", found.get("n_periods"), "periods")) if study else
                       (("mean_excess_net", found["mean_excess_net_pp"], "percentage points a day"), ("t_stat", found["t_stat"], None),
                       ("t_after_beta", found["t_deciding"], None), ("sharpe", found["sharpe"]["strategy"], None), ("sharpe_benchmark", found["sharpe"]["benchmark"], None)))]
            if study and hidden:
                numbers = []
            outcome = {"ok": "It has a result.", "running": "It is running now."}.get(item["status"], f"It {'failed' if item['status'] == 'failed' else 'was interrupted'}: {text(item['reason']) or 'the calculation did not end.'}")
            by = said("model" if (item["by"] or {}).get("model") else "unknown", by=item["by"])
            experiment = self.node("experiment", item["evidence_id"], item["formula"], f"{text(item['hypothesis'])}\n{outcome}", at=item["proposed_at"], market=market, evidence="exploratory",
                                   state="outdated" if old else "current", why=plain if item["status"] == "ok" else f"{outcome} {plain}",
                                   numbers=[one for one in numbers if one] if item["status"] == "ok" else None, source=source, by=by, outcome=item["status"] if item["status"] in OUTCOMES else None)
            self.edge(name, "tried", experiment, source, at=item["proposed_at"], by=by)
            tried.setdefault(item["formula"], []).append((item["proposed_at"], item["evidence_id"], encode(inputs)))
        for item in job["uncounted_proposals"]:
            if isinstance(same := item["same_as"], dict):
                repeated.append((name, f"experiment:{same['job_id']}/{same['number']}", source, item))
