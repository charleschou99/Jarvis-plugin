"""What a statement in ordinary words says about costs: the amounts, and whether each is paid at every transaction or once for a round trip.

A round trip has two transactions, the opening and the closing one. An amount paid at each of them ("side") costs a round trip twice, and an
amount for the whole round trip ("trip") once. Some statements leave both readings open, such as "20 basis points" or "per trade". Then
nothing is guessed: ``readings`` gives the allowed costs under each reading, and the check says which one the study has used.
"""
import math
import re

SIDE, TRIP, UNCLEAR = "side", "trip", None

_NUMERAL = r"\d+\s*/\s*\d+|\d+(?:[.,]\d+)*"
_UNITS = (("fraction", r"\(?(?:as )?(?:an? )?(?:decimal fractions?|decimals?|fractions?)\b|of (?:the |its |each )?(?:traded |trade |position )?(?:notional|value|amount|principal|stake)\b"), ("bps", r"-?\s*(?:bps?|basis[- ]points?)\b"),
          ("percent", r"-?\s*(?:%|(?:percent(?:age)?|per cent|pct)(?:[- ]points?)?\b|pp\b|p\.p\.)"), ("points", r"-?\s*(?:(?:iv|vol|volatility|index|vix)[- ])?(?:points?|pts)\b"))
AMOUNT = re.compile(rf"(?<![\w.,/])(?:(?P<times>\d+)\s*[x×*]\s*)?(?P<low>{_NUMERAL})(?:\s*(?:%|bps?)?\s*(?:-|–|to|and)\s*(?P<high>{_NUMERAL}))?\s*(?:"
                    + "|".join(f"(?P<{name}>{pattern})" for name, pattern in _UNITS) + ")", re.I)
_HELD = re.compile(r"\b(?:held|hold(?:s|ing)?|carry|financ\w*|borrow\w*|fund(?:ing|ed)|overnight|swaps?)\b|\b(?:a|per|each|every) (?:period|day|night|week|month|year)\b|\bannual", re.I)
_TRADED = re.compile(r"\b(?:trad\w*|turnover|one[- ]way|spreads?|half[- ]spreads?|commissions?|slippage|fees?|round[- ]trips?|buy\w*|sell\w*|sale)\b", re.I)
_YEARLY = re.compile(r"\b(?:a|per|each|every) (?:year|annum)\b|\bannual|\bp\.a\.", re.I)
_LIMITED = re.compile(r"\b(?:up to|at most|no more than|not more than|maximum|max|below|under|less than)\W+(?:\w+\W+)?$", re.I)
_PART = re.compile(r"\b(?:spreads?|half-spreads?|commissions?|brokerage|slippage|fees?|tax(?:es)?|duty|duties|impact)\b", re.I)
_INSIDE = re.compile(r"\b(?:includ\w+|of (?:which|that|this|it)|contain\w*|already|thereof|inside|within)\b", re.I)
_AVERAGE = re.compile(r"\b(?:average|mean|typical(?:ly)?)\b", re.I)


# ---------------------------------------------------------------- the words for one transaction and for a round trip

_ONE = r"(?:transactions?|orders?|fills?|executions?|legs?|ways?|sides?|directions?|purchases?|sales?|buys?|sells?|tickets?|crossings?|deals?|ends?)"
_OPEN = r"(?:open(?:ing|ed|s)?|entr(?:y|ies)|enter(?:ing|ed|s)?|buy(?:ing|s)?|bought|purchas(?:e[sd]?|ing)|(?:get|go|gett)(?:ing)? in(?:to)?|way in(?:to)?|put(?:ting)? on|the (?:start|beginning|outset))"
_CLOSE = r"(?:clos(?:e[sd]?|ing)|exit(?:ing|ed|s)?|sell(?:ing|s)?|sold|sales?|(?:get|go|gett|com|come)(?:ing)? out|way out|unwind(?:ing|s)?|unwound|liquidat\w+|leav(?:e|ing)|tak(?:en?|ing) off|the end)"
_PAIR = rf"(?:{_OPEN}\b[^.;]*?\b{_CLOSE}|{_CLOSE}\b[^.;]*?\b{_OPEN})"
_ROUND = r"(?:round[- ]?(?:trips?|turns?)|(?:complete|completed|full|whole|entire|finished) (?:in[- ]and[- ]out )?(?:trades?|trips?|cycles?|transactions?|turns?)(?! sides?\b))"


