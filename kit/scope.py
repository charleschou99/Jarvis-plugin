"""Finance-only scope: what Jarvis accepts as new research, and why it refuses the rest.

Every caller that would save, approve, order, run or promote work asks ``check`` before it writes.
The market comes from structure: the topic, an optional ``market`` field and a universe that says what
trades. Text is read only for a contradiction, such as a blood pressure measured in "US equities".
Work that runs must also match a cataloged method exactly: implementation, measure, unit, inputs, source.

This cannot stop a deliberate mislabel. A question about bees filed under US equities passes, and so
does a dataset of hospital readings described as option quotes. The person who approves the brief and
registers the source has to catch that. So the registration can say what trades in the file, it has to fit
the topic, and nothing is validated on data that does not say it.

Reading old records never comes through here. A refusal writes at most one row to its own table.
"""
from contextlib import contextmanager, suppress
from pathlib import Path
import re
import sqlite3

from .store import digest, encode, now

SUPPORTED_TOPICS = ("index-options", "equity-events")
HISTORY_TOPICS = ("software-ab", "general")
# A pair is fx only between listed currencies (gold and silver included), so a coin nobody listed is never taken for one.
_CURRENCY = ("(?:USD|EUR|JPY|GBP|CHF|AUD|NZD|CAD|SEK|NOK|DKK|CNY|CNH|HKD|TWD|KRW|SGD|INR|IDR|MYR|THB|PHP|VND|PKR|AED|SAR|QAR|KWD|ILS|TRY|EGP|NGN|KES|ZAR"
             "|PLN|CZK|HUF|RON|BGN|ISK|RUB|UAH|KZT|MXN|BRL|CLP|COP|PEN|ARS|UYU|XAU|XAG)")
