"""Independent trade identifiers and cross-file evidence of shared P&L.

Rows with only a balance in common provide different evidence than a reused trade.
Exact monetary digests and all earlier formats remain readable. The additional
channels here can raise uncertainty, never turn a verified match into a fresh look.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
import json

from .store import coded, digest


def key(*values):
    return digest(list(values))


def entry_id(row, plain):
    return tuple(plain(row.get(field) or "") for field in ("source_ledger_id", "source_entry_id"))


def require_entries(rows, plain):
    """New submissions only. Prior exports may have used these names for unrelated fields."""
    seen = set()
    for row in rows:
        pair = entry_id(row, plain)
        if not any(pair):
            continue
        if not all(pair) or pair in seen:
            raise coded("ledger_invalid", "Supply both source_ledger_id and source_entry_id as a unique pair per ledger entry, or leave both empty.")
        seen.add(pair)


def generic(trade):
    """Pure numbers and calendar IDs belong to each writer's local numbering scheme."""
    if not trade:
        return True
    if trade.lstrip("+-").replace(".", "", 1).isdigit():
        return True
    try:
        date.fromisoformat(trade.replace("/", "-"))
        return True
    except ValueError:
        return False


@dataclass
class Evidence:
    amounts: dict          # H(day, amount) -> (amount, H(day), H(optional calendar component))
    shifted: set           # The same amounts displaced one active day, for accidental agreement
    stable: set            # Substantive ID and day irrespective of amount
    settlement: set        # Substantive ID and amount irrespective of booking day
    shapes: set            # Varied runs, insensitive to constant fees and settlement-date shifts
    explicit: set          # Stable trade + measured gross components, independent of fees


def _shapes(found, amount, observed):
    """A sequence of at least eight varied daily amounts. Constant fees cancel in first differences.

    Require both signs or varied differences. A constant accrual, a staircase,
    or an alternating two-outcome contract is not an economic fingerprint.
    """
    if len(found) < 8:
        return set()
    totals = defaultdict(Decimal)
    with localcontext() as ctx:
        ctx.prec = 48
        for day, _, value, _ in found:
            try:
                n = Decimal(value)
                if not n.is_finite() or abs(n.adjusted()) > 128:
                    continue
                totals[day] += n
            except (ArithmeticError, ValueError, TypeError):
                continue  # The calculation refuses a malformed amount.
        active = [day for day in sorted(totals) if totals[day]]
        levels = [totals[day] for day in active]
        differences = [amount(b - a) for a, b in zip(levels, levels[1:])]
        return {key("profit-deltas", differences[i:i+7]) for i in range(len(differences)-6)
                if len(set(differences[i:i+7])) >= 5 and len(set(levels[i:i+8])) >= 6
                and (not observed or observed.intersection(active[i:i+8]))}


