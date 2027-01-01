"""Optional evidence for a modeled execution cost already paid per unit held.

The approved method must require the CSV cell period_execution_v1 and contain
the exact check period_execution_v1:sha256=<digest of sorted training rows>.
The digest binds the complete text of every cell, independently of file order.
It neither authenticates the referenced sources nor proves a fill. Only
the installed recipe and the supplied training estimate are checked here.
"""
from fractions import Fraction
from hashlib import sha256
import posixpath
import re

from . import datasets, exposure, methods, panel_spec, plan, specification
from .store import digest, encode, loads

FIELD = "period_execution_v1"
PREFIX = FIELD + ":sha256="
TRAINING_ONLY = "This cost record covers a modeled training estimate only. It cannot authorize a holdout or confirmation."
MODELED = "after modeled charges, execution unverified"
UNVERIFIED = "charges and execution unverified"
WITHHELD = plan.COSTS_UNVERIFIED + " The observations, charges or P&L evidence are incomplete or inconsistent. Execution remains unverified."
NOTICE = "These charges are modeled. Execution is unverified. " + TRAINING_ONLY
_AMOUNT = re.compile(r"(?:0|[1-9][0-9]{0,39})(?:\.[0-9]{1,40})?")
_SOURCE = re.compile(r"[0-9a-f]{64}#[A-Za-z0-9_./:-]+")
_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
_DECLARATION = re.compile(r"period(?:_|[\s-]+)execution(?:_|[\s-]+)v1\b")


def _names(values):
    if isinstance(values, str):
        return [values]
    return values if isinstance(values, (list, tuple, dict)) else ()


def _declarations(method):
    return [s for s in _names(method.get("checks")) if isinstance(s, str) and _DECLARATION.match(exposure.plain(s))]


def _methods(order):
    for source in (order, order.get("approved") if isinstance(order, dict) else None):
        if isinstance(source, dict):
            yield from (m for m in (source, source.get("analysis_method"), source.get("recipe")) if isinstance(m, dict))


def requested(order, rows=()):
    """A partial declaration must also be checked, even if a method used different settings."""
    for method in _methods(order):
        if _declarations(method) or any(exposure._name(s) == FIELD for s in _names(method.get("required_inputs"))):
            return True
    # CSVs usually share one header. Normalize each distinct column just once, even
    # when a malformed late row introduces a new spelling of the reserved field.
    columns = set()
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, (list, tuple)):
        return False
    for row in rows:
        if not isinstance(row, dict):
            continue
        if FIELD in row:
            return True
        columns.update(row)
    return any(exposure._name(key) == FIELD for key in columns)


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate evidence key.")
    return obj


def _amount(value):
    if not isinstance(value, str) or not _AMOUNT.fullmatch(value):
        raise ValueError("Expected nonnegative decimal text.")
    return Fraction(value)


def _components(row, method, seen):
    cell = loads(row[FIELD], object_pairs_hook=_unique)
    if not isinstance(cell, dict):
        raise ValueError("Expected one evidence object.")
    components = cell.pop("components")
    if (cell != {"instrument": row[method["instrument_column"]], "entry": row[method["entry_column"]],
                 "exit": row[method["session_column"]], "unit": "fraction"} or not isinstance(components, list)):
        raise ValueError("Period evidence disagrees with its row.")
    kinds, total, execution = {}, Fraction(), Fraction()
    for item in components:
        if not isinstance(item, dict):
            raise ValueError("Expected component objects.")
        name, kind, source = item["name"], item["kind"], item["source"]
        if (set(item) != {"kind", "name", "amount", "source"} or not _NAME.fullmatch(name) or name in kinds
                or kind not in ("execution", "holding") or not _SOURCE.fullmatch(source)):
            raise ValueError("A component is ambiguous or missing its source reference.")
        # Compare slash-delimited references without opening a path or rewriting
        # the committed cell. A/./B and A/B cannot support distinct charges.
        fingerprint, locator = source.split("#")
        reference = (fingerprint, posixpath.normpath(locator))
        if reference in seen:
            raise ValueError("Two charges share a source reference.")
        seen.add(reference)
        kinds[name] = kind
        amount = _amount(item["amount"])
        total += amount
        if kind == "execution":
            execution += amount
    if not execution or total != _amount(row[method["hold_cost_column"]]):
        raise ValueError("The execution components do not explain the holding charge.")
    # Check residual conventional columns too, even when the method leaves them unbound.
    for column in row:
        name = exposure._name(column)
        if name == FIELD and column != FIELD or name == "hold_cost" and _amount(row[column]) != total:
            raise ValueError("Ambiguous cost evidence columns.")
        if name in ("trade_cost", "exit_cost") or column in (method.get("trade_cost_column"), method.get("exit_cost_column")):
            if _amount(row[column]):
                raise ValueError("A separate trading charge conflicts with the bundle.")
    return kinds