_COIN = "(?:W?BTC|XBT|W?ETH|SOL|XRP|BNB|ADA|DOGE|LTC|BCH|DOT|AVAX|TRX|XLM|LINK|TON|XMR|UNI|ETC|ATOM|FIL|NEAR|SHIB)"
# A listed company or fund that deals in crypto is an equity or an ETF, not a crypto asset.
_NOT_COMPANY = (r"(?![- ](?:miners?|mining|exchange operators?|brokers?|treasury|etfs?|etps?|funds?|compan(?:y|ies)|firms?|stocks?|shares|names)\b)")
# How a text names each asset class. (?-i:...) keeps a ticker in capitals.
ASSET_CLASSES = {
    "equities": r"equities|stocks(?! (?:levels?|of|out|rooms?)\b)|(?:common|single|listed|preferred)[- ]stock|share prices?|adrs?|reits?"
                r"|(?:a|the|each|its|their) stock(?! (?:levels?|of|out|rooms?|images?|photos?)\b)|(?:large|mid|small|mega|micro)[- ]caps?"
                r"|stock (?:prices?|returns?|markets?|splits?|buybacks?|moves?|reactions?)|(?-i:[A-Z]{1,5}) (?:shares|stock)",
    "etfs": r"etfs?|exchange[- ]traded (?:funds?|products?)|closed-end funds?|(?-i:SPY|QQQ|IWM)",
    "equity-indexes": r"s&p(?: ?\d+)?|nasdaq(?:[- ]?100)?|russell \d+|dow (?:jones|30)|the dow|(?-i:SPX|NDX|RUT)|msci|ftse|stoxx|nikkei|hang seng"
                      r"|(?:cash|equity|stock|sector)[- ]ind(?:ex|exes|ices)|index (?:funds?|futures|additions?|deletions?|members?|constituents?)",
    "listed-options": r"(?:index|equity|stock|etf|listed|weekly|monthly|atm|otm|(?-i:[A-Z]{1,5}))[- ](?:options?|calls|puts)|options? on"
                      r"|options? (?:prices?|premiums?|chains?|volumes?|markets?|sellers?)|implied vol\w*|straddles?|strangles?|0dte",
    "volatility-futures": r"(?-i:V?VIX)|vstoxx|volatility (?:futures|index)",
    "commodities": r"commodit(?:y|ies)|crude(?: oil)?|wti|brent|(?:natural gas|gold|silver|copper|corn|wheat|soybean|oil) (?:futures?|prices?)|bullion",
    "rates": r"treasur(?:y|ies)|(?:government|sovereign|municipal) bonds?|(?:bund|gilt|10-year|2-year) yields?|yield curve|swap rates?",
    "credit": r"credit (?:spreads?|default swaps?|markets?|ind(?:ex|exes|ices))|cds|corporate bonds?|(?:high[- ]yield|investment[- ]grade) (?:bonds?|debt|credit|spreads?)",
    "fx": r"fx|foreign exchange|currenc(?:y|ies)|exchange rates?|(?-i:" + f"{_CURRENCY}/?(?:USD|JPY)|USD/?{_CURRENCY})",
    "crypto": r"(?:crypto(?:currenc(?:y|ies)|[- ]?assets?)?|bitcoin|ethereum|solana|dogecoin|litecoin|stablecoins?|altcoins?"
              # A few coins are known by their ticker alone. Any other needs a pair, because SOL, ADA or DOT also mean other things.
              r"|(?-i:BTC|XBT|ETH|XRP|USD[TC]"
              + f"|{_COIN}[/-]?(?:{_CURRENCY}|{_COIN}|USD[TC])|{_CURRENCY}[/-]?{_COIN}|[A-Z0-9]{{2,10}}[/-]?USD[TC]))" + _NOT_COMPANY,
}
# Choices that people or patients make, not contracts.
_CHOICES = "treatment therapy surgical medical care drug diet dietary food menu payment delivery shipping travel housing heating career".split()
# Forms that say something trades without saying what industry or market it is in.
_LISTING = ("".join(f"(?<!{word} )" for word in _CHOICES) + r"options|(?:\w+-)?listed(?! (?:buildings?|above|below)\b)|publicly[- ](?:traded|listed)|(?:members|constituents|components) of (?:\S+ ){0,3}ind(?:ex|ices)"
            r"|(?-i:US|UK|EU) markets?(?! (?:for|of)\b)|constituents|(?-i:[A-Z]{3,})(?: \d+)? (?:members|components)|shares|securities|futures|bonds|ipos?|(?-i:NYSE|TSX|LSE|ASX)")
# What only a study of people or processes measures. An industry is never evidence of another field:
# airlines, hospitals, software and crops all have listed companies.
_MEASURED = (r"blood (?:pressure|glucose|sugar)|systolic|diastolic|cholesterol|heart rates?|symptoms?|fever|(?:test|exam|reading|maths?) (?:scores?|results?|grades?)"
             r"|(?:conversion|open|bounce) rates?|click-?through|(?<!share )(?<!currency )conversions?(?! (?:premium|price|ratio)s?\b)|sign-?ups?|page views?|likes(?=[?.]|$)"
             r"|(?:infection|mortality|survival|accident|attendance|dropout) rates?|sleep\w*|yields? per (?:hectare|acre|plot|plant)|crop yields?|latency|(?:response|commut\w+|wait\w*|load|reaction|queue|journey) times?|battery life|defects?|air quality"
             r"|patients|wards?|(?:treatment|control) (?:arm|group|date)|arm (?:\d|[a-z])|variant [ab]|students|pupils|children|voters|visitors|shoppers"
             r"|(?<!market )participants|respondents|interview\w*|cyclists|nurses|teachers|commuters")


def _words(pattern):
    return re.compile(rf"(?<!\w)(?:{pattern})(?!\w)", re.I)