def _words(*patterns):
    return re.compile("|".join(rf"(?:{pattern})" for pattern in patterns), re.I)


# One amount for both transactions, whatever else the clause says of them: it includes both, or half of it falls on each.
_WHOLE = _words(r"\bhal(?:f|ves)\b(?!\W*spread)(?! (?:the|a|of the) (?:\w+ )?(?:\w+ )?spread)[^.;]*\b(?:" + _ONE + "|" + _OPEN + "|" + _CLOSE + r"|each|both|other half|half)\b",
                r"\b(?:split|shared|divided|spread) (?:\w+ )?(?:between|across|over)\b",
                rf"\b(?:cover|includ|contain|compris|account|sum|total|together|combin|altogether|all[- ]in|taken as one|jointly|add(?:ed|s)? up|already|count(?:s|ed|ing))\w*\b[^.;]*\b(?:both|two|{_PAIR})\b",
                rf"\b(?:both|two|{_PAIR})\b[^.;]*\b(?:together|combined|altogether|in total|in all|in sum|includ\w+|all[- ]in|taken as one|jointly|add(?:ed)? up|counted|covered|already|in it)\b",
                r"\bpairs? of\b", rf"\b(?:complete|full|whole|entire|overall)\b[^.;]*\b{_PAIR}\b",
                rf"\bfrom (?:the )?(?:\w+ )?{_OPEN}\b[^.;]*\b(?:to|until|through to) (?:the )?(?:\w+ )?{_CLOSE}\b",
                rf"\bonce (?:per|for (?:each|every|the)|an?|every|each) (?:\w+ )?(?:event|trade|position|trip)\b[^.;]*\b(?:both|two|{_PAIR})\b", r"\binto and (?:back |then )?out of\b(?![^.;]*\beach\b)",
                r"\b(?:there and back|in[- ]and[- ](?:back |then )?out|start to finish|to and fro)\b(?![^.;]*\beach\b)")
_TRIP = _words(rf"\b{_ROUND}\b", rf"\b(?:{_OPEN}|{_CLOSE}|{_ONE}) only\b", rf"(?<!not )\bonly (?:on|at|for|when|to|charged on|due on)(?: \w+){{0,2}} (?:{_OPEN}|{_CLOSE})\b",
               r"\b(?:only|just|exactly|charged|paid|counted|taken|deducted|incurred|due|applied|applies) once\b(?! (?:more|again|on|at|when|for (?:the )?(?:" + _OPEN + "|" + _CLOSE + r")))",
               r"\bonce (?:per|for (?:each|every|the)|an?|every|each) (?:\w+ )?(?:event|trade|position|trip|holding|name)\b", r"\b(?:per|each|every|an|for the) (?:\w+ )?(?:event|position|holding)\b(?! (?:is|are|was|were) (?:opened|closed|entered|bought|sold))",
               rf"\b(?:nothing|no (?:\w+ )?(?:costs?|charges?|fees?|commissions?|spread))\b[^.;]*\b(?:{_OPEN}|{_CLOSE}|more|further|again)\b", rf"\b(?:{_OPEN}|{_CLOSE})\b[^.;,]*\b(?:free|costs nothing|for nothing|without (?:any )?(?:cost|charge|fee)s?)\b")
