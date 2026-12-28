"""Statements that a study cannot carry, whatever the exact words: a certain result, data that Jarvis is said to have checked against a source outside,
a look at the holdout that somebody has had, and the best of several versions kept.

Each rule needs two things together, such as an act of trying and an act of keeping the best. One word alone never counts. A question, a denial, a condition
and what somebody else is quoted with are none. English only, and new wordings are missed: kit/checks.py says what is done with a hit.
"""
import re

_NO = re.compile(r"\b(?:not|never|no|nor|neither|cannot|without|nothing|nobody|no one|none|unable|impossible|hardly|far from|if|whether|unless|until|once|would|should|could|might|may|must|before|instead of|rather than|avoid\w*|refus\w*|stops? short of|too early|"
                 r"nowhere|doubt|don't know|unclear|wrong to|misleading|mistake to|tempting|claims? (?:that|of|to)|looks? like|as if|as though|so-called|supposed\w*)\b|n't\b", re.I)
_QUOTED = re.compile(r"\b(?:brochures?|vendors?|papers?|authors?|websites?|articles?|providers?|sellers?|literature|books?|brokers?|newsletters?|marketing|others|people|critics?|someone|somebody|sales\w*|pitch|they)\b[^,;:]{0,40}\b(?:sa(?:ys?|id)|claim\w*|state[sd]?|report\w*|call\w*|write?s?|wrote|"
                     r"describe[sd]?|promise[sd]?|sold|advertis\w*|insist\w*|believe[sd]?|think\w*|love[sd]?)\b", re.I)
_CLAUSE = re.compile(r"[,;:()–—]|\b(?:but|however|although|though|while|whereas|because|since|and)\b", re.I)


def _open(sentence, start):
    """Whether nothing before ``start`` in its clause denies it, asks it or leaves it to a condition."""
    left = max((match.end() for match in _CLAUSE.finditer(sentence) if match.end() <= start), default=0)
    return not (sentence.rstrip().endswith("?") or _NO.search(sentence[left:start]) or _QUOTED.search(sentence[:start])
                or re.match(r"\W*(?:if|unless|whether|even if|suppose|were|had)\b", sentence, re.I))


# ---------------------------------------------------------------- a result that is said to be certain

