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
from collections import UserDict
from contextlib import contextmanager, suppress
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from . import methods
from .store import digest, encode, now

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "recipes" / "catalog.json"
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
_OPENING = re.compile(r"(?:after|before|when|once|if|as|because|following)\b[^,]*$", re.I)
_DESCRIBES = re.compile(rf"[- ](?:[\w-]+ )?{_COMPANY}| of (?:{'|'.join(ASSET_CLASSES.values())}|preferred|debt|notes)", re.I)
_CHANGES = re.compile(r"\b(?:(?:rais|lower|reduc|cut|improv|increas|chang|affect|shorten|lift|boost|get|gain|ha[sv]|win)(?:e?s|e|ed|ing|t?ing)?"
                      r"|(?:predict|foretell|explain|rank|(?<!in )order)s?)(?: (?!by\b)[\w-]+){0,2} $", re.I)
_CAUSES = re.compile(rf"(?i:.*?\b(?:hurt|lift|move|affect|predict|drive|help|lead|hit|boost|weigh on|precede|explain|rank|order)s? )(?:.*(?i:\b(?:{_COMPANY}|\w{{3,}}[eo]rs\b))|[A-Z])")
# "Retailers that lose visitors" are chosen by it. "The first by visitors" are ranked by it, and "wounds dressed by nurses" are not.
_RELATIVE = re.compile(r"\b(?:that|which|who|whose)(?: [\w-]+){1,2} (?:(?:the|more|most|fewer|many|few) )*$", re.I)
_RANKED = re.compile(r"(?:(?<!ed )(?<!en )|\b(?:rank|sort|order|group|divid|select|weight|pick|chos)(?:ed|en) )\bby (?:[\w-]+ ){0,4}$", re.I)
_WHOSE = re.compile(r"\bwhose (?:[\w-]+ ){1,3}(?:(?:the|more|most|fewer|many|few|best|worst|\w+est) )*$", re.I)
_RESULT = re.compile(r", (?:so|then|hence|therefore)\b.*")
_SIDE = re.compile(r"\b(?:after|before|when|while|if|as|because|since|during|with|than|that|which|who|whose)\b", re.I)
_BUSINESS = _words(r"buy\w*|bought|sell\w*|sold|sales?|spend\w*|spent|pay\w*|paid|trad(?:e[rsd]*|ing)|invest\w*|markets?|pric(?:e[sd]?|ing)|demand|profits?|revenues?|earnings?|margins?|budgets?|customers?|shareholders?")
_CORRELATION = re.compile(r"\bcorrelation\b.*?\b(?:of|between) .+ (?:with|and|to|against) (.+)", re.I)


def _market_measure(text):
    """Whether a text states a kind of return, price, spread, volatility or liquidity. A return to work is none."""
    text = re.sub(r"\breturns?(?= (?:to(?! (?:share|stock|bond)?holders)|visits?|home)\b)", "", text, flags=re.I)
    return any(pattern.search(text) for pattern, _ in MEASURES.values())


def _outside(text, heads=(), finance=False):
    """A nonfinance quantity or subject that is the outcome of the text, or None. What drives a market move, or ranks instruments, is fine.

    A company named before the quantity is the subject, unless it is said to change or predict the quantity.
    "Makers' patients" and "stock returns" name no company as the subject.
    ``heads`` are the nouns by which the universe calls its companies. ``finance`` says that other fields name what trades and a market measure.
    """
    subject = re.compile(rf"\b(?:{_COMPANY}|(?:{'|'.join(map(re.escape, heads)) or '(?!)'})\b)(?!['’]| (?:returns?|prices?|markets?|volumes?|volatility)\b)", re.I)
    for sentence in re.split(r"(?<=[.?!])\s+", text):
        for found in _OUTSIDE.finditer(sentence):
            before, after = sentence[:found.start()], sentence[found.end():]
            company = subject.search(before) and (not _CHANGES.search(before) or _RELATIVE.search(before))
            ranked = finance and (_RANKED.search(before) or _WHOSE.search(before) or (so := _RESULT.search(after)) and _market_measure(so[0]))
            later = _SIDE.split(after)[0]  # In "do visitors foretell share prices" the last quantity is the outcome.
            if not (company or ranked or _TRADED.search(later) and _market_measure(later) or _DRIVER.search(before)
                    or _OPENING.match(before) and "," in after or _DESCRIBES.match(after) or _CAUSES.match(after)):
                return found.group()
    return None


