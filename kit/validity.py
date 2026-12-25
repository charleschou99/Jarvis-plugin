"""Research validity statistics: count the search and the overlap before judging the winner.

Pure functions, no I/O. Results are JSON-serialisable dicts. Two kinds of refusal:

* malformed input (duplicate identities, end before start, non-finite numbers) raises ValueError;
* a diagnostic that the evidence cannot support returns a `status` other than "ok" ("insufficient",
  "refused" or "inapplicable") with a `reason` and no figure, so final_assessment turns it into HOLD.

No function carries a default acceptance threshold. Only the fund sets those.

Sources: Bailey and Lopez de Prado, "The Deflated Sharpe Ratio" (2014); Bailey, Borwein, Lopez de Prado
and Zhu, "The Probability of Backtest Overfitting" (2015); Lopez de Prado, "Advances in Financial Machine
Learning" (2018), chapter 7, for purging and embargo.
"""
from datetime import date, datetime, timedelta
from itertools import combinations
import math
from statistics import NormalDist

EULER_GAMMA = 0.5772156649015329
NORMAL = NormalDist()
# A computing bound, not a statistical threshold: 16 blocks already means 12,870 splits (the paper's example).
MAX_BLOCKS = 16


# ---------------------------------------------------------------- inputs

def _moment(value, name):
    """A date or a timestamp; a date-only value stays a date so the two are never mixed silently."""
    try:
        if isinstance(value, str):
            return date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value)
    except ValueError:
        pass
    if isinstance(value, date):
        return value
    raise ValueError(f"{name} needs an ISO date or timestamp, not {value!r}.")


def _comparable(moments):
    kinds = {(isinstance(m, datetime), isinstance(m, datetime) and m.tzinfo is not None) for m in moments}
    if len(kinds) > 1:
        raise ValueError("Use only dates, only local timestamps or only timestamps with a zone; mixing them is ambiguous.")


def _finite(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number, not {value!r}.")
    return float(value)


def _count(value, name, least):
    if type(value) is not int or value < least:
        raise ValueError(f"{name} must be a whole number of at least {least}.")
    return value


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"State the {name}.")
    return value.strip()


def _stop(status, reason, **details):
    return {"status": status, "reason": reason, **details}


def _intervals(rows, *extra):
    """Parse rows with a unique id and a start/end interval; `extra` names further moments."""
    parsed = []
    for row in rows:
        item = {"id": row["id"], **{name: _moment(row[name], name) for name in ("start", "end", *extra)}}
        if "instrument" in row:
            item["instrument"] = row["instrument"]
        parsed.append(item)
    if len({item["id"] for item in parsed}) != len(parsed):
        raise ValueError("Every row needs its own identity; a duplicate was supplied.")
    _comparable([item[name] for item in parsed for name in ("start", "end", *extra)])
    for item in parsed:
        if item["end"] < item["start"]:
            raise ValueError(f"The interval of {item['id']} ends before it starts.")
    return parsed


def _overlap(a, b):
    """Positions run from the close of `start` to the close of `end`, so intervals that only touch do not
    overlap. Two intervals with the same start always do, which covers same-day events."""
    return a["start"] == b["start"] or (a["start"] < b["end"] and b["start"] < a["end"])


# ---------------------------------------------------------------- 1. walk-forward