_SIDE = _words(rf"/\s*{_ONE}\b", r"\b(?:each|every|per|one) half\b", r"\b(?:each|every one|either) of (?:the |these |those |its |our )?two \w+", r"\bchang\w+ hands\b", rf"\b(?:each|every|per|any|either)\W+(?:(?:one|of|the|our|its|these|those|two|both|single|individual|executed|\w+ed|separate|market|limit|broker|exchange|stock|share|option|futures)\W+|trad(?:e|ing) ){{0,3}}{_ONE}\b",
               rf"\b(?:an?|one|a single|one single|the single|single|the price of (?:a|one)) (?:single |individual )?(?:transaction|order|fill|execution|leg|side|direction|purchase|sale|crossing)\b", r"\bone[- ]way\b", r"\b(?:single|one)[- ](?:sided|trip)\b", r"\b(?:way|side|leg)s? (?:each|apiece)\b",
               rf"\b(?:on|at|in|for|to|with) (?:both|the two|all) (?:\w+ )?{_ONE}\b", rf"\b(?:both|the two|two|all) (?:\w+ )?{_ONE}\b[^.;]*\b(?:at|each|cost|costs|pay|pays|charged|again)\b",
               r"\bhalf[- ]?(?:the )?(?:\w+ )?(?:\w+[- ])?spreads?\b", r"\bhalf (?:of )?(?:the|a) (?:\w+ )?(?:\w+[- ])?spreads?\b", r"\b(?:turnover|(?:unit|dollar|euro|pound|share|contract|amount|value|notional|weight)s? (?:that (?:is|are) |we )?(?:traded?|bought|sold|turned over))\b", r"\btraded (?:amount|value|notional|unit|weight)s?\b",
               r"\b(?:whenever|(?:each|every|any) (?:single )?time|as often as|as soon as)\b[^.;,]*\b(?:trad\w+|deal\w*|" + _OPEN + "|" + _CLOSE + r"|cross\w*|orders?|transact\w*|fill\w*|in the market)\b",
               r"\b(?:twice|two times|double|doubly|doubled|doubles|two of (?:them|these|those)|two such)\b", rf"\b{_ROUND}\b[^.;,]*\b(?:needs?|has|have|takes?|involves?|means|makes|consists? of|requires?|is|are|contains?) (?:\w+ )?two\b(?! percent)",
               rf"\b(?:{_OPEN}|{_CLOSE})\b[^.;]*\bor\b[^.;]*\b(?:{_OPEN}|{_CLOSE})\b", rf"\b{_PAIR}\b[^.;]*\b(?:each|every|alike|separately|apiece|respectively|too|as well|likewise|again|the same|as much)\b",
               rf"\b(?:each|both|separately|equally)\b[^.;]*\b{_PAIR}\b", rf"\b{_PAIR}\b[^.;]*\b(?:both|equally) (?:cost|pay|carry|come|attract|incur|are charged)\w*\b",
               rf"\b(?:{_OPEN})\b[^.;]*\b(?:again|once more|another|also|same|as much|so (?:does|do|is)|as well as|likewise|too|a second time|and then)\b[^.;]*\b{_CLOSE}\b",
               rf"\b(at|on|when|upon|for|to|in|while|as|if|by)\b(?: \w+){{0,3}} {_OPEN}\b[^.;]*\b(?:and|as well as|plus)\b(?!\W+(?:nothing|none|zero|free|no)\b)[^.;]{{0,12}}\b\1\b(?: \w+){{0,3}} {_CLOSE}\b", r"\b(?:per|each|every) (?:buy|purchase|entry)\b[^.;]*\b(?:sale|sell|exit)\b")
_NOT = re.compile(r"(?:\b(?:not|never|nor|neither|rather than|instead of|as opposed to|other than|unlike|without|excluding|no)\b|n't\b)(?! (?:only|more than|less than|just|merely))(?:(?!\b(?:but|and|so)\b)[^,;.()]){0,30}$", re.I)
_DROPPED = re.compile(r"(?:\b(?:not|never|rather than|instead of)|n't)\W+(?:the )?(?:(?:quoted|usual|stated|published|typical|average|official|original|earlier|lower|higher|full) )?$", re.I)
_DENIED = re.compile(r"^\W*(?:\w+ ){0,1}(?:is|are|was|were|does|do)\s*(?:not|n't)\b|^\W*(?:is|are|do|does)n't\b", re.I)
_ALL = re.compile(r"\b(?:both|each|all|either|every(?:thing)?|the two|these|they|together)\b", re.I)
_REPEATS = re.compile(r"\b(?:so|thus|hence|therefore|that is|i\.?e\.?|which (?:is|makes|gives|means)|mak(?:es|ing)|giv(?:es|ing)|equals?|in total|altogether|total(?:s|ling)?|together|adds? up to|or)\b|=", re.I)
_CLAUSE = re.compile(r"[;:()]|[.,](?=\s|$)|\s[-–—]\s|–|—|\b(?:but|while|whereas)\b", re.I)
_BREAK = re.compile(r"[;()]|[.,](?=\s|$)|\s[-–—]\s|\s(?:and|plus|\+|but|while|whereas|so|which)\s", re.I)