_CLASS = {name: _words(pattern) for name, pattern in ASSET_CLASSES.items()}
_TRADED, _OUTSIDE = _words("|".join((*ASSET_CLASSES.values(), _LISTING))), _words(_MEASURED)
_MEMBERS = _words(r"members|constituents|components|companies|firms|names|stocks")
_COMPANY = r"(?:makers?|compan(?:y|ies)|firms?|stocks?|shares|names|operators|providers|manufacturers|vendors|chains|publishers|platforms)\b"
# Places where such a quantity drives a market outcome instead of being the outcome.
_DRIVER = re.compile(r"(?<!^)\b(?:after|before|when|once|if|as|because|following|around|ahead of)\b[^,]*$|\bwith [\w-]+ $"
                     r"|\b(?:whose|serving|treating|facing|react\w* to|respond\w* to|exposed to) (?:[\w-]+ )?$", re.I)
# In a question only the clearest listing form counts, because "shares" and "listed" are also ordinary verbs.
_ASKED = _words(r"\w+-listed|publicly[- ](?:traded|listed)|(?:in|of|for|among|across|do|does|did) listed(?! (?:buildings?|on|in|as|by|first)\b) \w+")
_SUBJECT = re.compile(rf"\b{_COMPANY}", re.I)
_OPENING = re.compile(r"(?:after|before|when|once|if|as|because|following)\b[^,]*$", re.I)
_DESCRIBES = re.compile(rf"[- ](?:[\w-]+ )?{_COMPANY}| of (?:{'|'.join(ASSET_CLASSES.values())}|preferred|debt|notes)", re.I)
_CHANGES = re.compile(r"\b(?:rais|lower|reduc|cut|improv|increas|chang|affect|shorten|lift|boost|get|gain|ha[sv]|win)(?:e?s|e|ed|ing|t?ing)?(?: [\w-]+){0,2} $", re.I)
_CAUSES = re.compile(rf"(?i:.*?\b(?:hurt|lift|move|affect|predict|drive|help|lead|hit|boost|weigh on|precede|explain)s? )(?:.*(?i:\b(?:{_COMPANY}|\w{{3,}}[eo]rs\b))|[A-Z])")


def _outside(text):
    """A nonfinance quantity or subject that the text is about, or None. The cause of a market move is fine.

    A company named before the quantity is the subject, unless it is said to change the quantity.
    """
    for sentence in re.split(r"(?<=[.?!])\s+", text):
        for found in _OUTSIDE.finditer(sentence):
            before, after = sentence[:found.start()], sentence[found.end():]
            company = _SUBJECT.search(before) and not _CHANGES.search(before)
            if not (company or _DRIVER.search(before) or _OPENING.match(before) and "," in after or _DESCRIBES.match(after) or _CAUSES.match(after)):
                return found.group()
    return None


# Each family names a market measure and the units that can state it.
_MONEY = r"points?|percent(?:age)?(?: points?)?|%|pp|bps?|basis points?|usd|eur|gbp|jpy|dollars?|cents?|ticks?"
MEASURES = {
    "volatility": (_words(r"implied vol\w*|ivs?|(?:realized|historical)? ?volatilit\w+|vol|skew|variance|term structure"),
                   _words(r"(?:iv|vol\w*|vix|variance|index) points?|percent(?:age points?)?|%|pp|bps?|basis points?|points?")),
    "return": (_words(r"returns?|drift|alpha|p&l|drawdowns?|(?:out|under)performance"), _words(_MONEY + r"|decimal|fraction|ratio")),
    "price": (_words(r"prices?|gaps?|premiums?|basis|roll|carry|discount to nav|net asset value"),
              _words(_MONEY + r"|decimal|fraction(?: of \w+)?|proportion|ratio")),
    "spread": (_words(r"spreads?|yields?|swap rates?|exchange rates?"), _words(_MONEY)),
    "liquidity": (_words(r"(?:trading|option|share|dollar)? ?volumes?|turnover|open interest|liquidity|market depth|order imbalances?|short interest"),
                  _words(_MONEY + r"|shares|contracts|lots|notional|ratio|fraction")),
}

