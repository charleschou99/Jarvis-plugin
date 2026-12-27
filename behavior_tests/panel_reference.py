"""An independent reference calculator for panels. It reads a blind packet and imports nothing from Jarvis.

It was written from the packet's instructions, the clause names and the definitions in DESIGN, not from kit/ or recipes/. It works
in cash flows: every instrument is a list of holdings over time, and costs are found by walking along that list.

Run it as a separate program: python panel_reference.py PACKET.json ANSWER.json
"""
from fractions import Fraction
from math import sqrt
import json
import sys


def _text(value):
    """A Fraction as decimal text, rounded half to even at 40 decimals."""
    scaled = round(value * 10 ** 40)
    whole, part = divmod(abs(scaled), 10 ** 40)
    return ("-" if scaled < 0 else "") + f"{whole}.{part:040d}"


def _root(value):
    """A square root as a Fraction with 45 correct decimals."""
    size, low, high = 10 ** 90, 0, 1
    wanted = value.numerator * size // value.denominator
    while high * high <= wanted:
        high *= 2
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (middle, high) if middle * middle <= wanted else (low, middle)
    return Fraction(low, 10 ** 45)


def _met(rule, cells):
    left, op = cells[rule["column"]].strip(), rule["op"]
    if op in ("is_blank", "is_present"):
        return (left == "") == (op == "is_blank")
    return {"equals": left == rule["value"], "not_equals": left != rule["value"]}[op]


def _left_out_by(spec, cells):
    if spec["eligibility"]["kind"] == "rows" and not all(_met(rule, cells) for rule in spec["eligibility"]["rules"]):
        return "eligibility"
    if spec["exclusions"]["kind"] == "rows" and any(_met(rule, cells) for rule in spec["exclusions"]["rules"]):
        return "exclusions"
    return None


def _holdings(rule, cards):
    """{instrument: weight} from the cards of one period, each (score, name)."""
    cards = sorted(cards, key=lambda card: card[1])
    cards.sort(key=lambda card: card[0], reverse=True)  # Stable, so equal scores stay in the order of the names.
    names = [name for _, name in cards]
    if rule["kind"] == "sign":
        return {name: Fraction((score > 0) - (score < 0), len(cards)) for score, name in cards}
    size = rule["per_side"] if rule["kind"] == "long_short" else rule["count"]
    book = {name: Fraction(1, size) for name in names[:size]}
    if rule["kind"] == "long_short":
        book.update({name: Fraction(-1, size) for name in names[::-1][:size]})
    return book


def _portfolio(spec, periods, scores):
    number = lambda cells, column: Fraction(cells[column].strip())
    costs, amounts = spec["costs"], []
    books = [_holdings(spec["weights"], [(score, name) for name, score in one.items()]) for one in scores]
    for index, (_, cards) in enumerate(periods):
        gain = sum(weight * number(cards[name], spec["outcome"]["column"]) for name, weight in books[index].items())
        if "hold" in costs:
            gain -= sum(abs(weight) * number(cards[name], costs["hold"]) for name, weight in books[index].items())
        if spec["comparator"]["kind"] == "column":
            gain -= number(next(iter(cards.values())), spec["comparator"]["column"])
        amounts.append(gain)
    if "trade" in costs:
        leaving = costs.get("last_exit", costs["trade"])
        # The day on which each period is entered. One that comes later than the end before it finds the drawer empty.
        entered = [min(cells[spec["entry_exit"]["entry"]].strip()[:10] for cells in cards.values()) for _, cards in periods]
        emptied = {index for index in range(1, len(periods)) if entered[index] > periods[index - 1][0]} if costs.get("between") != "held" else set()
        for name in {name for book in books for name in book}:
            path = [Fraction(0), *(book.get(name, Fraction(0)) for book in books), Fraction(0)]
            for step in range(1, len(path)):
                if step - 1 in emptied:
                    amounts[step - 2] -= abs(path[step - 1]) * (number(periods[step - 2][1][name], leaving) if path[step - 1] else 0)
                    amounts[step - 1] -= abs(path[step]) * (number(periods[step - 1][1][name], costs["trade"]) if path[step] else 0)
                    continue
                traded = abs(path[step] - path[step - 1])
                if traded and step == len(path) - 1:
                    amounts[-1] -= traded * number(periods[-1][1][name], leaving)
                elif traded and name in periods[step - 1][1]:
                    amounts[step - 1] -= traded * number(periods[step - 1][1][name], costs["trade"])
                elif traded:
                    amounts[step - 1] -= traded * number(periods[step - 2][1][name], leaving)
    return [100 * amount for amount in amounts], books


