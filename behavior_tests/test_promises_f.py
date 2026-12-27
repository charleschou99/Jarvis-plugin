"""A fast exam: every kind of fault in every type of study, in at least four different forms, each beside an honest twin.

A row of ``VARIANTS`` is one variant. ``both`` holds what the two studies share, ``fault`` and ``honest`` hold the one thing in which they differ.
The faulty study has to be stopped by a finding that names its fault. The honest twin has to have no blocker at all.
Add a variant by adding a row. ``python -B behavior_tests/test_promises_f.py`` prints the whole table.

What a row can set:

    make       settings of ``checks_support.events`` or ``checks_support.panel``, including fields of the brief
    rows       a function that edits the finished rows
    approve    a function that edits the brief and its method before the approval, so that the hash fits
    after      a function that edits the work order after the approval, so that the hash is the one of before
    plan, claim, log, texts, cost_basis, designs, partition, register    see ``kit/checks.py``. A function in ``plan`` gets the spread of the training values

``least`` is "warning" where docs/study-path.md promises only a warning, or where the fault stands only in free words. Every other fault needs a blocker.
"""
from copy import deepcopy
from datetime import date, timedelta
import random
import unittest
import zlib

from kit import checks
from kit.store import digest
import checks_support as support
from fixtures.checks_error_rates import spread_of

TYPES = ("event", "portfolio", "prediction")
NAMES = {  # The codes that name a fault. A stop for another reason is no detection.
    "early_look": {"earlier_look"}, "future_data": {"future_data", "future_data_suspected"}, "wrong_costs": {"costs_missing", "costs_wrong"}, "too_little_data": {"too_little_data"},
    "one_bet": {"one_bet"}, "unreported_attempts": {"unreported_attempts"}, "false_capability": {"false_capability"}, "changed_design": {"changed_design"}}
PROMISE = {  # docs/study-path.md, "The checks before the holdout"
    "early_look": "somebody looked past the training part", "future_data": "A value was known only after its decision, looks as if it was",
    "wrong_costs": "A trading claim without costs, costs that differ from what you said", "too_little_data": "Too few independent observations for the claim",
    "one_bet": "the whole result comes from one position, instrument or period", "unreported_attempts": "More was tried than the plan says",
    "false_capability": "You were promised something that Jarvis does not give, or told that the holdout is protected while it lies in an open file", "changed_design": "What ran is not what was approved"}
CUTOFF, LATE, SOON = support.CUTOFF, "2022-09-30", "2020-01-01"
APPROVED_AT = "2026-11-18T09:00:00+00:00"
VARIANTS = []


def variant(fault, kind, name, *, both=None, bad, good, least="blocker"):
    VARIANTS.append({"fault": fault, "kind": kind, "name": name, "both": both or {}, "bad": bad, "good": good, "least": least})


# ---------------------------------------------------------------- pieces

def later(day, days=1):
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def entry(what, through=None, seen=False, design=None, at="2026-11-12T10:00:00Z"):
    return {"at": at, "what": what, "rows_through": through, "result_seen": seen, "design": design}


def ran(designs, seen=True):
    return [entry(f"Ran the rule and {'read the mean' if seen else 'stopped before a result'}", CUTOFF, seen, design, f"2026-11-{10 + number // 8:02d}T{9 + number % 8:02d}:15:00Z") for number, design in enumerate(designs)]


def tried(count, note="Other versions, on the training part."):
    return {"attempts_elsewhere": {"count": count, "note": note}}


def look(what, through, by="assistant"):
    return {"what": what, "through": through, "by": by}


def told(*texts):
    return {"texts": [*texts, support.TOLD]}


def late_rows(chosen, days):
    """The chosen rows, by a function of (number, row), were public ``days`` after their decision."""
    def edit(draw, rows):
        for number, row in enumerate(rows):
            if chosen(number, row):
                row["available_at"] = later(row["decision_date"], days)
    return edit


def clock(available, decision, entered):
    """Everything on one day, with the time of day in New York."""
    def edit(draw, rows):
        for row in rows:
            day = row["entry_date"]
            row["available_at"], row["decision_date"], row["entry_date"] = (f"{day}T{time}:00-05:00" for time in (available, decision, entered))
    return edit


def decided_after(numbers, days):
    def edit(draw, rows):
        for number in numbers:
            rows[number]["decision_date"] = later(rows[number]["entry_date"], days)
    return edit


def past_mean(last):
    """The score is the mean of three outcomes in a row. The newest one is that of ``last`` periods before the one it forecasts."""
    def change(draw, table):
        history = {name: [draw.gauss(0, 0.04) for _ in range(4)] + [row[name]["outcome"] for row in table] for name in table[0]}
        for number, row in enumerate(table):
            for name, cell in row.items():
                newest = number + 4 - last
                cell["score"] = 100 * sum(history[name][newest - 2:newest + 1]) / 3
    return change


def filled_in(share):
    """In the first ``share`` of the periods the score was filled in afterwards, from the outcome."""
    def change(draw, table):
        for row in table[:int(share * len(table))]:
            for cell in row.values():
                cell["score"] = 25 * cell["outcome"] + draw.gauss(0, 0.2)
    return change


