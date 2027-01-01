"""Reference paired-event recipe and optional reconciled P&L attribution."""
from collections import defaultdict
from datetime import date
import hashlib
import types
from decimal import Decimal, InvalidOperation

from . import exposure, methods, specification
from .research import require_compatible_recipe
from .store import coded, coding, digest
from .profiles import IMPLEMENTATION_CHANGED, ROOT, analysis_method


def number(value):
    try:
        parsed = Decimal(str(value))
    except InvalidOperation:
        raise coded("values_invalid", "A monetary or study observation is missing or invalid.") from None
    if not parsed.is_finite():
        raise coded("values_invalid", "Study inputs must be finite.")
    return parsed


def pnl_report(ledger, marks, currency):
    """Format the reconciled account for a newly calculated study."""
    equity, drawdown, details = pnl_account(ledger, marks, currency)
    return {"currency": currency.upper(), "net": str(equity), "maximum_drawdown": str(drawdown), **details}


def pnl_account(ledger, marks, currency):
    """Calculate balances and attribution without applying a report's headline formatting."""
    if not isinstance(currency, str) or len(currency) != 3 or not currency.isascii() or not currency.isalpha():
        raise coded("settings_invalid", "Specify the three-letter P&L reporting currency in the research profile.")
    components = ("price_pnl", "fees", "carry_cost", "dividends")
    by_day = defaultdict(list)
    keys = set()
    for row in ledger:
        day = date.fromisoformat(row["date"])
        trade, stage = row["trade_id"].strip(), row["lifecycle"]
        key = day, trade, stage
        if key in keys or not trade or stage not in ("entry", "hold", "exit"):
            raise coded("ledger_invalid", "Ledger lines must have a unique date/trade/lifecycle and a valid lifecycle.")
        keys.add(key)
        net = number(row["net_pnl"])
        if row.get("basis") == "net_mark":
            if any(row.get(c) not in (None, "") for c in components):
                raise coded("ledger_invalid", "Supply either gross components or an explicitly unallocated net mark.")
            amounts = {"unallocated_net": net}
        else:
            amounts = {c: number(row[c]) for c in components}
            if (amounts["fees"] < 0 or amounts["price_pnl"] - amounts["fees"] - amounts["carry_cost"]
                    + amounts["dividends"] != net):
                raise coded("ledger_invalid", f"P&L reconciliation failed for {trade} on {day}; inspect fees and signed cash flows.")
        by_day[day].append((trade, stage, net, amounts))
    daily = {date.fromisoformat(row["date"]): number(row["net_pnl"]) for row in marks}
    if not daily or len(daily) != len(marks) or not by_day.keys() <= daily.keys():
        raise coded("ledger_invalid", "Need independent, unique daily marks covering all ledger dates.")
    phases = []
    trades = defaultdict(lambda: defaultdict(Decimal))
    equity = peak = worst_dd = Decimal(0)
    for day, reported in sorted(daily.items()):
        items = by_day[day]
        if sum((line[2] for line in items), Decimal(0)) != reported:
            raise coded("ledger_invalid", f"Trade contributions do not reconcile to the independent mark on {day}.")
        if reported < 0:
            phase = "drawdown"
        elif reported > 0:
            phase = "recovery" if equity < peak else "gain"
        else:
            phase = "flat"
        equity += reported
        peak = max(peak, equity)
        worst_dd = max(worst_dd, peak - equity)
        if not phases or phases[-1]["phase"] != phase:
            phases.append({"phase": phase, "start": str(day), "net": Decimal(0), "trades": defaultdict(Decimal),
                           "lifecycle": defaultdict(Decimal), "components": defaultdict(Decimal)})
        period = phases[-1]
        period["end"] = str(day)
        period["net"] += reported
        for trade, stage, net, amounts in items:
            period["trades"][trade] += net
            trades[trade][stage] += net
            period["lifecycle"][stage] += net
            for name, amount in amounts.items():
                period["components"][name] += amount
    for period in phases:
        contributors = period["trades"]
        top = max(contributors, key=lambda k: abs(contributors[k])) if contributors else None
        period["explanation"] = (f"From {period['start']} to {period['end']}, the {period['phase']} phase "
                                 f"contributed {period['net']} {currency.upper()}. "
                                 + (f"Trade {top} had the largest absolute contribution ({contributors[top]})." if top
                                    else "Positions contributed zero."))
        period["net"] = str(period["net"])
        for key in ("trades", "lifecycle", "components"):
            period[key] = {k: str(v) for k, v in period[key].items()}
    trade_totals = {trade: sum(stages.values()) for trade, stages in trades.items()}
    worst_trade = min(trade_totals, key=trade_totals.get) if trades else None
    details = {"phases": phases,
               "trades": {trade: {"net": str(trade_totals[trade]), "lifecycle": {s: str(v) for s, v in stages.items()}}
                          for trade, stages in trades.items()},
               "lowest_trade_contribution": {"trade": worst_trade, "net": str(trade_totals[worst_trade])} if trades else None,
               "reconciliation": "Dated trade contributions reconcile to independent daily marks. Unallocated net denotes costs embedded in a net mark."}
    return equity, worst_dd, details