def purged_walk_forward(observations, *, embargo_days, embargo_basis, folds=None, test_windows=None):
    """Chronological folds that train only on outcomes already known, listing every row removed.

    Each observation has `id`, `decision`, `start`, `end` (the label interval) and optionally `available`,
    the moment its outcome could first be used (default `end`). Rows arrive sorted by decision.

    Give either `folds` or `test_windows`. With k folds the distinct decision times are cut into k + 1 equal
    blocks: the first (plus any remainder) only trains and each later block is one test window. Explicit
    windows are (first decision, last decision), both inclusive.

    A fold is fitted once, at its first test decision T. Every earlier decision is a training candidate,
    including rows tested in earlier folds, and is removed when
      label_overlaps_test  its label interval overlaps the label interval of a test row
      not_yet_known        available >= T (known at the same moment is not known earlier)
      embargo              available < T but T - available <= embargo_days (calendar days)
    `reason` is the first that applies in that order and `all_reasons` lists each one.

    Deviation from Lopez de Prado: his embargo drops training rows that FOLLOW a test set. Walk-forward never
    trains on later rows, so the embargo here is a gap before the test window, applied in every fold.
    """
    basis = _text(embargo_basis, "basis for the embargo (information delay, horizon or dependency)")
    gap = timedelta(days=_count(embargo_days, "embargo_days", 0))
    rows = _intervals([{**row, "available": row.get("available", row["end"])} for row in observations],
                      "decision", "available")
    for row in rows:
        if row["start"] < row["decision"]:
            raise ValueError(f"The label of {row['id']} starts before its decision, so part of the outcome was already known.")
        if row["available"] < row["end"]:
            raise ValueError(f"The outcome of {row['id']} cannot be available before its label ends.")
    if any(later["decision"] < earlier["decision"] for earlier, later in zip(rows, rows[1:])):
        raise ValueError("Sort the observations by decision time.")
    if (folds is None) == (test_windows is None):
        raise ValueError("Give either a fold count or explicit test windows.")
    if folds is not None:
        # Cutting distinct times, not rows, keeps simultaneous decisions on the same side of a boundary.
        times = sorted({row["decision"] for row in rows})
        size = len(times) // (_count(folds, "folds", 1) + 1)
        if not size:
            raise ValueError("There are too few decision times for that many folds.")
        first = len(times) - size * folds
        windows = [(times[i], times[i + size - 1]) for i in range(first, len(times), size)]
    else:
        windows = [(_moment(low, "test window"), _moment(high, "test window")) for low, high in test_windows]
        _comparable([m for window in windows for m in window] + [row["decision"] for row in rows])
        if not windows or any(high < low for low, high in windows):
            raise ValueError("Each test window needs a first decision no later than its last.")
        if any(later[0] <= earlier[1] for earlier, later in zip(windows, windows[1:])):
            raise ValueError("Test windows must be chronological and must not overlap.")

    result = []
    for number, (low, high) in enumerate(windows, 1):
        test = [row for row in rows if low <= row["decision"] <= high]
        if not test:
            raise ValueError(f"Fold {number} has no test observations.")
        fit_at = test[0]["decision"]
        first_label = min(row["start"] for row in test)
        training, removed = [], []
        for row in rows:
            if row["decision"] >= fit_at:
                break
            reasons = []
            if row["end"] >= first_label and any(_overlap(row, other) for other in test):
                reasons.append("label_overlaps_test")
            if row["available"] >= fit_at:
                reasons.append("not_yet_known")
            elif fit_at - row["available"] <= gap:
                reasons.append("embargo")
            if reasons:
                removed.append({"id": row["id"], "reason": reasons[0], "all_reasons": reasons,
                                "label_end": row["end"].isoformat(), "available": row["available"].isoformat()})
            else:
                training.append(row["id"])
        if not training:
            raise ValueError(f"Fold {number} has no training observations left after purging.")
        later = windows[number][0] if number < len(windows) else None
        result.append({"fold": number, "fitted_at": fit_at.isoformat(), "test_from": low.isoformat(),
                       "test_to": high.isoformat(), "training": training, "test": [row["id"] for row in test],
                       "removed": removed, "later_rows_not_used": len(rows) - len(training) - len(removed) - len(test),
                       # The windows do not overlap in decisions, but a long label can still span two of them.
                       "test_labels_reaching_next_window": [row["id"] for row in test if later and row["end"] > later]})
    tested = [name for fold in result for name in fold["test"]]
    return {"status": "ok", "observations": len(rows), "embargo_days": embargo_days, "embargo_basis": basis,
            "folds": result, "stitched_test": tested, "never_tested": len(rows) - len(tested)}


# ---------------------------------------------------------------- 2. intervals

def rows_crossing(rows, cutoff):
    """Rows open across a cutoff: start <= cutoff < end. A split there would share their outcome."""
    parsed, at = _intervals(rows), _moment(cutoff, "cutoff")
    _comparable([at, *(row["start"] for row in parsed)])
    crossing = [row["id"] for row in parsed if row["start"] <= at < row["end"]]
    return {"cutoff": at.isoformat(), "rule": "start <= cutoff < end", "count": len(crossing), "ids": crossing}