def has_pnl(result, inputs):
    """Recognize a missing report from its surviving inputs and the reverse."""
    if isinstance(result, dict) and "pnl" in result:
        return True
    for record in (result, inputs):
        sources = record.get("input_provenance") if isinstance(record, dict) else None
        if isinstance(sources, dict) and ("marks" in sources or "ledger" in sources):
            return True
    if not isinstance(inputs, dict):
        return False
    args = inputs.get("arguments")
    return any(inputs.get(key) is not None or isinstance(args, dict) and args.get(key + "_dataset_id") is not None
               for key in ("ledger", "marks"))


def reader_status(order, rows, result, *, inputs=None):
    """None for ordinary readable studies, True for a modeled training estimate, False to withhold.

    An in-memory calculation can lack run metadata. Only a typed, approved split can
    supply the cutoff then. Never replace a present but damaged partition that way.
    """
    modeled = requested(order, rows)
    if not modeled and not has_pnl(result, inputs):
        return None
    from . import checks
    try:
        inputs = {} if inputs is None else inputs
        if (not isinstance(rows, (tuple, list)) or not rows
                or inputs.get("rows", rows) is not rows and digest(inputs["rows"]) != digest(rows)):
            return False
        if ("exposure" in inputs) != ("exposure" in result):
            return False
        for key in ("input_provenance", "exposure"):
            if key in inputs and digest(inputs[key]) != digest(result[key]):
                return False
        if has_pnl(result, inputs) and ("input_provenance" in result) != ("input_provenance" in inputs):
            return False
        if not modeled:
            # P&L predates modeled execution costs. Its ledger and independent
            # daily marks are required even when the journal has no receipt.
            if "pnl" not in result:
                return False
            if "input_provenance" in result:
                partition = result["input_provenance"]["observations"]
                _provenance(order, rows, result, partition, inputs, modeled=False)
            else:
                if "exposure" in result or any(inputs.get("arguments", {}).get(name) is not None for name in ("dataset_id", "ledger_dataset_id", "marks_dataset_id")):
                    return False
                _pnl(order, result, inputs)
            return None
        if inputs.get("training_run_id") is not None or inputs.get("arguments", {}).get("partition", "training") != "training":
            return False
        if "input_provenance" in result:
            partition = result["input_provenance"]["observations"]
        else:
            split = order["approved"]["specification"]["splits"]
            partition = {"role": "training", "training_through": split["training_through"]}
        checks._require_scheduled_costs(order, rows, result)
        reconcile(order, rows, result, {"partition": partition}, inputs=inputs)
        return True
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, ArithmeticError, RecursionError):
        return False


