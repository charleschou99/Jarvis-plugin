"""Qlib worker: scores one formula on one store. Runs in the .venv.

`run`, `daily` and the command line only accept the two training segments and a store that
ends by 2024-12-31. The prototype's door to the sealed holdout is not part of this copy.

Trading day t means: signal from data through the close of t, buy at the open of t+1, sell at
the open of t+2. Returns on row t cover exactly that open-to-open day.
"""
import argparse
import contextlib
import csv
import datetime as dt
import hashlib
import json
import logging
import math
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = Path(tempfile.gettempdir()) / "jarvis-lab"  # The caller points TEMP at its own scratch folder.
# Set before Qlib pulls in mlflow and matplotlib: no telemetry, nothing in the home folder.
os.environ.update(
    MLFLOW_DISABLE_TELEMETRY="true",
    DO_NOT_TRACK="true",
    MPLCONFIGDIR=str(CACHE / "matplotlib"),
    MLFLOW_TRACKING_URI=(CACHE / "mlruns").as_uri(),
)

import numpy as np
import pandas as pd

from lab import formula as guard
from lab import store as stores

SEGMENTS = {
    "research": (dt.date(2020, 1, 1), dt.date(2023, 12, 29)),  # The last positions are sold on 2023-12-31, so no later price is used.
    "validation": (dt.date(2024, 1, 1), dt.date(2024, 12, 29)),
}
HOLD, MIN_USABLE, COST = 6, 20, 0.001
YEAR = 365  # crypto trades every day
LAGS = 10  # days that a return may depend on, for the careful standard errors
# Calendar days loaded before the first signal. Must exceed the guard's look-back limit, because
# Qlib's own warm-up is one day short for Delta.
WARM_UP = guard.MAX_LOOKBACK + 10


class Refused(ValueError):
    """The request is outside what this worker may do."""


# ---------------------------------------------------------------- Qlib


def _custom_operators():
    from qlib.data import ops
    from qlib.data._libs.rolling import rolling_resi, rolling_rsquare, rolling_slope

    class EMA(ops.EMA):
        """Qlib's EMA weights, over the last N days only. Qlib's own EMA(x,N) reads all loaded
        history, so its value would change with the start date of the query."""

        def _load_internal(self, instrument, start_index, end_index, *args):
            series = _finite(self.feature.load(instrument, start_index, end_index, *args))
            x = np.concatenate([np.full(self.N - 1, np.nan), series.to_numpy()])
            seen = np.lib.stride_tricks.sliding_window_view(x, self.N)
            weights = (1 - 2 / (1 + self.N)) ** np.arange(self.N)[::-1]
            with np.errstate(invalid="ignore", divide="ignore"):
                total = np.where(np.isnan(seen), 0, seen) @ weights / (~np.isnan(seen) @ weights)
            return pd.Series(total, index=series.index)

    # In these three one infinite input turns every later value into NaN, however old it is.
    # The pandas-based operators treat infinity as missing, so these now do the same.
    class Slope(ops.Slope):
        def _load_internal(self, instrument, start_index, end_index, *args):
            series = _finite(self.feature.load(instrument, start_index, end_index, *args))
            return pd.Series(rolling_slope(series.to_numpy(), self.N), index=series.index)

    class Resi(ops.Resi):
        def _load_internal(self, instrument, start_index, end_index, *args):
            series = _finite(self.feature.load(instrument, start_index, end_index, *args))
            return pd.Series(rolling_resi(series.to_numpy(), self.N), index=series.index)

    class Rsquare(ops.Rsquare):
        def _load_internal(self, instrument, start_index, end_index, *args):
            series = _finite(self.feature.load(instrument, start_index, end_index, *args))
            out = pd.Series(rolling_rsquare(series.to_numpy(), self.N), index=series.index)
            flat = np.isclose(series.rolling(self.N, min_periods=1).std(), 0, atol=2e-05)  # as Qlib
            return out.mask(flat)

    return [EMA, Slope, Resi, Rsquare]


def _finite(series):
    return series.astype("float64").replace([np.inf, -np.inf], np.nan)