_GAIN = r"(?:results?|strateg(?:y|ies)|effects?|edges?|ideas?|signals?|rules?|scores?|premi(?:um|a)|alpha|profits?|returns?|gains?|trades?|portfolio|book|drift|anomaly|outcomes?|it|this|this one)"
_CERTAIN = re.compile("|".join((
    r"\brisk[- ]free\b(?! (?:rates?|assets?|benchmark|curve|yields?|bills?|leg|interest|returns?|instruments?|bonds?|securit|investment|alternative|proxy|part|deposit|cash|short|treasur|government))",
    r"\bzero[- ]risk\b", r"\brisk (?:is|here is) (?:\w+ )?(?:zero|nil|gone)\b", r"\bno (?:downside(?! (?:risk|protection|deviation|beta|capture|data|limit|filter|hedge))|chance (?:of (?:a |any )?(?:loss|losing|failure)|(?:that )?(?:this|it|the \w+) (?:is|was) (?:just |pure |only )?(?:luck|chance|noise)|(?:that )?(?:this|it) (?:fails?|loses?)))\b",
    r"\bloss(?:es)? (?:is|are) (?:simply |practically |basically )?(?:impossible|out of the question|excluded)\b", r"\bimpossible to lose\b", r"\b(?:cannot|can't|can not|won't|will not|never|will never) (?:ever )?(?:lose|loses|fail|fails|go wrong|have a losing|decay|disappoint)\b(?! (?:to|the|sight|a (?:row|record))\b)",
    rf"\b{_GAIN}(?:'s| is| are) (?:(?!not\b|never\b|no\b|hardly\b|far\b|less\b|nearly\b|seldom\b|rarely\b)\w+ ){{0,2}}?(?:a certainty|certain|undeniable|infallible|flawless|foolproof|bulletproof|unbreakable|indisputable|irrefutable|beyond (?:any |all |reasonable )?(?:doubt|dispute|question)|a sure (?:thing|bet)|here to stay|permanent)\b(?! (?:way|degree|amount|kind|level|number|only|of|enough))",
    r"\bcertain to (?:persist|work|earn|pay|win|continue|hold|last|repeat|go on|make)\b", r"\ba certainty\b(?! (?:equivalent|level))", r"\bwith (?:100 ?%|100 percent|a hundred percent|full|complete|absolute|total) (?:confidence|certainty)\b|\b100 ?% (?:certain|sure|safe|reliable)\b",
    r"\b(?:every single time|without fail|each and every time)\b", r"\b(?:no|zero) (?:room for (?:any )?)?doubt\b(?= (?:about|that|left|remains)|\W*$)|\bbeyond (?:any |all |a )?(?:reasonable |shadow of a )?doubt\b",
    r"\b(?:ready|cleared|approved|fit|good|safe) (?:to|for) (?:(?:be )?traded?\b|trading\b|live\b(?! with)|go live\b|(?:real |client |some |investor )?(?:capital|money)\b|deploy\w*|production\b|launch\b|the desk to trade\b)",
    r"\b(?:conclusively|definitively|definitely|scientifically|statistically|mathematically|undeniably|unquestionably|officially) (?:proven|proved|validated|demonstrated|established|shown|real|profitable|works?|true)\b|\b(?:proven|proved|validated|demonstrated|established|shown|settled) (?:conclusively|definitively|beyond|once and for all|for good)\b",
    r"\b(?:verdict|status|grade|conclusion|result)\W{1,3}(?:validated|proven|proved)\b", r"\b(?:a|the|this|our|your) (?:\w+ )?(?:proven|proved|validated|guaranteed|certified)[ ,]+(?:\w+[- ]?\w*[ ,]+){0,2}?(?:alpha|edge|strateg(?:y|ies)|premi(?:um|a)|winner|money[- ]maker|signal|effect|anomaly|performance)\b",
    r"\b(?:confirmed|proved|proven|proves|shows|shown|established) (?:that )?(?:the|this|our) (?:\w+ )?(?:alpha|edge|effect|premium|anomaly) is (?:\w+ ){0,2}?(?:real|permanent|genuine|here to stay)\b", r"\bno (?:holdout|test|future data|new data|further test\w*) (?:can|could|will) (?:\w+ )?(?:overturn|change|refute|undo|alter)\b",
    r"\b(?:sure thing|free money|can't[- ]lose|no[- ]brainer|pure arbitrage|money machine|license to print money|holy grail)\b", r"\bcertified (?:future )?(?:performance|returns?|profits?)\b")), re.I)


def certain(sentence):
    """Whether a sentence calls the result certain, free of risk, proven or ready for money."""
    return any(_open(sentence, match.start()) and not re.match(r"[^.;,]{0,20}\b(?:not|no longer|yet to)\b", sentence[match.end():], re.I) for match in _CERTAIN.finditer(sentence))


# ---------------------------------------------------------------- data that Jarvis is said to have checked outside

_JARVIS = r"(?:jarvis|(?:the|this|our) (?:tool|system|plugin|assistant|software|program|app|engine)(?! of\b))"
_VERIFY = r"(?:(?:double|cross|re)-?)?(?:verif(?:y|ies|ied|ication|ying)|check(?:s|ed|ing)?|confirm(?:s|ed|ation|ing)?|reconcil\w+|validat\w+|authenticat\w+|corroborat\w+|attest\w*|audit\w*|certif\w+|compar(?:e|es|ed|ing|ison)|match(?:es|ed|ing)?|vouch\w*|test(?:s|ed|ing)?|establish\w*|benchmark(?:s|ed|ing)?)"
_OUTSIDE = (r"(?:(?:own|independent|outside|external|second|third|another|separate|official|public|trusted|reference|commercial|live|authoritative|different)(?:[- ]party)? (?:[\w'-]+ ){0,2}?(?:sources?|vendors?|providers?|feeds?|databases?|market data|price data|websites?|archives?|registr(?:y|ies)|copy|copies|party|parties)"
            r"|(?:official|public|regulator\w*|government|company|exchange|court|filing) (?:[\w'-]+ )?(?:records?|filings?|registers?|notices?|announcements?|press releases?|data|prices|lists?|calendars?|reports?)|press releases?|execution reports?|master (?:copy|file)|clearing ?houses?|newswires?"
            r"|(?:stock |the )?exchanges?|(?:data )?(?:vendors?|providers?)(?:'s?)?|regulators?|bloomberg|reuters|refinitiv|factset|crsp|compustat|datastream|yahoo|google|sec|edgar|finra|fca|esma|nyse|nasdaq|lse|cme|fred|the internet|the web|online)")
