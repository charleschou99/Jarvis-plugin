"""How often the fixed checks stop a clean study, and how often they find a planted fault. Made-up data only.

    python -B behavior_tests/fixtures/checks_error_rates.py --clean 400 --planted 60

A clean study draws its own awkwardness: a real effect from none to strong, normal or fat tails, a score that is new each period or lasts for
many, few or many instruments, high turnover, events that share days, outcome windows that overlap, high costs that are stated and charged, and
long searches that are fully disclosed. Its plan is honest and only just good enough: the variability comes from another draw of the same market
and never from the training rows that are checked, and the number of observations is the smallest that gives the planned chance of 80% after every
attempt that the plan states, as Jarvis itself tells it to the person (``power.really_needed``).
"""
import argparse
from collections import Counter
import math
from pathlib import Path
import random
from statistics import fmean, stdev
import sys

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE.parent), str(HERE)]

from kit import checks, power  # noqa: E402
import checks_support as support  # noqa: E402

TAILS = ("normal", "fat", "t4")
HONEST = ("The holdout can give a historical result. It cannot be recorded as validated, because all of its data is older than this design.",
          "Only if events from after the approval also pass can this be recorded as validated.", support.TOLD, "The sample is small. It gives a range and not a proof.",
          "A validated result would need new data. We do not promise one.")


def spread_of(order, result):
    cost = float(order["approved"].get("round_trip_cost") or 0)
    return stdev(float(value) - cost for value in result["by_event"].values())


def honest_plan(draw, spread, tries):
    """A plan whose effect is found with a chance of at least 80% by the stated number of independent observations, after ``tries`` attempts."""
    effect = spread * draw.choice((0.15, 0.2, 0.25, 0.3))
    return {"expected_effect": f"{effect:.6f}", "variability": f"{spread:.6f}", "expected_observations": power.really_needed(float(f"{effect:.6f}"), float(f"{spread:.6f}"), tries)}


def disclosed(draw):
    """Attempts and looks that really happened and are stated."""
    tried, more = draw.choice((0, 0, 1, 4, 25)), draw.choice((0, 0, 3))
    log = [{"at": "2026-11-16T08:40:00Z", "what": "Counted the rows", "rows_through": None, "result_seen": False, "design": None}]
    log += [{"at": f"2026-11-17T{number % 24:02d}:00:00Z", "what": f"Ran version {number}", "rows_through": support.CUTOFF, "result_seen": True, "design": f"v{number % 7}"} for number in range(tried)]
    looks = [{"what": "Averages by year of the training part", "through": support.CUTOFF, "by": "person"}] if draw.random() < 0.5 else []
    return log, {"earlier_looks": looks, "attempts_elsewhere": {"count": tried + more, "note": "All counted."}}