def _start_qlib(folder):
    """Fresh Qlib on this store: one process, no disk cache, memory cache cleared."""
    import qlib

    qlib.init(
        provider_uri=str(Path(folder).resolve()),
        region="us",
        kernels=1,
        joblib_backend="threading",
        expression_cache=None,
        dataset_cache=None,
        local_cache_path=str(CACHE / "qlib"),
        logging_level=logging.ERROR,
        custom_ops=_custom_operators(),
        exp_manager={
            "class": "MLflowExpManager",
            "module_path": "qlib.workflow.expm",
            "kwargs": {"uri": (CACHE / "mlruns").as_uri(), "default_exp_name": "unused"},
        },
    )


def _load(folder, text, names, first, last):
    """Return {field: array of days x names}. `text` must already have passed the guard."""
    from qlib.data import D

    _start_qlib(folder)
    index = pd.date_range(first, last)

    def table(field):
        frame = D.features(list(names), [field], start_time=str(first), end_time=str(last), freq="day")
        if frame.empty:
            return np.full((len(index), len(names)), np.nan)
        wide = frame[field].unstack("instrument").reindex(index=index, columns=list(names))
        return wide.to_numpy(dtype="float64")

    return {"value": table(text), "open": table("$open"), "close": table("$close")}


# ---------------------------------------------------------------- portfolio


class _Book:
    """One portfolio, traded once a day at the open."""

    def __init__(self):
        self.weights = {}  # name -> share of value, drifted to the present; the rest is cash
        self.net, self.turnover, self.forced = [], [], 0

    def trade(self, target, growth, forced):
        """Move to `target` at the open, hold a day. `growth` is exit price / entry price."""
        names = sorted(set(self.weights) | set(target))
        traded = math.fsum(abs(target.get(n, 0.0) - self.weights.get(n, 0.0)) for n in names)
        start = 1 - COST * traded
        after = {n: w * growth[n] for n, w in target.items()}
        sold = math.fsum(after[n] for n in after if n in forced)
        end = 1 + math.fsum(after[n] - target[n] for n in after) - COST * sold
        self.weights = {n: v / end for n, v in after.items() if n not in forced}
        self.net.append(start * end - 1)
        self.turnover.append(traded + start * sold)
        self.forced += sum(n in forced for n in after)

    def close(self):
        """Sell what is left at the last open, on the last row."""
        held = math.fsum(self.weights.values())
        value = 1 + self.net[-1]
        self.net[-1] = value * (1 - COST * held) - 1
        self.turnover[-1] += value * held
        self.weights = {}