def shared_exposure(first, second):
    """Whether two sets of trades hold the same `instrument` at the same time, listing each overlap.

    Finding none is not proof of independence: different contracts on one underlying still move together,
    so pass the underlying as the instrument to test for that.
    """
    first, second = _intervals(first), _intervals(second)
    _comparable([row["start"] for row in first + second])
    for row in first + second:
        _text(row.get("instrument"), f"instrument of {row['id']}")
    overlaps = [{"first": a["id"], "second": b["id"], "instrument": a["instrument"],
                 "from": max(a["start"], b["start"]).isoformat(), "to": min(a["end"], b["end"]).isoformat()}
                for a in first for b in second if a["instrument"] == b["instrument"] and _overlap(a, b)]
    return {"shares_exposure": bool(overlaps), "overlaps": overlaps,
            "first_trades": len(first), "first_trades_sharing": len({item["first"] for item in overlaps}),
            "second_trades": len(second), "second_trades_sharing": len({item["second"] for item in overlaps}),
            "independence": ("These sets may not be counted as independent samples." if overlaps else
                             "No shared interval was found. That alone does not establish independence.")}


def non_overlapping_count(rows):
    """The most intervals that can be chosen with no two overlapping (earliest end first).

    Conservative: instruments are ignored, so simultaneous positions count once.
    """
    chosen = []
    for row in sorted(_intervals(rows), key=lambda item: (item["end"], item["start"])):
        if not chosen or not _overlap(chosen[-1], row):
            chosen.append(row)
    return {"rows": len(rows), "non_overlapping": len(chosen), "ids": [row["id"] for row in chosen]}


# ---------------------------------------------------------------- 6. applicability

def return_ratio_applicability(measure):
    """Whether Sharpe-type ratios and PBO mean anything for this measure. Unknown measures are refused.

    `measure` has `kind`, `unit`, `net_of_costs` and `capital_base`. Only a periodic strategy return, net of
    costs, as a fraction or percent of a stated capital base qualifies.
    """
    kind, unit = measure.get("kind"), measure.get("unit")
    base = measure.get("capital_base")
    if kind == "event_mean":
        reason = "A descriptive event mean is not the return of a strategy held through time."
    elif kind == "point_difference":
        reason = "A raw price or index point difference has no capital base, so it is not a return."
    elif kind != "periodic_strategy_return":
        reason = f"The measure {kind!r} is not a periodic strategy return."
    elif unit not in ("fraction_of_capital", "percent_of_capital"):
        reason = f"The unit {unit!r} is not a return on capital."
    elif not isinstance(base, str) or not base.strip():
        reason = "The capital base of the return is not stated."
    elif measure.get("net_of_costs") is not True:
        reason = "The returns are not stated to be net of costs."
    else:
        return {"status": "ok", "applicable": True, "kind": kind, "unit": unit, "capital_base": base.strip()}
    return _stop("inapplicable", reason, applicable=False, kind=kind, unit=unit)


# ---------------------------------------------------------------- 3. deflated Sharpe ratio

def _moments(values):
    """Mean, sum of squared deviations, deviations. Constant input gives exactly zero."""
    mean = math.fsum(values) / len(values)
    deviations = [0.0] * len(values) if min(values) == max(values) else [value - mean for value in values]
    return mean, math.fsum(d * d for d in deviations), deviations


def _flat(values, squares):
    """No variation beyond rounding, such as a constant built up by floating-point sums."""
    return squares <= len(values) * (1e-12 * max(map(abs, values))) ** 2


def expected_maximum_sharpe(trial_sharpe_variance, trials):
    """Expected best Sharpe among `trials` skill-less strategies (Bailey and Lopez de Prado 2014, eq. 1):

        SR0 = sqrt(V) * ((1 - g) * z(1 - 1/N) + g * z(1 - 1/(N e))),  g = Euler-Mascheroni, z = normal quantile

    V is the variance across trials of the PER-PERIOD Sharpe ratio. Deviation: the approximation is for large
    N and turns negative just above N = 1, where the true expectation is not, so the result is floored at zero.
    One trial involves no selection and gives zero.
    """
    trials = _finite(trials, "trials")
    if trials < 1:
        raise ValueError("At least one trial is needed.")
    if trials == 1:
        return 0.0
    variance = _finite(trial_sharpe_variance, "trial_sharpe_variance")
    if variance < 0:
        raise ValueError("A variance cannot be negative.")
    # -z(p) equals z(1 - p) and stays accurate for very large trial counts.
    quantiles = (-(1 - EULER_GAMMA) * NORMAL.inv_cdf(1 / trials) - EULER_GAMMA * NORMAL.inv_cdf(1 / (trials * math.e)))
    return max(0.0, math.sqrt(variance) * quantiles)


