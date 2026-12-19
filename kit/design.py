"""Local, ephemeral comparison of requested and saved research designs.

Normalize complete phrases before token matching. Only consume words within
a recognized construction. Never use a rank score as proof of equivalence.
"""
from decimal import Decimal, InvalidOperation
import re


# Parse requests for prior work before lexical analysis. These forms are
# instructions to look up a study only when they occur in a discourse role.
# A bare "recall", "recover", "mean" or "before" can be research content.
_RESEARCH_VERB = (r"(?:studi(?:ed|ying)|study|test(?:ed|ing)?|examin(?:e|ed|ing)|"
                  r"investigat(?:e|ed|ing)|analy[sz](?:e|ed|ing)|look(?:ed|ing)? (?:at|into)|"
                  r"check(?:ed|ing)?|research(?:ed|ing)?|evaluat(?:e|ed|ing)|"
                  r"compar(?:e|ed|ing)|explor(?:e|ed|ing)|run|ran)")
_LOOKUP_VERB = r"(?:find|retrieve|recall|recover|locate|summari[sz]e|revisit|pull up|bring back|dig up)"
_PERSONAL = r"(?:(?:have|had|did|do|can|could|would|will) )?(?:we|you|i) (?:ever |already |previously )?"
_REMEMBER = re.compile(
    rf"(?:^|(?<=[.!?:;,])\s+)(?:"
    rf"{_PERSONAL}{_RESEARCH_VERB}\b(?: (?:this|that|it)\b(?: before(?=\s*[:?.,!;]|$))?)?"
    rf"|(?:please )?{_LOOKUP_VERB} (?:it|this|that)(?: please)?(?=\s*[,.:;?!]|$)"
    r"|i mean\b|what (?:did|does) (?:our|the) (?:study|analysis|test) (?:show|conclude)\b"
    r"|(?:we|you) (?:concluded?|learn(?:ed)?|found|observed|saw)\b)", re.I)
_EMBEDDED = re.compile(rf"\b(?:when|while|if|where|after|before|unless|because) {_PERSONAL}{_RESEARCH_VERB}\b")


def research_text(text):
    """Return the economic content. Keep all qualifiers and structured input."""
    cleaned = _REMEMBER.sub(" ", " ".join(text.split()))
    if re.match(r"what did (?:our|the) .*\b(?:study|analysis|test)\b", cleaned, re.I):
        cleaned = re.sub(r"\bconclude\b(?=\s*[?!.]?$)", "", cleaned, flags=re.I)
    cleaned = _PAST_CHOICE.sub(_chosen_control, cleaned)
    return " ".join(cleaned.split()).strip(" ,:;") or text