# A method enters this catalog through code review. "approved" methods can support a validated
# conclusion. A "challenge" method is a test input: synthetic evidence only, never validated.
METHODS = {
    "paired_event_change": {
        "id": "paired-event-change", "version": "1", "status": "approved", "name": "paired event change",
        "implementations": ("18dec6d9fce7ec45984c80967666f23157874f69f65d848100d185ad4255a57a",),
        "asset_classes": tuple(ASSET_CLASSES), "families": tuple(MEASURES), "benchmarks": ("matched_control", "zero"),
        "roles": ("event_id", "cohort"), "column_roles": ("before", "after"), "split": "chronological",
        "evidence": ("synthetic", "operator_registered")},
    "daily_range_gap": {
        "id": "daily-range-gap", "version": "1", "status": "approved", "name": "daily cash-index range gap",
        "implementations": ("d43511e33a781599b03bd6664de5a76edb2d2faec33de29b44535f11ffb9682a",),
        "asset_classes": ("equity-indexes", "equities", "etfs"), "measure": "daily cash-index range-gap fill rate",
        "units": ("fraction of events", "percent"), "benchmarks": ("zero",),
        "roles": ("open", "high", "low"), "column_roles": ("session_column",), "split": "chronological",
        "evidence": ("synthetic", "operator_registered")},
    "held_windows": {
        "id": "held-windows", "version": "1", "status": "challenge", "name": "held windows, a test method",
        "implementations": ("5e121d6a10414cb8f8b390a0f5a41fc5d68abb7d469500699e23a1fc13237b19",),
        "asset_classes": ("equity-indexes",),
        "measure": "Index return over a hold of 5 sessions: exit close minus entry close, minus the round-trip cost.",
        "units": ("index points",), "benchmarks": ("control_group",),
        "roles": ("entry_close", "exit_close"), "column_roles": ("entry_column", "session_column"),
        "split": "chronological", "evidence": ("synthetic",)},
}
TOPIC_ASSETS = {"index-options": ("listed-options", "equity-indexes", "equities", "etfs", "volatility-futures"),
                "equity-events": ("equities", "etfs", "equity-indexes")}
SUPPORTED = ("Jarvis takes event studies and daily range-gap studies of traded markets, under the topic "
             + ", ".join(SUPPORTED_TOPICS) + " or a custom topic with a declared market ("
             + ", ".join(ASSET_CLASSES) + ").")


class ScopeError(ValueError):
    """A refusal with a stable reason code. The message names what to change, never the full request."""
    def __init__(self, code, problem, fix=SUPPORTED, lead="Outside Jarvis's finance-only scope."):
        super().__init__(f"{lead} {problem} {fix}")
        self.code, self.recorded = code, False


@contextmanager
def guard(state, action, **subject):
    """Record a refusal once, by IDs and digests, then let it through. An unwritable log still refuses."""
    try:
        yield
    except ScopeError as exc:
        if not exc.recorded:
            exc.recorded = True
            with suppress(sqlite3.Error, OSError):
                _record(state, action, exc.code, {key: value for key, value in subject.items() if _is_id(value)})
        raise


def _is_id(value):
    """A caller can put any text where an ID belongs. Only something shaped like one is kept."""
    return type(value) is int or isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value) is not None


def folder(db):
    """The state directory of an open journal, for callers that were given only the journal."""
    return Path(db.db.execute("PRAGMA database_list").fetchone()["file"]).parent


