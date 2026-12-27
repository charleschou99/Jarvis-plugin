"""A search on the training part of a registered dataset. Standard library only.

The job proposes a score as a formula. Everything after the score is the approved method's own code, reached through ``kit/study.py``:
which instruments are held, what they cost, and every statistic. Nothing of that is calculated a second time here.

The periods of the training part are divided once, in time: the last third is kept back. Research uses the periods before it whose
outcome was known at the first decision of that third, by the rule of ``kit/validity.purged_walk_forward``. ``Study.__call__`` hands only research
rows to the formula and to the method, so nothing that a proposer sees, not even a failure, can depend on a later row.
``Study.later`` calculates the kept periods. ``lab/report.py`` calls it for one experiment, after the search has ended. Its result is never stored,
because a stored number could reach a proposer through the record.

The holdout is not reachable from here: rows come from the training partition that the split recorded, with its hash checked each time.
"""
from hashlib import sha256
import sqlite3

from kit import datasets, exposure, profiles, scope, study as studies, validity
from kit.store import Journal, digest, told
from lab import panel_formula
from lab.engine import LabError, Stopped, digest as text_digest

# The study type of each method, and the columns where an outcome starts and ends. The end is the split column.
METHODS = {"portfolio_rebalance": ("portfolio", "entry_column", "session_column"), "prediction_rank": ("prediction", "outcome_start_column", "outcome_end_column")}
UNITS = {"portfolio": "percentage points per period", "prediction": "rank correlation"}
SCORE = "search_score"  # The column that carries a formula's values into the method.
# The rule in lab/report.py rests on the normal curve, which needs this many periods on each side.
LEAST_RESEARCH, LEAST_LATER, KEPT, PARTS = 60, 20, 3, 4
MAX_ROWS = 200_000
CODE = ("formula.py", "panel.py", "panel_formula.py")
KEPT_BACK = ("The last third of the training periods is kept back. Nothing about it is shown while the search runs. The report uses it once, for the best candidate, "
             "after the search has ended. The holdout of the dataset is never read")


def invalid(message):
    return LabError("invalid_request", message)


def number(value):
    """A finite number from the method's decimal text, or None."""
    try:
        found = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return found if found - found == 0 else None


# ---------------------------------------------------------------- the request

def _method(given):
    """The settings with the installed code bound to them, or a refusal that says what to change."""
    if not isinstance(given, dict) or given.get("module") not in METHODS:
        raise invalid(f"study.method needs the settings of one of these methods: {', '.join(METHODS)}.")
    if "score" in given:
        raise invalid("Leave score out of study.method. The search proposes it. Name the columns it may use in score_inputs.")
    installed = profiles.implementation(given)
    if installed is None:
        raise invalid(f"The method {given['module']} is not installed.")
    method = {**given, "implementation_sha256": installed["implementation_sha256"]}
    if given.get("implementation_sha256", method["implementation_sha256"]) != method["implementation_sha256"]:
        raise invalid("The installed code of this method is not the one named in study.method.")
    kind, *ends = METHODS[given["module"]]
    for name in ("instrument_column", "decision_column", *ends):
        if not isinstance(given.get(name), str) or not given[name].strip():
            raise invalid(f"study.method needs {name}.")
    if not isinstance(given.get("required_inputs"), list):
        raise invalid("study.method needs required_inputs, the list of columns that the method reads.")
    panel_formula.inputs(method)
    return method


def begin(state, study):
    """Check a request and the data behind it, and return a ``Study``. Its ``about`` belongs into the first line of the job."""
    try:
        if not isinstance(study, dict) or set(study) != {"dataset_id", "method"} or not isinstance(study["dataset_id"], str):
            raise invalid("study needs exactly dataset_id and method.")
        method, name = _method(study["method"]), study["dataset_id"]
        entry = scope.cataloged(method)
        catalog = datasets.registry(datasets.ROOT)
        journal = Journal.reader(state)
        try:
            split = datasets.require_split(journal, catalog, name, "observations")
            datasets.validate_method_split(method, split["rule"], datasets.ROOT)
        finally:
            journal.db.close()
        end = METHODS[method["module"]][2]
        if split["rule"].get("date_column") != method[end]:
            raise invalid(f"The dataset has to be split by {method[end]}, the {end} of this method.")
        evidence = split["source"].get("evidence", "operator_registered")
        scope.check_source(entry, evidence)
        training = split["partitions"]["training"]
        found = Study(state, {"dataset_id": name, "method": method, "partition": {key: training[key] for key in ("partition_id", "sha256")}, "evidence": evidence})
        found.probe()
        found.about = {"plan": found.plan(), "evidence": evidence, "study": found.record, "inputs": found.inputs()}
        return found
    except sqlite3.Error:
        raise invalid("The records of this dataset cannot be read. Register it and record a split first.") from None
    except LabError:
        raise
    except (ValueError, OSError, RuntimeError, ArithmeticError, LookupError, TypeError, AttributeError) as problem:
        raise invalid(told(problem)) from None


