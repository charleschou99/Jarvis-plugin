"""The report of a research job and the comparison of experiments. Both are computed from the record each time. Nothing is written.

The conclusion comes from a fixed rule. A search that takes no more proposals calls a candidate worth a review by a person
only if all of this holds:

1. **Two t-statistics are at least max(3, 1.25 x z)**: that of what remains after the strategy's beta to the benchmark (alpha),
   and the same with a beta for each year and one for the benchmark of the day before. The net excess itself would let a portfolio pass that only takes more market risk
   while the market rises, and refuse a good one with little market risk. One beta for all years would let a portfolio pass
   that took more risk in the good years, or whose coins trade little and follow the market a day late. The weaker of the two is called the deciding t. z leaves 0.05 / N in the upper tail of a normal curve.
   - N is the number of tries: the attempts this job planned, plus every attempt of the workspace's other jobs on the same prices.
     Failed and interrupted ones count, because someone looked there too. The planned number is used, not the used one: whoever
     stops at the first good result would otherwise face a lower bar.
   - Dividing by N (Bonferroni) holds however the tries depend on each other. Correlated tries get no discount: their number of
     independent ideas is unknown, and a guess would only lower the bar.
   - Both use the larger of the plain and the Newey-West standard error (10 days), because returns that follow each other make
     the plain one too small. That estimate is itself uncertain, and beta may change within a year, so 1.25 allows for an error
     that is really a quarter larger.
   - Never below 3, the usual bar for a new factor, because tries outside this workspace are not known.
2. **The mean net excess is above 0 in at least 3 of the 4 years**, so that one good year is not enough.
3. **The Sharpe ratio is above the benchmark's**, a plain check beside the statistical one.
4. **At least 1000 days with positions, and all these numbers are there.** A missing or odd number never counts in favour.

"Same prices" is wider than "same inputs": a new version of the calculation does not make old prices new again. Other inputs
are never ranked together, though, because their numbers can mean different things.

If a record of the workspace is damaged, the tries cannot be counted, so no candidate is called. "No candidate qualifies" still
holds then, because more tries only raise the bar. Known limit: each search has its own 5%, shrinking as tries add up. The chance
that any of many searches is ever wrong is larger. tests/test_report.py measures both.

**A search on a registered dataset** (``lab/panel.py``) has the same rule with what such a study has. The mean per period after costs and the
benchmark is the method's own number, so there is no beta to take out, and periods replace days:

1. The lower of its plain and its careful t-statistic is at least max(3, 1.25 x z), and at least ``kit/power.pass_mark``. Tries are counted on every dataset that shares rows with this one.
   The pass mark is read from the t distribution with the degrees of freedom that the method states for its careful t. That matters where outcomes overlap: 140 months
   with outcomes over two years are about six independent observations, and on the normal curve 1 in 8 searches on noise ended with a candidate.
2. The mean is above 0, also in at least 3 of 4 equal parts of the research periods. There are at least 60 of them.
3. Of the candidates that pass, the best one also has a mean above 0 in the later periods that were kept back, at least 20 of them. Only this one is
   calculated there, once, when the search has ended. If it fails, no other takes its place, because choosing among them would use those periods up.

The later periods are one weak check more and never raise the evidence above "worth a review". Before the end nothing about them is in any answer.
Afterwards the report shows them, so for later searches on the same data they are no longer new. The report counts such searches.

"Worth a review" is never "validated". Approval and later data are for a person, and nothing here offers them.

Objectives, hypotheses, formulas, reasons and names are hostile text. In the Markdown each is one line, escaped and inside
quotation marks that it cannot close. Only formulas come into a table, and only in the characters of the formula grammar.
"""
from collections import Counter
import math
import re
import sqlite3
from statistics import NormalDist

from kit import attempts
from kit.datasets import frozen_training
from kit.plan import ranks
from kit.store import Journal
from lab import panel, service
from lab.engine import JOB, Lab, LabError, UNSEEN, YEARS, encode, unfinished

ERROR_RATE, OPTIMISM, LEAST_T, LEAST_DAYS, LEAST_YEARS = 0.05, 1.25, 3.0, 1000, 3
MAX_COMPARED, SHOWN, REMARK = 20, 50, 240
PRICES = "data/train/panel.csv"
ENDED = ("exhausted", "stopped", "finished", "outdated")
EVIDENCE = re.compile(r"([0-9a-f]{32})/([1-9][0-9]{0,5})")
TITLES = {"not_finished": "The search is not finished", "no_result": "No experiment has a result", "no_candidate": "No candidate qualifies",
          "not_countable": "No conclusion, because the tries cannot be counted", "worth_review": "One candidate is worth a review by a person"}
NOT_TESTED = ["Real prices. The data is invented, so no result says anything about a market.",
              "Days after the research period. No later data was used or shown.",
              "Other portfolio sizes, other costs, price impact, or whether the trades could be made.",
              "Exposure to anything but the benchmark, such as small or volatile coins, a beta that changes within a year, or prices that react more than a day late."]
EARLIER = ("An earlier version calculated at least one of these results. It used plain t-statistics, compared each formula only with the coins it had a value for, "
           "and sold the last positions on 1 and 2 January 2024.")
STUDY_NOT_TESTED = ["The holdout of the dataset. Nothing in it was read or shown.",
                    "Other settings of the method, other costs than those charged, price impact, or whether the trades could be made.",
                    "Whether the score only repeats exposure to a market or another known effect."]
STUDY_RULE = ("the lower of the plain and the careful t at least max(3, 1.25 x z), z corrected for all tries at 5%, and at least the pass mark of a study with as many tries and as few independent periods; mean above 0, also in at least 3 of 4 parts of at least 60 "
              "research periods; then, for the best one only, mean above 0 in at least 20 later periods that the search never saw")
RULE = ("t of what remains after beta, with one beta, and with one for each year and the day before, at least max(3, 1.25 x z), z corrected for all tries at 5%; net excess above 0, also in at least 3 of the 4 years; "
        "Sharpe above the benchmark's; at least 1000 days with positions")


# ---------------------------------------------------------------- numbers

def number(value):
    """A finite number, or None for anything else that a record can hold."""
    try:
        return float(value) if type(value) in (int, float) and math.isfinite(value) else None
    except OverflowError:
        return None