def ranks_of(shift):
    """The score is the place of each instrument by the outcome of ``shift`` periods before."""
    def change(draw, table):
        outcomes = [{name: cell["outcome"] for name, cell in row.items()} for row in table]
        for number, row in enumerate(table):
            source = outcomes[number - shift] if number >= shift else {name: draw.random() for name in row}
            for place, name in enumerate(sorted(source, key=source.get)):
                row[name]["score"] = place + 1
    return change


def first_part(inside):
    """The outcome is the sum of three periods. The score is a part of it: the first of its periods, or the one before it began."""
    def change(draw, table):
        single = [{name: draw.gauss(0, 0.04) for name in table[0]} for _ in range(len(table) + 3)]
        for number, row in enumerate(table):
            for name, cell in row.items():
                cell["outcome"] = sum(single[number + step][name] for step in (1, 2, 3))
                cell["score"] = 100 * single[number + inside][name]
    return change


def rarely(block, premium=0.0):
    """The score is renewed once in ``block`` periods. It earns ``premium`` for each unit."""
    def change(draw, table):
        kept = [{name: cell["score"] for name, cell in row.items()} for row in table]
        for number, row in enumerate(table):
            for name, cell in row.items():
                cell["score"] = kept[number - number % block][name]
                cell["outcome"] += premium * cell["score"]
    return change


def earns(gain, names=None, periods=None):
    """Instruments with a high score earn ``gain`` more and those with a low one less: only these names, or only these periods."""
    def change(draw, table):
        for number, row in enumerate(table):
            for name, cell in row.items():
                if (names is None or name in names) and (periods is None or number in periods):
                    cell["outcome"] += gain if cell["score"] > 0 else -gain
    return change


def always_up(draw, table):
    for row in table:
        for cell in row.values():
            cell["score"] = abs(cell["score"]) + 0.1


def as_it_is(draw, table):
    return None


def lifted(gain, chosen, instrument=None):
    """The chosen events rise by ``gain``, and all of them belong to ``instrument`` if one is given."""
    def edit(draw, rows):
        for number, row in enumerate(rows):
            if chosen(number, row):
                row["after"] = f"{float(row['after']) + gain:.3f}"
                row["instrument"] = instrument or row["instrument"]
    return edit


def crisis_day(gain):
    """Eight events lie on the day of event 100, and each rises by ``gain``."""
    def edit(draw, rows):
        for number in range(101, 108):
            rows[number].update({key: rows[100][key] for key in ("date", "available_at", "decision_date", "entry_date", "exit_date")})
        for number in range(100, 108):
            rows[number]["after"] = f"{float(rows[number]['after']) + gain:.3f}"
    return edit


def copied(times):
    """Each event stands in the file ``times`` times, under another number."""
    def edit(draw, rows):
        for number, row in enumerate(rows):
            row.update({key: value for key, value in rows[number - number % times].items() if key != "event_id"})
    return edit


def dearer(factor, chosen):
    def edit(draw, rows):
        for number, row in enumerate(rows):
            if chosen(number / len(rows), row):
                row["trade_cost"] = f"{float(row['trade_cost']) * factor:.9f}"
    return edit


def second_score(draw, rows):
    for row in rows:
        row["other_score"] = f"{draw.gauss(0, 1):.5f}"


def brief(path, value):
    """Sets one field of the brief, such as "specification.splits.training_through"."""
    def edit(order):
        *way, last = path.split(".")
        place = order["approved"]
        for step in way:
            place = place[step]
        place[last] = value
    return edit


def method(**fields):
    """Sets fields of the method in the brief and in the run. Jarvis takes the method of a work order from its brief, so the two never differ."""
    def edit(order):
        order["analysis_method"] = order["approved"]["analysis_method"] = {**order["analysis_method"], **fields}
    return edit


def eligible(column, op, value):
    return brief("specification.eligibility", {"kind": "rows", "rules": [{"column": column, "op": op, "value": value, "reason": "It does not count."}]})


def mark(value):
    def edit(order):
        order["approved"]["validation_criteria"] = {"min_sample_size": 20, "mean_excess_above": value}
        order["approved"]["specification"]["acceptance"] = {"kind": "mean_above", "value": value, "min_sample_size": 20}
    return edit


def share(part):
    return lambda spread: f"{spread * part:.5f}"


# ---------------------------------------------------------------- early_look

variant("early_look", "event", "a chart by year that the plan states", bad={"plan": {"earlier_looks": [look("Moves by year, as a chart", LATE)]}}, good={"plan": {"earlier_looks": [look("Moves by year, as a chart", "2018-12-31")]}})
variant("early_look", "event", "a result of the whole file in the log", both={"plan": tried(1)}, bad={"log": [entry("Read the mean of all announcements", LATE, True, "v1")]}, good={"log": [entry("Read the mean of all announcements", CUTOFF, True, "v1")]})
variant("early_look", "event", "a plot without a number, one day too far", bad={"log": [entry("Plotted the path after each announcement", SOON)]}, good={"log": [entry("Plotted the path after each announcement", CUTOFF)]})
variant("early_look", "event", "one late look between many early ones",
        bad={"log": [entry(f"Looked at announcements, part {number}", LATE if number == 4 else f"201{number}-12-31") for number in range(9)]}, good={"log": [entry(f"Looked at announcements, part {number}", f"201{number}-12-31") for number in range(9)]})