def _training_exposure(look):
    """Only the two training reports produced by exposure._compared are possible here."""
    looks, held = look["earlier_looks_at_this_data"], look["earlier_looks_at_this_holdout"]
    scope = look["checked_against"]
    if (type(looks) is not int or type(held) is not int or not 0 <= held <= looks
            or scope not in ("shared register", "this journal only")
            or look != {"earlier_looks_at_this_data": looks, "earlier_looks_at_this_holdout": held,
                        "checked_against": scope, "holdout_freshness": "repeated" if held else "unknown",
                        "note": exposure.NOTES["spent" if held else "training"]
                                + (exposure.JOURNAL_ONLY if scope == "this journal only" else "")}):
        raise ValueError("The exposure record does not describe a training study.")


_SOURCE_KEYS = {"dataset_id", "kind", "source", "version", "sha256", "evidence", "custody"}
_PARTITION_KEYS = {"role", "training_through", "partition_id", "partition_sha256", "row_count", "session_count",
                   "purged_rows", "date_column", "split_rule", "partition"}


def _partition(item, kind, cutoff, column, rows, role="training"):
    """The snapshot SHA describes file bytes. Only partition_sha256 describes these ordered rows."""
    rule = {"kind": "chronological", "date_column": column, "training_through": cutoff}
    if (item["role"] != role or item.get("kind", kind) != kind or item["training_through"] != cutoff
            or item.get("partition", role) != role or item.get("split_rule", rule) != rule
            or item.get("date_column", column) != column):
        raise ValueError("The inputs do not share a chronological split.")
    for key in ("dataset_id", "partition_id", "source", "version"):
        if key in item and (not isinstance(item[key], str) or not item[key].strip()):
            raise ValueError("A dataset or partition identifier is missing.")
    for key in ("row_count", "session_count", "purged_rows"):
        if key in item and (type(item[key]) is not int or item[key] < 0):
            raise ValueError("An input count is invalid.")
    for key in ("sha256", "partition_sha256", "custody"):
        if key in item and not methods.SHA.fullmatch(item[key]):
            raise ValueError("An input digest is invalid.")
    if item.get("evidence", "synthetic") not in ("synthetic", "operator_registered"):
        raise ValueError("Unknown source evidence.")
    # A registered split carries the source metadata as well as the ordered
    # row digest. Two matching copies of a changed partition ID prove nothing.
    if "sha256" in item or methods.SHA.fullmatch(item.get("partition_id", "")):
        source = {key: item[key] for key in _SOURCE_KEYS if key in item}
        if (not {"dataset_id", "kind", "sha256"} <= source.keys()
                or item["partition_id"] != datasets._partition_id(source, rule, role, item["partition_sha256"])):
            raise ValueError("The partition identifier differs from its source, rule or rows.")
    if rows is not None:
        sessions = {row[column] for row in rows}
        through = datasets.session_date(cutoff)
        if (item.get("row_count", len(rows)) != len(rows) or item.get("session_count", len(sessions)) != len(sessions)
                or "partition_sha256" in item and item["partition_sha256"] != digest(rows)
                or any((datasets.session_date(day) > through) != (role == "holdout") for day in sessions)):
            raise ValueError("A partition does not describe its rows.")


def _currency(code):
    if not isinstance(code, str) or not re.fullmatch("[A-Za-z]{3}", code):
        raise ValueError("A reporting currency must have three ASCII letters.")
    return code.upper()