def profile(kind, rows, observed, amount, plain):
    """(exact matches, additional digests, evidence for comparison). Never save the plain-text profile."""
    found, source_rows = [], set()
    for row in rows:
        value = amount(row.get("net_pnl"))
        if value in (None, "", "0"):
            continue
        try:
            day = date.fromisoformat(row.get("date")).isoformat()
        except (TypeError, ValueError):
            continue
        trade = plain(row.get("trade_id") or "") if kind == "ledger" else ""
        if kind == "ledger":
            source, entry = entry_id(row, plain)
            if source and entry:
                source_rows.add(key("ledger-source-entry", source, entry))
        gross = amount(row["price_pnl"]) if row.get("basis") != "net_mark" and row.get("price_pnl") else None
        found.append((day, trade, value, gross))
    days = sorted({day for day, *_ in found})
    after = dict(zip(days, [*days[1:], *days[:1]]))
    # A ledger sometimes uses a different calendar from the events altogether.
    # Only infer administrative entries if the events actually line up with trades.
    aligned = bool(observed.intersection(days))
    amounts, shifted, exact, stable, settlement, explicit, administrative = {}, set(), source_rows, set(), set(), set(), set()
    for day, trade, value, gross in found:
        if not generic(trade):
            exact.add(key("profit-trade", day, trade, value))
            stable.add(key("profit-position", day, trade))
            settlement.add(key("profit-booking", trade, value))
            if gross and gross != "0":
                explicit.add(key("profit-gross", trade, day, gross))
        admin = None
        if aligned and day not in observed:
            admin = key("profit-calendar", day, value)
            administrative.add(admin)
        amounts[key("profit-day", day, value)] = (value, key("profit-active", day), admin)
        if len(days) > 1:
            shifted.add(key("profit-day", after[day], value))
    shapes = _shapes(found, amount, observed if aligned else set())
    saved = set(amounts) | {tag for _, tag, _ in amounts.values()} | stable | settlement | shapes | explicit | administrative
    # Keep v1 digests for validation of earlier studies even when these IDs are too weak for a direct match.
    saved.update(key("profit-trade", day, trade, value) for day, trade, value, _ in found if trade and generic(trade))
    return exact, saved, Evidence(amounts, shifted, stable, settlement, shapes, explicit)


def similar(profile, hits, minimum, factor, share, beyond):
    """Agreement over dates common to both books, with a ceiling for very long histories.

    Matching a trade by its components or finding a varied run is cause for review.
    A single coincidence of a coarse amount, numeric ID or calendar charge is not.
    """
    if profile.shapes & hits or profile.explicit & hits:
        return True
    if len(profile.stable & hits) >= minimum or len(profile.settlement & hits) >= minimum:
        return True
    matching = profile.amounts.keys() & hits
    if len(matching) < 2:
        return False
    kept = [profile.amounts[item] for item in matching if profile.amounts[item][2] not in hits]
    common = {day for _, day, _ in profile.amounts.values() if day in hits}
    # A v1 register did not yet hold the active-day digest.
    denominator = len(common) or len(profile.amounts)
    amount_count = len({v for v, _, _ in kept})
    same = len({day for _, day, _ in kept})
    # The whole submitted book may be a short excerpt from a larger one.
    # Require distinct dates and values throughout it, with no displaced match.
    if same == amount_count == len(profile.amounts) and not profile.shifted & hits:
        return True
    if amount_count < minimum or same < max(minimum, min(12, share * denominator), factor * len(profile.shifted & hits)):
        return False
    # A one-day permutation can miss accidental matches in a small book of coarse values.
    # Estimate the collision rate from all distinct pairs within the book as a second control.
    n = len(profile.amounts)
    counts = Counter(value for value, _, _ in profile.amounts.values())
    baseline = sum(k * (k - 1) for k in counts.values()) / (n * (n - 1))
    return beyond(same, baseline * denominator, max(same, denominator))


def overlaps(register, profiles, supplements, minimum, factor, share, beyond):
    """Look up the digest channels by index. Never pool chance matches across unrelated books."""
    found = set()
    for profile in profiles:
        needles = profile.amounts.keys() | profile.stable | profile.settlement | profile.shapes | profile.explicit
        if not needles:
            continue
        by_part = defaultdict(set)
        statement = "SELECT digest, part FROM seen WHERE digest IN (SELECT value FROM json_each(?))"
        for mark, part in register.execute(statement, (json.dumps(sorted(needles)),)):
            by_part[part].add(mark)
        for part, extra in supplements:
            if extra & needles:
                by_part[part].update(extra)
        if not by_part:
            continue
        more = profile.shifted | {tag for _, day, admin in profile.amounts.values() for tag in (day, admin) if tag}
        for mark, part in register.execute(statement, (json.dumps(sorted(more)),)):
            if part in by_part:
                by_part[part].add(mark)
        found.update(part for part, hits in by_part.items() if similar(profile, hits, minimum, factor, share, beyond))
    return found