def probabilistic_sharpe_ratio(sharpe, benchmark, observations, skewness, kurtosis):
    """Probability that the true Sharpe exceeds `benchmark` (Bailey and Lopez de Prado 2012):

        PSR = Phi((SR - SR*) * sqrt(T - 1) / sqrt(1 - skewness * SR + (kurtosis - 1) / 4 * SR^2))

    All Sharpe ratios are per period. Kurtosis is NOT excess: a normal distribution has 3. T may be fractional
    because the serial-dependence adjustment gives an equivalent length.
    """
    spread = 1 - skewness * sharpe + (kurtosis - 1) / 4 * sharpe ** 2
    if observations <= 1 or spread <= 1e-12:
        return _stop("insufficient", "The sampling error of the Sharpe ratio is undefined for this sample.")
    score = (sharpe - benchmark) * math.sqrt(observations - 1) / math.sqrt(spread)
    return {"status": "ok", "observations": observations, "sharpe_variance_term": spread, "z_score": score,
            "probability": NORMAL.cdf(score)}


def serial_dependence(returns, minimum_lags=1):
    """Lag autocorrelation and the number of independent observations carrying the same information on the mean:

        T_adjusted = T / (1 + 2 * sum over k = 1..K of (1 - k/T) * rho_k),  never more than T

    This is the classical variance inflation of a mean (Bayley and Hammersley 1946). K is the common
    floor(4 * (T/100)^(2/9)) rule, raised to `minimum_lags`. Positions held for h periods create known
    dependence, so pass at least h - 1. Negative autocorrelation earns no credit: T is never increased.
    """
    size = len(returns)
    _, squares, deviations = _moments(returns)
    if _flat(returns, squares):
        return _stop("insufficient", "The returns do not vary.")
    lags = min(size - 1, max(1, _count(minimum_lags, "minimum_lags", 1), int(4 * (size / 100) ** (2 / 9))))
    rho = [math.fsum(a * b for a, b in zip(deviations, deviations[lag:])) / squares for lag in range(1, lags + 1)]
    inflation = max(1.0, 1 + 2 * math.fsum((1 - lag / size) * value for lag, value in enumerate(rho, 1)))
    return {"status": "ok", "method": "variance inflation of the mean from lag autocorrelations, never below 1",
            "lags": lags, "autocorrelation_by_lag": rho, "variance_inflation": inflation,
            "observations": size, "adjusted_observations": size / inflation}


def sharpe_dispersion(trial_sharpes):
    """Sample variance (n - 1) of the per-period Sharpe ratios of all trials; None marks a trial without one."""
    known = [_finite(value, "trial Sharpe") for value in trial_sharpes if value is not None]
    missing = len(trial_sharpes) - len(known)
    if len(known) < 2:
        return _stop("insufficient", "At least two trials with a Sharpe ratio are needed.", trials_without_sharpe=missing)
    return {"status": "ok", "trials_with_sharpe": len(known), "trials_without_sharpe": missing,
            "variance": _moments(known)[1] / (len(known) - 1)}


def sharpe_statistics(returns):
    """Per-period Sharpe (mean / sample standard deviation with n - 1), and population skewness and kurtosis
    (m3 / m2^1.5 and m4 / m2^2, so a normal distribution has kurtosis 3). Returns are net and already in excess
    of any financing rate; nothing is annualised."""
    if any(value is None for value in returns):
        return _stop("insufficient", "Some returns are missing; they are never filled in.")
    returns = [_finite(value, "return") for value in returns]
    size = len(returns)
    if size < 2:
        return _stop("insufficient", "At least two returns are needed.")
    mean, squares, deviations = _moments(returns)
    if _flat(returns, squares):
        return _stop("insufficient", "The returns do not vary, so a Sharpe ratio is undefined.")
    second = squares / size
    deviation = math.sqrt(squares / (size - 1))
    return {"status": "ok", "observations": size, "mean_per_period": mean, "standard_deviation_per_period": deviation,
            "sharpe_per_period": mean / deviation,
            "skewness": math.fsum(d ** 3 for d in deviations) / size / second ** 1.5,
            "kurtosis": math.fsum(d ** 4 for d in deviations) / size / second ** 2}