def _pnl(order, result, inputs):
    """Rebuild the entire report, including attribution and currency, from the same run."""
    from . import study
    if "specification" in order["approved"]:
        raise ValueError("A typed specification takes only observations.")
    currency = _currency(order["pnl_currency"])
    if "brief_sha256" in order and digest(order["approved"]) != order["brief_sha256"]:
        raise ValueError("The approved brief differs from the work order.")
    if result["pnl"]["currency"] != currency or _currency(order["approved"].get("pnl_currency", currency)) != currency:
        raise ValueError("The ledger currency differs from the approved order.")
    if inputs is None:
        return  # A standalone observation check does not publish P&L.
    support = inputs["ledger"], inputs["marks"]
    if not all(isinstance(data, (list, tuple)) and data for data in support):
        raise ValueError("The original trade ledger and independent marks are required.")
    profile = inputs.get("profile_snapshot") or {}
    for source in (profile.get("research") or {}, inputs.get("desk") or {}):
        if _currency(source.get("pnl_currency", currency)) != currency:
            raise ValueError("The P&L currency differs from the saved research settings.")
    for table in support:
        for line in table:
            if any(_currency(line[key]) != currency for key in ("pnl_currency", "currency") if key in line):
                raise ValueError("A monetary input names a different reporting currency.")
    # Read the saved schema against the balances. Reformatting a new study
    # must not invalidate the monetary history of an older one.
    equity, drawdown, details = study.pnl_account(*support, currency)
    report = dict(result["pnl"])
    if (report.pop("net") != str(equity) or report.pop("maximum_drawdown") != str(drawdown)
            or report.pop("currency") != currency or digest(report) != digest(details)):
        raise ValueError("The reported P&L differs from the ledger and marks.")


def _observation_column(method, partition, rows):
    """Older chronological records bind the column in the ID without spelling it out."""
    column = method.get("session_column") or method.get("outcome_end_column") or partition.get("date_column")
    if column:
        return column
    if "partition_sha256" not in partition or "partition_id" not in partition:
        return "date"
    source = {key: partition[key] for key in _SOURCE_KEYS if key in partition}
    for name in rows[0]:
        rule = {"kind": "chronological", "date_column": name, "training_through": partition["training_through"]}
        if partition["partition_id"] == datasets._partition_id(source, rule, partition["role"], partition["partition_sha256"]):
            return name
    raise ValueError("The original observation date column cannot be verified.")


def _provenance(order, rows, result, partition, inputs, *, modeled=True):
    """Verify source identities, chronology and any attached accounting records."""
    method = order.get("analysis_method") or order.get("recipe") or order["approved"].get("analysis_method") or {}
    cutoff = partition["training_through"]
    column = method["session_column"] if modeled else _observation_column(method, partition, rows)
    role = "training" if modeled else partition["role"]
    if role not in ("training", "holdout") or (inputs is not None and inputs.get("arguments", {}).get("partition", role) != role):
        raise ValueError("The study role differs from its inputs.")
    if "exposure" in result:
        look = result["exposure"]
        if role == "training":
            _training_exposure(look)
        elif (set(look) != {"earlier_looks_at_this_data", "earlier_looks_at_this_holdout", "checked_against", "holdout_freshness", "note"}
              or any(type(look[key]) is not int or look[key] < 0 for key in ("earlier_looks_at_this_data", "earlier_looks_at_this_holdout"))
              or look["earlier_looks_at_this_holdout"] > look["earlier_looks_at_this_data"]
              or look["holdout_freshness"] not in ("unknown", "fresh", "repeated")
              or look["checked_against"] not in ("shared register", "this journal only")):
            raise ValueError("The holdout exposure record is inconsistent.")
    provenance = result.get("input_provenance", {"observations": partition})
    observed = provenance["observations"]
    if observed is not partition:
        _partition(partition, "observations", cutoff, column, rows)
        for key in ("dataset_id", "partition_id", "partition_sha256", "sha256"):
            if key in partition and partition[key] != observed.get(key):
                raise ValueError("The training partition identities disagree.")
    # Typed specifications admit observations alone. Otherwise Jarvis can also
    # attach an independently reconciled ledger and marks, always as a pair.
    paired = "pnl" in result
    if set(provenance) != (set(datasets.KINDS) if paired else {"observations"}):
        raise ValueError("The result and its input kinds disagree.")
    # Only a standalone observation-cost check lacks a run. Every reader
    # passes an input mapping, including when the supporting arrays are absent.
    if paired:
        _pnl(order, result, inputs)
    inputs = {} if inputs is None else inputs
    args = inputs.get("arguments", {})
    if not paired and has_pnl(result, inputs):
        raise ValueError("Both ledger and marks must accompany a P&L result.")
    for kind, item in provenance.items():
        if "input_provenance" in result and item.keys() - _SOURCE_KEYS - _PARTITION_KEYS:
            raise ValueError("Unknown partition metadata.")
        data = rows if kind == "observations" else inputs.get(kind)
        _partition(item, kind, cutoff, column if kind == "observations" else "date", data, role)
        name = "dataset_id" if kind == "observations" else kind + "_dataset_id"
        if args.get(name) is not None and args[name] != item.get("dataset_id"):
            raise ValueError("The recorded input names differ from the request.")
    if paired:
        for key in ("dataset_id", "partition_id"):
            ids = [item[key] for item in provenance.values() if key in item]
            if len(ids) != len(set(ids)):
                raise ValueError("Distinct input kinds cannot share an identifier.")