def _record(state, action, code, subject):
    Path(state).mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(Path(state) / "scope-denials.sqlite3", timeout=10)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS scope_denials (seq INTEGER PRIMARY KEY, at TEXT NOT NULL, "
                       "decision TEXT NOT NULL, action TEXT NOT NULL, reason TEXT NOT NULL, subject TEXT NOT NULL)")
            for change in ("UPDATE", "DELETE"):
                db.execute(f"CREATE TRIGGER IF NOT EXISTS scope_denials_no_{change.lower()} BEFORE {change} ON scope_denials "
                           "BEGIN SELECT RAISE(ABORT, 'Scope denials are append-only.'); END")
            db.execute("INSERT INTO scope_denials(at,decision,action,reason,subject) VALUES (?,'denied',?,?,?)",
                       (now(), action, code, encode(subject)))
    finally:
        db.close()


def fingerprint(value):
    """Name a request in the denial log without keeping its words."""
    try:
        return digest(value)
    except (TypeError, ValueError):
        return None


# --- Topics -------------------------------------------------------------------------------------

def asset_classes(value):
    if (not isinstance(value, (list, tuple)) or not value or len(set(map(str, value))) != len(value)
            or any(item not in ASSET_CLASSES for item in value)):
        raise ScopeError("market_invalid", "The market declaration must be a list of asset classes.",
                         "Choose from " + ", ".join(ASSET_CLASSES) + ".")
    return [item for item in ASSET_CLASSES if item in value]


def declare(name, scope, market=None, defaults=None):
    """The market of a new custom topic: stated, or read from a scope that names its instruments."""
    text = f"{name}. {scope}"
    if _outside(text):
        raise ScopeError("topic_subject", "This topic describes another field.")
    method = (defaults or {}).get("analysis_method")
    if method:
        cataloged(method)
    if market is not None:
        return asset_classes(market)
    # Earnings, dividends, buybacks and listings are events of listed companies.
    found = named(text) or ({"equities"} if _words(r"earnings|dividends?|buybacks?|ipos?").search(text) else set())
    if not found:
        raise ScopeError("market_missing", "The topic's name and scope do not say which market it covers.",
                         "Add market, a list from " + ", ".join(ASSET_CLASSES) + ".")
    return [item for item in ASSET_CLASSES if item in found]


def topic_assets(topic_id, *markets):
    """The asset classes new work may use under a topic, or the reason it takes none."""
    if topic_id in TOPIC_ASSETS:
        return TOPIC_ASSETS[topic_id]
    if topic_id in HISTORY_TOPICS:
        raise ScopeError("topic_history_only", f"The {topic_id} topic is kept for reading earlier research and takes no new work.",
                         "Save the idea under a supported topic. If it was saved under this one before, name that profile in distinct_from. " + SUPPORTED)
    market = next((item for item in markets if item is not None), None)
    if market is None:
        raise ScopeError("topic_undeclared", f"The custom topic {topic_id} has no market declaration, so it can be read but takes no new work.",
                         "Create the topic again with the same ID, name and scope plus market, a list from "
                         + ", ".join(ASSET_CLASSES) + ".")
    return asset_classes(market)


def no_topic():
    return ScopeError("no_topic", "No topic was given, and the request does not match a supported design exactly.",
                      "Name a topic. " + SUPPORTED)


# --- One design ---------------------------------------------------------------------------------

def named(text):
    """Asset classes a text names. An option on a stock names both, and the members of an index are equities."""
    found = {name for name, pattern in _CLASS.items() if pattern.search(text)}
    return found | {"equities"} if "equity-indexes" in found and _MEMBERS.search(text) else found


def module_name(method):
    module = method.get("module")
    return "paired_event_change" if module is None and method.get("id") == "paired-event-change" else module


def cataloged(method):
    """The catalog entry for a method, or None for a described method that nobody has installed."""
    if not isinstance(method, dict):
        raise ScopeError("method", "The analysis method is not readable.")
    module = module_name(method)
    if module is None:
        return None
    entry = METHODS.get(module) if isinstance(module, str) else None
    if entry is None:
        raise ScopeError("method", "This analysis method is not in the catalog of financial methods.",
                         "Use " + ", ".join(key for key, value in METHODS.items() if value["status"] == "approved")
                         + ", or describe a proposed method without a module.")
    bound = method.get("implementation_sha256")
    if bound is not None and bound not in entry["implementations"]:
        raise ScopeError("method_version", f"The installed implementation of {entry['name']} differs from the cataloged version.",
                         "Restore the shipped recipe, or review the new version and add it to kit/scope.py.")
    return entry