def _outside_measure(metric, heads):
    """The same for the measure itself. In "correlation of visitors with the later return" only what follows "with" is the outcome."""
    found = _OUTSIDE.search(metric)
    if not found or not _market_measure(metric):
        return found and found.group()
    if pair := _CORRELATION.search(metric):
        found = _OUTSIDE.search(pair[1])
        return found.group() if found else None if _market_measure(pair[1]) else metric
    return _outside(metric, heads, True)


# What follows these words says how the instruments were chosen, never what trades. "That are" goes on naming them.
_CHOSEN = re.compile(r"(?:^|[,(]?\s+)(?:(?:that|which)(?! (?:is|are|was|were)\b)|who|whose|where|with|without|by|than|after|before|when|while|if|because|except|excluding|against"
                     r"|(?!listed|traded|quoted)(?:\w+(?:ed|en)|held|bought|sold) (?:by|on|to|for|from|against|with)|(?<=[a-z]s )(?!trading)[a-z]+ing)\b", re.I)
_PLACE = re.compile(r"\s+(?:of|on|in|at|from|for|to|during|over|across|around|near|within|between|since|through|under)\b", re.I)
_LISTED = _words(r"(?:\w+-)?listed(?! (?:buildings?|above|below)\b)|publicly[- ](?:traded|listed)")
_INSTRUMENT = _words("|".join((*ASSET_CLASSES.values(), _LISTING, r"contracts?|spot|pairs?|coins?|tokens?|swaps?|forwards?|notes?|bills?|yields?|spreads?|prices?|curves?|indexes|indices")))
_AGENT = _words(rf"{_COMPANY}|\w{{3,}}[eo]rs")
_OWN = set(ASSET_CLASSES) & {"equities", "etfs", "equity-indexes", "listed-options"}  # What a listed company itself has or belongs to.


def _phrases(text):
    """The part of each sentence that says what trades, without how it was chosen."""
    return [kept for part in re.split(r"(?<=[.;?!])\s+", text) if (kept := part[:found.start()] if (found := _CHOSEN.search(part)) else part).strip(" .;")]


def _is_company(phrase):
    """Crude oil producers are companies, and crude oil futures are not. The last word of the phrase decides."""
    last = (phrase.split() or [""])[-1].strip(".,;:?!()")
    return not _INSTRUMENT.fullmatch(last) and bool(_AGENT.fullmatch(last) or _LISTED.search(phrase))


def _trades(text, beside=False):
    """What a universe says: (the asset classes it names, whether it says that something trades, the nouns for its companies).

    ``beside`` reads a population whose universe already says it: only an instrument by name can then contradict, so days of large
    crude oil moves do not.
    """
    classes, said, heads = set(), False, set()
    for phrase in _phrases(text):
        lead, *rest = _PLACE.split(phrase)
        last = (lead.split() or [""])[-1].strip(".,;:?!()")
        if beside and not (_is_company(lead) or _INSTRUMENT.fullmatch(last)):
            continue
        parts = [lead] if _is_company(lead) and _LISTED.search(lead) else [lead, *rest]
        named_here = named(phrase if len(parts) > 1 else lead)
        for part in parts:
            if _is_company(part):
                named_here -= named(part) - _OWN
        traded = any(_LISTED.search(part) or named(part) & _OWN if _is_company(part) else _TRADED.search(part) for part in parts) or bool(named_here)
        classes, said = classes | named_here, said or traded
        if traded:
            heads |= {word for part in parts if len(word := (part.split() or [""])[-1].strip(".,;:?!()").lower()) > 3 and word.isalpha()}
    if not said:  # Companies whose stock is above five dollars are listed. Airlines that do not hedge crude oil may not be.
        said = bool(_LISTED.search(text) or _words("shares").search(text) or named(text) & _OWN)
    return classes, said, heads | {word[:-1] for word in heads if word.endswith("s")}