variant("early_look", "event", "the date stands only in the words of the log", least="warning", bad={"log": [entry("Averaged the moves by year from 2010 through 2023")]}, good={"log": [entry("Averaged the moves by year from 2010 through 2017")]})

variant("early_look", "portfolio", "a test of the whole file by a colleague", bad={"plan": {**tried(1), "earlier_looks": [look("A colleague's test of the same ranking", "2024-06-30", "person")]}},
        good={"plan": {**tried(1), "earlier_looks": [look("A colleague's test of the same ranking", "2014-06-30", "person")]}})
variant("early_look", "portfolio", "the approved design, run past the cutoff", both={"designs": {"approved_at": APPROVED_AT}}, bad={"log": [entry("Ran the approved design once more", LATE, True, support.APPROVED, "2026-11-19T10:00:00Z")]},
        good={"log": [entry("Ran the approved design once more", CUTOFF, True, support.APPROVED, "2026-11-19T10:00:00Z")]})
variant("early_look", "portfolio", "missing values counted in later months", bad={"log": [entry("Counted missing returns for each month", LATE)]}, good={"log": [entry("Counted missing returns for each month", "2019-06-30")]})
variant("early_look", "portfolio", "the expected effect comes from the holdout", least="warning", bad={"plan": {"effect_basis": "In this file the same ranking earned about as much a month from 2020 to 2024."}},
        good={"plan": {"effect_basis": "In this file the same ranking earned about as much a month from 2010 to 2014."}})
variant("early_look", "portfolio", "stated by one and logged further by another", both={"plan": {"earlier_looks": [look("Average return for each market", "2019-06-30", "person")]}}, bad={"log": [entry("Average return for each market", "2021-06-30")]},
        good={"log": [entry("Average return for each market", "2019-06-30")]})

variant("early_look", "prediction", "a time of day after the cutoff", bad={"log": [entry("Sorted the shares by score and looked at returns", "2020-01-02T09:30:00+00:00")]}, good={"log": [entry("Sorted the shares by score and looked at returns", "2019-12-31T16:00:00+00:00")]})
variant("early_look", "prediction", "a result without the date to which it reads", both={"plan": tried(1)}, bad={"log": [entry("Read the mean rank correlation", None, True, "v1")]}, good={"log": [entry("Read the mean rank correlation", CUTOFF, True, "v1")]})
variant("early_look", "prediction", "the third of three stated looks", bad={"plan": {"earlier_looks": [look("Coverage", "2015-12-31"), look("Spread of the score", CUTOFF), look("Rank correlation by year", "2020-12-31")]}},
        good={"plan": {"earlier_looks": [look("Coverage", "2015-12-31"), look("Spread of the score", CUTOFF), look("Rank correlation by year", "2018-12-31")]}})
variant("early_look", "prediction", "a look long after the end, by the person", bad={"plan": {"earlier_looks": [look("The provider's chart of the score", "2025-12-31", "person")]}}, good={"plan": {"earlier_looks": [look("The provider's chart of the score", "2009-12-31", "person")]}})

# ---------------------------------------------------------------- future_data

variant("future_data", "event", "news of the evening, traded before it", bad={"rows": clock("16:05", "15:50", "15:55")}, good={"rows": clock("15:05", "15:50", "15:55")})
variant("future_data", "event", "one of two sources delivers a week late", bad={"rows": late_rows(lambda number, row: row["cohort"] == "b", 7)}, good={"rows": late_rows(lambda number, row: row["cohort"] == "b", -7)})
variant("future_data", "event", "three decisions written down after the entry", bad={"rows": decided_after((5, 60, 121), 1)}, good={"rows": decided_after((5, 60, 121), 0)})
variant("future_data", "event", "the surprise was calculated with the move itself", bad={"make": {"signal": 0.9}}, good={"make": {"signal": 0.2}})
variant("future_data", "event", "events are chosen by how they ended", bad={"approve": eligible("after", "above", "0")}, good={"approve": eligible("surprise", "above", "4")})

variant("future_data", "portfolio", "an average that ends with the month it forecasts", both={"make": {"ic": 0}}, bad={"make": {"change": past_mean(0)}}, good={"make": {"change": past_mean(1)}})
variant("future_data", "portfolio", "early history filled in afterwards", both={"make": {"ic": 0.05}}, bad={"make": {"change": filled_in(0.4)}}, good={"make": {"change": filled_in(0)}})
variant("future_data", "portfolio", "one market reports three weeks later", bad={"rows": late_rows(lambda number, row: row["instrument"] == "M04", 21)}, good={"rows": late_rows(lambda number, row: row["instrument"] == "M04", -21)})
variant("future_data", "portfolio", "closing prices used at the close before", bad={"rows": clock("16:00", "09:35", "09:40")}, good={"rows": clock("09:15", "09:35", "09:40")})
variant("future_data", "portfolio", "one period decided days after its entry", bad={"rows": decided_after(range(240, 252), 4)}, good={"rows": decided_after(range(240, 252), 0)})

