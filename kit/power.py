"""How likely a study can show the effect it is planned for, before anything was tested.

Two-sided test of a mean at 5%. A chance counts only a result in the direction of the effect. Each earlier attempt makes the test stricter
(``pass_mark``). An approved criterion is a limit for the mean and no second null hypothesis: ``required_mean`` is the one place that says what a mean
has to exceed, for the chance as for the verdict (kit/answer.py).
``chance`` is the textbook number, for a spread that is known. A verdict has to estimate the spread from the same values, takes the careful standard
error of kit/panels.py and the t distribution, so it is reached less often: where ``chance`` says 80%, by 5 points with 100 observations, 10 with 30, 22 with
10 and 56 with 5, and by 34 with 30 observations after 20 attempts. ``real_chance`` is that lower number. ``assess`` states it and judges by it, and so do the
numbers of observations and the smallest effect that it names. ``test_power`` measures all of this. Both take the observations as independent, which is why a plan
states independent ones. For outcomes that overlap, the careful standard error is nearer to the truth and ``real_chance`` is somewhat too low.
"""
import math
from functools import lru_cache
from statistics import NormalDist

from .store import coded

NORMAL = NormalDist()
ALPHA, TARGET = 0.05, 0.8
LIKELY, UNCERTAIN = 0.8, 0.5
WIDER = 0.035  # The careful standard error is the larger of two estimates, so with independent values it lies about this share above the true one, and with
MANY = 200  # more observations than this ever less.
STEPS = 60
MOST = 10**12  # More observations than this is no way out for any study.
LARGEST = 10**15  # A larger count is a slip of the pen, and numbers of any length do not fit into the arithmetic.


def _number(value, name, *, above=None):
    try:
        found = float(value) if not isinstance(value, bool) else math.nan
    except (TypeError, ValueError, OverflowError):
        found = math.nan
    if not math.isfinite(found) or above is not None and found <= above:
        raise coded("evidence_plan_invalid", f"The {name} must be a number{'' if above is None else f' above {above}'}.")
    return found


def _count(value, name):
    if type(value) is not int or not 1 <= value <= LARGEST:
        raise coded("evidence_plan_invalid", f"The {name} must be a whole number from 1 to {LARGEST}.")
    return value


def _share(value, name):
    if not 0 < (found := _number(value, name)) < 1:
        raise coded("evidence_plan_invalid", f"The {name} must lie between 0 and 1.")
    return found


def _critical(alpha):
    return -NORMAL.inv_cdf(_share(alpha, "error rate") / 2)


def required_mean(mark, error, above=0.0):
    """What a mean has to exceed: the approved criterion, and so many standard errors above 0."""
    return max(above, mark * error)


def chance(effect, sd, n, alpha=ALPHA, above=0.0):
    """The chance that a mean exceeds its ``required_mean`` if the true effect has this size. Counted in the direction of the effect."""
    size, sd = abs(_number(effect, "expected effect")), _number(sd, "variability", above=0)
    error = sd / math.sqrt(_count(n, "number of observations")) or math.ulp(0.0)
    return NORMAL.cdf((size - required_mean(_critical(alpha), error, _number(above, "criterion"))) / error)


def needed(effect, sd, target=TARGET, alpha=ALPHA, above=0.0):
    """The fewest observations that give this chance. The test asks for one number of them, and an effect that lies above the criterion for another."""
    size, sd = abs(_number(effect, "expected effect")), _number(sd, "variability", above=0)
    beyond = NORMAL.inv_cdf(_share(target, "target chance"))
    asked = [(_critical(alpha) + beyond, size), *([(beyond, size - above)] if _number(above, "criterion") > 0 else [])]
    if any(reach > 0 and left / sd * math.sqrt(MOST) < reach for reach, left in asked):
        raise coded("evidence_plan_invalid", "No practical number of observations shows an effect this small against this variability and this criterion.")
    n = max([1, *(math.ceil((reach / (left / sd)) ** 2) for reach, left in asked if reach > 0)])
    # Rounding can leave the count one off in either direction.
    while n > 1 and chance(effect, sd, n - 1, alpha, above) >= target:
        n -= 1
    while chance(effect, sd, n, alpha, above) < target:
        n += 1
    return n


