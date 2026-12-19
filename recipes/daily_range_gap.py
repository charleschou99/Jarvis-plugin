"""Daily cash-index range gap.

Measure openings more than 0.30% beyond the prior session's high or low.
Track touches of that prior range boundary over 1, 5, and 20 sessions.
"""
from decimal import Decimal

from kit.datasets import session_date
from kit.profiles import analysis_method
from kit.study import number


def bar(row, session_column):
    session = session_date(row[session_column])
    opening, high, low = (number(row[name]) for name in ("open", "high", "low"))
    if not 0 < low <= opening <= high:
        raise ValueError("Each cash-index bar must have positive prices and low <= open <= high.")
    return session, opening, high, low


def evaluate(order, rows):
    method = analysis_method(order)
    column = method["session_column"]
    threshold = Decimal("0.003")
    horizons = (1, 5, 20)
    bars = sorted(bar(row, column) for row in rows)
    if not bars or len({item[0] for item in bars}) != len(bars):
        raise ValueError("Supply one cash-index bar per session.")
    reference = order.get("prior_session_reference")
    previous = bar(reference, column) if reference is not None else None
    reference_session = str(previous[0]) if previous is not None else None
    if previous is not None and previous[0] >= bars[0][0]:
        raise ValueError("The reference bar must precede the first scored session.")

    events = []
    for index, current in enumerate(bars):
        session, opening, _, _ = current
        prior = previous
        previous = current
        if prior is None:
            continue
        prior_session, _, prior_high, prior_low = prior
        if opening > prior_high * (1 + threshold):
            direction, boundary = "up", prior_high
        elif opening < prior_low * (1 - threshold):
            direction, boundary = "down", prior_low
        else:
            continue
        follow_up = bars[index:index + max(horizons)]
        fill = next((offset for offset, (_, _, high, low) in enumerate(follow_up, start=1)
                     if (direction == "up" and low <= boundary) or (direction == "down" and high >= boundary)), None)
        events.append({"session": str(session), "prior_session": str(prior_session), "direction": direction,
                       "boundary": str(boundary), "observed_sessions": len(follow_up), "fill_session": fill})
    fills = {}
    for horizon in horizons:
        eligible = [event for event in events if event["observed_sessions"] >= horizon]
        filled = sum(event["fill_session"] is not None and event["fill_session"] <= horizon for event in eligible)
        fills[str(horizon)] = {"eligible": len(eligible), "filled": filled,
                               "rate": str(Decimal(filled) / len(eligible)) if eligible else None}
    return {"question": order["question"], "unit": order["unit"], "events": events, "fill_rates": fills,
            "reference_session": reference_session,
            "limitations": ["Event day counts as session one. Each rate uses events with full follow-up.",
                            "Supply consecutive exchange sessions. The recipe does not infer missing market sessions."]}