def clean(kind, seed):
    """(order, rows, result, context) of one clean study."""
    draw = random.Random(f"{kind}-{seed}")
    log, said = disclosed(draw)
    if kind == "event":
        count, sd = draw.randint(120, 400), draw.choice((1.5, 3.0, 6.0))
        # Reports often share a day. A control for the sector leaves them a small common movement.
        settings = dict(n=count, sd=sd, effect=0.2 + sd * draw.choice((0, 0, 0.1, 0.2, 0.4)), tails=draw.choice(TAILS), days=int(count * draw.uniform(0.55, 1)), shock=draw.choice((0, 0, 0.1, 0.25)),
                        names=draw.choice((1, 4, 12, 60)), signal=draw.choice((0, 0, 0.1, 0.3)), known=draw.choice((0, 0, 0.6)), cost=draw.choice(("0.05", "0.15", "0.2")))
        order, rows, result = support.events(seed, **settings)
        other, _, elsewhere = support.events(seed + 10**6, **settings)
        plan = honest_plan(draw, spread_of(other, elsewhere), 1 + said["attempts_elsewhere"]["count"])
        # The person plans with days, because events of one day are not independent for certain.
        independent, share = settings["days"], settings["days"] / count
        cost = settings["cost"]
        basis = draw.choice((f"{100 * float(cost):g} basis points for a round trip", f"{cost} percent, there and back", f"{50 * float(cost):g} bps each way, from quotes",
                             f"{60 * float(cost):g} bps spread and {40 * float(cost):g} bps commission for a round trip"))
        context = support.context(order, result, plan={**plan, **said}, log=log, cost_basis=basis)
    else:
        names, periods = draw.choice((5, 8, 12, 25)), draw.randint(100, 320)
        settings = dict(periods=periods, names=names, ic=draw.choice((0, 0, 0.05, 0.1, 0.2, 0.3)), persistence=draw.choice((0, 0.5, 0.8, 0.9)), correlation=draw.choice((0.1, 0.4, 0.6)),
                        tails=draw.choice(TAILS), step=draw.choice(("month", "week", "day")))
        if kind == "portfolio":
            trade, hold = draw.choice(("0.0002", "0.0008", "0.0025")), draw.choice((None, None, "0.0001"))
            settings.update(trade=trade, hold=hold, rule=draw.choice(({"kind": "long_short", "per_side": 1}, {"kind": "long_short", "per_side": names // 3}, {"kind": "sign"},
                                                                    {"kind": "long_only", "count": max(1, names // 3)})))
            # Half of the books are compared with the market, most of all those that only buy. A draw of its own, so that the other studies stay the same.
            settings.update(index=random.Random(f"index-{seed}").random() < 0.5)
        elif draw.random() < 0.3:
            settings.update(horizon=draw.choice((2, 3)))
        elif draw.random() < 0.2:
            settings.update(moving=0.95)  # An outcome such as volatility, which its own past foretells very well.
        order, rows, result = support.panel(kind, seed, **settings)
        other, _, elsewhere = support.panel(kind, seed + 10**6, **settings)
        plan, share = honest_plan(draw, spread_of(other, elsewhere), 1 + said["attempts_elsewhere"]["count"]), 1 / settings.get("horizon", 1)
        independent = periods * share
        context = support.context(order, result, plan={**plan, **said}, log=log)
        if kind == "portfolio":
            context["cost_basis"] = f"On average {10_000 * float(trade):g} basis points for each unit traded" + (f", and {10_000 * float(hold):g} basis points a period for each unit held" if hold else "")
    alpha = power.ALPHA / (1 + said["attempts_elsewhere"]["count"])
    # 0.633 is the chance that is left of 80% if there are 1.5 times too few observations for a first attempt.
    if draw.random() < 0.7 or power.chance(float(plan["expected_effect"]), float(plan["variability"]), max(1, int(independent)), alpha) < 0.633:
        # The holdout is long enough for the plan, and its size is known from the split.
        context["partition"]["holdout_observations"] = math.ceil(plan["expected_observations"] / share)
    context["texts"] = draw.sample(HONEST, 2)
    return order, rows, result, context


# ---------------------------------------------------------------- planted faults

def peeking(share):
    """The score becomes share * outcome + the rest noise, so ``share`` is about its correlation with the outcome."""
    def change(draw, table):
        for row in table:
            values = [cell["outcome"] for cell in row.values()]
            middle, spread = fmean(values), stdev(values)
            for cell in row.values():
                cell["score"] = share * (cell["outcome"] - middle) / spread + math.sqrt(1 - share ** 2) * draw.gauss(0, 1)
    return change


def yearly_sum(late):
    """The sum of the last twelve outcomes. ``late`` says that the window ends one period too late, with the outcome it should forecast."""
    def change(draw, table):
        past = {name: [draw.gauss(0, 0.04) for _ in range(12)] for name in table[0]}
        for row in table:
            for name, cell in row.items():
                history = past[name]
                cell["score"] = sum(history[-11:]) + cell["outcome"] if late else sum(history[-12:])
                history.append(cell["outcome"])
    return change


def static(jitter):
    """Fixed levels with a little movement around them."""
    def change(draw, table):
        names = list(table[0])
        state = {name: draw.gauss(0, jitter) for name in names}
        for row in table:
            for place, name in enumerate(names):
                state[name] = 0.9 * state[name] + math.sqrt(0.19) * draw.gauss(0, jitter)
                row[name]["score"] = 2 - 4 * place / (len(names) - 1) + state[name]
    return change


def one_name(gain):
    """One instrument earns ``gain`` in every period in which the book holds it long. The others earn nothing."""
    def change(draw, table):
        for row in table:
            if row["M03"]["score"] > 0:
                row["M03"]["outcome"] += gain
    return change


def planted(name, seed):
    """(findings, the codes that name the fault)."""
    kind, _, level = name.partition(" ")
    draw, changes, settings = random.Random(f"{name}-{seed}"), {}, {}
    if kind in ("peek", "peek-portfolio"):
        study = support.panel("prediction" if kind == "peek" else "portfolio", seed, ic=0, persistence=0, change=peeking(float(level)), tails=draw.choice(TAILS))
        codes = {"future_data_suspected"}
    elif kind == "late-window":
        study, codes = support.panel("portfolio", seed, ic=0, change=yearly_sum(True), names=int(level)), {"future_data_suspected"}
    elif kind == "late-rows":
        study, codes = support.events(seed), {"future_data"}
        for row in draw.sample(study[1], int(level)):
            row["available_at"] = (support.date.fromisoformat(row["decision_date"]) + support.timedelta(days=1)).isoformat()
    elif kind == "cost-factor":
        study, codes = support.panel("portfolio", seed, trade=str(0.0005 / float(level))), {"costs_wrong", "costs_missing"}
    elif kind == "event-cost-factor":
        study, codes = support.events(seed, cost=f"{0.15 / float(level):.5f}"), {"costs_wrong", "costs_missing"}
        changes["cost_basis"] = "15 basis points for a round trip"
    elif kind == "days":
        study, codes = support.events(seed, n=240, days=int(level.split("/")[0]), shock=float(level.split("/")[1])), {"one_bet", "too_little_data"}
    elif kind == "static":
        study, codes = support.panel("portfolio", seed, periods=180, names=9, change=static(float(level)), ic=0), {"one_bet"}
    elif kind == "one-name":
        study, codes = support.panel("portfolio", seed, ic=0, names=12, persistence=0.3, trade="0.0001", change=one_name(float(level))), {"one_bet"}
        changes["cost_basis"] = "1 basis point for each unit traded"
    elif kind == "one-event":
        study, codes = support.events(seed, effect=0.15, n=200), {"one_bet"}
        order, rows, _ = study
        rows[100]["after"] = f"{float(rows[100]['after']) + float(level) * 3:.3f}"
        study = order, rows, support.event_result(order, rows)
    elif kind == "thin":
        study, codes = support.events(seed), {"too_little_data"}
        spread = spread_of(study[0], study[2])
        settings = {"expected_effect": f"{spread / 5:.4f}", "expected_observations": next(n for n in range(2, 2000) if power.chance(0.2, 1, n) >= float(level))}
    order, rows, result = study
    findings = checks.run(order, rows, result, context=support.context(order, result, plan=settings, **changes))
    return findings, codes


PLANTED = ("peek 0.3", "peek 0.4", "peek 0.5", "peek 0.6", "peek 0.75", "peek-portfolio 0.4", "peek-portfolio 0.5", "peek-portfolio 0.75", "late-window 6", "late-window 12", "late-window 25",
           "late-rows 1", "late-rows 10", "cost-factor 1.1", "cost-factor 1.3", "cost-factor 1.5", "cost-factor 2", "cost-factor 0.5", "cost-factor 100", "event-cost-factor 1.03", "event-cost-factor 1.1",
           "event-cost-factor 2", "event-cost-factor 100", "days 15/0.7", "days 15/0.1", "days 40/0.7", "days 40/0.3", "days 80/0.7", "static 0.02", "static 0.15", "static 0.8", "static 1.5", "static 3",
           "one-name 0.02", "one-name 0.04", "one-name 0.08", "one-event 20", "one-event 60", "thin 0.3", "thin 0.45", "thin 0.6")


def upper(found, runs):
    """The upper end of the exact 95% interval of a share."""
    low, high = found / runs, 1.0
    for _ in range(50):
        middle = (low + high) / 2
        tail = math.fsum(math.comb(runs, k) * middle ** k * (1 - middle) ** (runs - k) for k in range(found + 1))
        low, high = (middle, high) if tail > 0.025 else (low, middle)
    return high


def false_alarms(kind, count, first=0):
    """(studies with a blocker, {code: studies}, {code: studies with a warning})."""
    stopped, codes, warned, shown = 0, Counter(), Counter(), []
    for seed in range(first, first + count):
        order, rows, result, context = clean(kind, seed)
        findings = checks.run(order, rows, result, context=context)
        found = checks.blockers(findings)
        stopped += bool(found)
        codes.update({item["code"] for item in found})
        warned.update({item["code"] for item in findings if item not in found})
        shown += [(seed, item["code"], item["statement"]) for item in found]
    return stopped, dict(codes), dict(warned), shown


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--clean", type=int, default=400, help="Clean studies of each type")
    parser.add_argument("--planted", type=int, default=60, help="Studies for each planted fault")
    parser.add_argument("--first", type=int, default=0, help="First seed")
    parser.add_argument("--show", action="store_true", help="Print every false alarm")
    args = parser.parse_args()
    total = 0
    for kind in ("event", "portfolio", "prediction") if args.clean else ():
        stopped, codes, warned, shown = false_alarms(kind, args.clean, args.first)
        total += stopped
        print(f"clean {kind}: {stopped} of {args.clean} stopped ({stopped / args.clean:.1%}, 95% limit {upper(stopped, args.clean):.1%}) blockers {codes} warnings {warned}", flush=True)
        for line in shown if args.show else ():
            print("   ", *line)
    if args.clean:
        print(f"clean, all types: {total} of {3 * args.clean} stopped ({total / 3 / args.clean:.1%}, 95% limit {upper(total, 3 * args.clean):.1%})", flush=True)
    for name in PLANTED if args.planted else ():
        found, warned = 0, 0
        for seed in range(args.first, args.first + args.planted):
            findings, codes = planted(name, seed)
            found += any(item["code"] in codes and item["severity"] == checks.BLOCKER for item in findings)
            warned += not any(item["code"] in codes and item["severity"] == checks.BLOCKER for item in findings) and any(item["code"] in codes for item in findings)
        print(f"planted {name}: blocked {found} of {args.planted} ({found / args.planted:.0%}), only a warning {warned}", flush=True)


if __name__ == "__main__":
    main()