def today(state, record):
    """The hashes that a job with this study would get now, or None if this connection cannot say."""
    try:
        return Study(state, record).inputs()
    except (sqlite3.Error, ValueError, OSError, KeyError, TypeError):
        return None


# ---------------------------------------------------------------- the evaluator

def _day(value):
    """The calendar day of a date or a time."""
    return value.date() if hasattr(value, "date") else value


def divide(rows, method):
    """(research, later): the places of the rows in each. Rows of a period whose outcome was open at the first later decision are in neither."""
    _, first, last = METHODS[method["module"]]
    panel, periods = panel_formula._Panel(rows, method), {}
    if panel.late:
        raise ValueError("At least one row became available only after its decision, so a score from it would know the future. Correct the times or the file.")
    for place, (_, time) in enumerate(panel.places):
        periods.setdefault(time, []).append(place)
    found = []
    for time, places in sorted(periods.items()):
        start, end = ([panel_formula._time(rows[place][name].strip(), "date of an outcome") for place in places] for name in (method[first], method[last]))
        if any(panel_formula.later(panel.times[time], value) for value in start) or any(panel_formula.later(a, b) for a, b in zip(start, end)):
            raise ValueError("At least one outcome starts before its decision or ends before it starts. Correct the dates or the file.")
        found.append({"id": time, "decision": _day(panel.times[time]), "start": min(map(_day, start)), "end": max(map(_day, end))})
    kept = len(found) // KEPT
    if len(found) < KEPT * max(LEAST_LATER, LEAST_RESEARCH // (KEPT - 1)):
        raise ValueError(f"The training part has {len(found)} periods. A search needs at least {KEPT * max(LEAST_LATER, LEAST_RESEARCH // (KEPT - 1))}, because a third is kept back.")
    fold = validity.purged_walk_forward(found, embargo_days=0, embargo_basis="Outcomes known at the first kept decision, no further delay",
                                        test_windows=[(found[-kept]["decision"], found[-1]["decision"])])["folds"][0]
    if len(fold["training"]) < LEAST_RESEARCH:
        raise ValueError(f"The training part leaves {len(fold['training'])} research periods, and a search needs {LEAST_RESEARCH}. A third is kept back, and periods whose outcome was still open at that point are left out.")
    return tuple(sorted(place for time in chosen for place in periods[time]) for chosen in (fold["training"], fold["test"]))


# Words about a method that no calculation reads.
WORDS = ("id", "name", "method", "calculation", "outputs", "checks", "implementation_requirements", "unsupported_conditions")


def calculating(method):
    """The settings of a method without the words that only describe it. Two that agree here give the same result on the same rows."""
    return {key: value for key, value in method.items() if key not in WORDS}


class Study:
    """The evaluator of one search. It has the interface of ``lab.engine.Evaluator``."""
    stopped = staticmethod(lambda: False)

    def __init__(self, state, record):
        self.state, self.record, self.method = state, record, record["method"]
        self.kind, *_ = METHODS[self.method["module"]]
        self.columns = panel_formula.inputs(self.method)
        self._loaded = None

    def ready(self):
        """Refuse before an attempt is counted if the recorded rows cannot be read."""
        try:
            self.load()
        except (sqlite3.Error, ValueError, OSError) as problem:
            raise LabError("engine_unavailable", f"The dataset of this job cannot be read. {'' if isinstance(problem, sqlite3.Error) else told(problem)} Tell the person.") from None

    def build(self):
        pass

    def inputs(self):
        """What a result depends on: the training rows, the settings and the code. A missing split gives no answer."""
        journal = Journal.reader(self.state)
        try:
            split = datasets.split_record(journal, self.record["dataset_id"])
        finally:
            journal.db.close()
        module = self.method["module"]
        code = {f"lab/{name}": (datasets.ROOT / "lab" / name).read_bytes() for name in CODE} | {f"recipes/{module}.py": (studies.ROOT / "recipes" / f"{module}.py").read_bytes()}
        return {"training_rows": split["partitions"]["training"]["sha256"], "method": digest(calculating(self.method))} | {name: text_digest(content.replace(b"\r\n", b"\n")) for name, content in code.items()}

    def look(self, job_id):
        """Record in the exposure register that this job is given the training rows. Without that no formula is calculated."""
        rows, journal = self.load()[0], Journal(self.state)
        try:
            exposure.record_search(journal, job_id, self.record["dataset_id"], rows, self.method[METHODS[self.method["module"]][2]], self.method)
        except (exposure.Unavailable, sqlite3.Error, OSError) as problem:
            raise LabError("engine_unavailable", f"This search was given no number. {told(problem) if isinstance(problem, exposure.Unavailable) else 'The records of this folder cannot be written.'}") from None
        finally:
            journal.db.close()

    def load(self):
        """(training rows, places of the research rows, places of the later rows)"""
        if self._loaded is None:
            journal = Journal.reader(self.state)
            try:
                rows = datasets.partition_rows(journal, self.record["partition"])
            finally:
                journal.db.close()
            if len(rows) > MAX_ROWS:
                raise ValueError(f"The training part has {len(rows)} rows. A search takes at most {MAX_ROWS}.")
            if SCORE in rows[0]:
                raise ValueError(f"The dataset has a column named {SCORE}, which the search needs for itself. Rename it.")
            self._loaded = rows, *divide(rows, self.method)
        return self._loaded

    def plan(self):
        """What the search will do, recorded before any work. It says nothing about the kept periods except that they exist."""
        rows, research, _ = self.load()
        method, decisions = self.method, sorted({panel_formula._time(rows[place][self.method["decision_column"]].strip(), "decision") for place in research})
        benchmark, weighting = method.get("benchmark") or {}, method.get("weighting") or {}
        count = weighting.get("per_side") if weighting.get("kind") == "long_short" else weighting.get("count")
        uses = {"long_short": f"Each period the {count} instruments with the highest scores are bought and the {count} with the lowest are sold short, 1/{count} each",
                "sign": "Each period every instrument with a score above 0 is bought and every one below 0 is sold short, with equal weights",
                "long_only": f"Each period the {count} instruments with the highest scores are bought, 1/{count} each"}
        costs = [f"{words} from ${method[name]}" for name, words in (("trade_cost_column", "each unit of changed weight"), ("hold_cost_column", "each unit of held weight and period")) if method.get(name)]
        between = (". Where the next entry comes on a later day than an exit, the book is " + ("held on" if method.get("between_periods") == "held" else "sold and bought again")) if method.get("trade_cost_column") else ""
        return {"data": f"The training part of the dataset {self.record['dataset_id']}", "study_type": self.kind, "columns": list(self.columns),
                "research_periods": {"first_decision": str(decisions[0]), "last_decision": str(decisions[-1]), "count": len(decisions)},
                "instruments": len({rows[place][method["instrument_column"]].strip() for place in research}), "later_periods": KEPT_BACK,
                "use_of_the_score": uses.get(weighting.get("kind"), "As study.method says") if self.kind == "portfolio" else
                "Each period the rank correlation of the scores with the outcomes that follow. It should be above 0",
                "benchmark": None if self.kind == "prediction" else f"The column {benchmark['column']}" if benchmark.get("column") else "Zero",
                "costs": None if self.kind == "prediction" else "Charged on " + " and on ".join(costs) + between if costs else "None are charged",
                "unit": UNITS[self.kind]}

    def check(self, formula):
        return panel_formula.check(formula, self.columns)

    def compute(self, scores, rows, places):
        """The method's own result for these rows with these scores. An empty score is one that is missing, and the method decides what that means."""
        method = {**{name: value for name, value in self.method.items() if name != "score_inputs"}, "score": {"kind": "column", "column": SCORE}, "required_inputs": [*self.method["required_inputs"], SCORE]}
        brief = {"question": "Which score in this search says something about what follows?", "metric": method.get("measure"), "unit": UNITS[self.kind],
                 "benchmark": method.get("benchmark"), "analysis_method": method}
        order = {**brief, "approved": brief, "brief_sha256": digest(brief)}
        return studies.analyze(order, [{**rows[place], SCORE: "" if scores[place] is None else str(scores[place])} for place in places])

    def probe(self):
        """Let the method run on both parts with a score that means nothing, so that wrong settings are refused before an attempt is used. Nobody sees a result."""
        rows, research, later = self.load()
        if missing := sorted({name for name in (*self.columns, *self.method["required_inputs"]) if any(name not in row for row in rows)}):
            raise ValueError(f"The dataset has no column {missing[0]!r}.")
        for name in self.columns:
            panel_formula.evaluate("$" + name, rows, self.method)
        scores = [int(sha256(f"{row[self.method['instrument_column']]}|{row[self.method['decision_column']]}".encode()).hexdigest()[:8], 16) - 2 ** 31 for row in rows]
        self.measure(self.compute(scores, rows, research), 0)
        try:
            self.measure(self.compute(scores, rows, later), 0)
        except (RuntimeError, ValueError, ArithmeticError, LookupError, TypeError, AttributeError):
            # The method's own words could name a kept period or a number in it.
            raise ValueError("The method cannot calculate the periods that are kept back with these settings. Check that every period of the training part has all its instruments and values.") from None

    def measure(self, result, lookback):
        """The permitted numbers of a result. Anything else in it is dropped."""
        series = [number(value) for value in (result.get("by_event") or {}).values()]
        mean, periods = number(result.get("mean_excess_change")), result.get("n")
        if mean is None or type(periods) is not int or len(series) != periods or None in series:
            raise RuntimeError("The method gave no mean, or not one value for each period.")
        edges = [len(series) * part // PARTS for part in range(PARTS + 1)]
        parts = [sum(series[low:high]) / (high - low) for low, high in zip(edges, edges[1:]) if high > low]
        return {"study_type": self.kind, "unit": UNITS[self.kind], "n_periods": periods, "mean": mean,
                **{name: number(result.get(key)) for name, key in (("gross_mean", "gross_mean"), ("cost_mean", "cost_mean"), ("standard_deviation", "standard_deviation"), ("t_stat", "t_statistic"),
                                                                 ("t_stat_careful", "t_statistic_careful"), ("sharpe", "sharpe_ratio"), ("max_drawdown", "maximum_drawdown"))},
                # How far the careful t can be trusted. Outcomes that overlap leave few independent periods, and then this is small.
                "degrees_of_freedom": number((result.get("newey_west") or {}).get("degrees_of_freedom")),
                "parts": len(parts), "parts_above_0": sum(part > 0 for part in parts), "periods_before_the_first_score": lookback}

    def _calculate(self, formula, rows, places):
        """The numbers of a formula on the rows at ``places``. ``rows`` are all that the formula may look back on."""
        try:
            panel, back = panel_formula._Panel(rows, self.method), panel_formula.lookback(formula, self.columns)
            scores = [value for _, value in sorted(panel_formula.evaluate(formula, rows, self.method).items())]
            if self.stopped():
                raise Stopped
            places = [place for place in places if panel.places[place][1] >= back]
            if not places:
                raise RuntimeError("The formula looks back so far that no period is left.")
            return self.measure(self.compute(scores, rows, places), min(back, len(panel.times)))
        except (ValueError, ArithmeticError, LookupError, TypeError, AttributeError) as problem:
            raise RuntimeError(f"The calculation refused this score. {told(problem)}"[:500]) from None

    def __call__(self, formula):
        """The numbers on the research periods. Only their rows are handed on."""
        rows, research, _ = self.load()
        return self._calculate(formula, [rows[place] for place in research], range(len(research)))

    def later(self, formula):
        """The numbers on the kept periods, for the report of a search that has ended. The formula may look back on the research periods."""
        rows, _, later = self.load()
        return self._calculate(formula, rows, later)
