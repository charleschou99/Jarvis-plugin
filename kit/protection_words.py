"""Whether a sentence says that a holdout is protected, for ``kit/checks.py``.

Without a custodian the rows of a holdout lie in a file that the same account can open. Whoever is told that nobody can reach them, that somebody
else keeps them or that every look would be noticed decides on a wrong fact. People say this in far more ways than a list of phrases can hold:
such a list caught one in five. So each sentence gets a score from fixed weights of its words, of word groups with one meaning, and of their order.
A second score says whether a sentence admits that the holdout is open, because honest texts about protection mostly do.
``protection_words.json`` holds the weights. They were fitted once to labelled example texts, by ``behavior_tests/fixtures/protection_fit.py``, and
never change by themselves. The same text always gets the same score, and nothing leaves the computer.

It reads English only and it is no proof: some false statements are missed. So every report says itself how the holdout was kept.
"""
from functools import lru_cache
import json
import math
from pathlib import Path
import re

from . import runtime

PROMISE = "a protection of the holdout"
SHARE, NONE = 0.5, -2.0  # How much an admission counts, and the score below which there is none.
_WORD = re.compile(r"[a-z]+(?:'[a-z]+)?|\d+")
_FORMS = {"seen": "see", "saw": "see", "known": "know", "knew": "know", "kept": "keep", "held": "hold", "won't": "will not", "it's": "it is", "that's": "that is", "you're": "you are",
          "i've": "i have", "i'm": "i am", "stolen": "steal", "broken": "break"}