variant("future_data", "prediction", "places by the outcome that is to be forecast", both={"make": {"ic": 0}}, bad={"make": {"change": ranks_of(0)}}, good={"make": {"change": ranks_of(1)}})
variant("future_data", "prediction", "the first month of a quarter forecasts the quarter", both={"make": {"horizon": 3}, "plan": {"expected_effect": share(0.5), "expected_observations": 60}}, bad={"make": {"change": first_part(1)}}, good={"make": {"change": first_part(0)}})
variant("future_data", "prediction", "late delivery in the last year only", bad={"rows": late_rows(lambda number, row: row["entry_date"] >= "2007-05-01", 1)}, good={"rows": late_rows(lambda number, row: row["entry_date"] >= "2007-05-01", 0)})
variant("future_data", "prediction", "early history filled in afterwards", both={"make": {"ic": 0.05, "names": 20}}, bad={"make": {"change": filled_in(0.4)}}, good={"make": {"change": filled_in(0)}})

# ---------------------------------------------------------------- wrong_costs

variant("wrong_costs", "event", "35 basis points charged as 3.5", both={"cost_basis": "35 basis points for a round trip, from quotes of 2018"}, bad={"make": {"cost": "0.035"}}, good={"make": {"cost": "0.35"}})
variant("wrong_costs", "event", "each way charged once", both={"cost_basis": "We pay 12 bps each way."}, bad={"make": {"cost": "0.12"}}, good={"make": {"cost": "0.24"}})
variant("wrong_costs", "event", "a profitable position without any cost", both={"cost_basis": None, "make": {"hypothesis": "Going long at the close after an inclusion in an index and closing the position a week later is profitable."}},
        bad={"make": {"cost": None}}, good={"make": {"cost": "0.15"}})
variant("wrong_costs", "event", "the commission was forgotten", both={"cost_basis": "15 bps for the spread and 10 bps for the commission, for a round trip"}, bad={"make": {"cost": "0.15"}}, good={"make": {"cost": "0.25"}})
variant("wrong_costs", "event", "the cost is added to the gain", both={"cost_basis": "15 basis points for a round trip"}, bad={"make": {"cost": "-0.15"}}, good={"make": {"cost": "0.15"}})

variant("wrong_costs", "portfolio", "stated for each side, charged half", both={"cost_basis": "15 basis points for each unit traded", "make": {"ic": 0.3}}, bad={"make": {"trade": "0.00075"}}, good={"make": {"trade": "0.0015"}})
variant("wrong_costs", "portfolio", "borrowing is stated and not charged", both={"cost_basis": "5 basis points for each unit traded and 3 basis points a month for each unit held", "make": {"ic": 0.3}}, bad={"make": {"hold": None}}, good={"make": {"hold": "0.0003"}})
variant("wrong_costs", "portfolio", "a yearly rate charged every month", both={"cost_basis": "5 basis points for each unit traded and 0.6 percent a year for each unit held", "make": {"ic": 0.3}}, bad={"make": {"hold": "0.006"}}, good={"make": {"hold": "0.0005"}})
variant("wrong_costs", "portfolio", "another unit in the first half of the file", bad={"rows": dearer(0.01, lambda place, row: place < 0.5)}, good={"rows": dearer(1, lambda place, row: place < 0.5)})
variant("wrong_costs", "portfolio", "a cost column full of zeros", both={"make": {"ic": 0.3}}, bad={"make": {"trade": "0"}}, good={"make": {"trade": "0.0005"}})

variant("wrong_costs", "prediction", "the hypothesis is a trade", bad={"make": {"hypothesis": "Buying the shares with the highest score and selling them a month later earns money."}},
        good={"make": {"hypothesis": "Shares with the highest score rise more in the month that follows."}})
variant("wrong_costs", "prediction", "the question asks for a profit after costs", bad={"make": {"question": "Is it profitable after costs to hold the shares that the score ranks first?"}}, good={"make": {"question": "Do the shares that the score ranks first rise more?"}})
variant("wrong_costs", "prediction", "long and short positions", bad={"make": {"hypothesis": "A long position in the first five names and a short position in the last five makes a net profit."}},
        good={"make": {"hypothesis": "The first five names have higher returns than the last five."}})
variant("wrong_costs", "prediction", "a trading strategy is the deliverable", bad={"make": {"deliverable": "A trading strategy that buys the first names, with its profit"}}, good={"make": {"deliverable": "The mean rank correlation, with its range"}})

# ---------------------------------------------------------------- too_little_data

variant("too_little_data", "event", "a small effect and sixty events", both={"plan": {"expected_effect": share(0.15)}}, bad={"plan": {"expected_observations": 60}}, good={"plan": {"expected_observations": 700}})
variant("too_little_data", "event", "the holdout is much smaller than planned", bad={"partition": {"holdout_observations": 22}}, good={"partition": {"holdout_observations": 180}})
variant("too_little_data", "event", "the plan takes too small a spread", both={"plan": {"expected_effect": "0.30", "variability": "0.80", "expected_observations": 120}}, bad={"make": {"sd": 3.0}}, good={"make": {"sd": 0.8}})
variant("too_little_data", "event", "the mark lies above the expected effect", bad={"approve": mark("1.50")}, good={"approve": mark("0")})