# Ordered grammar for economic roles. Both questions and saved fields use it.
_OPEN = r"(?:today(?: s)? )?(?:open(?:s|ed|ing)?)(?: prices?)?"
_PRIOR_CLOSE = r"(?:prior|previous|yesterday(?: s)?|last) clos(?:e|ing)(?: prices?)?"
_CLOSE = rf"(?:{_PRIOR_CLOSE}|clos(?:e|ing)(?: prices?)?)"
_JUMP = r"(?:jumps?|gaps?|dislocations?|discontinuit(?:y|ies)|repricings?)"
_PEER = r"(?:stocks?|shares?|equities|firms?|companies|names?|peers?|controls?|twins?|benchmarks?|samples?)"
_HORIZON = r"(?:next|following|subsequent) (?:trading )?(?:day |session )?clos(?:e|ing (?:bell|price))"
_RULES = (
    # Comparator roles. A zero cost, duration or threshold is not a control.
    (r"(?:compared|in comparison) (?:with|to)", "versus"),
    (r"(?:benchmarked )?(?:using|used|use|against|vs|versus|relative to) (?:a )?(?:fixed )?"
     r"(?:zero|no change)(?! (?:costs?|fees?|slippage|bps?|basis|percent|days?|rates?))"
     r"(?: (?:baseline|reference|comparator|benchmark))?", "zero benchmark"),
    (r"(?:zero|no change) (?:baseline|reference|comparator)", "zero benchmark"),
    (r"(?:including )?(?:every|each|all) (?=(?:overnight|opening|events?|gaps?|stocks?|shares?|equities)\b)", "all "),
    (r"(?:tell|show|remind|give) us(?= (?:about|what|the)|$)", ""),
    # Boundary prices define an opening gap. Preserve e.g. the size, direction
    # and any selection criterion outside those boundaries.
    (r"(?:share|stock) prices? (?=open)", "equity "),
    (r"following (?!(?:the )?(?:trading |session |calendar )?(?:day|close|session))", "after "),
    (r"(no|zero) control group", r"\1 control"),
    (rf"(?:jumps?|gaps?) between {_CLOSE} and {_OPEN}", "overnight gap"),
    (rf"{_OPEN} (?:versus|vs|(?:far )?away from|off) (?:the |their )?{_PRIOR_CLOSE}(?: {_JUMP})?", "overnight gap"),
    (rf"{_CLOSE} to {_OPEN}(?: {_JUMP})?", "overnight gap"),
    (rf"(?:overnight|{_OPEN}) (?:prices? )?{_JUMP}", "overnight gap"),
    (rf"(?:prices? )?{_JUMP} (?:overnight|at (?:the )?open)", "overnight gap"),
    (r"(?:jumping|jumped|gapping|gapped|gaps?) at (?:the )?open", "overnight gap"),
    (r"gapp(?:ing|ed)", "gap"),
    (r"(?:company|corporate|quarterly|financial) results?(?: announcements?)?", "earnings announcement"),
    (r"interest rate decisions?", "rate decision"),
    (r"post earnings(?= (?:overnight )?gaps?)", "earnings only"),
    (r"earnings (?:window|dates?|days?)", "earnings only"),
    # Match the relation and object together. A named modifier like
    # 'size' or 'beta' remains visible to the comparison.
    (rf"(?:adjusted for |matching |outperform(?:ed|s)? |(?:using|used|use) (?:a |the )?)?(?:comparable|similar|matched|paired) {_PEER}"
     r"(?: (?:as (?:the |a )?)?(?:baseline|counterfactual))?", "matched control"),
    (r"twins? names?", "matched control"),
    (r"(?:peer|control) (?:group(?: baseline)?|adjust(?:ment|ed)|match(?:ing|ed))", "matched control"),
    (r"(?:subtracting|net of|less) (?:the )?(?:peer|control) returns?", "matched control"),
    (r"(?:against|versus|vs|relative to|with|using) (?:their |the )?peers?", "matched control"),
    (r"after removing matched controls?", "matched control"),
    (r"(?:measure[ds]?|held|holding|exit(?:s|ed|ing)?) (?:at |through |until |to )?(?:the )?(?=next |following |subsequent )", ""),
    (rf"(?:ending (?:at |on )?(?:the )?)?{_HORIZON}(?: (?:exit|horizon|price))?", "next close"),
    (r"(?:subsequent )?(?:one|1) (?:trading )?session(?: horizon)?", "1 day"),
    (r"follow through|keep (?:the |that )?move|lasts?(?= (?:until|through|to) )", "persist"),
    (r"prices? (?:response|reaction)", "reaction"),
    (r"performance", "return"),
    (r"at the money", "atm"),
    (r"(?:out of sample|held out|hold out)", "holdout"),
    (r"in sample", "training"),
)
_PHRASES = [(re.compile(rf"\b(?:{pattern})\b"), replacement) for pattern, replacement in _RULES]


# Only resolve a parenthetical retrospective correction between two distinct
# complete controls. Preserve negatives in change requests and saved fields.
_COMPARATOR = rf"(?:matched {_PEER}|zero(?: benchmark)?|sector benchmark|market benchmark)"
_PAST_CHOICE = re.compile(
    rf"\bused (?:a |the )?({_COMPARATOR}), not (?:the |a )?({_COMPARATOR})(?=[,?.!;]|$)", re.I)


def _chosen_control(match):
    if match[1].split()[0].casefold() == match[2].split()[0].casefold():
        return match[0]
    return "used " + match[1]


def normalize(text):
    finance = bool(re.search(r"\b(?:stocks?|shares?|equit(?:y|ies)|market|trading|returns?|prices?|earnings|overnight|opening|peers?|index|options?|volatility|bps|forex|bonds?|futures|commodities|crypto|sp500|spy|gaps? (?:up|down|revert\w*|persist\w*))\b", text))
    generic_rules = (r"(?:compared|in comparison) (?:with|to)",
                     r"(?:tell|show|remind|give) us(?= (?:about|what|the)|$)",
                     r"following (?!(?:the )?(?:trading |session |calendar )?(?:day|close|session))",
                     r"(?:out of sample|held out|hold out)", r"in sample")
    for (pattern, replacement), (source, _) in zip(_PHRASES, _RULES):
        if finance or source in generic_rules:
            text = pattern.sub(replacement, text)
    return " ".join(text.split())


# Explicit field values are constraints, including on a verbatim title. Never
# compare a bag of words here: "before", "after", signs, order and IDs matter.
_TEXT = {"question", "hypothesis", "universe", "population", "event_definition",
         "window", "metric", "benchmark_description"}


def agrees(field, value, saved):
    if saved in (None, "", [], {}):
        return False
    # A caller may specify only the comparator, method module or coverage
    # start. Every supplied component must agree, including nested IDs.
    if isinstance(value, dict) and isinstance(saved, dict):
        return bool(value) and all(key in saved and agrees(key, part, saved[key])
                                   for key, part in value.items())
    if field == "round_trip_cost" and not isinstance(value, bool) and not isinstance(saved, bool):
        try:
            left, right = Decimal(str(value)), Decimal(str(saved))
            return left.is_finite() and right.is_finite() and left == right
        except InvalidOperation:
            pass  # A descriptive cost still needs an exact match.
    if field in _TEXT and isinstance(value, str) and isinstance(saved, str):
        return " ".join(value.casefold().split()) == " ".join(saved.casefold().split())
    return type(saved) is type(value) and saved == value