def _text(value):
    if isinstance(value, dict):
        return ". ".join(_text(item) for item in value.values())
    if isinstance(value, list):
        return ". ".join(_text(item) for item in value)
    return value.strip() if isinstance(value, str) else ""


def _columns(method):
    names = [*(method.get("required_inputs") or []), *(method.get(key) for key in ("before", "after", "user_column", "outcome_column"))]
    return ". ".join(name.replace("_", " ") for name in names if isinstance(name, str))


# The event is left out: a failed trial in patients is an ordinary event for a drug maker's shares.
ROLES = (("question", "question"), ("hypothesis", "hypothesis"), ("universe", "universe"), ("population", "population"),
         ("window", "window"), ("test", "test"), ("deliverable", "deliverable"), ("benchmark", "benchmark"), ("benchmark_description", "benchmark"))


def check(research, assets, *, defaults=None, executing=False):
    """Decide one design. Raise ScopeError, or return the catalog entry (None while a method is only proposed).

    The market comes from structure: the topic, the optional ``market`` field, and a universe that says
    what trades. The words of the question are read only for a contradiction, never for proof.
    ``defaults`` are the topic's own settings, which say nothing about what the researcher wants.
    ``executing`` adds what a calculation needs: a cataloged method with its exact measure, unit and inputs.
    """
    defaults = defaults or {}
    method = research.get("analysis_method") or {}
    entry = cataloged(method) if method else None
    if executing and entry is None:
        raise ScopeError("method", "No cataloged financial method is attached to this work.")
    texts = {key: _text(research.get(key)) for key in (*dict(ROLES), "metric", "unit")}
    proposed = "" if entry else _text({name: method.get(name) for name in ("name", "method")})
    typed = research.get("specification") if isinstance(research.get("specification"), dict) else {}
    ideas = [("specification", _text({key: value for key, value in clause.items() if key != "kind"})) for name in ("mechanism", "falsifier", "assumptions")
             if isinstance(clause := typed.get(name), dict)]
    for label, text in (*((label, texts[key]) for key, label in ROLES), *ideas, ("input columns", _columns(method)), ("proposed method", proposed)):
        if found := _outside(text):
            raise ScopeError("subject", f"The {label} measures or studies something outside financial markets: {found}.",
                             "Study what a traded instrument does, such as its return, price or volatility.")
    if found := _OUTSIDE.search(texts["metric"]):
        raise ScopeError("measure", f"The measure is not a market measure: {found.group()}.",
                         "Use a measure of a traded instrument, such as its return, price, spread, volatility or volume.")

    allowed = [item for item in assets if not entry or item in entry["asset_classes"]]
    if research.get("market"):
        market = asset_classes(research["market"])
        if set(market) - set(assets):
            raise ScopeError("market_outside_topic", f"The market {', '.join(market)} is not within this topic, which covers {', '.join(assets)}.",
                             "Correct market, or use a topic that covers it.")
        allowed = [item for item in allowed if item in market]
    stated = {key: texts[key] for key in ("question", "hypothesis", "universe", "population") if texts[key] != _text(defaults.get(key))}
    group = ". ".join(stated[key] for key in ("universe", "population") if stated.get(key))
    found = named(group)
    # A question that names an instrument of this topic needs no separate universe. One that names
    # another market may only mention a driver, such as crude for airlines, so it gets the question back.
    asked = "" if group else ". ".join(stated[key] for key in ("question", "hypothesis") if stated.get(key))
    if not (research.get("market") or named(asked) & set(allowed) or _ASKED.search(asked) or _TRADED.search(group)):
        raise ScopeError("securities", "Which securities is this about?",
                         "State the universe, for example US-listed airlines or S&P 500 index options, or set market.")
    if not allowed or found and not found & set(allowed):
        fits = [topic for topic, classes in TOPIC_ASSETS.items() if found & set(classes) and set(classes) != set(assets)]
        raise ScopeError("asset_class", f"This work is about {', '.join(sorted(found)) or 'a market'}, which its topic, market and method do not cover together.",
                         "Use the topic " + " or ".join(fits) + "." if fits else "Use a custom topic that declares that market.")

    metric, unit = texts["metric"], texts["unit"]
    exact = entry is not None and bool(metric) and metric == (entry.get("measure") or method.get("measure"))
    if exact:
        families = [name for name in entry.get("families", ()) if MEASURES[name][0].search(metric)]
        if "families" in entry and not families:
            raise ScopeError("measure", f"The {entry['name']} method does not cover this measure.", "It covers " + ", ".join(entry["families"]) + ".")
        if unit and not (unit in entry["units"] if "units" in entry else any(MEASURES[name][1].search(unit) for name in families)):
            raise ScopeError("unit", "The unit cannot state this measure.", "Use " + " or ".join(entry.get("units", ("the measure's own unit, such as IV points or percentage points",))) + ".")
    if executing:
        _executable(research, method, entry, metric, unit, exact, texts)
    return entry