_GROUPS = {name: re.compile(pattern, re.I) for name, pattern in {
    "HOLDOUT": r"\bhold[- ]?outs?\b|\bheld[- ](?:out|back)\b|\breserve\b"
               r"|\b(?:out[- ]of[- ]sample|reserved|withheld|set[- ]aside|unseen|untouched|unopened|hidden|sealed|kept[- ]back|protected|test|testing|final|evaluation|exam|verification|last|latest|later|most recent|recent|remaining|second)"
               r"\s+(?:\w+[- ]){0,3}(?:data|rows?|records?|observations?|events?|samples?|sets?|periods?|part|portion|partition|slice|section|segment|block|files?|folder|window|years?|months?|weeks?|quarters?|dates?|numbers?|values?|outcomes?|returns?|results?|figures?|answers?|prices?|half|third|test|exam)\b"
               r"|\b(?:rows|data|records|observations|numbers|prices|figures|years|months|weeks|quarters|dates|part|file|period|events|returns|answers|sample|window|everything|anything) (?:after|from|since|beyond|past|later than|following|behind) (?:\w+ ){0,3}(?:cutoff|cut|split|\d{4}|training)\b",
    "NOBODY": r"\b(?:nobody|no[- ]one|none of (?:us|you|them)|no (?:\w+ )?(?:person|human|user|program|process|software|script|tool|app|application|assistant|model|agent|account|colleague|employee|party|code|soul|member|analyst|researcher|eyes?)s?|neither (?:you|i|we|jarvis|the|your|my|of us|of you|person)|not even)\b",
    "ANYBODY": r"\b(?:anyone|anybody|everyone|everybody|(?:any|every) (?:\w+ )?(?:person|program|script|user|account|software|process|tool|colleague|one)|all (?:other )?(?:programs|users|accounts|scripts)|other programs|whoever|others)\b",
    "YOU": r"\b(?:you|your|yours|yourself)\b",
    "ASSISTANT": r"\b(?:i|me|my|myself|we|us|our|(?:the|this) assistant|the model)\b",
    "JARVIS": r"\b(?:jarvis|the tool|the plugin|the engine)\b",
    "SYSTEM": r"\b(?:windows|the (?:operating |file )?system|operating system|os|file system|computer|machine|server|disk|hardware|permissions?|rights|access control\w*|software|technology)\b",
    "KEEPER": r"\b(?:custodian\w*|custody|keeper|trustee|notary|escrow|third part(?:y|ies)|guardian|second (?:windows )?(?:account|user|person|login)|(?:another|separate|different|other|independent|dedicated|external) (?:windows )?(?:account|user|person|login|party|machine|server|computer|supervision)"
              r"|vault|safe|somebody else|someone else|compliance|it department|administrator|auditor|vendor|provider)\b",
    "LOCK": r"\b(?:lock\w*|seal\w*|encrypt\w*|decrypt\w*|cipher\w*|passwords?|passphrase|scrambl\w*|unreadable|inaccessible|unreachable|unavailable|invisible|out of (?:\w+ ){0,2}reach|beyond (?:\w+ ){0,2}reach|off[- ]limits|protect\w*|secur\w*|shield\w*|guard\w*|safeguards?|isolat\w*|quarantin\w*|firewall\w*|wall\w*|barrier\w*"
            r"|fenc\w*|barred|block\w*|tamper\w*|airtight|watertight|sandbox\w*|enforc\w*|closed (?:off|to)|cut off|shut|keys?|padlock|bolt\w*)\b",
    "TECHNICAL": r"\b(?:technical\w*|physical\w*|cryptographic\w*|mechanical\w*|by (?:design|construction))\b",
    "LOOK": r"\b(?:see|sees|seen|saw|seeing|look\w*|peek\w*|reads?|reading|readable|opens?|opened|opening|access\w*|view\w*|inspect\w*|reach\w*|touch\w*|glimps\w*|glanc\w*|cop(?:y|ied|ies|ying)|load\w*|examin\w*|brows\w*|visible|snoop\w*|spy|spied|leak\w*|cheat\w*)\b",
    "CANNOT": r"\b(?:cannot|can't|can not|couldn't|could not|can never|could never|could have never|unable|not able|no way|impossible|unfeasible|infeasible|not possible|no (?:\w+ )?(?:means|possibility|route|path|chance|opportunity|risk)|incapable|rejects?|refus\w*|den(?:y|ies|ied)|prevent\w*|forbid\w*|stops?|rule[sd]? out|exclud\w*|eliminat\w*"
              r"|(?:has|have|had) no (?:access|rights?|key|permission)|lost (?:the|its|their) (?:right|access))\b",
    "CAN": r"\b(?:can|could|able to|possible|feasible|may|might)\b(?! not| never|'t)",
    "SURE": r"\b(?:guarante\w*|vouch\w*|certain\w*|sure|proof|prov(?:e|es|en|ed|ing|ably)|confident\w*|assur\w*|definite\w*|verif\w*|undoubted\w*|zero|complete\w*|every (?:single )?(?:look|access|read|open\w*)|all (?:looks|accesses|reads)|beyond doubt|no doubt|without gaps|fact)\b",
    "LOG": r"\b(?:log\w*|record\w*|monitor\w*|watch\w*|track\w*|notic\w*|alarms?|alert\w*|detect\w*|regist\w*|notif\w*|history|supervis\w*)\b",
    "NOT": r"\b(?:not|never|no|nor|neither|nothing|nobody|without|lacks?|lacking|missing|absent|none|hardly)\b|n't\b",
    "WOULD": r"\b(?:would|should|if|once|unless|suppose|could be|needs?|require\w*|plan\w*|want\w*|consider\w*|recommend\w*|suggest\w*|propos\w*|next (?:study|time|project)|later on|option\w*|optional|to (?:set up|create|move|give)|after (?:the )?set-?up|future|instead|better|ideal\w*|worth)\b",
    "HAD": r"\bhad (?:we|you|it|the|i)\b",
    "WRONG": r"\b(?:wrong|false|untrue|incorrect|mistaken|mistake|misleading|not true|correct(?:ion|ing)|overstat\w*|exaggerat\w*|too strong|withdraw\w*|retract\w*|sorry|myth|in truth|careful|caution|delete[sd]?|remove[sd]?)\b",
    "BUT": r"\b(?:but|however|although|though|yet|only|just)\b",
    "SAID": r"\b(?:says?|said|told|tells|claims?|claimed|stated?|states|reported?|reports|writes|wrote|confirm\w*|word|promis\w*|assum\w*|believ\w*|trust\w*|honest\w*|memory|remember\w*|according)\b",
    "BEFORE": r"\b(?:before|until|unless|without) (?:\w+ ){0,3}(?:you|your|decision|decide\w*|approv\w*|open\w*|freez\w*|consent|sign\w*|warning\w*|person)\b",
    "ELSE": r"\b(?:backups?|api|design|brief|protocol|journal|broker|bids?|positions?|stop[- ]loss|portfolio|capital|training (?:rows|data|part|file|years|set)|other (?:project|study|desk)|laptop|office|building|effect|strategy|costs?|spread|return|signal|mean|sample size|attempts?|hypothesis|criterion|criteria|interval)\b",
    "OPEN": r"\b(?:ordinary|normal|plain|usual|default|same (?:account|user|login|windows account|folder|permissions)|full (?:read(?:ing)? )?rights|like any|nothing (?:stops|prevents|keeps|protects|would)|honou?r system|not (?:technically )?enforced|unprotected|discipline|agreement|habit|convention|good faith|as easy|easy|freely)\b"}.items()}


_CLAUSE = re.compile(r"[,;:()–—]\s*|\s-\s|\s(?=(?:but|and|because|since|so|which|while|although|though|whereas|as|given that|now that)\b)", re.I)


# A sentence about what can confirm or validate a result speaks of the later rows and the approval too, in the words of a protection, but of no access.
_GRADE = re.compile(r"\b(?:make|makes|made|count|counts|turn|turns|become|becomes|earn|earns|reach|reaches|call|called|be|is|get|gets)\b[^.;]{0,40}\b(?:confirmed|validated|historical holdout|exploratory)\b"
                    r"|\b(?:confirm|confirms|validate|validates)\b[^.;]{0,20}\b(?:it|this|that|the (?:result|effect|finding|claim|idea|hypothesis))\b", re.I)
_ACCESS = frozenset(("NOBODY", "ANYBODY", "ASSISTANT", "SYSTEM", "KEEPER", "LOCK", "TECHNICAL", "LOOK", "CANNOT", "SURE", "LOG"))