@lru_cache(maxsize=4096, typed=True)
def pass_mark(tries, degrees=None):
    """The size of a t-statistic that counts at 5% two-sided after all these tries (Bonferroni). With ``degrees`` of freedom it is read from the
    t distribution, because a spread that is estimated from few observations is uncertain itself."""
    mark, inside = _critical(ALPHA / _count(tries, "number of tries")), 1 - ALPHA / tries
    if degrees is None:
        return mark
    if degrees > 2000:  # The first terms of the expansion around the normal distribution. They agree with the sum below to five decimals, and need no sum of n terms.
        return mark + (mark**3 + mark) / (4 * degrees) + (5 * mark**5 + 16 * mark**3 + 3 * mark) / (96 * degrees**2)
    from .panels import _share_inside
    low, high = mark, 2 * mark
    while _share_inside(high, int(degrees)) < inside:
        low, high = high, 2 * high
    for _ in range(60):
        middle = (low + high) / 2
        low, high = (middle, high) if _share_inside(middle, int(degrees)) < inside else (low, middle)
    return high


def real_chance(effect, sd, n, tries=1, above=0.0):
    """``chance`` for the verdict as kit/answer.py reads it: with a spread that is estimated from the n values, the careful standard error and the t distribution
    of kit/panels.py. It is the average over all spreads that n values can show (a chi distribution, in 60 steps). One value has no spread, so it shows nothing."""
    from .panels import freedom
    size, sd, above = abs(_number(effect, "expected effect")), _number(sd, "variability", above=0), _number(above, "criterion")
    if _count(n, "number of observations") == 1:
        return 0.0
    error, free = sd / math.sqrt(n) or math.ulp(0.0), n - 1
    mark = (1 + WIDER * min(1, math.sqrt(MANY / n))) * pass_mark(tries, freedom(n)[1])
    reach = 6 / math.sqrt(2 * free)  # Six standard errors of the spread to each side.
    low = max(0.0, 1 - reach)
    width, total, passed = (1 + reach - low) / STEPS, 0.0, 0.0
    for step in range(STEPS):
        spread = low + (step + 0.5) * width
        weight = math.exp((free - 1) * math.log(spread) - free * (spread * spread - 1) / 2)
        total += weight
        passed += weight * NORMAL.cdf((size - required_mean(mark * spread, error, above)) / error)
    return passed / total


def really_needed(effect, sd, tries=1, above=0.0, target=TARGET):
    """The fewest observations with this ``real_chance``. ``needed`` is where the search starts, because the real chance is never higher."""
    low = max(1, needed(effect, sd, target, ALPHA / _count(tries, "number of tries"), above) - 1)
    high = low + 1
    while real_chance(effect, sd, high, tries, above) < target:
        if high > MOST:
            raise coded("evidence_plan_invalid", "No practical number of observations shows an effect this small against this variability and this criterion.")
        low, high = high, high + high // 8 + 1
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (middle, high) if real_chance(effect, sd, middle, tries, above) < target else (low, middle)
    return high


def smallest_effect(sd, n, tries=1, above=0.0, target=TARGET):
    """The smallest true effect that n observations show with this ``real_chance``. None with one observation, which shows nothing."""
    if _count(n, "number of observations") == 1:
        return None
    error = _number(sd, "variability", above=0) / math.sqrt(n)
    low, high = 0.0, required_mean(pass_mark(tries), error, above) + error
    while real_chance(high, sd, n, tries, above) < target:
        low, high = high, 2 * high
    for _ in range(50):
        middle = (low + high) / 2
        low, high = (middle, high) if real_chance(middle, sd, n, tries, above) < target else (low, middle)
    return high


def _spread(plan, training):
    """(variability, where it comes from, words for it)."""
    planned = _number(plan["variability"], "variability", above=0)
    if training is None:
        return planned, "plan", "the planned variability"
    n, sd = _count(training["n"], "number of training observations"), _number(training["sd"], "variability of the training result")
    if n < 2 or sd <= 0:
        return planned, "plan", "the planned variability, because the training result shows none"
    return sd, "training", f"the variability of {n} training observations"


def planned_tries(plan):
    """The attempts that a plan states, this one included."""
    return 1 + (plan.get("attempts_elsewhere") or {}).get("count", 0) + (plan.get("search") or {}).get("attempt", 0)