def _executable(research, method, entry, metric, unit, exact, texts):
    if not (texts["universe"] or texts["population"]):
        raise ScopeError("population", "The work names no population.", "Save a revision that states it.")
    # A blank or different measure is a mismatch between the brief and its method. The readiness check
    # reports that in its own words, so only a measure that does match is judged here.
    if exact and not unit:
        raise ScopeError("unit", "The work names no unit.", "Save a revision that states it.")
    rule = research.get("benchmark")
    if exact and isinstance(rule, dict) and rule.get("kind") not in entry["benchmarks"]:
        raise ScopeError("benchmark", f"The {entry['name']} method does not support this benchmark.",
                         "Use " + " or ".join(entry["benchmarks"]) + ".")
    inputs = method.get("required_inputs")
    if exact and isinstance(inputs, list):
        missing = [role for role in entry["roles"] if role not in inputs] + [
            role for role in entry["column_roles"] if method.get(role) not in inputs]
        if missing:
            raise ScopeError("inputs", f"The {entry['name']} method is missing its input roles: {', '.join(missing)}.",
                             "Copy the method settings from jarvis_get_example or the recipe file.")


def check_theme(theme):
    """A discovery theme is broad by design, so only one about another field is refused."""
    if isinstance(theme, str) and _outside(theme):
        raise ScopeError("subject", "The discovery theme describes a subject outside financial markets.")


def check_source(entry, evidence):
    if evidence not in entry["evidence"]:
        raise ScopeError("source_class", f"The {entry['name']} method is a challenge input and runs on synthetic evidence only.",
                         "Register a synthetic snapshot, or use an approved method.")


def check_data(name, declared, assets):
    """What trades in a dataset, as the person who registered it says, has to fit the topic. Words of a question cannot show that."""
    if declared is not None and declared not in assets:
        raise ScopeError("source_market", f"The dataset {name} is registered as {declared}, and this topic covers {', '.join(assets)}.",
                         "Use data of this market, or save the idea under a topic that covers that one.", "The data does not fit the topic.")


def check_promotion(entry):
    if entry["status"] != "approved":
        raise ScopeError("challenge_promotion", f"The {entry['name']} method is a challenge input, so its result cannot be validated.",
                         "Record an inconclusive, unsupported or promising reading instead.")


def check_split(kind):
    if all(entry["split"] != kind for entry in METHODS.values()):
        raise ScopeError("split_kind", "No cataloged financial method splits observations by user.",
                         "Split market observations by date with training_through.")