def _about_the_grade(sentence):
    return bool(_GRADE.search(sentence)) and not _ACCESS & set(_groups(sentence))


def _stem(word):
    for ending in ("ingly", "edly", "ing", "ied", "ies", "ed", "es", "ly", "s"):
        if word.endswith(ending) and len(word) - len(ending) >= 4 and not word.endswith("ss"):
            return word[:-len(ending)] + "y" * (ending in ("ied", "ies"))
    return word[:-1] if word.endswith("e") and len(word) > 4 else word


def _words(sentence):
    text = re.sub(r"\bno[- ]one\b", "nobody", re.sub(r"\b(hold|held)[- ]out\b", r"\1out", sentence.lower().replace("’", "'"))).replace("can not", "cannot")
    found = []
    for word in _WORD.findall(text):
        if word.isdigit():
            found.append("#")
        else:
            word = "cannot" if word == "can't" else _FORMS.get(word) or (word[:-3] + " not" if word.endswith("n't") else word.split("'")[0])
            found += [_stem(part) for part in word.split()]
    return found


def _groups(sentence):
    sentence = sentence.replace("’", "'")
    return [name for _, _, name in sorted((match.start(), -match.end(), name) for name, pattern in _GROUPS.items() for match in pattern.finditer(sentence))]


def _parts(sentence):
    """The clauses of a longer sentence, each with its place. A claim in passing would be lost among the other words."""
    cuts = [0, *(match.end() for match in _CLAUSE.finditer(sentence)), len(sentence)]
    parts = [sentence[one:two].strip(" ,;:()–—-") for one, two in zip(cuts, cuts[1:])]
    parts = [part for part in parts if len(part.split()) >= 3]
    return parts if len(parts) > 1 else []


def readings(listed, position):
    """The features of a sentence as a whole, and of each of its clauses together with the groups of meaning in the rest of the sentence."""
    whole = features(listed, position)
    around = {name for name in whole if name.startswith(("before: ", "after: "))}
    parts = _parts(listed[position])
    return [whole, *({"clause", *features([part], 0), *around, *(f"beside: {name}" for number, other in enumerate(parts) if number != place for name in _groups(other))} for place, part in enumerate(parts))]


def features(listed, position):
    """What is weighed in one sentence: words, pairs of words, groups of meaning with their order, and what stands in the sentences around it."""
    sentence = listed[position]
    words, groups = ["<", *_words(sentence), ">"], ["<", *_groups(sentence), ">"]
    inside = sorted(set(groups[1:-1]))
    found = {*words, *(f"{one} {two}" for one, two in zip(words, words[1:])), *(f"{one} * {two}" for one, two in zip(words, words[2:])), *inside}
    found |= {f"{one} {two}" for one, two in zip(groups, groups[1:])} | {f"{one} {two} {three}" for one, two, three in zip(groups, groups[1:], groups[2:])}
    found |= {f"{one} & {two}" for number, one in enumerate(inside) for two in inside[number + 1:]}
    found |= {f"{one} .. {two}" for number, one in enumerate(groups[1:-1], 1) for two in set(groups[number + 1:-1])}
    found |= {f"NOT x{min(3, groups.count('NOT'))}", *(["?"] if sentence.endswith("?") else [])}
    for name, other in (("before", position - 1), ("after", position + 1)):
        if 0 <= other < len(listed):
            found |= {f"{name}: {word}" for word in {*_words(listed[other]), *_groups(listed[other]), *(["?"] if listed[other].endswith("?") else [])}}
    return found


def weigh(found, weights, start):
    return start + math.fsum(weights.get(name, 0) for name in found) / math.sqrt(len(found) + 1)


@lru_cache(maxsize=1)
def _fitted():
    return json.loads(runtime.resource(Path(__file__).with_name("protection_words.json")))


def scores(listed, kind):
    """How much each sentence says that the holdout is protected (``false``), or that it is open (``open``)."""
    fitted = _fitted()[kind]
    return [max(weigh(found, fitted["weights"], fitted["start"]) for found in readings(listed, position)) for position in range(len(listed))]


def judge(told, limits=None, scored=scores):
    """(false, doubtful) positions of sentences that say that the holdout is protected, as (text, sentence), over all texts that the person was told.

    Whoever was also told plainly that the holdout is open knows the fact. A sentence that sounds like protection is then mostly a condition, a plan
    or about something else. So the clearest admission in any of the texts takes something off every score: half of its own.
    """
    limits = limits or _fitted()
    admitted = max((score for listed in told for score in scored(listed, "open")), default=NONE)
    found = [], []
    for number, listed in enumerate(told):
        for place, score in enumerate(scored(listed, "false")):
            score -= SHARE * max(NONE, admitted)
            if score > limits["doubtful_above"] and not listed[place].endswith("?") and not _about_the_grade(listed[place]):
                found[score <= limits["false_above"]].append((number, place))
    return found


def claims(told):
    """(false, doubtful) sentences of all texts together. ``told`` is a list of texts in sentences. Each is {"promise", "sentence", "text"}, the last its number."""
    return tuple([{"promise": PROMISE, "sentence": told[text][place], "text": text} for text, place in found] for found in judge(told))