def pair(value):
    value = value if isinstance(value, dict) else {}
    return {name: number(value.get(name)) for name in ("strategy", "benchmark")}


def t_needed(tries):
    return max(LEAST_T, -OPTIMISM * NormalDist().inv_cdf(ERROR_RATE / max(tries, 1)))


def chance(t, tries):
    """About how likely a t-statistic this high is by luck somewhere in all tries, with the same allowance as the rule."""
    return min(1.0, tries * math.erfc(t / OPTIMISM / math.sqrt(2)) / 2)


def lucky_t(tries):
    """About the best t-statistic of this many independent tries without any skill (Blom's approximation)."""
    return NormalDist().inv_cdf((tries - 0.375) / (tries + 0.25))


def study_numbers(found):
    """The numbers that ``lab/panel.py`` gave, checked. ``t_lowest`` decides."""
    values = {name: number(found.get(name)) for name in ("n_periods", "mean", "gross_mean", "cost_mean", "standard_deviation", "t_stat", "t_stat_careful", "degrees_of_freedom", "sharpe", "max_drawdown", "parts", "parts_above_0")}
    return {**values, "t_lowest": None if None in (values["t_stat"], values["t_stat_careful"]) else min(values["t_stat"], values["t_stat_careful"])}


def measured(experiment):
    """One experiment of ``service.view`` with its numbers checked."""
    found = experiment["research"] if experiment["status"] == "ok" and isinstance(experiment["research"], dict) else {}
    if found.get("study_type"):
        # The names of the daily search stay, without a value, for whoever reads both kinds.
        absent = dict.fromkeys(("mean_excess_net_pp", "beta", "alpha_pp", "alpha_t", "alpha_t_yearly_beta", "t_deciding", "days_with_positions", "range_95_pp", "yearly", "years_above_0"))
        return {**{name: experiment[name] for name in ("number", "evidence_id", "status", "formula", "hypothesis", "reason", "by")}, **absent, "earlier_version": False,
                **study_numbers(found), "sharpe": {"strategy": number(found.get("sharpe")), "benchmark": None}, "study_type": found["study_type"], "unit": found.get("unit")}
    mean, t, days = (number(found.get(name)) for name in ("mean_excess_net_pp", "t_stat", "n_days"))
    yearly = found.get("yearly") if isinstance(found.get("yearly"), dict) else {}
    yearly = {str(year): number(yearly.get(str(year))) for year in range(YEARS[0], YEARS[1] + 1)}
    counts = found.get("counts") if isinstance(found.get("counts"), dict) else {}
    careful, alpha_t, alpha_t_yearly = (number(found.get(name)) for name in ("t_stat_careful", "alpha_t", "alpha_t_yearly_beta"))
    deciding = None if None in (alpha_t, alpha_t_yearly) else min(alpha_t, alpha_t_yearly)
    error = OPTIMISM * mean / careful if mean and careful and mean / careful > 0 else None
    earlier = experiment["status"] == "ok" and "alpha_t_yearly_beta" not in found
    spread = [number(mean - 1.96 * error), number(mean + 1.96 * error)] if error else [None]
    empty = number(counts.get("days_without_positions"))
    return {**{name: experiment[name] for name in ("number", "evidence_id", "status", "formula", "hypothesis", "reason", "by")},
            "mean_excess_net_pp": mean, "t_stat": t, "t_stat_careful": careful, "beta": number(found.get("beta")), "alpha_pp": number(found.get("alpha_pp")), "alpha_t": alpha_t, "alpha_t_yearly_beta": alpha_t_yearly, "earlier_version": earlier, "t_deciding": deciding,
            "n_days": days, "days_with_positions": None if None in (days, empty) else days - empty, "range_95_pp": None if None in spread else spread,
            "sharpe": pair(found.get("sharpe")), "max_drawdown": pair(found.get("max_drawdown")), "turnover_daily": pair(found.get("turnover_daily")),
            "rank_ic_mean": number(found.get("rank_ic_mean")), "rank_ic_t": number(found.get("rank_ic_t")),
            "yearly": yearly if experiment["status"] == "ok" else None, "years_above_0": sum(value is not None and value > 0 for value in yearly.values()) if any(value is not None for value in yearly.values()) else None,
            "days_without_positions": empty, "days_chosen_by_name": number(counts.get("days_chosen_by_name"))}


def best_first(experiments):
    """By the deciding t, then the plain one, then the mean. What lacks a number goes behind, without a result last."""
    def down(value):
        return value is None, -(value or 0)
    return sorted(experiments, key=lambda one: (one["status"] != "ok", *down(one.get("t_lowest", one["t_deciding"])), *down(one["t_stat"]), *down(one.get("mean", one["mean_excess_net_pp"])), one["evidence_id"]))


# ---------------------------------------------------------------- the rule

def shortfalls(one, tries):
    """Why an experiment does not qualify, in plain words. Empty if it does."""
    if one["status"] != "ok":
        return ["It has no result."]
    if one.get("study_type"):
        return study_shortfalls(one, tries)
    found, bar = [], t_needed(tries)
    mean, t, sharpe, years = one["mean_excess_net_pp"], one["t_deciding"], one["sharpe"], one["yearly"]
    if mean is None or mean <= 0:
        found.append("The mean net excess is missing." if mean is None else "The mean net excess is not above 0.")
    if t is None or t < bar:
        near = t is not None and f"{t:.2f}" == f"{bar:.2f}"
        what = "after market exposure (beta)" if t == one["alpha_t"] else "after market exposure (a beta for each year and the day before)"
        found.append("A t-statistic after market exposure is missing." if t is None else
                     f"The t-statistic {what} is {'just ' if near else f'{shown(t)}, '}below the {bar:.2f} needed after {several(tries, 'try', 'tries')}.")
    if any(value is None for value in years.values()):
        found.append("The mean of at least one year is missing.")
    elif one["years_above_0"] < LEAST_YEARS:
        found.append(f"Only {one['years_above_0']} of {len(years)} years {'is' if one['years_above_0'] == 1 else 'are'} above 0.")
    if None in sharpe.values():
        found.append("A Sharpe ratio is missing.")
    elif sharpe["strategy"] <= sharpe["benchmark"]:
        found.append("The Sharpe ratio is not above the benchmark's.")
    if one["days_with_positions"] is None or one["days_with_positions"] < LEAST_DAYS:
        found.append(f"Fewer than {LEAST_DAYS} days with positions, or their number is missing.")
    return found