# These cues describe the likely role of unexplained words. They do not
# establish that the value of a field changed.
_DIMENSIONS = {
    "analysis_method": r"regressions?|ols|winsori[sz]\w*|bootstrap\w*|medians?|trimmed|weighted|weighting|estimator|difference in differences|method(?:ology)?",
    "unit": r"bps?|basis points?|percent(?:age points?)?|iv points?|dollars?|cents?|ticks?",
    "metric": r"conversion rates?|activation rates?|click[ -]through rates?|latenc(?:y|ies)|throughput|error rates?|retention rates?|realized volatility|realised volatility|variance|turnover|median|drawdown|hit rate|log returns?|vwap|spread|pnl|volume",
    "benchmark": r"benchmark\w*|controls?|matching|counterfactual|peer\w*|adjustment|neutral|baseline|comparators?",
    "round_trip_cost": r"costs?|commissions?|slippage|fees?|bid ask|friction\w*",
    "dataset_id": r"snapshots?|datasets?|data|vendors?|vintage|samples?|coverage|history|panels?",
    "window": r"hours?|days?|sessions?|minutes?|weeks?|months?|quarters?|horizon|holding|exit|close|intraday",
    "partition": r"training|holdout|split|cutoff|validation set",
    "population": r"only|excluding|exclude|subset|cohort|filter\w*|caps?|deciles?|quintiles?|percentile\w*",
    "universe": r"countries|country|geography|universe|market|exchange|listed",
}
_CUES = {field: re.compile(rf"\b(?:{pattern})\b") for field, pattern in _DIMENSIONS.items()}


def residual_fields(words, unknown):
    """Label unresolved words locally. A nearby cue is a hint, never proof."""
    fields = set()
    for i, word in enumerate(words):
        if word not in unknown:
            continue
        direct = {key for key, cue in _CUES.items() if cue.fullmatch(word)}
        if direct:
            fields.update(direct)
            continue
        context = " ".join(words[max(0, i-2):i+3])
        fields.update(key for key, cue in _CUES.items() if cue.search(context))
    return fields


_COUNTS = {"one": "1", "two": "2", "three": "3", "five": "5", "ten": "10",
           "twenty": "20", "thirty": "30", "sixty": "60"}


def _day_counts(text):
    return {_COUNTS.get(number, number) for number in re.findall(
        r"\b(\d+|" + "|".join(_COUNTS) + r") (?:trading )?(?:days?|sessions?)\b", text)}


def _directions(text):
    return {direction for direction, pattern in (
        ("continuation", r"\b(?:persist\w*|continuation|continue\w*|extend\w*)\b"),
        ("reversal", r"\b(?:rever[st]\w*|fill\w*|fade\w*)\b"),
    ) if re.search(pattern, text)}


def contrasts(query, saved, hypothesis):
    """Return categorical restrictions hidden by broader retrieval concepts."""
    # A research action inside a condition is part of the event even if the
    # verb is normally a lookup cue or stop word.
    if set(_EMBEDDED.findall(query)) - set(_EMBEDDED.findall(saved)):
        yield "event_definition"
    requested_days, saved_days = _day_counts(query), _day_counts(saved)
    if saved_days and requested_days - saved_days:
        yield "window"
    # A two-sided question about the response can cover its opposite.
    # A directional hypothesis or explicit restriction is a separate claim.
    requested = _directions(query)
    prior = _directions(hypothesis)
    if (requested and prior and requested.isdisjoint(prior)) or (
            len(requested) > 1 and re.search(r"\b(?:rather than|instead of)\b", query)):
        yield "hypothesis"
    groups = (
        ("event_definition", r"hikes?|cuts?|upgrades?|downgrades?|dividends?|mergers?|splits?|ipos?|buybacks?|cpi|pce|payrolls?|jobless|unemployment|surprises?|inclusions?|additions?|deletions?"),
        ("hypothesis", r"not|never|opposite|contrary|negative|positive|increase\w*|decrease\w*|higher|lower|upward|downward"),
        ("population", r"(?:up|down) only|only (?:up|down)|positive gaps?|negative gaps?|excluding|except"),
        ("window", r"before|pre|calendar"),
        ("benchmark", r"without (?:a |the )?(?:match\w*|peers?|controls?|benchmark\w*)"),
        ("metric", r"realized|realised|implied|atm|otm|itm"),
    )
    for key, pattern in groups:
        regex = rf"\b(?:{pattern})\b"
        if set(re.findall(regex, query)) - set(re.findall(regex, saved)):
            yield key