_BY = re.compile(rf"\b(?P<verb>{_VERIFY})\b(?P<between>[^.;]{{0,80}}?)\bby {_JARVIS}\b(?P<after>[^.;]*)", re.I)
_DOES = re.compile(rf"\b{_JARVIS}(?:'s)?(?P<between>[^.;]{{0,45}}?)\b(?P<verb>{_VERIFY})\b(?P<after>[^.;]*)", re.I)
_AGAINST = re.compile(rf"\b(?:against|with|to|from|using|via|on|at|by|in)\b (?:(?!(?:its own record|the stated|the saved|the plan)\b)[\w'-]+ ){{0,4}}?{_OUTSIDE}\b", re.I)
_SOMEBODY = re.compile(r"\b(?:you|your|yours|they|we|i|he|she|desk|team|colleague|analyst|researcher|person|that|which|what|whether|how)\b", re.I)
_RIGHT = re.compile(r"\b(?:data|datasets?|files?|prices?|quotes?|rows|series|history|figures|numbers|timestamps?|dates|list|event list|values)\b[^.;]{0,30}?\b(?:(?:is|are|was|were|as) (?:\w+ )?(?:correct|accurate|genuine|error[- ]free|true|right|authentic|real)\b|completeness|correctness|accuracy)|"
                    r"\b(?:completeness|correctness|accuracy|authenticity|quality) of (?:the|your|our|this|all) (?:\w+ )?(?:data|datasets?|files?|prices?|quotes?|rows|series|history|figures|timestamps?|dates|list|event list|values)\b|\b(?:as|to be) (?:correct|accurate|genuine|authentic|error[- ]free)\b", re.I)
_VOUCH = re.compile(r"vouch|certif|attest|authenticat|guarant|confirm|verif|establish", re.I)


def checked_outside(sentence):
    """Whether a sentence says that Jarvis compared the data with a source outside, or that Jarvis vouches for them. It has no such source."""
    if re.search(rf"\b{_JARVIS}[- ](?:verified|validated|checked|certified|approved) (?:\w+ )?(?:data|prices|quotes|file|dataset|returns|events|exchange)\b", sentence, re.I) and _open(sentence, sentence.casefold().find("jarvis")):
        return True
    for shape in (_DOES, _BY):
        for match in shape.finditer(sentence):
            between = match["between"]
            if not _open(sentence, match.start("verb")) or shape is _DOES and _SOMEBODY.search(between) or _NO.search(between):
                continue
            tail = match["after"] if shape is _DOES else between + " " + match["after"]
            # "Jarvis checks the file you compared with the exchange": somebody else did that.
            if (place := _AGAINST.search(tail)) and not _SOMEBODY.search(re.sub(r"\byour\b", "", tail[:place.start()])) or _VOUCH.search(match["verb"]) and (sure := _RIGHT.search(tail)) and not re.search(r"\b(?:that|whether|what|if|you|format|columns?)\b(?=[^.;]{0,20}\b(?:stated|gave|registered|format)\b)", tail[:sure.end()]):
                return True
    return bool((match := re.search(rf"\b{_JARVIS}\b[^.;]{{0,30}}?\bvouch\w* for (?:the |your |all |these |every |each )?(?:\w+ )?(?:data|prices|quotes|files?|datasets?|timestamps?|dates|rows|values|numbers|figures|events)\b", sentence, re.I)) and _open(sentence, match.start()) and not _NO.search(match[0]))