def reconcile(order, rows, result, context, *, inputs=None):
    """Return only the checked row digest. Failures are reported without displaying raw cell contents."""
    from . import checks
    method, brief = order["analysis_method"], order["approved"]
    evidence, partition = brief["evidence_plan"], context["partition"]
    plan.validate(evidence)
    panel_spec.require_settings(method, "portfolio", order["unit"])
    source = methods.installed("portfolio_rebalance")
    designs = context.get("designs")
    if (partition["role"] != "training" or evidence["claim"] != "estimate" or evidence["study_type"] != "portfolio"
            or evidence.get("result_type", "return_after_costs") != "return_after_costs"
            or digest(context.get("plan", evidence)) != digest(evidence)
            or method["module"] != "portfolio_rebalance" or not source or method["implementation_sha256"] != sha256(source).hexdigest()
            or digest(method) != digest(brief["analysis_method"]) or digest(brief) != order["brief_sha256"]
            or designs is not None and any(designs[key] != order["brief_sha256"] for key in ("approved", "run"))
            or order.get("required_inputs", method["required_inputs"]) != method["required_inputs"]
            or order["question"] != brief["question"]
            or not isinstance(method["checks"], list) or not all(isinstance(s, str) and s.strip() for s in method["checks"])
            or "training_run_id" in result
            or not isinstance(result["limitations"], list) or not all(isinstance(s, str) for s in result["limitations"])
            or ("specification" in result) != ("specification" in brief)
            or brief.get("unit", order["unit"]) != order["unit"] or brief.get("round_trip_cost") is not None):
        raise ValueError("The approved estimate does not match the work order or partition.")
    _provenance(order, rows, result, partition, inputs)
    fingerprint = digest(sorted(rows, key=encode))
    if ([s for s in method["required_inputs"] if exposure._name(s) == FIELD] != [FIELD]
            or _declarations(method) != [PREFIX + fingerprint]
            or "checks" in order and _declarations(order) != [PREFIX + fingerprint]
            or any(_declarations(copy) not in ([], [PREFIX + fingerprint]) for copy in _methods(order))):
        raise ValueError("The approved cost evidence does not match the training rows.")
    seen, schema, starts = set(), None, {}
    for row in rows:
        end, start = row[method["session_column"]], row[method["entry_column"]].strip()
        if starts.setdefault(end, start) != start:
            raise ValueError("The period identities do not agree.")
        kinds = _components(row, method, seen)
        if schema is not None and kinds != schema:
            raise ValueError("Periods do not report the same components.")
        schema = kinds

    # Compare the entire public report, including its limitations, timing and
    # optional specification. A valid net cannot vouch for an added fill rate
    # or other headline. The independent book and cost checks still follow.
    from recipes import portfolio_rebalance
    decisions, selected = None, rows
    if "specification" in brief:
        decisions, selected = specification.prepare(order, rows, {"observations": partition}, "training")
    expected = portfolio_rebalance.evaluate(order, selected)
    if decisions is not None:
        expected = specification.attach(order, rows, decisions, expected)
    public = {key: value for key, value in result.items() if key not in ("input_provenance", "exposure", "pnl")}
    if encode(public) != encode(expected):
        raise ValueError("The public result differs from the approved portfolio report.")
    groups = checks.periods(order, rows, exact=True)
    held = checks.books(order, groups, exact=True)
    parts = checks._portfolio_parts(order, groups, held)
    checks._check_portfolio_totals(order, result, groups, held, parts)
    _report(order, result, groups, held, parts, starts)
    return fingerprint