def _read_universe(universe_csv):
    months = {}
    with open(universe_csv, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            month, name = row["month"], row["instrument"]
            if dt.datetime.strptime(month, "%Y-%m").strftime("%Y-%m") != month:
                raise Refused(f"unreadable month {month!r}")
            if name in months.setdefault(month, set()):
                raise Refused(f"{name} is listed twice in {month}")
            months[month].add(name)
    return months


def _simulate(text, folder, months, start, end):
    """The shared calculation. Callers decide which dates and which store are allowed."""
    days = [start + dt.timedelta(n) for n in range((end - start).days + 1)]
    calendar = stores.calendar(folder)
    if not days or start < calendar[0] or end + dt.timedelta(2) > calendar[-1]:
        raise Refused("the store does not cover these dates and the two days after them")
    wanted = {f"{d:%Y-%m}" for d in days}
    if wanted - set(months):
        raise Refused(f"the universe has no month {min(wanted - set(months))}")
    names = sorted(set().union(*(months[m] for m in wanted)))
    unknown = set(names) - set(stores.instruments(folder))
    if unknown:
        raise Refused(f"the store has no {min(unknown)}")
    first = max(calendar[0], start - dt.timedelta(WARM_UP))
    data = _load(folder, text, names, first, end + dt.timedelta(2))
    column = {n: i for i, n in enumerate(names)}

    strategy, benchmark = _Book(), _Book()
    chosen, ics = [], []
    counts = dict.fromkeys(("member_days", "usable_member_days", "no_value", "no_entry_price"), 0)
    counts["days_without_positions"] = counts["days_chosen_by_name"] = 0
    for day in days:
        t = (day - first).days
        value, buy = data["value"][t], data["open"][t + 1]
        members = sorted(months[f"{day:%Y-%m}"])
        priced = [n for n in members if buy[column[n]] > 0]
        # Infinity is not a value: it comes from dividing by zero or a float32 overflow.
        usable = [n for n in priced if math.isfinite(value[column[n]])]
        counts["member_days"] += len(members)
        counts["no_entry_price"] += len(members) - len(priced)
        counts["no_value"] += len(priced) - len(usable)
        counts["usable_member_days"] += len(usable)
        if len(usable) < MIN_USABLE:
            counts["days_without_positions"] += 1
            usable = []
        growth, forced = {}, set()
        for n in priced:
            i = column[n]
            sell = data["open"][t + 2][i]
            if not sell > 0:
                sell = data["close"][t + 1][i]  # same bar as the entry, so it exists
                forced.add(n)
            growth[n] = sell / buy[i]
        order = sorted(usable, key=lambda n: (-value[column[n]], n))
        top = order[:HOLD]
        # Equal values at the edge: the alphabet decided, not the formula.
        counts["days_chosen_by_name"] += int(len(order) > HOLD and value[column[order[HOLD - 1]]] == value[column[order[HOLD]]])
        strategy.trade({n: 1 / len(top) for n in top}, growth, forced)
        benchmark.trade({n: 1 / len(priced) for n in priced}, growth, forced)  # The same for every formula.
        chosen.append(top)
        if usable:
            ics.append(_rank_correlation([value[column[n]] for n in usable], [growth[n] for n in usable]))
    strategy.close()
    benchmark.close()
    counts["sold_at_last_close"] = {"strategy": strategy.forced, "benchmark": benchmark.forced}
    return {"days": days, "chosen": chosen, "strategy": strategy, "benchmark": benchmark, "ics": ics, "counts": counts}


# ---------------------------------------------------------------- statistics


def _rank_correlation(a, b):
    a, b = pd.Series(a).rank().to_numpy(), pd.Series(b).rank().to_numpy()
    a, b = a - a.mean(), b - b.mean()
    size = math.sqrt((a @ a) * (b @ b))
    return float(a @ b) / size if size else None


def _t_stat(values):
    if len(values) < 2:
        return None
    spread = float(np.std(values, ddof=1))
    return float(np.mean(values)) / (spread / math.sqrt(len(values))) if spread else None


def _regression(y, x=None):
    """Mean of y, or intercept and slope of y on x, one slope for each column: (coefficients, t of the first one). None where it cannot be computed.

    The t uses the larger of the plain standard error and the Newey-West one, which allows returns to depend on the
    days before them and on changing volatility."""
    y = np.asarray(y, dtype="float64")
    columns = np.ones((len(y), 1)) if x is None else np.column_stack([np.ones(len(y)), x])
    free = len(y) - columns.shape[1]
    if free < 1 or np.linalg.matrix_rank(columns) < columns.shape[1]:
        return None, None
    inverse = np.linalg.inv(columns.T @ columns)
    found = inverse @ columns.T @ y
    left = y - columns @ found
    scores = columns * left[:, None]
    spread = scores.T @ scores
    for lag in range(1, min(LAGS, len(y) - 1) + 1):
        shifted = scores[lag:].T @ scores[:-lag]
        spread += (1 - lag / (LAGS + 1)) * (shifted + shifted.T)
    plain, careful = inverse[0, 0] * (left @ left) / free, (inverse @ spread @ inverse)[0, 0] * len(y) / free
    error = math.sqrt(max(plain, careful))
    # A strategy that is the benchmark leaves rounding only.
    return found, float(found[0]) / error if error > 1e-12 * max(1.0, float(np.abs(y).max())) else None


def _path(net):
    """Growth, risk and how long the account stays below its earlier high."""
    wealth = peak = 1.0
    worst, below, spells = 0.0, 0, []
    for r in net:
        wealth *= 1 + r
        if wealth >= peak:
            if below:
                spells.append(below + 1)  # counts the day the old high is reached again
            peak, below = wealth, 0
        else:
            below += 1
            worst = min(worst, wealth / peak - 1)
    spread = float(np.std(net, ddof=1)) if len(net) > 1 else 0.0
    return {
        "cagr": wealth ** (YEAR / len(net)) - 1,
        "sharpe": float(np.mean(net)) / spread * math.sqrt(YEAR) if spread else None,
        "max_drawdown": worst,
        "avg_recovery_days": float(np.mean(spells)) if spells else None,
        "max_recovery_days": max(spells + [below]),
        "unrecovered_days": below,
    }


def _summary(result):
    days, books = result["days"], {k: result[k] for k in ("strategy", "benchmark")}
    excess = [100 * (s - b) for s, b in zip(books["strategy"].net, books["benchmark"].net)]
    ics = [x for x in result["ics"] if x is not None]
    paths = {k: _path(book.net) for k, book in books.items()}
    # What is left after the part of the strategy that its share of the benchmark explains.
    line, alpha_t = _regression(*(100 * np.asarray(books[k].net) for k in ("strategy", "benchmark")))
    # The same with a beta for each year, because a beta that was high in the good years would look like skill. And with the
    # benchmark of the day before (Dimson), because coins that trade little follow the market late and seem to have less beta.
    years = sorted({d.year for d in days})
    market = 100 * np.asarray(books["benchmark"].net)
    market = np.column_stack([market[:, None] * np.array([[d.year == year for year in years] for d in days]), np.r_[0, market[:-1]]])
    out = {
        "n_days": len(days),
        "mean_excess_net_pp": float(np.mean(excess)),
        "t_stat": _t_stat(excess),
        "t_stat_careful": _regression(excess)[1],
        "beta": None if line is None else float(line[1]),
        "alpha_pp": None if line is None else float(line[0]),
        "alpha_t": alpha_t,
        "alpha_t_yearly_beta": _regression(100 * np.asarray(books["strategy"].net), market)[1],
        "rank_ic_mean": float(np.mean(ics)) if ics else None,
        "rank_ic_t": _t_stat(ics),
        "turnover_daily": {k: float(np.mean(book.turnover)) for k, book in books.items()},
    }
    for key in paths["strategy"]:
        out[key] = {k: paths[k][key] for k in books}
    out["yearly"] = {
        str(year): float(np.mean([e for e, d in zip(excess, days) if d.year == year]))
        for year in years
    }
    out["counts"] = {**result["counts"], "rank_ic_days": len(ics)}
    return out


def _rows(result):
    return [
        {"date": str(d), "strategy_net_return": f"{100 * s:.10f}", "benchmark_net_return": f"{100 * b:.10f}"}
        for d, s, b in zip(result["days"], result["strategy"].net, result["benchmark"].net)
    ]


def _code_sha256():
    here = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for name in ("formula.py", "store.py", "evaluate.py"):
        digest.update(hashlib.sha256((here / name).read_bytes()).digest())
    return digest.hexdigest()


# ---------------------------------------------------------------- ordinary use: training only


def _training(formula, store, universe_csv, segment):
    if segment not in SEGMENTS:
        raise Refused(f"segment must be one of {sorted(SEGMENTS)}")
    text = guard.check(formula)
    days, digest = stores.inspect(store)
    stores.require_training_only(days)
    months = _read_universe(universe_csv)
    if max(months, default="") > stores.TRAIN_LAST_DATE[:7]:
        raise Refused("the universe holds months after the training data")
    return text, digest, _simulate(text, store, months, *SEGMENTS[segment])


def run(formula, store, universe_csv, segment):
    """Metrics for one training segment."""
    text, digest, result = _training(formula, store, universe_csv, segment)
    return {
        "formula": text,
        "segment": segment,
        **_summary(result),
        "store_sha256": digest,
        "universe_sha256": hashlib.sha256(Path(universe_csv).read_bytes()).hexdigest(),
        "code_sha256": _code_sha256(),
    }


def daily(formula, store, universe_csv, segment):
    """Per-day net returns in percentage points for one training segment."""
    return _rows(_training(formula, store, universe_csv, segment)[2])


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m lab.evaluate", allow_abbrev=False)
    parser.add_argument("--formula", required=True)
    parser.add_argument("--store", required=True)
    parser.add_argument("--universe", required=True)
    parser.add_argument("--segment", required=True, choices=sorted(SEGMENTS))
    args = parser.parse_args(argv)
    try:
        # Libraries may print; only the result goes to stdout.
        with contextlib.redirect_stdout(sys.stderr):
            result = run(args.formula, args.store, args.universe, args.segment)
    except (Refused, guard.FormulaError, stores.StoreError) as problem:
        print(f"refused: {problem}", file=sys.stderr)
        return 2
    print(json.dumps(result, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