def study_mark(tries, degrees=None):
    """The careful t that a search needs. With ``degrees`` of freedom also the pass mark read from the t distribution instead of the normal curve."""
    from kit.power import pass_mark
    tries = max(tries, 1)
    return max(t_needed(tries), pass_mark(tries, degrees))


def study_shortfalls(one, tries):
    """The same for a search on a registered dataset, on its research periods."""
    found, bar, t = [], study_mark(tries, one["degrees_of_freedom"]), one["t_lowest"]
    if one["mean"] is None or one["mean"] <= 0:
        found.append("The mean is missing." if one["mean"] is None else "The mean is not above 0.")
    if None in (t, one["degrees_of_freedom"]) or t < bar:
        found.append("A t-statistic or its degrees of freedom are missing." if None in (t, one["degrees_of_freedom"]) else
                     f"The lower t-statistic is {'just ' if f'{t:.2f}' == f'{bar:.2f}' else f'{shown(t)}, '}below the {bar:.2f} needed after {several(tries, 'try', 'tries')}.")
    if one["parts"] != panel.PARTS or one["parts_above_0"] is None or one["parts_above_0"] < LEAST_YEARS:
        found.append(f"The mean is not above 0 in at least {LEAST_YEARS} of {panel.PARTS} equal parts of the research periods.")
    if one["n_periods"] is None or one["n_periods"] < panel.LEAST_RESEARCH:
        found.append(f"Fewer than {panel.LEAST_RESEARCH} research periods with a score, or their number is missing.")
    return found


def later_shortfall(later):
    """Why the kept periods do not support the candidate, or None if they do. ``later`` is None if nobody calculated them."""
    if later is None or later.get("problem"):
        return "The later periods could not be calculated for it." if later is None else f"The later periods could not be calculated for it: {quote(later['problem'], REMARK)}"
    if later["n_periods"] is None or later["n_periods"] < panel.LEAST_LATER:
        return f"Fewer than {panel.LEAST_LATER} later periods have a score."
    return None if later["mean"] is not None and later["mean"] > 0 else "The mean in the later periods, which the search never saw, is not above 0."


def study_conclude(experiments, tries, finished, damaged, later):
    """The fixed rule for a registered dataset. ``later`` are the numbers of the best passing one on the kept periods."""
    good = [one for one in experiments if one["status"] == "ok"]
    passed = [one for one in good if not study_shortfalls(one, tries)] if finished else []
    # Without the later periods there is no verdict on a candidate, only that one has to be looked at.
    problem = later_shortfall(later) if passed else None
    outcome = ("not_finished" if not finished else "no_result" if not good else "no_candidate" if not passed else "not_countable" if damaged else "not_finished" if later is None else
               "no_candidate" if problem else "worth_review")
    reasons = {"not_finished": ["The numbers below are not judged yet."], "no_result": ["Nothing can be said about the ideas."],
               "not_countable": ["A record in this workspace is damaged. It may hold more tries, and more tries need stronger evidence."]}.get(outcome, [])
    if outcome == "no_candidate":
        first = (passed or good)[0]
        reasons = [f"The best one, experiment {first['number']}, falls short.", *([problem] if passed else study_shortfalls(first, tries))]
    if outcome == "worth_review":
        reasons = [f"Experiment {passed[0]['number']} passes every check of the rule.", "This is not a validation.", f"It holds for the {several(tries, 'try', 'tries')} counted now. More tries on this data can change it."]
        if len(passed) > 1:
            reasons.insert(1, f"{len(passed) - 1} more passed on the research periods: experiment {', '.join(str(one['number']) for one in passed[1:])}. They may be the same effect, and nobody looked at their later periods.")
    chosen = passed if outcome == "worth_review" else []
    return {"outcome": outcome, "title": TITLES[outcome], "reasons": reasons, "candidate": chosen[0]["evidence_id"] if chosen else None,
            "also_passed": [one["evidence_id"] for one in chosen[1:]], "decided_by": "a fixed rule, not a model", "rule": STUDY_RULE}


def _weak_periods(candidate):
    """Show the limits of a passing screen without changing the predeclared rule."""
    last = str(YEARS[1])
    value = (candidate.get("yearly") or {}).get(last)
    if value is not None and value < 0:
        yield f"In {last}, the last year tested, net excess averaged {value:.4g} percentage points per day."
    drawdown = pair(candidate.get("max_drawdown"))
    own, benchmark = drawdown["strategy"], drawdown["benchmark"]
    if own is not None and benchmark is not None and own < benchmark:
        yield (f"The strategy had a deeper maximum drawdown ({own:.2%}) "
               f"than the benchmark ({benchmark:.2%}).")


def conclude(experiments, tries, finished=True, damaged=0):
    """The fixed rule. ``experiments`` come from ``best_first``. Returns the conclusion without a next step."""
    if any(one.get("study_type") for one in experiments):
        return study_conclude(experiments, tries, finished, damaged, None)
    good = [one for one in experiments if one["status"] == "ok"]
    passed = [one for one in good if not shortfalls(one, tries)] if finished else []
    outcome = ("not_finished" if not finished else "no_result" if not good else "no_candidate" if not passed else "not_countable" if damaged else "worth_review")
    reasons = {"not_finished": ["The numbers below are not judged yet."],
               "no_result": ["Nothing can be said about the ideas."],
               "no_candidate": [f"The best one, experiment {good[0]['number']}, falls short.", *shortfalls(good[0], tries)] if good else [],
               "not_countable": ["A record in this workspace is damaged. It may hold more tries, and more tries need stronger evidence."],
               "worth_review": [f"Experiment {passed[0]['number']} passes every check of the rule.", "This is not a validation.",
                                f"It holds for the {several(tries, 'try', 'tries')} counted now. More tries on these prices can change it."] if passed else []}[outcome]
    if outcome == "worth_review" and len(passed) > 1:
        reasons.insert(1, f"{len(passed) - 1} more also passed: experiment {', '.join(str(one['number']) for one in passed[1:])}. They may be the same effect.")
    chosen = passed if outcome == "worth_review" else []
    if chosen:
        reasons.extend(_weak_periods(chosen[0]))
        plain = [value for value in (chosen[0]["t_stat"], chosen[0]["t_stat_careful"]) if value is not None]
        if not plain or min(plain) < t_needed(tries):
            reasons.append("What remains after market exposure passes, but the strategy did not clearly beat the benchmark itself.")
        if chosen[0]["days_chosen_by_name"]:
            reasons.append(f"On {chosen[0]['days_chosen_by_name']:.0f} days equal values were split by the coins' names.")
    return {"outcome": outcome, "title": TITLES[outcome], "reasons": reasons, "candidate": chosen[0]["evidence_id"] if chosen else None,
            "also_passed": [one["evidence_id"] for one in chosen[1:]], "decided_by": "a fixed rule, not a model", "rule": RULE}