# "Shares" as a noun: a team that shares lunch, or the vote shares of parties, name no market.
_SHARES = re.compile(r"\b(?:listed|traded|ordinary|common|preferred) shares\b|(?:^|[.:;,?] |\b(?:do|does|did|the|of|in|for|among|and|or|us|uk|eu) )(?:shares of (?!the\b|an?\b)(?:[\w-]+ ){0,4}[\w-]+s\b"
                     rf"|stocks of (?:[\w-]+ ){{0,4}}(?:{_COMPANY}|\w{{3,}}[eo]rs\b))", re.I)
_NOUN_SHARES = re.compile(r"(?<!market )(?<!vote )(?<!voting )\bshares\b", re.I)


def _companies(phrase):
    """Whether a phrase says that shares of companies are studied, though it names no asset class."""
    first = re.split(r"\s+and\s+", _PLACE.split(phrase)[0])[0]
    return bool(_is_company(first) and _LISTED.search(first) or _SHARES.search(phrase))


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

TOPIC_ASSETS = {"index-options": ("listed-options", "equity-indexes", "equities", "etfs", "volatility-futures"),
                "equity-events": ("equities", "etfs", "equity-indexes")}
SUPPORTED = ("Jarvis takes event studies, portfolio and prediction studies over periods, and daily range-gap studies of traded markets, under the topic "
             + ", ".join(SUPPORTED_TOPICS) + " or a custom topic with a declared market ("
             + ", ".join(ASSET_CLASSES) + ").")


class ScopeError(ValueError):
    """A refusal with a stable reason code. The message names what to change, never the full request."""
    def __init__(self, code, problem, fix=SUPPORTED, lead="Outside Jarvis's finance-only scope."):
        super().__init__(f"{lead} {problem} {fix}")
        self.code, self.recorded = code, False


# --- The catalog of methods ---------------------------------------------------------------------
# A method enters recipes/catalog.json through code review. "approved" methods can support a validated
# conclusion. A "challenge" method is a test input: synthetic evidence only, never validated.

_BENCHMARKS = ("zero", "matched_control", "control_group", "column")
_STUDY_TYPES = ("event", "portfolio", "prediction")


def _is_id(value):
    """A caller can put any text where an ID belongs. Only something shaped like one is kept."""
    return type(value) is int or isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value) is not None


def _words_of(choices=None, *, empty=False):
    return lambda value: (isinstance(value, list) and (empty or bool(value)) and all(isinstance(item, str) and item.strip() for item in value)
                          and len(set(value)) == len(value) and (choices is None or set(value) <= set(choices)))


def _is_text(value):
    return isinstance(value, str) and bool(value.strip())


def _choice(*choices):
    return lambda value: isinstance(value, str) and value in choices


_ENTRY = {"id": _is_id, "version": _is_text, "status": _choice("approved", "challenge"), "name": _is_text, "study_type": _choice(*_STUDY_TYPES),
          "implementations": lambda value: _words_of()(value) and all(re.fullmatch(r"[0-9a-f]{64}", item) for item in value),
          "asset_classes": lambda value: value == "all" or _words_of(ASSET_CLASSES)(value), "benchmarks": _words_of(_BENCHMARKS),
          "roles": _words_of(empty=True), "column_roles": _words_of(empty=True), "split": _choice("chronological"),
          "evidence": _words_of(("synthetic", "operator_registered")),
          "families?": lambda value: value == "all" or _words_of(MEASURES)(value), "measure?": _is_text, "units?": _words_of()}


def _unique(pairs):
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("it states one name twice")
    return found


