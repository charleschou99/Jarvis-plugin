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

"Worth a review" is never "validated". Approval and later data are for a person, and nothing here offers them.

Objectives, hypotheses, formulas, reasons and names are hostile text. In the Markdown each is one line, escaped and inside
quotation marks that it cannot close. Only formulas come into a table, and only in the characters of the formula grammar.
"""
from collections import Counter
import math
import re
from statistics import NormalDist

from lab import service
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


def measured(experiment):
    """One experiment of ``service.view`` with its numbers checked."""
    found = experiment["research"] if experiment["status"] == "ok" and isinstance(experiment["research"], dict) else {}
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
    return sorted(experiments, key=lambda one: (one["status"] != "ok", *down(one["t_deciding"]), *down(one["t_stat"]), *down(one["mean_excess_net_pp"]), one["evidence_id"]))


# ---------------------------------------------------------------- the rule

def shortfalls(one, tries):
    """Why an experiment does not qualify, in plain words. Empty if it does."""
    if one["status"] != "ok":
        return ["It has no result."]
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


def conclude(experiments, tries, finished=True, damaged=0):
    """The fixed rule. ``experiments`` come from ``best_first``. Returns the conclusion without a next step."""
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
    return inputs.get(PRICES) or encode(inputs)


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
        same = [other for other in others if _prices(other) == _prices(chosen)]
        planned, elsewhere = max(job["attempts"]["limit"], job["attempts"]["used"]), sum(len(other.of("attempt")) for other in same)
        tries = planned + elsewhere
        stale = None if current is None else current != start["inputs"]
        conclusion = conclude(experiments, tries, job["status"] in ENDED, len(damaged))
        old = any(one["earlier_version"] for one in experiments)
        if old and conclusion["outcome"] == "no_candidate":
            conclusion["reasons"] = ["At least one result comes from an earlier version without the numbers that are needed now, so it cannot be judged."] + [
                line for line in conclusion["reasons"] if not all(one["earlier_version"] for one in experiments if one["status"] == "ok")]
        finished, kinds = conclusion["outcome"] != "not_finished", Counter(item["kind"] for item in job["uncounted_proposals"])
        for one in experiments:
            one["shortfalls"] = shortfalls(one, tries) if finished else None
        best = next((one for one in experiments if one["t_deciding"] is not None), None)
        uncertainty = [f"{several(tries, 'try', 'tries')} counted: {planned} planned in this job and {elsewhere} made in {several(len(same), 'other job')} on the same prices. "
                       f"A candidate needs a t-statistic of at least {t_needed(tries):.2f}, after its beta to the benchmark is taken out.",
                       "Tries in other workspaces, in deleted jobs or outside Jarvis are not known here. Slightly changed prices also start a new count."]
        if tries > 1:
            uncertainty.append(f"Without any skill, the best of {tries} independent tries would still reach a t-statistic of about {lucky_t(tries):.1f}.")
        if best:
            luck = chance(best["t_deciding"], tries)
            odds = "less than 0.01%" if luck < 0.0001 else f"about {luck:.2%}" if luck < 0.01 else f"about {luck:.0%}"
            uncertainty.append(f"Experiment {best['number']}: " + ("luck alone easily gives such a t-statistic." if luck > 0.99 else f"a t-statistic like its lowest one after beta, {shown(best['t_deciding'])}, comes by luck somewhere in all tries in {odds} of such searches, if the assumptions of the rule hold.")
                               + (f" Its mean is likely between {shown(best['range_95_pp'][0], 4)} and {shown(best['range_95_pp'][1], 4)} pp a day (95%, before the correction for tries)." if best["range_95_pp"] else ""))
        uncertainty.append(EARLIER if old else "The t-statistics allow for returns that depend on the 10 days before them. The rule adds an allowance for a standard error that is a quarter larger. Correlated tries get no discount.")
        uncertainty.append("The 5% holds for one search. Over many searches the chance of at least one false candidate is higher, so judge a candidate by all the searches made, not only by this one.")
        other_tries = sum(len(other.of("attempt")) for other in others) - elsewhere
        if other_tries:
            uncertainty.append(f"{several(other_tries, 'try', 'tries')} on other prices in this workspace {'is' if other_tries == 1 else 'are'} not counted.")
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
                           "on_other_prices": other_tries, "damaged_jobs": len(damaged), "t_needed": t_needed(tries)},
                 "experiments": experiments, "uncertainty": uncertainty, "not_tested": [NOT_TESTED[0], *NOT_TESTED[2:]] if old else NOT_TESTED,
                 "remarks": [{"number": one["number"], "text": one["hypothesis"], "by": one["by"]} for one in sorted(experiments, key=lambda one: one["number"])],
                 "next_step": _next(conclusion["outcome"], job, stale, old, damaged),
                 "record": {**job["evidence"], "activity_sha256": chosen.activity.hashes[-1] or None, "build": service.build()}}
        return {"report": {**found, "text": markdown(found)}, "job": job}
    return service.answer(call)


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
        gathered = {}
        for job in chosen:
            rows = [measured(item) for item in view(job)["experiments"] if wanted is None or item["evidence_id"] in wanted]
            if rows:
                gathered.setdefault(encode(job.entries[0]["inputs"]), (job.entries[0]["inputs"], []))[1].extend(rows)
        total, room, groups = sum(len(rows) for _, rows in gathered.values()), SHOWN, []
        # Today's inputs first, then the newest.
        for inputs, rows in sorted(reversed(gathered.values()), key=lambda group: group[0] != current):
            kept = best_first(rows)[:room]
            room -= len(kept)
            if wanted is None:
                kept = [{name: value for name, value in one.items() if name != "hypothesis"} for one in kept]
            if kept:
                groups.append({"inputs": inputs, "inputs_current": None if current is None else inputs == current, "total": len(rows), "experiments": kept})
        found = {"total": total, "shown": SHOWN - room, "comparable": len(gathered) < 2, "groups_total": len(gathered), "groups": groups, "damaged_jobs": len(damaged)}
        lines = ["# Comparison of experiments", "", f"{found['shown']} of {several(total, 'experiment')}. Synthetic data, research days only. Nothing here is validated.",
                 "A high place among many tries can be luck. The report of a job judges its candidates and corrects for all tries.", ""]
        if not found["comparable"]:
            lines += [f"These experiments used {len(gathered)} different sets of data or calculation. Compare numbers only within a group.", ""]
        if damaged:
            lines += [f"{several(len(damaged), 'job record')} cannot be read, so experiments may be missing.", ""]
        for place, group in enumerate(groups, 1):
            when = {True: "the present data and calculation", False: "earlier data or an earlier calculation", None: "data that this connection cannot check"}[group["inputs_current"]]
            lines += [f"## Group {place}: {when}", "", f"{len(group['experiments'])} of {group['total']} shown.", "", *table(group["experiments"], "evidence_id"), ""]
        lines.append(UNITS if groups else "There are no experiments yet.")
        totals = {"jobs": len(jobs), "attempts_used": sum(len(job.of("attempt")) for job in jobs), "damaged_jobs": len(damaged)}
        return {"comparison": {**found, "text": "\n".join(lines) + "\n"}, "totals": totals}
    return service.answer(call)