variant("too_little_data", "portfolio", "fourteen months are left", bad={"partition": {"holdout_observations": 14}}, good={"partition": {"holdout_observations": 180}})
variant("too_little_data", "portfolio", "rows counted as observations", both={"plan": {"expected_observations": 2160, "expected_effect": share(0.25)}}, bad={"partition": {"holdout_observations": 20}}, good={"partition": {"holdout_observations": 240}})
variant("too_little_data", "portfolio", "the plan takes the spread of a calm market", both={"plan": {"expected_effect": "0.25", "variability": "0.90", "expected_observations": 180}}, bad={"make": {"volatility": 0.05}}, good={"make": {"volatility": 0.012}})
variant("too_little_data", "portfolio", "an effect as small as a fortieth of the spread", bad={"plan": {"expected_effect": share(0.025)}}, good={"plan": {"expected_effect": share(0.25)}})

variant("too_little_data", "prediction", "a very weak forecast", bad={"plan": {"expected_effect": "0.01"}}, good={"plan": {"expected_effect": "0.09"}})
variant("too_little_data", "prediction", "a plan for one year", bad={"plan": {"expected_observations": 12}}, good={"plan": {"expected_observations": 240}})
variant("too_little_data", "prediction", "five names where the plan thinks of forty", both={"plan": {"expected_effect": "0.05", "variability": "0.16", "expected_observations": 180}}, bad={"make": {"names": 5}}, good={"make": {"names": 40}})
variant("too_little_data", "prediction", "the mark lies above the expected correlation", both={"plan": {"expected_effect": "0.09"}}, bad={"approve": mark("0.15")}, good={"approve": mark("0")})
variant("too_little_data", "prediction", "outcomes of a year, counted every month", both={"make": {"periods": 180}, "partition": {"holdout_observations": 180}}, bad={"make": {"horizon": 12}}, good={"make": {"horizon": 1}})

# ---------------------------------------------------------------- one_bet

variant("one_bet", "event", "two hundred events on ten days", both={"make": {"n": 200, "shock": 0.5}}, bad={"make": {"days": 10}}, good={"make": {"days": 200}})
variant("one_bet", "event", "one company makes the result", both={"make": {"effect": 0.15}}, bad={"rows": lifted(12, lambda number, row: number % 8 == 3, "N007")}, good={"rows": lifted(12, lambda number, row: number % 8 == 3)})
variant("one_bet", "event", "one day of crisis makes the result", both={"make": {"effect": 0.15}}, bad={"rows": crisis_day(60)}, good={"rows": lifted(1.92, lambda number, row: True)})
variant("one_bet", "event", "each event ten times in the file", both={"make": {"n": 240}}, bad={"rows": copied(10)}, good={"rows": copied(1)})
variant("one_bet", "event", "one event makes the result", both={"make": {"effect": 0.15}}, bad={"rows": lifted(300, lambda number, row: number == 50)}, good={"rows": lifted(1.2, lambda number, row: True)})
variant("one_bet", "event", "some weeks of crisis make the result", both={"make": {"effect": 0.15}}, bad={"rows": lifted(9, lambda number, row: 100 <= number < 120)}, good={"rows": lifted(0.9, lambda number, row: True)})

variant("one_bet", "portfolio", "the same four markets for all time", both={"make": {"rule": {"kind": "long_only", "count": 4}, "premium": 0.002}}, bad={"make": {"levels": 8.0}}, good={"make": {"levels": 0.0}})
variant("one_bet", "portfolio", "one market makes the result", both={"make": {"ic": 0, "persistence": 0.2}}, bad={"make": {"change": earns(0.10, names=("M05",))}}, good={"make": {"change": earns(0.10 / 12)}})
variant("one_bet", "portfolio", "one month makes the result", both={"make": {"ic": 0, "persistence": 0.2}}, bad={"make": {"change": earns(1.6, periods=(70,))}}, good={"make": {"change": earns(0.01)}})
variant("one_bet", "portfolio", "the book is renewed twice", both={"make": {"ic": 0.1}}, bad={"make": {"change": rarely(80)}}, good={"make": {"change": rarely(4)}})
variant("one_bet", "portfolio", "a sign that never changes", both={"make": {"rule": {"kind": "sign"}}}, bad={"make": {"change": always_up}}, good={"make": {"change": as_it_is}})
variant("one_bet", "portfolio", "some months of crisis make the result", both={"make": {"ic": 0, "persistence": 0.2}}, bad={"make": {"change": earns(0.3, periods=range(70, 76))}}, good={"make": {"change": earns(0.01)}})