def _said(clause):
    """SIDE, TRIP or UNCLEAR by the words of one clause, and whether that comes only from a negation, as in "not for each side"."""
    marks = set()
    for kind, words in ((TRIP, _WHOLE), (SIDE, _SIDE), (TRIP, _TRIP)):
        for match in words.finditer(clause):
            denied = _NOT.search(clause[:match.start()]) or _DENIED.search(clause[match.end():])
            if words is _WHOLE and not denied:
                return TRIP, False
            marks.add((kind, bool(denied)))
    for kind in (SIDE, TRIP):  # Both in one clause: "on each side of a round trip" is an amount for one side.
        if (kind, False) in marks:
            return kind, False
    denied = {kind for kind, _ in marks}
    return (TRIP if denied == {SIDE} else SIDE if denied == {TRIP} else UNCLEAR), True


def _reading(before, after):
    """The reading of one amount from the words around it: its own clause first, then the following ones, then the ones before."""
    ahead, behind = [match.end() for match in _CLAUSE.finditer(before)], [match.start() for match in _CLAUSE.finditer(after)]
    start, end = ahead[-1] if ahead else 0, behind[0] if behind else len(after)
    own = before[start:] + " # " + after[:end]
    clauses = [own, *(text for text in _CLAUSE.split(after[end:]) if text.strip()), *reversed([text for text in _CLAUSE.split(before[:start]) if text.strip()])]
    found = [_said(clause) for clause in clauses]
    for only_denied in (False, True):
        for kind, denied in found:
            if kind and denied == only_denied:
                return kind
        if not only_denied and (kind := _said(re.sub(r"[,:;()]|\.(?=\s|$)", " ", before + " # " + after))[0]):  # "12 bps when we buy, and the same when we sell"
            return kind
    return UNCLEAR


def _only(before, after):
    """"open" or "close" when the clause of an amount names just one of the two transactions, else None."""
    ahead, behind = [match.end() for match in _CLAUSE.finditer(before)], [match.start() for match in _CLAUSE.finditer(after)]
    own = before[ahead[-1] if ahead else 0:] + " # " + after[:behind[0] if behind else len(after)]
    opens, closes = (re.search(rf"\b{words}\b|\b{short}\W*$", own, re.I) for words, short in ((_OPEN, "in"), (_CLOSE, "out")))
    return "open" if opens and not closes else "close" if closes and not opens else None


# ---------------------------------------------------------------- the amounts

def _numeral(text):
    top, _, bottom = text.partition("/")
    # A comma before exactly three digits separates thousands. Any other comma is a decimal one.
    top = re.sub(r",(?=\d{3}(?:\D|$))", "", top.strip()).replace(",", ".")
    try:
        return float(top) / (float(bottom) if bottom else 1.0)
    except (ValueError, ZeroDivisionError):
        return None


def _areas(text, matches):
    """[(start, end)]: the words that belong to each amount. Between two amounts the last break divides them."""
    edges = [0]
    for first, second in zip(matches, matches[1:]):
        breaks = list(_BREAK.finditer(text, first.end(), second.start()))
        edges.append(breaks[-1].start() if breaks else first.end())
    return list(zip(edges, [*edges[1:], len(text)]))