def _ranks(values):
    return [Fraction(sum(other < one for other in values) + sum(other <= one for other in values) + 1, 2) for one in values]


def _prediction(spec, periods, scores):
    amounts = []
    for (_, cards), one in zip(periods, scores):
        x = _ranks(list(one.values()))
        y = _ranks([Fraction(cards[name][spec["outcome"]["column"]].strip()) for name in one])
        middle = Fraction(len(x) + 1, 2)
        joint = sum((a - middle) * (b - middle) for a, b in zip(x, y))
        amounts.append(joint / _root(sum((a - middle) ** 2 for a in x) * sum((b - middle) ** 2 for b in y)))
    return amounts, None


def calculate(spec, rows, formula=None):
    """(dates, amounts, books, the left out rows). ``formula`` gives {(date, name): score} for a formula, worked out by the caller."""
    who, when = spec["identity"]["instrument"], spec["identity"]["period"]
    left_out, table = [], {}
    for position, cells in enumerate(rows, 1):
        if clause := _left_out_by(spec, cells):
            left_out.append({"row": position, "clause": clause})
        else:
            table.setdefault(cells[when].strip(), {})[cells[who].strip()] = cells
    scores = [{name: Fraction(cells[spec["score"]["column"]].strip()) for name, cells in table[day].items() if cells[spec["score"]["column"]].strip()}
              if formula is None else {name: formula[day, name] for name in table[day] if formula.get((day, name)) is not None} for day in sorted(table)]
    periods = [(day, table[day]) for day in sorted(table)]
    while formula is not None and not scores[0]:
        scores, periods = scores[1:], periods[1:]
    amounts, books = (_portfolio if spec["study_type"] == "portfolio" else _prediction)(spec, periods, scores)
    return [day for day, _ in periods], amounts, books, left_out


def answer(packet, formula=None, prepared_by="behavior_tests/panel_reference.py"):
    days, amounts, _, left_out = calculate(packet["specification"], [dict(zip(packet["columns"], item[1:], strict=True)) for item in packet["rows"]], formula)
    years = {}
    for day, amount in zip(days, amounts):
        years.setdefault(day[:4], []).append(amount)

    def total(values):
        return {"n": len(values), "value": _text(sum(values) / len(values))}
    return {"packet_id": packet["packet_id"], "prepared_by": prepared_by, "left_out": left_out,
            "rows": [{"row": number, "id": day, "included": True, "group": day[:4], "contribution": _text(amount)} for number, (day, amount) in enumerate(zip(days, amounts), 1)],
            "totals": {**total(amounts), "groups": {year: total(values) for year, values in years.items()}}}


def statistics(values, per_year, lag):
    """The numbers of a series from their textbook definitions, in floating point."""
    values = [float(value) for value in values]
    n, mean = len(values), sum(values) / len(values)
    gamma = [sum((values[t] - mean) * (values[t - back] - mean) for t in range(back, n)) / n for back in range(lag + 1)]
    plain = sqrt(gamma[0] / (n - 1))
    long_run = gamma[0] + 2 * sum((1 - back / (lag + 1)) * gamma[back] for back in range(1, lag + 1))
    sd = sqrt(gamma[0] * n / (n - 1))
    line = [sum(values[:end]) for end in range(n + 1)]
    return {"mean": mean, "sd": sd, "t": mean / plain, "careful": mean / max(plain, sqrt(max(long_run, 0) / (n - 1))), "sharpe": mean / sd * sqrt(per_year),
            "fall": max(max(line[:end + 1]) - line[end] for end in range(n + 1))}


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as source:
        result = answer(json.load(source))
    with open(sys.argv[2], "w", encoding="utf-8") as target:
        json.dump(result, target, indent=2)