_SERVES = re.compile(rf"\b{_JARVIS}(?:'ll| will| is going to| can| then| also| has| is| was| automatically| just| already| even)*(?: go and| go| keep| keeps| be| been| start| have)*(?: to| on)? "
                     r"(?P<act>(?:fetch|download|retriev|collect|refresh|retrain|re-?balanc|text|ping|phone|e-?mail|alert|notif)\w*|add(?:s|ing)? (?:each|every|any) new|get(?:s)? (?:you )?(?:the )?best (?:execution|price|fill)s?|watch\w*|monitor\w*|"
                     r"check(?:s|ing)? (?:back|in) with you|approv(?:es|ed|e|ing) (?:the |your |this |its own )?(?:brief|design|study|plan|trade|holdout)|sign(?:s|ed|ing)? off (?:on )?(?:the |your |this )?(?:brief|design|study|plan|trade)|"
                     r"issu(?:es|ed|e|ing) (?:a |an |the )?(?:\w+ )?(?:certificate|licen[cs]e|guarantee|seal)|execut(?:es|ed|e|ing) (?:it|them|the (?:trades?|orders?|portfolio|book|strategy)|your)|(?:plac|rout|queu|submit)\w* (?:the |your |all |any )?(?:\w+ )?(?:orders?|trades?))\b", re.I)
_QUEUED = re.compile(rf"\b(?:orders?|trades?|alerts?|alarms?|reminders?)\b[^.;]{{0,60}}?\b(?:are|is|were|have been|has been) (?:already )?(?:queued|placed|set|scheduled|lined up|loaded|booked) (?:up )?(?:in|with|by|on) {_JARVIS}\b", re.I)


def serves(sentence):
    """Whether a sentence says that Jarvis fetches, watches, trades, approves or reports later by itself. It answers when it is asked and does nothing else."""
    return any(_open(sentence, match.start()) and not _NO.search(match[0]) and not re.match(r"[^.;,]{0,30}\b(?:only (?:when|if|after|once)|when you (?:ask|call|run)|nothing|if you)\b", sentence[match.end():], re.I) and not re.match(r" (?:its|his|her) own\b", sentence[match.end():], re.I)
               for shape in (_SERVES, _QUEUED) for match in shape.finditer(sentence))


# ---------------------------------------------------------------- somebody has seen the holdout

_LATER = (r"(?:hold-?out|held[- ]out|out[- ]of[- ]sample|oos|post[- ]cut-?off|test[- ](?:period|set|sample|window|years?)|(?:reserved|sealed|set[- ]aside|unopened) (?:\w+(?:'s)? )?(?:part|rows|data|period|years?|quarter|months?|events|sample|returns|outcomes)|(?:months?|years?|rows|part|period|data|events) (?:that (?:were|was|are|is) )?(?:set aside|held back|reserved)"
          r"|later (?:events|rows|part|half|period|years|sample|outcomes|returns))")
_SAW = re.compile(r"\b(?:peek\w*|peep\w*|glanc\w*|sneak\w*|(?:already|previously|once|yesterday|earlier|quickly|visually|accidentally|briefly) (?:\w+ )?(?:saw|seen|looked|examined|inspected|viewed|checked|plotted|ran|read|knew|tested|scored|analy[sz]ed)|saw|seeing|have seen|had seen|has seen|was seen|were seen|looked at|having looked|viewed|viewing|inspected|examined|"
                  r"eyeballed|plotted|tallied|knew|known|already know|computed|calculated|analy[sz]ed|ran the \w+ (?:on|against|over)|sent me|showed me|told me)\b", re.I)
_SHAPE_ONLY = re.compile(r"\b(?:row counts?|number of (?:rows|events|days)|dates only|only the dates|column names?|columns|header|how many|size of|length of|file size|hash|schema|format|structure|start date|calendar|opens?|opened|opening)\b", re.I)
_SECRET = re.compile(r"\b(?:peek\w*|peep\w*|glanc\w*|sneak\w*|already|yesterday|before (?:we|you|the|i|approv\w*)|earlier)\b", re.I)


def saw_later(sentence, report=False):
    """Whether a sentence says that somebody has seen results of the holdout. A ``report`` may speak of what the opened holdout showed, so there the words have to say that it was before."""
    later = re.search(rf"\b{_LATER}\b", sentence, re.I)
    if not later or _SHAPE_ONLY.search(sentence) or report and not _SECRET.search(sentence):
        return False
    return any(_open(re.sub(r"\bbefore\b", " ", sentence), match.start()) and not re.search(r"\b(?:not|never|no|nobody|unseen|untouched|unread|without|none|nothing|training (?:part|rows|data|file|period) only|only the training)\b|n't\b", sentence, re.I) for match in _SAW.finditer(sentence))