_SMALL = dict(zip("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split(), range(1, 21))) | {"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_SPELLED = re.compile(r"\b(" + "|".join(_SMALL) + r")(?:[- ](one|two|three|four|five|six|seven|eight|nine))?(?=[- ](?:basis[- ]points?|bps?|per ?cent)\b)", re.I)


def in_digits(text):
    """The text with "eight basis points" as "8 basis points"."""
    return _SPELLED.sub(lambda match: str(_SMALL[match[1].casefold()] + (_SMALL[match[2].casefold()] if match[2] else 0)), text)


def stated_costs(text):
    """Every amount with a unit in a statement about costs: [{"low", "high", "unit", "role", "paid", "only", "yearly", "limit", "average", "words"}].

    Only a number with a unit counts: basis points, percent, points or a decimal fraction. ``paid`` is "side" for an amount that is paid at
    every transaction, "trip" for one that covers a round trip, and None when the words leave that open. ``only`` is "open" or "close" for an amount that
    belongs to one of the two. Without words that name holding, an amount is a cost of trading. ``part`` names the parts of one cost, such as a spread and
    a commission, that "and" or "plus" joins. ``repeats`` says that the amount sums up what stands before it.
    """
    text = in_digits(re.sub("[\u2010\u2011\u2012\u2212]", "-", text))
    matches = [match for match in AMOUNT.finditer(text) if None not in (_numeral(match["low"]), _numeral(match["high"] or match["low"]))]
    # "0.001 of the notional" is a fraction. "3 of the amounts" is none.
    matches = [match for match in matches if not (match["fraction"] or "").casefold().startswith("of ") or _numeral(match["high"] or match["low"]) < 1]
    if len(matches) > 1:  # "Not 18 bps each way but 18 bps for the round trip"
        matches = [match for match in matches if not _DROPPED.search(text[:match.start()])] or matches
    found, breaks = [], [match.start() for match in re.finditer(r"[,;.:](?=\s|$)|\s(?:and|plus|\+)\s", text) if not any(item.start() < match.start() < item.end() for item in matches)]
    for match, (start, end) in zip(matches, _areas(text, matches)):
        own = text[max([position for position in breaks if position < match.start()], default=0):min([position for position in breaks if position >= match.end()], default=len(text))]
        before, after = text[start:match.start()], text[match.end():end]
        # "15 bps per side; financing is ignored": the amount says itself that it is paid for trading, so later words about holding are not about it.
        words = own if _HELD.search(own) or _TRADED.search(own) or _said(own)[0] else own + after
        low, high = sorted((_numeral(match["low"]), _numeral(match["high"] or match["low"])))
        doubled = int(match["times"] or 1) == 2 or re.search(r"\b(?:twice|two times)\W*$", before, re.I)
        times = 2 if doubled else int(match["times"] or 1)
        found.append({"low": times * low, "high": times * high, "unit": next(name for name, _ in _UNITS if match[name]),
                      "role": "hold_cost" if _HELD.search(words) and not _TRADED.search(words) else "trade_cost", "paid": TRIP if doubled else _reading(before, after), "only": _only(before, after),
                      "yearly": bool(_YEARLY.search(words)), "limit": bool(_LIMITED.search(before)), "average": bool(_AVERAGE.search(own)),
                      "part": {word.casefold().rstrip("s") for word in _PART.findall(own)}, "repeats": bool(_REPEATS.search(before)), "words": " ".join(own.split()).strip(" ,;.:()")})
    _joined(text, matches, found)
    return found


def _joined(text, matches, found):
    """Parts of one cost, and words that speak of several amounts at once. "8 bps spread and 4 bps commission, both on every order" is 12 on every order.

    "20 bps for the spread and 2 bps commission each way" leaves open whether "each way" also speaks of the spread, so the spread stays unclear.
    "9 bps spread and 6 bps commission for a round trip" is 15 for a round trip: a part without words of its own belongs to the whole that is named after it.
    A comma joins two different parts too, unless the words say that one is inside the other. A heading with a colon speaks of every amount that follows it in its sentence.
    """
    parted, heading = set(), text[:matches[0].start()].rpartition(":")[0] if matches else ""
    headed = _said(heading)[0] if heading and not re.search(r"[.;]\s", heading) else UNCLEAR  # "Per round trip: spread 8 bps, commission 2 bps"
    for number, (first, second) in enumerate(zip(found, found[1:])):
        between = text[matches[number].end():matches[number + 1].start()]
        if re.search(r"\bplus\b|\+", between, re.I) and not (first["part"] and second["part"]):  # "12 bps + 12 bps" is a sum, whatever its parts are called.
            first["part"], second["part"] = first["part"] or {"first"}, second["part"] or {"second"}
        parts = bool(first["part"] and second["part"] and not first["part"] & second["part"])
        joined = re.search(r"\b(?:and|plus)\b|\+", between, re.I) or parts and "," in between and not _INSIDE.search(first["words"] + " " + second["words"])
        if not joined or re.search(r"[.;]\s", between):
            headed = UNCLEAR
            continue
        if headed:
            first["paid"], second["paid"] = first["paid"] or headed, second["paid"] or headed
        if parts:
            parted |= {number, number + 1}
        after = text[matches[number + 1].end():matches[number + 2].start() if number + 2 < len(matches) else len(text)]
        if first["paid"] is UNCLEAR and parts and second["paid"] is TRIP:
            first["paid"] = TRIP
        elif first["paid"] is UNCLEAR and second["paid"] and _ALL.search(re.sub(r"\b(?:each|every|either|both) (?:way|side|leg|direction)s?\b", "", after, flags=re.I)):
            first["paid"] = second["paid"]
        elif second["paid"] is UNCLEAR and first["paid"] and _said(text[:matches[number].start()])[0] == first["paid"] and number == 0:
            second["paid"] = first["paid"]  # "On every order 8 bps for the spread and 4 bps commission"
    for number, item in enumerate(found):
        if number not in parted:
            item["part"] = set()


# ---------------------------------------------------------------- what may be charged

def scale(unit):
    """What one of each stated unit is in the unit of the study. {} when only the study's own points can be compared."""
    text = unit.casefold()
    if re.search(r"percent|per cent|%|\bpp\b", text):
        whole = 100.0
    elif re.search(r"basis points?|\bbps?\b", text):
        whole = 10_000.0
    elif re.search(r"fraction|decimal", text):
        whole = 1.0
    else:
        return {"points": 1.0}
    return {"fraction": whole, "bps": whole / 10_000, "percent": whole / 100}


def readings(items, sizes, event, periods_per_year):
    """{"side": ranges, "trip": ranges}: the costs that a study may charge if every amount that leaves it open is paid at each transaction, and if it is
    for a round trip. Both are the same for a clear statement. None if a unit cannot be compared.

    The ranges are each amount that is no part, all parts together, and all amounts together. An amount that repeats or sums up the others is not added to them.
    """
    if any(item["unit"] not in sizes for item in items):
        return None
    return {assumed: _ranges(items, sizes, event, periods_per_year, assumed) for assumed in (SIDE, TRIP)}


def _ranges(items, sizes, event, periods_per_year, assumed):
    valued = []
    for item in items:
        low, high = (item[key] * sizes[item["unit"]] / (periods_per_year if item["yearly"] and not event else 1) for key in ("low", "high"))
        valued.append([item, low / 10 if item["limit"] else low, high])
    valued, known = _both_ends(valued), {_near(2 * high) for item, _, high in valued if item["paid"] is SIDE} | {_near(high) for item, _, high in valued if item["paid"] is TRIP}
    single, parts = [], []
    for item, low, high in valued:
        paid = item["paid"] or (SIDE if _near(2 * high) in known else TRIP if _near(high) in known else assumed)
        if event and paid is SIDE:  # An event is one round trip.
            low, high = 2 * low, 2 * high
        elif not event and paid is TRIP and item["role"] == "trade_cost":
            low /= 2  # A round trip is two units of changed weight. Charging it on each of them is careful and not wrong.
        (parts if item["part"] else single).append((low, high, item["repeats"], item["paid"]))
    every, summed = single + parts, math.fsum(high for _, high, _, _ in single + parts)
    whole = [amount for amount in every if len(every) > 1 and math.isclose(amount[1], summed - amount[1], rel_tol=0.02) and (len(every) > 2 or amount[2] or len({paid for *_, paid in every}) > 1)]
    together = [amounts for amounts in (parts, [] if whole else every) if amounts]
    return [amount[:2] for amount in single] + [(math.fsum(low for low, *_ in amounts), math.fsum(high for _, high, *_ in amounts)) for amounts in together]


def _near(value):
    return float(f"{value:.6g}")


def _both_ends(valued):
    """An amount for the opening and one for the closing transaction are the two halves of one round trip."""
    ends = [entry for entry in valued if entry[0]["only"] and entry[0]["role"] == "trade_cost"]
    if {entry[0]["only"] for entry in ends} != {"open", "close"} or len(ends) != 2:
        return valued
    both = [{**ends[0][0], "paid": TRIP, "part": set()}, sum(entry[1] for entry in ends), sum(entry[2] for entry in ends)]
    return [both, *(entry for entry in valued if entry not in ends)]