def deflated_sharpe(returns, *, measure, frequency, trial_sharpe_variance, raw_trials, effective_trials,
                    minimum_observations, periods_per_year=None, minimum_lags=1):
    """Deflated Sharpe ratio: the PSR against the best Sharpe expected from luck across the search.

        DSR = PSR(SR0),  SR0 = expected_maximum_sharpe(V, N)     (Bailey and Lopez de Prado 2014, eq. 2)

    Reported for the raw trial count and, separately, for the effective count, each before and after the
    serial-dependence adjustment (an addition to the paper, which assumes independent returns). `value` is the
    raw count after adjustment. `trial_sharpe_variance` must be per period at the same `frequency`.
    `periods_per_year` only adds a labelled annualised Sharpe (times its square root, which assumes no serial
    dependence); no other figure uses it. `minimum_observations` applies to the adjusted length as well.
    """
    applies = return_ratio_applicability(measure)
    if applies["status"] != "ok":
        return applies
    frequency = _text(frequency, "return frequency")
    minimum = _count(minimum_observations, "minimum_observations", 3)
    if len(returns) < minimum:
        return _stop("insufficient", f"{len(returns)} observations are fewer than the stated minimum of {minimum}.")
    stats = sharpe_statistics(returns)
    if stats["status"] != "ok":
        return stats
    if raw_trials is None:
        return _stop("insufficient", "The raw number of trials is missing.")
    _count(raw_trials, "raw_trials", 1)
    if raw_trials > 1 and trial_sharpe_variance is None:
        return _stop("insufficient", "The variance of the Sharpe ratio across trials is missing.")
    if raw_trials > 1 and _finite(trial_sharpe_variance, "trial_sharpe_variance") == 0:
        return _stop("insufficient", "The trial Sharpe ratios do not vary, so the effect of the search cannot be measured.")
    if effective_trials is not None and not 1 <= _finite(effective_trials, "effective_trials") <= raw_trials:
        raise ValueError("The effective trial count must lie between one and the raw count.")

    dependence = serial_dependence([float(value) for value in returns], minimum_lags)
    adjusted = dependence["adjusted_observations"]

    def judged(trials):
        best = expected_maximum_sharpe(trial_sharpe_variance, trials)

        def at(length):
            if length < minimum:
                return _stop("insufficient", f"The equivalent of {length:.1f} independent observations is below the stated minimum of {minimum}.")
            return probabilistic_sharpe_ratio(stats["sharpe_per_period"], best, length, stats["skewness"], stats["kurtosis"])
        return {"trials": trials, "expected_maximum_sharpe": best,
                "before_serial_adjustment": at(stats["observations"]), "after_serial_adjustment": at(adjusted)}

    raw = judged(raw_trials)
    details = {**stats, "frequency": frequency, "sharpe_basis": f"per {frequency} period, not annualised",
               "annualised_sharpe": None, "trial_sharpe_variance": trial_sharpe_variance,
               "minimum_observations": minimum, "serial_dependence": dependence, "raw_trial_count": raw,
               "effective_trial_count": (judged(effective_trials) if effective_trials is not None else
                                         _stop("insufficient", "No effective trial estimate was supplied."))}
    if periods_per_year is not None:
        periods = _finite(periods_per_year, "periods_per_year")
        if periods <= 0:
            raise ValueError("periods_per_year must be positive.")
        details["annualised_sharpe"] = {"value": stats["sharpe_per_period"] * math.sqrt(periods),
                                        "periods_per_year": periods, "method": "per-period Sharpe times the square root of periods per year"}
    headline = raw["after_serial_adjustment"]
    if headline["status"] != "ok":
        # No Sharpe or probability leaves here; the dependence figures only explain the refusal.
        return _stop(headline["status"], headline["reason"], serial_dependence=dependence)
    return {**details, "value": headline["probability"],
            "value_meaning": "Probability that the true Sharpe exceeds the best expected from luck, "
                             "using the raw trial count and the serially adjusted sample length"}


# ---------------------------------------------------------------- 4. effective trials

def _aligned(candidates):
    """Return ({name: returns}, {name: reason excluded}, dates) or a refusal string.

    `candidates` maps a name to [[date, net return], ...]. A None return marks a gap: that candidate is left
    out and reported. Different dates or lengths make the comparison itself invalid, so all are refused.
    """
    dates = None
    usable, excluded = {}, {}
    for name, series in candidates.items():
        own = [_moment(day, "return date") for day, _ in series]
        _comparable(own)
        if any(later <= earlier for earlier, later in zip(own, own[1:])):
            raise ValueError(f"The dates of {name} must be unique and increasing.")
        if dates is None:
            dates = own
        elif len(own) != len(dates):
            return f"{name} has {len(own)} observations and the others {len(dates)}. Lengths must be equal."
        elif own != dates:
            return f"{name} is not on the same dates as the other candidates."
        if any(value is None for _, value in series):
            excluded[name] = f"{sum(value is None for _, value in series)} missing returns"
        else:
            usable[name] = [_finite(value, f"return of {name}") for _, value in series]
    return usable, excluded, dates or []