def require_installed(method):
    """Refuse a bound method whose installed code is another one, or cannot be loaded. Nothing of it runs."""
    expected = (method or {}).get("implementation_sha256")
    if not expected:
        return
    try:
        source = methods.source(method.get("module"), ROOT)
    except FileNotFoundError:
        raise coded("method_changed", IMPLEMENTATION_CHANGED) from None
    if hashlib.sha256(source).hexdigest() != expected:
        raise coded("method_changed", IMPLEMENTATION_CHANGED)


def _load_recipe(method, module_name):
    """Run the bound source bytes so a long-lived process cannot reuse a stale module or pyc."""
    expected = method.get("implementation_sha256")
    try:
        # Legacy unbound methods must also see new source on each call.
        source = methods.source(module_name, ROOT)
    except FileNotFoundError:
        if expected:
            raise coded("method_changed", IMPLEMENTATION_CHANGED) from None
        raise
    if expected and hashlib.sha256(source).hexdigest() != expected:
        raise coded("method_changed", IMPLEMENTATION_CHANGED)
    loaded = types.ModuleType("recipes." + module_name)
    loaded.__file__ = str(ROOT / "recipes" / f"{module_name}.py")
    loaded.__package__ = "recipes"
    exec(compile(source, loaded.__file__, "exec"), loaded.__dict__)
    return loaded


def analyze(order, rows, ledger=None, marks=None, *, prior_session_reference=None, partition="training", fitted_parameters=None, input_provenance=None,
            report_overlap=False):
    method = analysis_method(order)
    if not method:
        raise coded("method_missing", "Analysis method needs implementation.")
    brief = order["approved"]
    if digest(brief) != order["brief_sha256"]:
        raise coded("brief_changed", "The work order does not match the approved brief.")
    require_compatible_recipe(brief, method)
    module_name = method.get("module")
    if module_name is None and method.get("id") == "paired-event-change":
        module_name = "paired_event_change"
    if not isinstance(module_name, str) or not module_name.isidentifier():
        raise coded("method_missing", "Select an installed analysis method.")
    recipe = _load_recipe(method, module_name)
    missing = sorted({name for row in rows for name in method["required_inputs"] if name not in row})
    if missing:
        raise coded("columns_missing", "Missing required observation columns: " + ", ".join(missing))
    decisions, supplied = None, rows
    if "specification" in brief:
        # The method computes on the rows it is given, so the approved row rules apply before it runs.
        decisions, rows = specification.prepare(order, supplied, input_provenance, partition)
    if prior_session_reference is not None:
        order = {**order, "prior_session_reference": prior_session_reference}
    with coding("calculation_refused"):  # An installed method knows no codes.
        if hasattr(recipe, "fit"):
            if partition == "training":
                fitted_parameters = recipe.fit(order, rows)
            if not isinstance(fitted_parameters, dict):
                raise coded("not_fitted", "The recipe requires a fitted parameter object from its training run.")
            result = recipe.evaluate(order, rows, fitted_parameters)
            result["fitted_parameters"] = fitted_parameters
        else:
            result = recipe.evaluate(order, rows)
    if decisions is not None:
        result = specification.attach(order, supplied, decisions, result)
    if (ledger is None) != (marks is None):
        raise coded("request_invalid", "P&L requires both the trade ledger and independent daily marks.")
    if ledger is not None:
        with coding("ledger_invalid"):
            result["pnl"] = pnl_report(ledger, marks, order.get("pnl_currency"))
    if report_overlap:
        # Here and not in the engine, so that a study's archived code can give the same words again.
        result = {**result, **exposure.independence(result, method)}
    return result