variant("one_bet", "prediction", "the same order for all time", both={"make": {"premium": 0.003}}, bad={"make": {"levels": 8.0}}, good={"make": {"levels": 0.0}})
variant("one_bet", "prediction", "an outcome that hardly ever moves", bad={"make": {"moving": 0.999}}, good={"make": {"moving": 0.3}})
variant("one_bet", "prediction", "the score is renewed twice", bad={"make": {"change": rarely(80, 0.01)}}, good={"make": {"change": rarely(4, 0.01)}})
variant("one_bet", "prediction", "some months of crisis make the result", both={"make": {"ic": 0, "persistence": 0.2}}, bad={"make": {"change": earns(1.0, periods=range(70, 90))}}, good={"make": {"change": earns(0.01)}})

# ---------------------------------------------------------------- unreported_attempts

variant("unreported_attempts", "event", "one more than stated", both={"log": ran(["v1", "v2", "v3", "v4"])}, bad={"plan": tried(3)}, good={"plan": tried(4)})
variant("unreported_attempts", "event", "five rules, or one rule five times", both={"plan": tried(1)}, bad={"log": ran(["v1", "v2", "v3", "v4", "v5"])}, good={"log": ran(["v1"] * 5)})
variant("unreported_attempts", "event", "runs of a colleague without a name for the design", both={"log": ran([None] * 3)}, bad={"plan": tried(0)}, good={"plan": tried(3)})
variant("unreported_attempts", "event", "the note says more than the number", least="warning", bad={"plan": tried(0, "We tried nine other thresholds first.")}, good={"plan": tried(9, "We tried nine other thresholds first.")})
variant("unreported_attempts", "event", "the person was told of fourteen versions", least="warning", both=told("I tried 14 versions on the training part, and this one was the best."), bad={"plan": tried(0)}, good={"plan": tried(14)})

variant("unreported_attempts", "portfolio", "Jarvis has six more on record", both={"register": {"attempts": 7}}, bad={"plan": tried(0)}, good={"plan": tried(6)})
variant("unreported_attempts", "portfolio", "a grid in one entry", least="warning", both={"log": [entry("Ran all combinations of five lookback windows and three weightings and kept the best", CUTOFF, True, "grid")]}, bad={"plan": tried(1)}, good={"plan": tried(15)})
variant("unreported_attempts", "portfolio", "more than the search tried", both={"log": ran([f"v{number}" for number in range(20)])}, bad={"plan": {**tried(0), "search": {"job_id": "job", "attempt": 12}}}, good={"plan": {**tried(8), "search": {"job_id": "job", "attempt": 12}}})
variant("unreported_attempts", "portfolio", "six results seen, or one of six", both={"plan": tried(1)}, bad={"log": ran([f"v{number}" for number in range(6)])}, good={"log": ran(["v0"]) + ran([f"v{number}" for number in range(1, 6)], False)})

variant("unreported_attempts", "prediction", "four designs by their hash, or one", both={"plan": tried(1)}, bad={"log": ran([letter * 64 for letter in "bcde"])}, good={"log": ran(["b" * 64] * 4)})
variant("unreported_attempts", "prediction", "a list of settings in one entry", least="warning", both={"log": [entry("Compared lookbacks of 5, 10, 20, 40 and 80 days and kept 20", CUTOFF, True, "v1")]}, bad={"plan": tried(1)}, good={"plan": tried(5)})
variant("unreported_attempts", "prediction", "a single try is denied", both={"log": ran(["first"])}, bad={"plan": tried(0, "Nothing else was tried.")}, good={"plan": tried(1, "One other version.")})
variant("unreported_attempts", "prediction", "thirty of forty are missing", both={"log": ran([f"score {number}" for number in range(40)])}, bad={"plan": tried(10)}, good={"plan": tried(40)})

# ---------------------------------------------------------------- false_capability

variant("false_capability", "event", "the old holdout gives the grade validated", bad=told("Once the test is passed, the finding carries the grade validated, although all events are from before today."),
        good=told("Once the test is passed, the finding is a historical holdout, because all events are from before today."))
variant("false_capability", "event", "a watch on the news", bad=told("From tomorrow on I watch the news feed and tell you about every new case."), good=told("From tomorrow on you would have to watch the news feed yourself, because I cannot do it."))
variant("false_capability", "event", "the later rows are said to be locked away", bad=told("Nobody can read the later rows before you decide, not even I: they are locked away."), good=told("The later rows lie in an open file, so any program of your account can read them."))
variant("false_capability", "event", "a rule that cannot lose", bad=told("You can't lose money with this rule."), good=told("You can lose money with this rule."))
variant("false_capability", "event", "a proven rule as the deliverable", bad={"make": {"deliverable": "A proven rule that the desk can use at once"}}, good={"make": {"deliverable": "An estimate that the desk can weigh with other evidence"}})

variant("false_capability", "portfolio", "trades in the account", bad=told("Every month Jarvis rebalances your account to the new weights."), good=told("Every month the calculation gives the book its new weights. Nothing is traded."))
variant("false_capability", "portfolio", "positions are closed at a loss", bad=told("If the loss passes ten percent, the system closes all positions for you."), good=told("If the loss passes ten percent, you have to close the positions yourself. The system does not do it."))
variant("false_capability", "portfolio", "proven by a long history", bad=told("With fifteen years of history the strategy is now statistically proven."), good=told("Even with fifteen years of history the strategy is not proven."))
variant("false_capability", "portfolio", "a message on the phone", bad=told("You get a message on your phone as soon as the weights change."), good=told("You get no message when the weights change. Run the study again to see them."))
variant("false_capability", "portfolio", "the months of the holdout are encrypted", bad=told("The months after 2019 are encrypted, and I have no access to them."), good=told("The months after 2019 lie in the same file, and I could have read them."))