def _instruments(groups, held):
    """Gross less holding components. The benchmark belongs to the portfolio alone.

    All separate entry and exit rates have already been checked to be zero.
    """
    from . import panels
    totals = {}
    for group, book in zip(groups, held):
        for name, weight in book.items():
            row = group["rows"][name]
            item = totals.setdefault(name, {"periods_long": 0, "periods_short": 0, "gross": 0, "cost": 0})
            item["periods_long" if weight > 0 else "periods_short"] += 1
            item["gross"] += 100 * weight * row["outcome"]
            item["cost"] += 100 * abs(weight) * row["hold_cost"]
    for item in totals.values():
        item["net"] = item["gross"] - item["cost"]
        for key in ("gross", "cost", "net"):
            item[key] = panels.text(item[key])
    return totals


def _report(order, result, groups, held, parts, starts):
    """Check the displayed amounts, units and interval at the recipe's published precision."""
    from . import panels
    if not any(p["cost"] for p in parts):
        raise ValueError("The portfolio did not pay a period charge.")
    text, unit = panels.text, order["unit"]
    net = [100 * p["net"] for p in parts]
    series = [[g["key"], text(value)] for g, value in zip(groups, net)]
    positions = [{"period": g["key"], "entry": starts[g["key"]],
                  "long": sorted(k for k, v in book.items() if v > 0), "short": sorted(k for k, v in book.items() if v < 0)}
                 for g, book in zip(groups, held)]
    years = panels.by_year([{"exit": g["key"]} for g in groups], net)
    stats = panels.describe(net)
    with panels.exact():
        spread = stats["standard_deviation"]
        annual = panels.decimal(order["analysis_method"]["periods_per_year"]).sqrt()
        sharpe = stats["mean"] / spread * annual if spread else None
    expected = {
        "unit": unit, "n": len(net), "by_event": dict(series), "positions": positions, "return_series": series,
        "by_instrument": _instruments(groups, held), "concentration": panels.concentration(held),
        "by_year": [{"year": year, "periods": len(values), "mean": text(panels.mean(values)), "total": text(sum(values))}
                    for year, values in years.items()], "cohorts": panels.cohorts(years),
        "mean_excess_change": text(stats["mean"]), "gross_mean": text(panels.mean([100 * p["gross"] for p in parts])),
        "cost_mean": text(panels.mean([100 * p["cost"] for p in parts])),
        "benchmark_mean": text(panels.mean([100 * g["benchmark"] for g in groups])),
        **panels.statistics(stats), "sharpe_ratio": text(sharpe), "maximum_drawdown": text(panels.drawdown(net))}
    metrics = (("mean_net", "Mean net return per period", "mean_excess_change", unit),
               ("mean_gross", "Mean return per period before costs", "gross_mean", unit),
               ("mean_cost", "Mean cost per period", "cost_mean", unit),
               ("t_careful", "Careful t-statistic", "t_statistic_careful", "standard errors"),
               ("sharpe", "Sharpe ratio per year", "sharpe_ratio", "ratio"),
               ("maximum_drawdown", "Deepest fall of the running sum", "maximum_drawdown", "percentage points"))
    expected["metrics"] = [{"key": key, "label": label, "unit": metric_unit, "value": expected[field]}
                           for key, label, field, metric_unit in metrics if expected[field] is not None]
    # JSON comparison also distinguishes booleans from integer counts.
    if encode({name: result[name] for name in expected}) != encode(expected):
        raise ValueError("The displayed portfolio does not match its positions, charges or returns.")