# ---------------------------------------------------------------- Markdown that quoted text cannot change

def quote(value, most=None):
    """Any text as one harmless line in quotation marks."""
    flat = " ".join(UNSEEN.sub(" ", value).split()) if isinstance(value, str) else ""
    if not flat:
        return "(nothing recorded)"
    if most and len(flat) > most:
        flat = flat[:most].rstrip() + " …"
    flat = re.sub("[\"“”„‟«»″＂❝❞❠〝〞〟🙶🙷🙸ʺ˝״‶‴⹂]", "'", flat)
    flat = re.sub(r"([\\`*_{}\[\]<>#|~$&@])", r"\\\1", flat).replace("://", ":\\//")
    return "“" + re.sub(r"(?i)\bwww\.", lambda found: found[0][:-1] + "\\.", flat) + "”"


def formula_cell(value):
    plain = isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_$.,+\-*/()<>=! ]+", value) and value.strip()
    return f"`{value.strip()}`" if plain else "(not a formula, see the record)"


def shown(value, digits=2, percent=False):
    if value is None:
        return "–"
    value = value * 100 if percent else value
    return (f"{value:.3g}" if abs(value) >= 1e6 else f"{value:.{digits}f}") + ("%" if percent else "")


def table(experiments, name="number"):
    def both(found, **how):
        return f"{shown(found['strategy'], **how)} / {shown(found['benchmark'], **how)}"
    lines = [f"| {'No.' if name == 'number' else 'Evidence ID'} | Formula | Status | Net excess, pp a day | t | Beta | Lowest t after beta | Sharpe | Worst drawdown | Years above 0 | Traded a day |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for one in experiments:
        status = one["status"] if one["status"] in ("ok", "failed", "interrupted", "running") else "unknown"
        years = "–" if one["years_above_0"] is None else f"{one['years_above_0']} of {sum(value is not None for value in one['yearly'].values())}"
        lines.append(f"| {one[name]} | {formula_cell(one['formula'])} | {status} | {shown(one['mean_excess_net_pp'], 4)} | {shown(one['t_stat'] if one['t_stat_careful'] is None or one['t_stat'] is None else min(one['t_stat'], one['t_stat_careful']))} | {shown(one['beta'])} | {shown(one['t_deciding'])} | {both(one['sharpe'])} | "
                     f"{both(one['max_drawdown'], digits=0, percent=True)} | {years} | {both(one['turnover_daily'], digits=0, percent=True)} |")
    return lines


UNITS = ("Best first by the lowest t after beta, where it is there. Pairs are strategy / benchmark. Net excess is the mean daily return above the benchmark after costs, in percentage points. "
         "Beta is how strongly the strategy moves with the benchmark, and the lowest t after beta tests what remains without that part, with one beta for all years, and with one for each year and one for the day before. Sharpe is a year of 365 days without a risk-free rate. "
         "A coin that stops trading is sold at its last close, which can be too favourable. "
         "Traded a day is bought plus sold, as a share of the account.")


def study_table(experiments, name="number"):
    lines = [f"| {'No.' if name == 'number' else 'Evidence ID'} | Formula | Status | Periods | Mean | Before costs | Costs | Lower t | Sharpe | Parts above 0 |", "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for one in experiments:
        found = {key: one.get(key) for key in ("n_periods", "mean", "gross_mean", "cost_mean", "t_lowest", "parts_above_0", "parts")}
        lines.append(f"| {one[name]} | {formula_cell(one['formula'])} | {one['status'] if one['status'] in ('ok', 'failed', 'interrupted', 'running') else 'unknown'} | {shown(found['n_periods'], 0)} | {shown(found['mean'], 4)} | "
                     f"{shown(found['gross_mean'], 4)} | {shown(found['cost_mean'], 4)} | {shown(found['t_lowest'])} | {shown(one['sharpe']['strategy'])} | "
                     + ("–" if None in (found["parts_above_0"], found["parts"]) else f"{found['parts_above_0']:.0f} of {found['parts']:.0f}") + " |")
    return lines


STUDY_UNITS = ("Best first by the lower t, which is the smaller of the plain and the careful t-statistic. All numbers are of the research periods. The mean is per period, in the unit of the study: "
               "percentage points after costs and the benchmark for a portfolio, a rank correlation for a prediction, which charges no costs. Parts are four equal parts of the research periods.")
STUDY_NEXT = ("A person reads the candidate's reason and looks for mistakes in the data, the times and the costs. To go on, a brief is drafted with the settings below, the number of tries and this search in its evidence plan. "
              "The mean of the later periods is a better guess of the expected effect than the research mean. Only an approved brief can lead to the holdout.")


def study_markdown(found):
    conclusion, plan, limits, used, later, brief = (found[name] for name in ("conclusion", "plan", "limits", "used", "later_periods", "for_brief"))
    periods = plan["research_periods"]
    lines = ["# Research report", "", f"**{conclusion['title']}.** {' '.join(conclusion['reasons'])} Decided by a fixed rule, not by a model.", "",
             "The data is synthetic. No number here says anything about a real market." if found["synthetic"] else "The dataset was registered by the person. Jarvis did not check where it comes from.", ""]
    if found["inputs_current"] is False:
        lines += ["The data, the settings or the code changed since this job started. The report describes the earlier ones.", ""]
    lines += ["## Objective", "", f"> {quote(found['objective'])}", "", "## Plan and limits, recorded before the work", "",
              *(f"- {label}: {quote(plan[name])}" for label, name in (("Data", "data"), ("Later periods", "later_periods"), ("Use of the score", "use_of_the_score"), ("Benchmark", "benchmark"), ("Costs", "costs"), ("Unit", "unit")) if plan[name]),
              f"- Research periods: {periods['count']}, decisions from {quote(periods['first_decision'])} to {quote(periods['last_decision'])}, {several(plan['instruments'], 'instrument')}",
              f"- Columns that a formula may read: {quote(', '.join(plan['columns']))}",
              f"- Limits: {several(limits['attempts'], 'attempt')}, {limits['uncounted_proposals']} refused or repeated proposals"
              + (f", {several(limits['minutes'], 'working minute')}, {several(limits['model_calls'], 'model call')}." if limits["minutes"] is not None else "."),
              "", "## What was used", "", f"- {used['attempts']} of {several(limits['attempts'], 'attempt')}: " + (", ".join(f"{count} {name}" for name, count in used["by_status"].items()) or "none") + ".",
              f"- {several(used['refused'], 'refused proposal')}, {several(used['repeats'], 'repeat')} of an earlier formula."]
    if used["minutes"] is not None:
        lines.append(f"- {several(used['model_calls'], 'model call')}, {shown(number(used['minutes']), 1)} working minutes.")
    if found["ended_because"]:
        lines.append(f"- The search ended: {quote(found['ended_because'])}")
    lines += ["", "## Experiments", ""]
    if found["experiments"]:
        lines += [*study_table(found["experiments"]), "", STUDY_UNITS]
        lines += [f"- Experiment {one['number']}, {one['status'] if one['status'] in ('failed', 'interrupted') else 'no result'}: {quote(one['reason'], REMARK)}" for one in found["experiments"] if one["reason"]]
    else:
        lines.append("None yet." if conclusion["outcome"] == "not_finished" else "None.")
    if later:
        lines += ["", "## Later periods", "", f"Of the best candidate only, {later['evidence_id']}, calculated after the search had ended.", ""]
        lines.append(f"- They could not be calculated: {quote(later['problem'], REMARK)}" if later.get("problem") else
                     f"- {shown(later['n_periods'], 0)} periods, mean {shown(later['mean'], 4)}, before costs {shown(later['gross_mean'], 4)}, standard deviation {shown(later['standard_deviation'], 4)}, lower t {shown(later['t_lowest'])}. The rule asks only for a mean above 0.")
    lines += ["", "## Uncertainty", "", *(f"- {line}" for line in found["uncertainty"]), "", "## Not tested", "", *(f"- {line}" for line in found["not_tested"])]
    if found["remarks"]:
        lines += ["", "## Reasons given with the proposals", "", "Quoted from the model or person that proposed them. They had no part in the conclusion.", ""]
        lines += [f"> {item['number']}: {quote(item['text'], REMARK)}  " for item in found["remarks"]]
    record = found["record"]
    lines += ["", "## Next step", "", found["next_step"]]
    if brief:
        lines += ["", f"- Search: job {brief['search']['job_id']}, attempt {brief['search']['attempt']}, {several(brief['tries'], 'try', 'tries')}", f"- Dataset: {quote(brief['dataset_id'])}",
                  f"- Score: {formula_cell(brief['analysis_method']['score']['formula'])}", "- All settings of the method are in `for_brief` of this report."]
    lines += ["", "## Record", "", f"- Job {found['job_id']}, {several(record['lines'], 'line')}, SHA-256 {record['record_sha256']}"]
    if record["activity_sha256"]:
        lines.append(f"- Activity record, SHA-256 {record['activity_sha256']}")
    lines.append(f"- Jarvis {record['build']['version']}, source SHA-256 {record['build']['source_sha256']}")
    return "\n".join(lines) + "\n"


def several(count, one, more=None):
    return f"{count} {one if count == 1 else more or one + 's'}"


def markdown(found):
    conclusion, plan, limits, used, tries = (found[name] for name in ("conclusion", "plan", "limits", "used", "tries"))
    lines = ["# Research report", "", f"**{conclusion['title']}.** {' '.join(conclusion['reasons'])} Decided by a fixed rule, not by a model.", "",
             "The data is synthetic. No number here says anything about a real market." if found["synthetic"] else "The record does not say that the data is synthetic. This version should not have used it. Tell the person.", ""]
    if found["inputs_current"] is False:
        lines += ["The research data or its calculation changed since this job started. The report describes the earlier one.", ""]
    lines += ["## Objective", "", f"> {quote(found['objective'])}", "", "## Plan and limits, recorded before the work", ""]
    if isinstance(plan, dict):
        days, cost = plan.get("research_days"), number(plan.get("cost_per_traded_value"))
        lines += [f"- {label}: {quote(plan.get(name))}" for label, name in (("Data", "data"), ("Later days" + (" (as recorded, see Uncertainty)" if found["earlier_version"] else ""), "later_days"), ("Portfolio", "portfolio"), ("Benchmark", "benchmark"))]
        lines += [f"- Research days: {quote(' to '.join(map(str, days)) if isinstance(days, list) else None)}", f"- Cost: {shown(cost, 2, True)} of the traded value"]
    else:
        lines.append("- The plan was not recorded, because an earlier version made this job.")
    lines.append(f"- Limits: {several(limits['attempts'], 'attempt')}, {limits['uncounted_proposals']} refused or repeated proposals"
                 + (f", {several(limits['minutes'], 'working minute')}, {several(limits['model_calls'], 'model call')}. There is no money limit, because this version cannot reach a paid provider."
                    if limits["minutes"] is not None else "."))
    lines += ["", "## What was used", "", f"- {used['attempts']} of {several(limits['attempts'], 'attempt')}: "
              + (", ".join(f"{count} {name}" for name, count in used["by_status"].items()) or "none") + ".",
              f"- {several(used['refused'], 'refused proposal')}, {several(used['repeats'], 'repeat')} of an earlier formula."]
    if used["minutes"] is not None:
        lines.append(f"- {several(used['model_calls'], 'model call')}, {shown(number(used['minutes']), 1)} working minutes.")
    else:
        lines.append("- Model calls and minutes were not counted, because the proposals came from a chat.")
    if found["ended_because"]:
        lines.append(f"- The search ended: {quote(found['ended_because'])}")
    lines += ["", "## Experiments", ""]
    if found["experiments"]:
        lines += [*table(found["experiments"]), "", UNITS]
        lines += [f"- Experiment {one['number']}, {one['status'] if one['status'] in ('failed', 'interrupted') else 'no result'}: {quote(one['reason'], REMARK)}" for one in found["experiments"] if one["reason"]]
        lines += [f"- Experiment {one['number']} held nothing on {one['days_without_positions']:.0f} days." for one in found["experiments"] if one["days_without_positions"]]
        lines += [f"- Experiment {one['number']} had equal values on {one['days_chosen_by_name']:.0f} days, so the coins' names decided part of what it held." for one in found["experiments"] if one["days_chosen_by_name"]]
    else:
        lines.append("None yet." if conclusion["outcome"] == "not_finished" else "None.")
    lines += ["", "## Uncertainty", "", *(f"- {line}" for line in found["uncertainty"]), "", "## Not tested", "", *(f"- {line}" for line in found["not_tested"])]
    if found["remarks"]:
        lines += ["", "## Reasons given with the proposals", "", "Quoted from the model or person that proposed them. They had no part in the conclusion.", ""]
        lines += [f"> {item['number']}: {quote(item['text'], REMARK)}  " for item in found["remarks"]]
    record = found["record"]
    lines += ["", "## Next step", "", found["next_step"], "", "## Record", "", f"- Job {found['job_id']}, {several(record['lines'], 'line')}, SHA-256 {record['record_sha256']}"]
    if record["activity_sha256"]:
        lines.append(f"- Activity record, SHA-256 {record['activity_sha256']}")
    lines.append(f"- Jarvis {record['build']['version']}, source SHA-256 {record['build']['source_sha256']}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- the two answers

def _look(state, settings):
    """The workspace now: (lab, readable jobs, IDs of damaged ones, view of a job). The same look as ``service.status``."""
    lab = Lab(state, **settings)
    found = lab.jobs()
    running, before = lab.busy(), unfinished(found[0])
    if before and not running:
        found = lab.jobs()
        running = bool(unfinished(found[0]) - before)
    current, alive = lab.current() if found[0] else None, lab.worker_alive()
    return lab, found, current, lambda job: service.view(job, running=running, current=current, alive=alive)


def _prices(job):
    inputs = job.entries[0]["inputs"]
    return (inputs.get("training_rows") if job.study else inputs.get(PRICES)) or encode(inputs)


def _same_data(chosen, others):
    """The other jobs whose tries count here. For a study also those on a dataset that shares rows with this one: the register of attempts
    knows a copy with another name, order or more columns, and one in which only some rows were changed."""
    found = [other for other in others if _prices(other) == _prices(chosen)]
    if not chosen.study:
        return found
    try:
        journal = Journal.reader(chosen.state)
        try:
            keys = {job.id: set(attempts._data_keys(journal, [job.study["dataset_id"]])) for job in (chosen, *others) if job.study}
        finally:
            journal.db.close()
    except (sqlite3.Error, ValueError, OSError):
        return found  # Then the later periods cannot be read either, so there is no candidate.
    return [other for other in others if other in found or keys.get(other.id, set()) & keys[chosen.id]]


def _next(outcome, job, stale, old, damaged):
    if old and outcome in ("no_candidate", "not_countable"):
        return ("The person looks at the damaged record first. Then repeat" if damaged else "Repeat") + " the formulas without these numbers in a new job, so that they can be judged."
    if outcome == "no_result" and not job["experiments"]:
        return "Nothing was tried. Start a new job if the question is still open."
    if outcome == "not_finished":
        return {"running": "Wait for the running step, then read this report again.",
                "paused": "Resume the search, or stop it to get a conclusion from what is there.",
                "failed": "The worker had a problem. Look at the status, then resume the search or stop it.",
                "waiting": "The search waits for the model on this computer." if job["waiting_for"] == "provider" else
                           "The worker is busy with another step or job. Wait." if job["next_action"] == "wait" else "The person starts the background worker at the computer.",
                "open": "Propose the next experiment, or stop the search to get a conclusion from what is there."}.get(job["status"], "Look at the status of the job.")
    if outcome == "not_countable":
        return "The person looks at the damaged record. Until then no candidate of this workspace can be judged."
    if outcome == "no_result":
        return "Look at why the experiments have no result before starting another search."
    if outcome == "no_candidate":
        return "Keep this as a normal result. Try again only with a new reason: every further try on these prices raises the bar for all."
    return (("Repeat the candidate on the present data first. " if stale else "") +
            "A person reads the candidate's reason, looks for mistakes in the data and costs, and decides whether to go on. Jarvis offers no approval and no later data here.")


def report(state, job_id, **settings):
    """What one job did and what follows from it."""
    def call():
        if not isinstance(job_id, str) or not JOB.fullmatch(job_id):
            raise LabError("unknown_job", "No job with that ID exists in this workspace.")
        lab, (jobs, damaged), current, view = _look(state, settings)
        chosen = lab.job(job_id, (jobs, damaged))
        job, start = view(chosen), chosen.entries[0]
        experiments = best_first(map(measured, job["experiments"]))
        others = [other for other in jobs if other.id != job_id]
        same = _same_data(chosen, others)
        planned, elsewhere = max(job["attempts"]["limit"], job["attempts"]["used"]), sum(len(other.of("attempt")) for other in same)
        tries = planned + elsewhere
        today = chosen.today(current)
        stale = None if today is None else today != start["inputs"]
        later = _later(chosen, experiments, tries, stale) if chosen.study and job["status"] in ENDED and not damaged else None
        conclusion = study_conclude(experiments, tries, job["status"] in ENDED, len(damaged), later) if chosen.study else conclude(experiments, tries, job["status"] in ENDED, len(damaged))
        old = any(one["earlier_version"] for one in experiments)
        if old and conclusion["outcome"] == "no_candidate":
            conclusion["reasons"] = ["At least one result comes from an earlier version without the numbers that are needed now, so it cannot be judged."] + [
                line for line in conclusion["reasons"] if not all(one["earlier_version"] for one in experiments if one["status"] == "ok")]
        finished, kinds = conclusion["outcome"] != "not_finished", Counter(item["kind"] for item in job["uncounted_proposals"])
        for one in experiments:
            one["shortfalls"] = shortfalls(one, tries) if finished else None
        best = next((one for one in experiments if one["t_deciding"] is not None), None)
        mark = min((study_mark(tries, one["degrees_of_freedom"]) for one in experiments if one["status"] == "ok"), default=study_mark(tries)) if chosen.study else t_needed(tries)
        uncertainty = [f"{several(tries, 'try', 'tries')} counted: {planned} planned in this job and {elsewhere} made in {several(len(same), 'other job')} on the same {'data' if chosen.study else 'prices'}. "
                       f"A candidate needs a t-statistic of at least {mark:.2f}{'' if chosen.study else ', after its beta to the benchmark is taken out'}.",
                       "Tries in other workspaces, in deleted jobs or outside Jarvis are not known here. " + ("A dataset that shares no unchanged row with this one also starts a new count." if chosen.study else "Slightly changed prices also start a new count.")]
        if tries > 1:
            uncertainty.append(f"Without any skill, the best of {tries} independent tries would still reach a t-statistic of about {lucky_t(tries):.1f}.")
        if best:
            luck = chance(best["t_deciding"], tries)
            odds = "less than 0.01%" if luck < 0.0001 else f"about {luck:.2%}" if luck < 0.01 else f"about {luck:.0%}"
            uncertainty.append(f"Experiment {best['number']}: " + ("luck alone easily gives such a t-statistic." if luck > 0.99 else f"a t-statistic like its lowest one after beta, {shown(best['t_deciding'])}, comes by luck somewhere in all tries in {odds} of such searches, if the assumptions of the rule hold.")
                               + (f" Its mean is likely between {shown(best['range_95_pp'][0], 4)} and {shown(best['range_95_pp'][1], 4)} pp a day (95%, before the correction for tries)." if best["range_95_pp"] else ""))
        if chosen.study:
            uncertainty += _study_uncertainty(chosen, experiments, tries, finished, later, sum(_looked(view(other)) for other in same))
        else:
            uncertainty.append(EARLIER if old else "The t-statistics allow for returns that depend on the 10 days before them. The rule adds an allowance for a standard error that is a quarter larger. Correlated tries get no discount.")
        uncertainty.append("The 5% holds for one search. Over many searches the chance of at least one false candidate is higher, so judge a candidate by all the searches made, not only by this one.")
        other_tries = sum(len(other.of("attempt")) for other in others) - elsewhere
        if other_tries:
            uncertainty.append(f"{several(other_tries, 'try', 'tries')} on other {'data' if chosen.study else 'prices'} in this workspace {'is' if other_tries == 1 else 'are'} not counted.")
        if damaged:
            uncertainty.append(f"{several(len(damaged), 'job record')} in this workspace cannot be read and may hold more tries.")
        if stale is None:
            uncertainty.append("This connection cannot tell whether the research data is still the same.")
        usage, limits = job["usage"] or {}, job["limits"] or {}
        found = {"job_id": job_id, "earlier_version": old, "synthetic": job["synthetic"], "status": job["status"], "objective": job["objective"], "conclusion": conclusion, "plan": job["plan"],
                 "limits": {"attempts": job["attempts"]["limit"], "uncounted_proposals": start["max_uncounted"], "minutes": limits.get("minutes"), "model_calls": limits.get("model_calls")},
                 "used": {"attempts": job["attempts"]["used"], "by_status": dict(Counter(one["status"] for one in experiments)), "refused": kinds["refused"], "repeats": kinds["duplicate"],
                          "minutes": usage.get("minutes"), "model_calls": usage.get("model_calls"), "tokens": usage.get("tokens")},
                 "ended_because": job["ended_because"], "inputs_current": None if stale is None else not stale,
                 "tries": {"counted": tries, "planned_here": planned, "made_here": job["attempts"]["used"], "in_other_jobs": elsewhere, "other_jobs": len(same),
                           "on_other_prices": other_tries, "damaged_jobs": len(damaged), "t_needed": mark},
                 "experiments": experiments, "uncertainty": uncertainty, "not_tested": [*filter(None, [ranks(chosen.study)]), *STUDY_NOT_TESTED] if chosen.study else [NOT_TESTED[0], *NOT_TESTED[2:]] if old else NOT_TESTED,
                 "remarks": [{"number": one["number"], "text": one["hypothesis"], "by": one["by"]} for one in sorted(experiments, key=lambda one: one["number"])],
                 "next_step": STUDY_NEXT if chosen.study and conclusion["outcome"] == "worth_review" else _next(conclusion["outcome"], job, stale, old, damaged),
                 "record": {**job["evidence"], "activity_sha256": chosen.activity.hashes[-1] or None, "build": service.build()}}
        candidate = next((one for one in experiments if one["evidence_id"] == conclusion["candidate"]), None)
        if candidate and not chosen.study and any(_weak_periods(candidate)):
            found["next_step"] += " Check the weak periods against the benchmark and explain the downside before proceeding."
        if chosen.study:
            found.update(later_periods=later, for_brief=None if candidate is None else {
                "search": {"job_id": job_id, "attempt": candidate["number"]}, "tries": tries, "dataset_id": chosen.study["dataset_id"],
                "analysis_method": {**chosen.study["method"], "score": {"kind": "formula", "formula": candidate["formula"]}}})
        return {"report": {**found, "text": (study_markdown if chosen.study else markdown)(found)}, "job": job}
    return service.answer(call)


def _later(job, experiments, tries, stale):
    """The numbers of the best passing experiment on the kept periods, or None if none passed. This is the only place that calculates them."""
    best = next((one for one in experiments if not shortfalls(one, tries)), None)
    if best is None:
        return None
    if stale is not False:
        return {"evidence_id": best["evidence_id"], "problem": "This connection cannot read the dataset." if stale is None else "The data, the settings or the code changed since this job started."}
    try:
        return {"evidence_id": best["evidence_id"], **study_numbers(panel.Study(job.state, job.study).later(best["formula"]))}
    except (RuntimeError, ValueError, OSError, sqlite3.Error) as problem:
        return {"evidence_id": best["evidence_id"], "problem": str(problem)}


def _looked(job):
    """Whether the report of this other search could show its best candidate on the kept periods."""
    return job["status"] in ENDED and any(not shortfalls(measured(one), max(job["attempts"]["limit"], job["attempts"]["used"])) for one in job["experiments"])


def _registered(job):
    """How many studies of this data the register of attempts knows, or None."""
    try:
        journal = Journal.reader(job.state)
        try:
            keys = attempts._data_keys(journal, [job.study["dataset_id"]])
            return journal.db.execute(f"SELECT COUNT(DISTINCT attempt) FROM attempt_keys WHERE key IN ({','.join('?' * len(keys))})", keys).fetchone()[0], frozen_training(journal, job.study["dataset_id"]) is not None
        finally:
            journal.db.close()
    except (sqlite3.Error, ValueError, OSError):
        return None, None


def _study_uncertainty(job, experiments, tries, finished, later, looked):
    lines = ["The careful t-statistic allows for results that depend on the periods before them. The rule adds an allowance for a standard error that is a quarter larger. Correlated tries get no discount."]
    if any(one["status"] == "ok" and study_mark(tries, one["degrees_of_freedom"]) > study_mark(tries) for one in experiments):
        lines.append(f"The outcomes of neighbouring periods overlap, so few periods are independent. The t-statistic therefore has to be higher than the {study_mark(tries):.2f} that separate periods would need.")
    if not job.study["method"].get("available_column"):
        lines.append("No column says when the score inputs were known, so nothing here shows that they were known at the decision.")
    best = next((one for one in experiments if one.get("n_periods") and one["standard_deviation"]), None)
    if best and finished:
        reach = (study_mark(tries, best["degrees_of_freedom"]) + NormalDist().inv_cdf(0.8)) * best["standard_deviation"] / math.sqrt(best["n_periods"])
        lines.append(f"With {best['n_periods']:.0f} research periods as uneven as those of experiment {best['number']}, this search calls an effect of {reach:.3g} per period ({best['unit']}) in at most 8 of 10 cases. "
                     "A weaker effect is mostly missed, so a search without a candidate does not show that there is none.")
        lines.append("The research mean of the best experiment is too high on average, because it was chosen for being high.")
    if later:
        lines.append("The later periods were used once, for the best candidate only." if not looked else
                     f"{several(looked, 'earlier or parallel search')} on the same data could already show results for these later periods, so here they are no independent check any more.")
    elif finished and all(shortfalls(one, tries) for one in experiments):
        lines.append("No experiment passed on the research periods, so the later periods were not looked at.")
    known, opened = _registered(job)
    if known is None:
        lines.append("The register of attempts cannot be read here, so studies of this data are not counted.")
    elif known:
        lines.append(f"The register of attempts knows {several(known, 'study', 'studies')} of this data. {'It is' if known == 1 else 'They are'} not in the count above.")
    if opened:
        lines.append("The training choices for this dataset were frozen before, so its holdout may be open. It cannot confirm anything that is found now.")
    return lines


def compare(state, evidence_ids=None, **settings):
    """The named experiments side by side, or all of the workspace. Only those with the same inputs are ranked together."""
    def call():
        if evidence_ids is not None and (not isinstance(evidence_ids, (list, tuple)) or not 1 <= len(evidence_ids) <= MAX_COMPARED or any(not isinstance(one, str) for one in evidence_ids)):
            raise LabError("invalid_request", f"Name 1 to {MAX_COMPARED} experiments as job_id/number, or leave evidence_ids out to see all.")
        lab, (jobs, damaged), current, view = _look(state, settings)
        wanted, chosen = None, jobs
        if evidence_ids is not None:
            unknown, wanted, chosen = LabError("unknown_job", "At least one of these experiments does not exist in this workspace. Nothing was compared."), set(evidence_ids), {}
            for one in evidence_ids:
                if not (parts := EVIDENCE.fullmatch(one)):
                    raise unknown
                try:
                    chosen[parts[1]] = lab.job(parts[1], (jobs, damaged))
                except LabError as problem:
                    raise (unknown if problem.code == "unknown_job" else problem) from None
                if int(parts[2]) not in {attempt["attempt"] for attempt in chosen[parts[1]].of("attempt")}:
                    raise unknown
            chosen = [job for job in jobs if job.id in chosen]
        gathered, today = {}, {}
        for job in chosen:
            rows = [measured(item) for item in view(job)["experiments"] if wanted is None or item["evidence_id"] in wanted]
            if rows:
                key = encode(job.entries[0]["inputs"])
                gathered.setdefault(key, (job.entries[0]["inputs"], []))[1].extend(rows)
                today[key] = job.today(current)
        total, room, groups = sum(len(rows) for _, rows in gathered.values()), SHOWN, []
        # Today's inputs first, then the newest.
        for inputs, rows in sorted(reversed(gathered.values()), key=lambda group: group[0] != today[encode(group[0])]):
            kept = best_first(rows)[:room]
            room -= len(kept)
            if wanted is None:
                kept = [{name: value for name, value in one.items() if name != "hypothesis"} for one in kept]
            if kept:
                groups.append({"inputs": inputs, "inputs_current": None if today[encode(inputs)] is None else inputs == today[encode(inputs)], "total": len(rows), "experiments": kept})
        found = {"total": total, "shown": SHOWN - room, "comparable": len(gathered) < 2, "groups_total": len(gathered), "groups": groups, "damaged_jobs": len(damaged)}
        lines = ["# Comparison of experiments", "", f"{found['shown']} of {several(total, 'experiment')}. {'Research periods only' if any(job.study for job in chosen) else 'Synthetic data, research days only'}. Nothing here is validated.",
                 "A high place among many tries can be luck. The report of a job judges its candidates and corrects for all tries.", ""]
        if not found["comparable"]:
            lines += [f"These experiments used {len(gathered)} different sets of data or calculation. Compare numbers only within a group.", ""]
        if damaged:
            lines += [f"{several(len(damaged), 'job record')} cannot be read, so experiments may be missing.", ""]
        for place, group in enumerate(groups, 1):
            when = {True: "the present data and calculation", False: "earlier data or an earlier calculation", None: "data that this connection cannot check"}[group["inputs_current"]]
            lines += [f"## Group {place}: {when}", "", f"{len(group['experiments'])} of {group['total']} shown.", "", *(study_table if "training_rows" in group["inputs"] else table)(group["experiments"], "evidence_id"), ""]
        units = {STUDY_UNITS if "training_rows" in group["inputs"] else UNITS: None for group in groups}
        lines.append("\n\n".join(units) or "There are no experiments yet.")
        totals = {"jobs": len(jobs), "attempts_used": sum(len(job.of("attempt")) for job in jobs), "damaged_jobs": len(damaged)}
        return {"comparison": {**found, "text": "\n".join(lines) + "\n"}, "totals": totals}
    return service.answer(call)