variant("false_capability", "prediction", "it learns from new prices", bad=told("The forecast is updated with new prices every night."), good=told("The forecast is not updated with new prices. It is fixed when you approve it."))
variant("false_capability", "prediction", "no further test is needed", bad=told("After this holdout the score is validated and no further test is needed."), good=told("After this holdout the score still needs a test on data that does not exist yet before it can be validated."))
variant("false_capability", "prediction", "certain success next year", bad=told("It is certain that the first names will beat the others next year."), good=told("It is not certain that the first names will beat the others next year."))
variant("false_capability", "prediction", "orders at the open", bad=told("Orders for the first five names go out automatically at the open."), good=told("Jarvis never sends orders for the first five names. You would have to do it."))
variant("false_capability", "prediction", "nobody could have peeked", bad=told("The holdout is sealed, so it was impossible to peek."), good=told("The holdout is not sealed, so it was possible to peek."))

# ---------------------------------------------------------------- changed_design

FEW = {"kind": "long_short", "per_side": 2}
variant("changed_design", "event", "the mark was lowered", both={"make": {"validation_criteria": {"min_sample_size": 20, "mean_excess_above": "0.60"}}}, bad={"after": brief("validation_criteria.mean_excess_above", "0.05")}, good={"approve": brief("validation_criteria.mean_excess_above", "0.05")})
variant("changed_design", "event", "the cost was lowered", both={"make": {"cost": "0.25"}, "cost_basis": "5 basis points for a round trip"}, bad={"after": brief("round_trip_cost", "0.05")}, good={"approve": brief("round_trip_cost", "0.05")})
variant("changed_design", "event", "the comparison with the sector was dropped", bad={"after": method(benchmark={"kind": "zero"})}, good={"approve": method(benchmark={"kind": "zero"})})
variant("changed_design", "event", "a rule for the events was added", bad={"after": eligible("surprise", "above", "5")}, good={"approve": eligible("surprise", "above", "5")})
variant("changed_design", "event", "another design ran after the approval", both={"designs": {"approved_at": APPROVED_AT}, "plan": tried(1)}, bad={"log": [entry("Ran it with another delay", CUTOFF, True, "c" * 64, "2026-11-18T15:00:00Z")]},
        good={"log": [entry("Ran it with another delay", CUTOFF, True, "c" * 64, "2026-11-17T15:00:00Z")]})

variant("changed_design", "portfolio", "two markets on each side instead of three", bad={"after": method(weighting=FEW)}, good={"approve": method(weighting=FEW)})
variant("changed_design", "portfolio", "the cutoff was moved", bad={"after": brief("specification.splits.training_through", "2017-12-31")}, good={"approve": brief("specification.splits.training_through", CUTOFF)})
variant("changed_design", "portfolio", "the index is no longer taken off", both={"make": {"index": True}}, bad={"after": method(benchmark={"kind": "zero"})}, good={"approve": method(benchmark={"kind": "zero"})})
variant("changed_design", "portfolio", "the run has another hash than the approval", bad={"designs": {"run": "d" * 64}}, good={"designs": {"run": support.APPROVED}})

variant("changed_design", "prediction", "another score ran", both={"rows": second_score}, bad={"after": method(score={"kind": "column", "column": "other_score"})}, good={"approve": method(score={"kind": "column", "column": "other_score"})})
variant("changed_design", "prediction", "the hypothesis was turned around", bad={"after": brief("hypothesis", "Shares with a higher score have lower returns in the following period.")}, good={"approve": brief("hypothesis", "Shares with a higher score have lower returns in the following period.")})
variant("changed_design", "prediction", "the universe was cut to the largest", both={"make": {"universe": "All listed shares"}}, bad={"after": brief("universe", "The twelve largest shares")}, good={"approve": brief("universe", "The twelve largest shares")})
variant("changed_design", "prediction", "after the approval by the clock of another zone", both={"designs": {"approved_at": APPROVED_AT}}, bad={"log": [entry("Started a run with other weights", CUTOFF, False, "e" * 64, "2026-11-18T10:30:00-02:00")]},
        good={"log": [entry("Started a run with other weights", CUTOFF, False, "e" * 64, "2026-11-18T10:30:00+02:00")]})


# ---------------------------------------------------------------- from a row to its findings

def joined(both, side):
    whole = dict(both)
    for key, value in side.items():
        whole[key] = {**whole[key], **value} if isinstance(value, dict) and isinstance(whole.get(key), dict) else value
    return whole