def effective_trial_estimate(candidates, *, raw_trials):
    """ESTIMATE of the number of independent trials from the average pairwise correlation of trial returns:

        N_eff = rho + (1 - rho) * M        (Bailey and Lopez de Prado 2014, appendix)

    for the M trials with usable returns. Deviations, both conservative: a negative average correlation is
    treated as zero, and each of the raw trials without usable returns counts as one independent trial. An
    average hides clusters, so this never replaces the raw count reported beside it.
    """
    _count(raw_trials, "raw_trials", 1)
    aligned = _aligned(candidates)
    if isinstance(aligned, str):
        return _stop("refused", aligned, raw_trials=raw_trials)
    usable, excluded, _ = aligned
    if len(candidates) > raw_trials:
        raise ValueError("There are more return series than registered trials.")
    scaled = []
    for name, values in usable.items():
        squares, deviations = _moments(values)[1:] if values else (0.0, [])
        if not values or _flat(values, squares):
            excluded[name] = "returns do not vary"
        else:
            scale = math.sqrt(squares)
            scaled.append([d / scale for d in deviations])
    used = len(scaled)
    if used < 2:
        return _stop("insufficient", "At least two trials with varying returns are needed to estimate correlation.",
                     raw_trials=raw_trials, excluded=excluded)
    # Unit vectors: |sum|^2 = M + 2 * (sum of pairwise correlations), which avoids M^2 separate products.
    total = math.fsum(math.fsum(column) ** 2 for column in zip(*scaled))
    average = (total - used) / (used * (used - 1))
    applied = min(1.0, max(0.0, average))
    return {"status": "ok", "label": "estimate", "method": "average pairwise correlation: rho + (1 - rho) * M",
            "raw_trials": raw_trials, "effective_trials_estimate": applied + (1 - applied) * used + raw_trials - used,
            "average_correlation": average, "average_correlation_applied": applied, "trials_with_returns": used,
            "trials_counted_as_independent_without_returns": raw_trials - used, "excluded": excluded}


# ---------------------------------------------------------------- 5. probability of backtest overfitting

def _same(a, b):
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)