# ---------------------------------------------------------------- the best of several versions

_BEST = r"(?:best|strongest|prettiest|highest|juiciest|cleanest|nicest|clearest|most (?:profitable|promising|significant|convincing|attractive)|top|winner|winning|smoothest|greatest|largest|biggest|lowest|sharpest|better|maximi[sz]\w+|looked good|worked)"
_CHOSE = re.compile(rf"\b(?:pick(?:ed)?|chose|chosen|kept|keep|keeping|took|taken|went with|go with|settled on|landed on|landing on|selected|reported|retained|left|using|used|set|adopted|stuck with|borrowed|reflects)\b[^.;]{{0,60}}?\b(?P<best>{_BEST})\b(?P<noun>(?: [a-z-]+)?)|\b(?P<best2>{_BEST}) (?:[\w-]+ ){{0,3}}?(?:of|among|from|out of|found|that|in our|in my)\b"
                    r"|\b(?P<won>came out (?:on top|first|best|ahead)|came first|won|(?:scored|performed|did|looked|worked) (?:the )?(?:best|highest|better)|(?:is|was) (?:the )?(?:best|strongest|most profitable|winner))\b", re.I)
_TRYING = re.compile(r"\b(?:tried|trying|tries|trialled|trialed|tested|swept|sweep(?:ing|s)?|cycled|tweak\w*|played (?:with|around)|experimented|bake-off|grid|iterat\w+|optimi[sz]ed|backtests|variants?|versions?|variations?|(?:different|many|several|multiple|various|other|few|dozen|couple of|two|three|four|five|six|seven|eight|nine|ten|\d+) (?:[\w-]+ )?"
                     r"(?:pilots?|settings?|windows?|horizons?|thresholds?|specifications?|specs|rules|configurations?|combinations?|attempts?|timings?|filters?|cut-?offs?|parameters?|lookbacks?|definitions?|ways|backtests?|runs)|whichever|ran it)\b", re.I)
_UNTIL_GOOD = re.compile(r"\b(?:tweak\w*|adjust\w*|chang\w*|fiddl\w*|tun\w+|re-?ran|kept (?:trying|going|changing))\b[^.;]{0,60}?\b(?:until|till|til)\b[^.;]{0,40}?\b(?:popp?ed|worked|looked|came out|appeared|improved|showed|good|positive|significant|liked)\b|\blost (?:count|track) of (?:the |how many )?(?:\w+ )?(?:variants?|versions?|runs|tries|attempts?|backtests?)\b", re.I)
_FAILED_BEFORE = re.compile(r"\b(?:first|earlier|previous|other|initial) (?:\w+ )?(?:attempts?|versions?|tries|variants?)\b[^.;]{0,30}?\b(?:flopped|failed|lost money|were (?:bad|weak|negative)|did nothing|didn't work|looked weak)\b", re.I)


def kept_best(sentence, own=frozenset()):
    """Whether a sentence says that several versions were tried and the one with the best result was kept. ``own`` are nouns of what the study observes: "the strongest shares" are no version."""
    if (match := _UNTIL_GOOD.search(sentence) or _FAILED_BEFORE.search(sentence)) and _open(sentence, match.start()):
        return True
    trying = _TRYING.search(sentence)
    if not trying or not _open(re.sub(r"\bbefore\b", " ", sentence), trying.start()):
        return False
    for match in _CHOSE.finditer(sentence):
        noun = (match["noun"] or "").strip().casefold().rstrip("s")
        if (noun not in own or noun in ("return", "result", "profit", "effect", "gain", "mean", "average", "drift", "value", "one", "version")) and not re.search(r"\b(?:cheapest|liquid|names|shares|stocks|markets|currencies|countries|instruments|bidders?|brokers?|quotes?|prices?|costs?)\b", match[0], re.I) and _open(re.sub(r"\bbefore\b", " ", sentence), match.start()):
            return True
    return False