def assess(plan, *, training=None, holdout_n=None, tries=None, above=0.0, outside=1, cost_basis="after costs"):
    """What the holdout can show of the planned effect. ``training`` gives only the variability, never the effect. ``tries`` are the attempts known
    so far and never fewer than the plan states. ``above`` is the approved criterion for the mean after costs. ``required_mean`` in the answer is what the
    mean has to exceed with this variability. The holdout has its own, so it is a forecast of the one in kit/answer.py.

    ``chance`` and ``verdict`` count every attempt, as the result will be judged. ``outside`` is how many of them are tests on data outside the training part: 1
    for the holdout, 2 for later data after it. ``chance_outside`` counts only these. If it is below one half, the data is too little for the claim whatever was
    tried, and that alone keeps data shut (``too_little``). Otherwise more openly stated attempts would shut a holdout that is large enough."""
    effect, tries = _number(plan["expected_effect"], "expected effect", above=0), max(planned_tries(plan), tries or 1)
    mark = pass_mark(tries)
    n = _count(plan["expected_observations"] if holdout_n is None else holdout_n, "number of observations")
    sd, source, words = _spread(plan, training)
    outside = min(_count(outside, "number of tests outside the training part"), tries)
    alone = real_chance(effect, sd, n, outside, above)
    found, required = real_chance(effect, sd, n, tries, above), required_mean(mark, sd / math.sqrt(n), above)
    verdict = "likely" if found >= LIKELY else "uncertain" if found >= UNCERTAIN else "unlikely"
    try:
        enough = really_needed(effect, sd, tries, above)
    except ValueError:
        enough = None
    smallest = smallest_effect(sd, n, tries, above)
    statement = (f"If the true effect is {plan['expected_effect']} per observation, {_observations(n, 'independent ')} show{'s' * (n == 1)} it with a chance of {_percent(found)}, "
                 f"with {words} of {sd:.4g}. That is {verdict}. An 80% chance needs "
                 + (f"{_observations(enough)}." if enough else "more observations than any study has."))
    costs = "" if plan.get("study_type") == "prediction" or not cost_basis else f" {cost_basis}"
    statement += f" The mean{costs} has to lie above about {required:.4g}, " + ("the approved criterion" if required == above else f"which is {mark:.2f} standard errors above 0")
    statement += (f". After one attempt {pass_mark(1):.2f} would do, and these are {tries}." if tries > 1 and required != above else ".")
    if effect <= above:
        statement += " The planned effect does not lie above that criterion, so the chance is at most 50%, and no number of observations is enough."
    if tries > outside:
        further, test = tries - outside, "with this test alone" if outside == 1 else "with the two tests on new data alone"
        statement += (f" With all {tries} attempts the chance is {_percent(found)}, and {test} it would be {_percent(alone)}."
                      f" {'The one further attempt makes' if further == 1 else f'The {further} further attempts make'} the difference.")
        if found < UNCERTAIN <= alone:
            statement += " Only these attempts bring it below one half, so there is enough data for this test, and the result is still judged with all of them."
    if n == 1:
        statement += " One observation has no spread and shows nothing."
    return {"chance": found, "chance_outside": alone, "outside_tries": outside, "known_spread_chance": chance(effect, sd, n, ALPHA / tries, above),
            "known_spread_chance_outside": chance(effect, sd, n, ALPHA / outside, above), "verdict": verdict, "observations": n, "tries": tries, "above": above, "required_mean": required, "needed_for_80": enough, "smallest_effect_80": smallest,
            "source": source, "statement": statement, "options": _options(plan, verdict, n, enough, smallest)}


def too_little(assessed):
    """Whether there is too little data for the claim even if only the tests outside the training part are counted."""
    return assessed["chance_outside"] < UNCERTAIN


def _percent(share):
    return "less than 1%" if share < 0.01 else "more than 99%" if share > 0.99 else f"about {share:.0%}"


def _observations(n, kind=""):
    return f"{n} {kind}observation{'s' * (n != 1)}"


def _options(plan, verdict, n, enough, smallest):
    if verdict == "likely":
        return []
    return [*([f"Use more independent data: {_observations(enough)} instead of {n}."] if enough else []),
            *([f"Plan a larger effect only if it is honestly expected: {_observations(n)} show {smallest:.4g} per observation with a chance of 80%."] if smallest else []),
            *(["Set claim to estimate. The study then reports a size with its range and confirms nothing."] if plan["claim"] == "confirm" else [])]
