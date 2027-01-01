"""Rates approved with the brief, independent of the old reading of ordinary sentences.

Convert each quote once. A portfolio pays a fractional rate on changed weight and on weight held.
A paired event states the total cost in study units. A charge belongs to one applicable group only.
"""
from decimal import Context, Decimal, ROUND_CEILING, localcontext
from fractions import Fraction

from .cost_words import scale
from .protocol import _amount, _has, _text


TRADING = ("one_side", "round_trip")
HOLDING = ("per_period", "per_year")
UNITS = {"bps": 10_000, "percent": 100, "fraction": 1}
FORM = ('a nonempty list of {"amount": nonnegative decimal text, "unit": bps, percent, fraction or study_unit, '
        '"basis": one_side or round_trip for trading, per_period or per_year for holding, '
        '"group": all, long, short or a list of exact instrument IDs, "source": text}. '
        'For each kind of cost choose one grouping and one rate per group. Use the total of the components.')


def _label(text):
    return _text(text) and text.isprintable()


def _group(value):
    return (value in ("all", "long", "short") or
            isinstance(value, list) and bool(value) and all(map(_label, value)) and len(set(value)) == len(value))


def valid(costs):
    """One grouping scheme per role. In particular, an ID named 'short' remains an ID."""
    if not isinstance(costs, list) or not costs:
        return False
    seen, by = {}, {}
    for item in costs:
        if not _has(item, amount=_amount, unit=lambda s: isinstance(s, str) and (s in UNITS or s == "study_unit"),
                    basis=lambda s: s in (*TRADING, *HOLDING), group=_group, source=_label):
            return False
        role, group = item["basis"] in TRADING, item["group"]
        grouping = "id" if isinstance(group, list) else "all" if group == "all" else "direction"
        names = group if grouping == "id" else [group]
        if by.setdefault(role, grouping) != grouping or seen.setdefault(role, set()).intersection(names):
            return False
        seen[role].update(names)
    return True


def describe(item):
    """Quote exact identifiers. Repeated spaces must stay distinguishable even in HTML."""
    import json

    def literal(value):
        return json.dumps(value, ensure_ascii=False).replace("  ", " \\u0020")

    group = item["group"]
    where = "instruments " + literal(group) if isinstance(group, list) else group
    basis = {"round_trip": "per round trip", "one_side": "per side", "per_period": "per period held", "per_year": "per year held"}
    return f"{item['amount']} {item['unit'].replace('_', ' ')} {basis[item['basis']]} · {where} · {literal(item['source'])}"


class Conflict(ValueError):
    def __init__(self, message, *, missing=False):
        super().__init__(message)
        self.code = "costs_missing" if missing else "costs_wrong"


def _rate(quote, units, periods):
    """Return exactly one side or one period. No percentage is guessed from the size of a number."""
    unit = quote["unit"]
    if unit not in units:
        raise Conflict("The charge cannot be converted to this unit of the study. State it in study units.")
    rate = Fraction(quote["amount"]) / units[unit]
    if quote["basis"] == "round_trip":
        return rate / 2
    if quote["basis"] == "per_year":
        if type(periods) is not int or periods < 1:
            raise Conflict("An annual charge needs an explicit positive periods_per_year in the method.")
        return rate / periods
    return rate


def _matches(paid, expected):
    """Compare a declared payment before aggregation, never by a relative float tolerance.

    Dividing an annual charge by the periods per year can give a recurring
    decimal. A stated decimal must then round up at 15 or more significant
    digits. No rounded payment may turn break-even into a gain.
    """
    if isinstance(paid, float):
        paid = Decimal(str(paid))
    if paid == expected:
        return True
    if paid < expected or not expected:
        return False
    denominator = expected.denominator
    for divisor in (2, 5):
        while denominator % divisor == 0:
            denominator //= divisor
    if denominator == 1:
        return False
    # The shortest accepted decimal is rounded upward to 15 significant
    # digits. At higher precision require the next decimal at that precision.
    value = paid if isinstance(paid, Decimal) else Decimal(str(paid))
    digits = "".join(map(str, value.as_tuple().digits)).rstrip("0")
    with localcontext(Context(prec=max(len(digits), 15), rounding=ROUND_CEILING)):
        return value == Decimal(expected.numerator) / Decimal(expected.denominator)


class Schedule:
    """Normalize the terms and refuse a conflict that can be seen before a result is calculated."""

    def __init__(self, costs, kind, method, unit, round_trip):
        if not valid(costs):
            raise Conflict("The approved costs are incomplete or their groups overlap.")
        if kind == "prediction":
            raise Conflict("A prediction only ranks. It cannot charge trading or holding costs.")
        if kind == "event" and not method.get("period_costs"):
            if method.get("module") != "paired_event_change" and method.get("id") != "paired-event-change":
                raise Conflict("This method has no checked rule for deducting the approved charges.")
            if len(costs) != 1 or costs[0]["group"] != "all" or costs[0]["basis"] not in TRADING:
                raise Conflict("An event needs one trading rate for all observations.")
            if not _amount(round_trip):
                raise Conflict("An event needs its round_trip_cost in study units.", missing=True)
            # 'study_unit' needs no conversion, even if it cannot be expressed as a percentage.
            whole = scale(unit or "").get("fraction")
            divisors = {name: Fraction(size, int(whole)) for name, size in UNITS.items()} if whole else {}
            expected = 2 * _rate(costs[0], {**divisors, "study_unit": 1}, None)
            if Fraction(round_trip) != expected:
                raise Conflict("The event's round_trip_cost must pay the quoted amount for both sides together.",
                               missing=not Fraction(round_trip) and expected > 0)
            return
        if round_trip is not None:
            raise Conflict("The method charges each period already. Leave out round_trip_cost.")
        if kind == "portfolio" and method.get("module") != "portfolio_rebalance":
            raise Conflict("The method has no verified portfolio calculation for these charges.")
        if kind == "event" and (not isinstance(method["period_costs"], dict) or method["period_costs"].get("scale") not in (1, 100, 10_000)):
            raise Conflict("The period cost scale is not available.")
        units = {**UNITS, "study_unit": 100 if kind == "portfolio" else method["period_costs"]["scale"]}
        self.rates = {"trade_cost": {}, "hold_cost": {}}
        self.by = {}
        for quote in costs:
            role = "trade_cost" if quote["basis"] in TRADING else "hold_cost"
            group = quote["group"]
            rate = _rate(quote, units, method.get("periods_per_year"))
            if rate and not float(rate):
                raise Conflict("The period rate is too small to represent.")
            if kind == "portfolio" and rate and not method.get(role + "_column"):
                raise Conflict(f"The approved charge needs {role}_column.", missing=True)
            self.by[role] = "id" if isinstance(group, list) else "all" if group == "all" else "direction"
            for key in (group if isinstance(group, list) else [group]):
                self.rates[role][key] = rate
        if not self.rates["trade_cost"]:
            raise Conflict("State the charge for each trade, including any zero rate.", missing=True)

    def compare(self, role, instrument, side, paid):
        """Only called for a trade or holding with positive size, never for idle quotes."""
        key = {"id": instrument, "all": "all", "direction": side}.get(self.by.get(role))
        expected = self.rates[role].get(key)
        if expected is None and role == "trade_cost":
            raise Conflict("A trade is outside every approved cost group.", missing=True)
        if not _matches(paid, expected or 0):
            what = "trading" if role == "trade_cost" else "holding"
            if expected and not paid:
                raise Conflict(f"A {what} charge is missing on a position that owes it.", missing=True)
            raise Conflict(f"A {what} charge differs from the rate approved for its group.")