def _block_scores(values, blocks, size, metric):
    """Metric of one candidate over every half of the blocks, from per-block sums. None means undefined."""
    centre = math.fsum(values) / len(values)  # Centring first keeps the sums of squares accurate.
    parts = []
    for index in range(blocks):
        part = values[index * size:(index + 1) * size]
        parts.append((math.fsum(v - centre for v in part), math.fsum((v - centre) ** 2 for v in part), min(part), max(part)))
    count = size * blocks // 2
    scores = {}
    for half in combinations(range(blocks), blocks // 2):
        chosen = [parts[index] for index in half]
        total = math.fsum(part[0] for part in chosen)
        mean = centre + total / count
        low, high = min(part[2] for part in chosen), max(part[3] for part in chosen)
        if metric == "mean":
            scores[half] = mean
        elif low == high:
            scores[half] = 0.0 if low == 0 else None
        else:
            variance = (math.fsum(part[1] for part in chosen) - total * total / count) / (count - 1)
            scores[half] = mean / math.sqrt(variance) if variance > 0 else None
    return scores


def _cscv(usable, length, blocks, metric):
    if type(blocks) is not int or blocks < 2 or blocks % 2 or blocks > MAX_BLOCKS:
        return _stop("refused", f"The number of blocks must be even, from 2 to {MAX_BLOCKS}.", blocks=blocks)
    size = length // blocks
    if size * blocks < 4:
        return _stop("refused", f"{length} observations are too few for {blocks} blocks.", blocks=blocks)
    scores = {name: _block_scores(values, blocks, size, metric) for name, values in usable.items()}
    undefined = sorted(name for name, by_half in scores.items() if None in by_half.values())
    if undefined:
        return _stop("refused", "The Sharpe ratio is undefined (constant non-zero returns) for " + ", ".join(undefined) + ".", blocks=blocks)
    splits = []
    for half in combinations(range(blocks), blocks // 2):
        other = tuple(index for index in range(blocks) if index not in half)
        inside = {name: by_half[half] for name, by_half in scores.items()}
        outside = {name: by_half[other] for name, by_half in scores.items()}
        best = max(inside.values())
        winners = [name for name, value in inside.items() if _same(value, best)]
        # Rank 1 is worst. A tie takes the lowest tied rank, and tied winners are judged by the worst of them.
        ranks = {name: 1 + sum(value < outside[name] and not _same(value, outside[name]) for value in outside.values())
                 for name in winners}
        winner = min(winners, key=lambda name: (ranks[name], name))
        relative = ranks[winner] / (len(usable) + 1)
        splits.append({"in_sample_blocks": list(half), "winner": winner, "in_sample_tied_winners": len(winners),
                       "out_of_sample_rank": ranks[winner],
                       "out_of_sample_tied": sum(_same(value, outside[winner]) for value in outside.values()) - 1,
                       "relative_rank": relative, "logit": math.log(relative / (1 - relative))})
    # Compare whole ranks, not logits, so "exactly the median" never depends on rounding.
    twice = [2 * split["out_of_sample_rank"] - len(usable) - 1 for split in splits]
    below, at = sum(value < 0 for value in twice), twice.count(0)
    return {"status": "ok", "blocks": blocks, "splits": len(splits), "observations_per_block": size,
            "observations_used": size * blocks, "trailing_observations_dropped": length - size * blocks,
            "splits_below_median": below, "splits_at_median": at, "fraction_below_median": below / len(splits),
            "probability_of_overfitting": (below + at) / len(splits),
            "splits_with_in_sample_ties": sum(split["in_sample_tied_winners"] > 1 for split in splits),
            "splits_with_rank_ties": sum(split["out_of_sample_tied"] > 0 for split in splits), "detail": splits}


def backtest_overfitting(candidates, *, measure, blocks, sensitivity_blocks, metric):
    """Probability of backtest overfitting by combinatorially symmetric cross-validation (CSCV).

    `candidates` maps a name to [[date, net return], ...] on common dates, for every configuration tried. Rows
    are cut into S = `blocks` consecutive blocks. For each choice of S/2 blocks the best candidate by `metric`
    ("sharpe" per period, or "mean") is ranked r = 1 (worst) .. N on the other half:

        w = r / (N + 1),   logit = ln(w / (1 - w)),   PBO = share of splits with logit <= 0

    A split exactly at the median counts as overfit in `value`; `fraction_below_median` leaves it out. Ties
    never favour the strategy: tied winners are judged by the one that does worst out of sample, and a rank tie
    takes the lowest rank. A half with only zero returns (no position) has a Sharpe of 0. When the length is
    not divisible by S the LATEST observations are dropped and counted. `sensitivity_blocks` are further
    predeclared block counts, summarised beside the main one.

    A selection diagnostic only: it trains on later data, does not purge labels across block edges and does not
    replace chronological forward evidence.
    """
    applies = return_ratio_applicability(measure)
    if applies["status"] != "ok":
        return applies
    if metric not in ("sharpe", "mean"):
        raise ValueError("The selection metric must be sharpe or mean.")
    aligned = _aligned(candidates)
    if isinstance(aligned, str):
        return _stop("refused", aligned)
    usable, excluded, dates = aligned
    if len(usable) < 2:
        return _stop("refused", "At least two candidates with complete returns are needed.", excluded=excluded)
    main = _cscv(usable, len(dates), blocks, metric)
    common = {"metric": metric, "candidates": len(usable), "excluded": excluded, "observations": len(dates)}
    if main["status"] != "ok":
        return {**common, **main}
    sensitivity = []
    for count in sensitivity_blocks:
        other = _cscv(usable, len(dates), count, metric)
        other.pop("detail", None)
        sensitivity.append(other)
    return {**common, **main, "block_sensitivity": sensitivity,
            "tie_treatment": "Tied in-sample winners: the worst out of sample. Tied ranks: the lowest. At the median: counted as overfit.",
            "value": main["probability_of_overfitting"],
            "value_meaning": "Share of splits in which the in-sample winner ranked at or below the median out of sample"}


# ---------------------------------------------------------------- 7. model cutoff cohorts

def cutoff_cohort(*, decision, resolution, cutoff, prediction_recorded=None):
    """Place one case relative to what the model could have known.

    `cutoff` is None (unknown), a date, or an (earliest, latest) pair; `latest` must cover any later tuning.
      prospective   the prediction was recorded before the resolution, whatever the cutoff
      post_cutoff   the decision day is after the latest possible cutoff day
      pre_cutoff    the decision day is on or before the earliest possible cutoff day, even if the outcome
                    came later (`outcome_after_cutoff` marks that)
      uncertain     the cutoff or decision is missing, or the cutoff range covers the decision
    `prediction_recorded` must come from a trusted record, not from the person claiming it.
    """
    def day(moment):
        return moment.date() if isinstance(moment, datetime) else moment

    decided, resolved, recorded = (None if value is None else _moment(value, name) for value, name in
                                   ((decision, "decision"), (resolution, "resolution"), (prediction_recorded, "prediction_recorded")))
    if decided and resolved and day(resolved) < day(decided):
        raise ValueError("The resolution is before the decision.")
    bounds = None
    if cutoff is not None:
        pair = cutoff if isinstance(cutoff, (list, tuple)) else (cutoff, cutoff)
        if len(pair) != 2:
            raise ValueError("A cutoff range needs an earliest and a latest date.")
        if None not in pair:
            bounds = [day(_moment(value, "cutoff")) for value in pair]
            if bounds[1] < bounds[0]:
                raise ValueError("The cutoff range ends before it starts.")

    def result(cohort, reason):
        after = day(resolved) > bounds[1] if resolved and bounds else None
        return {"cohort": cohort, "reason": reason, "outcome_after_cutoff": after}

    if recorded and resolved:
        timed = isinstance(recorded, datetime) and isinstance(resolved, datetime)
        if timed:
            _comparable([recorded, resolved])
        # With only a date on either side, the same day cannot show which came first.
        if (recorded < resolved) if timed else (day(recorded) < day(resolved)):
            return result("prospective", "The prediction was recorded before the outcome was resolved.")
    if bounds is None:
        return result("uncertain", "The model cutoff is unknown, so the case cannot count as post-cutoff.")
    if decided is None:
        return result("uncertain", "The decision date is missing.")
    if day(decided) > bounds[1]:
        return result("post_cutoff", "The decision is after the latest possible model cutoff.")
    if day(decided) <= bounds[0]:
        return result("pre_cutoff", "The decision is on or before the model cutoff.")
    return result("uncertain", "The range of possible model cutoffs covers the decision date.")


# ---------------------------------------------------------------- 8. final assessment

def final_assessment(required_limits, diagnostics):
    """HOLD unless every predeclared limit is filled in and met. It never approves: a person decides.

    `required_limits` maps a diagnostic name to {"minimum": x} and/or {"maximum": y}; meeting a bound exactly is
    enough. `diagnostics` maps the same names to results with `status` and `value`, such as the ones above.
    """
    def number(value):
        return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)

    reasons, checks = [], []
    diagnostics = diagnostics or {}
    if not required_limits:
        reasons.append("No required limits have been set.")
    for name, limit in (required_limits or {}).items():
        found = diagnostics.get(name)
        value = found.get("value") if isinstance(found, dict) else None
        stated = (isinstance(limit, dict) and bool(limit) and limit.keys() <= {"minimum", "maximum"}
                  and all(number(bound) for bound in limit.values()))
        if not stated:
            problem = "the required limit is empty or not a number"
        elif not isinstance(found, dict):
            problem = "the diagnostic is missing"
        elif found.get("status") != "ok":
            problem = f"the diagnostic is {found.get('status') or 'without a status'}: {found.get('reason') or 'no reason given'}"
        elif not number(value):
            problem = "the diagnostic has no usable value"
        elif "minimum" in limit and value < limit["minimum"]:
            problem = f"{value} is below the required minimum of {limit['minimum']}"
        elif "maximum" in limit and value > limit["maximum"]:
            problem = f"{value} is above the required maximum of {limit['maximum']}"
        else:
            problem = None
        if problem:
            reasons.append(f"{name}: {problem}")
        checks.append({"diagnostic": name, "limit": limit if stated else None, "value": value if number(value) else None, "met": problem is None})
    return {"decision": "HOLD" if reasons else "limits met", "reasons": reasons, "checks": checks,
            "diagnostics_without_a_limit": sorted(set(diagnostics) - set(required_limits or {})),
            "note": "This is not an approval. A person decides."}