# A private method also names its settings file, because its folder has no other list of them.
_PRIVATE = {**_ENTRY, "recipe": lambda value: (isinstance(value, dict) and set(value) == {"file", "sha256"} and _is_text(value["file"])
                                               and isinstance(value["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", value["sha256"]) is not None)}


def read_catalog(raw, private=False):
    """The methods in the bytes of a catalog, or ValueError that says what is wrong with it."""
    fields = _PRIVATE if private else _ENTRY
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(value, dict) or set(value) != {"schema", "methods"} or value["schema"] != "jarvis-method-catalog/1" or not isinstance(value["methods"], dict) or not value["methods"]:
        raise ValueError('it needs exactly "schema": "jarvis-method-catalog/1" and "methods"')
    checks, needed = {name.rstrip("?"): check for name, check in fields.items()}, {name for name in fields if not name.endswith("?")}
    found = {}
    for module, entry in value["methods"].items():
        if not module.isidentifier() or not isinstance(entry, dict):
            raise ValueError(f"{module!r} is no module with settings")
        if wrong := sorted((needed - set(entry)) | (set(entry) - set(checks))):
            raise ValueError(f"{module} lacks or does not take {', '.join(wrong)}")
        if wrong := [name for name in entry if not checks[name](entry[name])]:
            raise ValueError(f"{module} has an invalid {wrong[0]}")
        if "families" not in entry and not {"measure", "units"} <= set(entry):
            raise ValueError(f"{module} needs families, or measure and units")
        whole = {"asset_classes": ASSET_CLASSES, "families": MEASURES}
        found[module] = {name: tuple(whole[name]) if item == "all" and name in whole else tuple(item) if isinstance(item, list) else item for name, item in entry.items()}
    if len({entry["id"] for entry in found.values()}) != len(found):
        raise ValueError("two methods have the same id")
    return found


class _Catalog(UserDict):
    """The methods in recipes/catalog.json, read again as soon as the file changes. A server needs no restart for it.

    A broken file is never replaced by what was read before, because that could still admit a method that was just taken out. It
    leaves the catalog empty: earlier records stay readable, and everything that starts new work is refused with the reason.

    The private methods of this computer (kit/methods.py) come after them. They can add to the shipped ones and never replace one.
    """
    def __init__(self):
        self._read = (None, {}, None)  # The bytes, the methods and what is wrong. One assignment, so no thread sees half of it.

    def _current(self):
        try:
            raw = CATALOG.read_bytes()
        except OSError:
            raw = b""
        if raw != self._read[0]:
            try:
                self._read = raw, read_catalog(raw), None
            except (ValueError, RecursionError) as exc:
                why = str(exc) if type(exc) is ValueError else "it is no readable JSON"
                self._read = raw, {}, why if raw else "it is missing or empty"
        return self._read

    def shipped(self):
        return self._current()[1]

    @property
    def data(self):
        shipped = self.shipped()
        own = methods.private().entries if shipped else {}
        return {**own, **shipped} if own else shipped

    def problem(self):
        """None, or the refusal for new work while the catalog cannot be read."""
        why = self._current()[2]
        return why and ScopeError("catalog", f"The catalog of methods in recipes/{CATALOG.name} cannot be used: {why}.",
                                  "Restore the shipped file. No server restart is needed. Earlier records stay readable.", "Jarvis takes no new work now.")

    def __missing__(self, module):
        raise self.problem() or KeyError(module)

    def get(self, module, default=None):
        return self.data.get(module, default)

    def copy(self):
        return dict(self.data)


METHODS = _Catalog()


def _usable():
    if problem := METHODS.problem():
        raise problem


def capabilities(module):
    """What a method can reach today: {"study_type", "grades", "why"}. Every text that tells a person what is possible reads this.

    The grades are the highest that the method allows. What a study reaches also depends on its data and on when its design was approved.
    """
    from . import panel_spec, specification
    if problem := METHODS.problem():
        return {"study_type": None, "grades": [], "why": str(problem)}
    entry = METHODS.get(module) if isinstance(module, str) else None
    if entry is None:
        if why := methods.why_not(module, ROOT):
            return {"study_type": None, "grades": [], "why": why}
        return {"study_type": None, "grades": [], "why": "This method is not in the catalog of financial methods, so Jarvis cannot run it."}
    kind = {"study_type": entry["study_type"]}
    try:
        source = methods.source(module, ROOT)
    except ValueError as problem:
        return {**kind, "grades": [], "why": f"The {entry['name']} method cannot run. {problem}"}
    except OSError:
        return {**kind, "grades": [], "why": f"The code of the {entry['name']} method is not installed here, so it cannot run."}
    if sha256(source).hexdigest() not in entry["implementations"]:
        return {**kind, "grades": [], "why": f"The installed code of the {entry['name']} method is not a reviewed version, so it cannot run."}
    if entry["status"] != "approved" or "operator_registered" not in entry["evidence"]:
        return {**kind, "grades": ["exploratory"], "why": f"The {entry['name']} method is a challenge input. It runs on synthetic data only, and its result cannot be validated."}
    if module not in specification.METHODS and panel_spec.METHODS.get(module) != entry["study_type"]:
        return {**kind, "grades": ["exploratory"], "why": f"The {entry['name']} method has no typed specification. Jarvis cannot show that it tests the stated idea, so its result stays exploratory."}
    return {**kind, "grades": ["exploratory", "historical_holdout", "confirmed"],
            "why": "The method is reviewed, and its result is calculated a second time from a typed specification. Without such a specification in the brief a result stays exploratory."}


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
    _, said, heads = _trades(scope)
    if _outside(text, heads, said):
        raise ScopeError("topic_subject", "This topic describes another field.")
    method = (defaults or {}).get("analysis_method")
    if method:
        cataloged(method)
    if market is not None:
        return asset_classes(market)
    # Earnings, dividends, buybacks and listings are events of listed companies.
    found = _topic_market(name, scope) or ({"equities"} if _words(r"earnings|dividends?|buybacks?|ipos?").search(text) else set())
    if not found:
        raise ScopeError("market_missing", "The topic's name and scope do not say which market it covers.",
                         "Add market, a list from " + ", ".join(ASSET_CLASSES) + ".")
    return [item for item in ASSET_CLASSES if item in found]


def _topic_market(name, scope):
    """The asset classes that a scope names. Listed companies are equities, whatever they hedge or are ranked by."""
    found = set()
    for phrase in _phrases(scope):
        found |= _trades(phrase)[0]
        noun = _NOUN_SHARES.search(phrase)
        # "Bank shares drift" and "airline shares after a strike" are nouns too.
        if _companies(phrase) or noun and (_market_measure(_NOUN_SHARES.sub("", phrase)) or noun.end() == len(phrase) and noun.start() and re.search(re.escape(phrase) + r"\s+\w", scope)
                                           or re.match(r" (?:around|during|on|at|near)\b", phrase[noun.end():])):
            found.add("equities")
    return found or named(f"{name}. {scope}")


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


def _period_cost_terms(research, method):
    """A method with period costs charges them itself, in the size of its scale. A brief that says otherwise fails only after the data was read."""
    from . import plan  # It imports this module.
    from .cost_words import scale
    if not (contract := plan.declared_period_costs(method)):
        return
    why = None
    if research.get("round_trip_cost") not in (None, ""):
        why = "This method charges period costs from the rows, so the brief takes no round_trip_cost."
    elif (whole := scale(research.get("unit") or "").get("fraction")) and whole != contract.get("scale"):
        why = "The unit of the study does not fit the scale of the period costs of this method."
    if why:
        raise ScopeError("period_costs_differ", why, "Correct the brief, frame a new draft and approve it.", "Jarvis cannot take this work as stated.")


def cataloged(method):
    """The catalog entry for a method, or None for a described method that nobody has installed."""
    if not isinstance(method, dict):
        raise ScopeError("method", "The analysis method is not readable.")
    module = module_name(method)
    if module is None:
        return None
    _usable()
    entry = METHODS.get(module) if isinstance(module, str) else None
    own = methods.private()
    if entry is None and own.problem:
        raise ScopeError("method", f"This analysis method is not among those of the plugin, and the private methods cannot be used now: {own.problem}.",
                         methods.FIX, "Jarvis cannot take this work now.")
    if module in own.entries and (why := own.problem_of(module, ROOT)):
        raise ScopeError("method", f"The {entry['name']} method cannot be used now: {why}.", methods.FIX, "Jarvis cannot take this work now.")
    if entry is None:
        raise ScopeError("method", "This analysis method is not in the catalog of financial methods.",
                         "Use " + ", ".join(key for key, value in METHODS.items() if value["status"] == "approved")
                         + ", or describe a proposed method without a module.")
    bound = method.get("implementation_sha256")
    if bound is not None and bound not in entry["implementations"]:
        raise ScopeError("method_version", f"The installed implementation of {entry['name']} differs from the cataloged version.",
                         "Put the approved version of your method back, or draft the idea again with the installed version and approve it." if module in own.entries
                         else "Restore the shipped recipe, or review the new version and add its hash to recipes/catalog.json.")
    from . import plan  # It imports this module.
    if why := plan.contract_problem(method):
        raise ScopeError("period_costs_differ", why, "Give the settings of the method as they were reviewed, frame a new draft and approve it.", "Jarvis cannot take this work as stated.")
    return entry


def _text(value):
    if isinstance(value, dict):
        return ". ".join(_text(item) for item in value.values())
    if isinstance(value, list):
        return ". ".join(_text(item) for item in value)
    return value.strip() if isinstance(value, str) else ""


def _columns(method, finance):
    """The names of the input columns. In a market study only those of the outcome are read, because a score may hold any quantity."""
    rule = method.get("benchmark")
    names = [*([] if finance else method.get("required_inputs") or []), *(method.get(key) for key in ("before", "after", "user_column", "outcome_column", "return_column")),
             rule.get("column") if isinstance(rule, dict) else None]
    return ". ".join(name.replace("_", " ") for name in names if isinstance(name, str))


# The event is left out: a failed trial in patients is an ordinary event for a drug maker's shares.
ROLES = (("question", "question"), ("hypothesis", "hypothesis"), ("universe", "universe"), ("population", "population"),
         ("window", "window"), ("test", "test"), ("deliverable", "deliverable"), ("benchmark", "benchmark"), ("benchmark_description", "benchmark"))


def check_observations(research, name, catalog, *, confirmation=False):
    """Verify a named dataset against an accessible registration without reading any rows.

    A plan binds one snapshot for the training and holdout pair. Confirmation uses a different file,
    but it has to state the same market. A guessed dataset ID gives no information about hidden files.
    """
    chosen = (research.get("evidence_plan") or {}).get("dataset")
    if chosen is None:
        return
    entry = catalog.get(name) or {}
    if (entry.get("kind") != "observations" or entry.get("asset_class") != chosen.get("asset_class")
            or not confirmation and (name != chosen.get("dataset_id") or entry.get("sha256") != chosen.get("sha256"))):
        raise ScopeError("dataset_mismatch", "The observation dataset does not match its registration, market or approved snapshot.",
                         "Check the accessible observations in the dataset list and frame the design again if it changed.",
                         "The data does not fit the design.")


def _registered_market(research, assets, allowed, chosen):
    from . import datasets, gate, plan
    if not plan._dataset(chosen):
        raise ScopeError("dataset_mismatch", "The dataset declaration is incomplete.", "Copy the ID, asset class and digest from the dataset list.")
    catalog = gate.datasets_shown(datasets.registry(ROOT))
    check_observations(research, chosen["dataset_id"], catalog)
    if research.get("market"):
        market = asset_classes(research["market"])
        if set(market) - set(assets):
            raise ScopeError("market_outside_topic", "The stated market lies outside this topic.", "Use a topic that covers the market.")
        allowed = [item for item in allowed if item in market]
    check_data(chosen["dataset_id"], chosen["asset_class"], allowed)


def check(research, assets, *, defaults=None, executing=False):
    """Decide one design. Raise ScopeError, or return the catalog entry (None while a method is only proposed).

    A declared and verified observation registration decides what trades. A study without one uses
    the topic, optional market and words of the design as before.
    ``defaults`` are the topic's own settings, which say nothing about what the researcher wants.
    ``executing`` adds what a calculation needs: a cataloged method with its exact measure, unit and inputs.
    """
    _usable()
    defaults = defaults or {}
    method = research.get("analysis_method") or {}
    entry = cataloged(method) if method else None
    if entry:
        _period_cost_terms(research, method)
    if executing and entry is None:
        raise ScopeError("method", "No cataloged financial method is attached to this work.")
    texts = {key: _text(research.get(key)) for key in (*dict(ROLES), "metric", "unit")}
    proposed = "" if entry else _text({name: method.get(name) for name in ("name", "method")})
    typed = research.get("specification") if isinstance(research.get("specification"), dict) else {}
    ideas = [(name, _text({key: value for key, value in clause.items() if key != "kind"})) for name in ("mechanism", "falsifier", "assumptions")
             if isinstance(clause := typed.get(name), dict)]
    allowed = [item for item in assets if not entry or item in entry["asset_classes"]]
    if "dataset" in (research.get("evidence_plan") or {}):
        _registered_market(research, assets, allowed, research["evidence_plan"]["dataset"])
        return _measurement(research, method, entry, texts, executing)
    stated = {key: texts[key] for key in ("question", "hypothesis", "universe", "population") if texts[key] != _text(defaults.get(key))}
    # What trades is read first, because it decides which other words are only a signal or a way of choosing.
    kinds, said, heads = _trades(texts["universe"])
    more, also, others = _trades(texts["population"], beside=said)
    asked = "" if stated.get("universe") or stated.get("population") else ". ".join(stated[key] for key in ("question", "hypothesis") if stated.get(key))
    known = bool(research.get("market") or said or also or named(asked) & set(allowed) or _ASKED.search(asked))
    heads, measure = heads | others, texts["metric"] or _text(method.get("measure"))
    finance = known and _market_measure(measure) and not _outside_measure(measure, heads)

    signal = " ".join([*(texts[key] for key in ("question", "hypothesis", "test")), _columns(method, False).replace("_", " "), _text(method.get("score"))]).lower()

    def foreign(label, text):
        if finance and label in ("mechanism", "assumptions"):
            # The reason may lie anywhere, but it has to lead to a market, or be about the signal of this very study.
            found = _outside(text, heads, finance)
            return None if not found or _BUSINESS.search(text) or _TRADED.search(text) or found.lower().rstrip("s") in signal else found
        if finance and label in ("test", "deliverable", "window", "benchmark", "falsifier", "proposed method") and _market_measure(text):
            return None  # "Regress returns on visitors" says what is compared.
        if label in ("universe", "population") and known:
            subject = re.compile(rf"(?i:{'|'.join([_COMPANY, *(re.escape(word) + chr(92) + 'b' for word in heads)])})")
            text = ". ".join(core if _trades(core)[1] or subject.search(core) else part for part in re.split(r"(?<=[.;?!])\s+", text) for core in (". ".join(_phrases(part)),))
        return _outside(text, heads, finance)

    for label, text in (*((label, texts[key]) for key, label in ROLES), *ideas, ("input columns", _columns(method, finance)), ("proposed method", proposed)):
        if found := foreign(label, text):
            label = "specification" if label in ("mechanism", "falsifier", "assumptions") else label
            raise ScopeError("subject", f"The {label} measures or studies something outside financial markets: {found}.",
                             "Study what a traded instrument does, such as its return, price or volatility.")
    if found := _outside_measure(texts["metric"], heads):
        raise ScopeError("measure", f"The measure is not a market measure: {found}.",
                         "Use a measure of a traded instrument, such as its return, price, spread, volatility or volume.")

    if research.get("market"):
        market = asset_classes(research["market"])
        if set(market) - set(assets):
            raise ScopeError("market_outside_topic", f"The market {', '.join(market)} is not within this topic, which covers {', '.join(assets)}.",
                             "Correct market, or use a topic that covers it.")
        allowed = [item for item in allowed if item in market]
    # A question that names an instrument of this topic needs no separate universe. One that names
    # another market may only mention a driver, such as crude for airlines, so it gets the question back.
    kinds, said, _ = _trades(stated.get("universe", ""))
    more, also, _ = _trades(stated.get("population", ""), beside=said)
    found = kinds | more
    if not found and not set(allowed) & (_OWN | {"credit", "volatility-futures"}) and any(map(_companies, _phrases(stated.get("universe", "")))):
        found = {"equities"}  # A company can also have bonds or options, but it is no currency and no commodity.
    if not (research.get("market") or said or also or named(asked) & set(allowed) or _ASKED.search(asked)):
        raise ScopeError("securities", "Which securities is this about?",
                         "State the universe, for example US-listed airlines or S&P 500 index options, or set market.")
    if not allowed or found and not found & set(allowed):
        fits = [topic for topic, classes in TOPIC_ASSETS.items() if found & set(classes) and set(classes) != set(assets)]
        raise ScopeError("asset_class", f"This work is about {', '.join(sorted(found)) or 'a market'}, which its topic, market and method do not cover together.",
                         "Use the topic " + " or ".join(fits) + "." if fits else "Use a custom topic that declares that market.")

    return _measurement(research, method, entry, texts, executing)


def _measurement(research, method, entry, texts, executing):
    """A verified asset class never waives the calculation, unit or method checks."""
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
    if evidence not in entry["evidence"] or (entry["status"] != "approved" and evidence != "synthetic"):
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
    _usable()
    if all(entry["split"] != kind for entry in METHODS.values()):
        raise ScopeError("split_kind", "No cataloged financial method splits observations by user.",
                         "Split market observations by date with training_through.")