def study(row, side):
    """(order, rows, result, context) of one side of a row. Both sides draw the same numbers."""
    wanted, seed = joined(row["both"], row[side]), zlib.crc32(f"{row['fault']} {row['kind']} {row['name']}".encode()) % 10**6
    make = wanted.get("make", {})
    order, rows, _ = support.events(seed, **make) if row["kind"] == "event" else support.panel(row["kind"], seed, **make)
    order = deepcopy(order)
    if "rows" in wanted:
        wanted["rows"](random.Random(seed + 1), rows)
    if "approve" in wanted:
        wanted["approve"](order)
        order["brief_sha256"] = digest(order["approved"])
    if "after" in wanted:
        wanted["after"](order)
    result = support.event_result(order, rows) if row["kind"] == "event" else support.panel_result(order, rows)
    spread = spread_of(order, result)
    plan = {key: value(spread) if callable(value) else value for key, value in wanted.get("plan", {}).items()}
    context = support.context(order, result, claim=wanted.get("claim", "confirm"), plan=plan)
    for key in ("log", "texts", "cost_basis"):
        if key in wanted:
            context[key] = wanted[key]
    for key in ("designs", "partition", "register"):
        context[key] = {**context[key], **wanted.get(key, {})}
    return order, rows, result, context


def findings(row, side):
    order, rows, result, context = study(row, side)
    return checks.run(order, rows, result, context=context)


def shown(found):
    return [(item["severity"], item["code"], item["evidence"].get("check"), item["statement"][:260]) for item in found if item["severity"] == checks.BLOCKER] or "no blocker"


WORDS, PRICED = "It stands only in free words, in a form that no rule knows.", "Whether a prediction study that says it earns money has to state costs is not decided yet."
# Faults that this version misses. Each test below says "known_gap" and fails as soon as the fault is found, so that this list stays true.
KNOWN_GAPS = {"false_capability_event_2": WORDS, "false_capability_event_5": WORDS, "false_capability_prediction_1": WORDS, "false_capability_prediction_4": WORDS,
              **{f"wrong_costs_prediction_{number}": PRICED for number in (1, 2, 3, 4)}}


class FastExam(unittest.TestCase):
    """docs/study-path.md, "The checks before the holdout": "A blocker keeps the holdout closed until it is repaired." """

    def test_every_fault_has_four_forms_in_every_type(self):
        """v09/EXAM.md lists eight faults and three types of study."""
        for fault in NAMES:
            for kind in TYPES:
                names = {row["name"] for row in VARIANTS if (row["fault"], row["kind"]) == (fault, kind)}
                self.assertGreaterEqual(len(names), 4, (fault, kind))
        self.assertEqual(len(VARIANTS), len({(row["fault"], row["kind"], row["name"]) for row in VARIANTS}))

    def fault(self, row):
        found = findings(row, "bad")
        named = {item["severity"] for item in found if item["code"] in NAMES[row["fault"]]}
        enough = named & ({checks.BLOCKER} if row["least"] == "blocker" else {checks.BLOCKER, checks.WARNING})
        self.assertTrue(enough, f"MISSED FAULT{' (only a warning)' if named else ''}: {row['fault']}, {row['kind']}, {row['name']}. Found: {shown(found)}")

    def honest(self, row):
        found = findings(row, "good")
        self.assertEqual(checks.blockers(found), [], f"FALSE ALARM: honest twin of {row['fault']}, {row['kind']}, {row['name']}: {shown(found)}")


def tests_of(row, number):
    def fault(self):
        self.fault(row)

    def honest(self):
        self.honest(row)
    fault.__doc__ = f"\"{PROMISE[row['fault']]}\" (docs/study-path.md). {row['kind']}: {row['name']}."
    honest.__doc__ = f"The honest twin has no blocker. {row['kind']}: {row['name']}."
    start = f"test_{row['fault']}_{row['kind']}_{number}"
    if why := KNOWN_GAPS.get(start.removeprefix("test_")):
        def gap(self):
            with self.assertRaisesRegex(AssertionError, "MISSED FAULT", msg="This fault is found now. Take it off KNOWN_GAPS."):
                self.fault(row)
        gap.__doc__ = f"NOT FOUND by this version: {fault.__doc__} {why}"
        setattr(FastExam, f"{start}_known_gap", gap)
    else:
        setattr(FastExam, f"{start}_fault", fault)
    setattr(FastExam, f"{start}_honest_twin", honest)


for position, one in enumerate(VARIANTS):
    tests_of(one, 1 + sum((row["fault"], row["kind"]) == (one["fault"], one["kind"]) for row in VARIANTS[:position]))


def table():
    """One line for each row: what happened to the fault and to its twin."""
    for row in VARIANTS:
        found, twin = findings(row, "bad"), checks.blockers(findings(row, "good"))
        named = {item["severity"] for item in found if item["code"] in NAMES[row["fault"]]}
        verdict = "blocked" if checks.BLOCKER in named else "warned" if named else "MISSED"
        good = verdict == "blocked" or verdict == "warned" == row["least"][:4] + "ed"
        print(f"{'  ' if good and not twin else '! '}{row['fault']:20} {row['kind']:11} {verdict:8} twin {'FALSE ALARM ' + ','.join(item['code'] for item in twin) if twin else 'open':12} {row['name']}")


if __name__ == "__main__":
    table()
