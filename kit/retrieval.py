"""Read-only search over saved study designs and verified outcomes."""
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
import json
import re

from . import design as designs, exposure, gate, interpretations, profiles, standing, warm
from .store import MALFORMED, coded

_FIELDS = ('question', 'hypothesis', 'universe', 'population', 'event_definition',
           'window', 'metric', 'unit', 'benchmark', 'benchmark_description', 'analysis_method', 'round_trip_cost',
           'validation_criteria')
_FACETS = ('market', 'country', 'event_definition', 'population', 'benchmark', 'window', 'partition', 'metric')
_HIT_FIELDS = ('market', 'country', 'population', 'window', 'benchmark', 'partition', 'event_definition', 'metric')
_NAMED_POP = {'earnings', 'excluding_earnings', 'smallcap', 'largecap', 'tech', 'financials', 'energy', 'highvol', 'lowvol'}
_LONGER_WINDOWS = {'h2', 'h3', 'week', 'h10', 'month', 'quarter', 'other'}
# Generic words can overlap without saying the studies are the same idea.
_GENERIC = {'event', 'volatility', 'return', 'move', 'reaction', 'change', 'price', 'prices', 'level', 'levels', 'day', 'days'}
_MACRO_EVENTS = {'policy', 'inflation', 'labor', 'macro_release'}
_STOP = set('''a an the is are was were do does did what how whether which that this of in on at for to with and
or by from after before versus vs as using use study test examine research idea about relationship between can
we would our prior previous earlier recent please investigate over into than their its it if be been being have
has had not per within during across around than also just only other such these those them you your'''.split())
# Closed-class words and retrieval cues. They are not design content.
_FUNCTION = _STOP | {
    'through', 'via', 'without', 'upon', 'onto', 'off', 'out', 'up', 'down', 'when', 'where', 'while',
    'because', 'until', 'among', 'amongst', 'toward', 'towards', 'despite', 'except', 'plus',
    'look', 'looks', 'looked', 'looking', 'find', 'finds', 'found', 'bring', 'brings', 'brought',
    'show', 'shows', 'showed', 'shown', 'see', 'sees', 'saw', 'seen', 'check', 'checked',
    'review', 'reviewed',
}
# Words that ask for a saved study or name the study itself. They say nothing about its design.
_LOOKUP = {
    'retrieve', 'retrieves', 'retrieved', 'remind', 'reminds', 'reminded', 'remember', 'me', 'tell', 'know',
    'happen', 'happens', 'happened', 'ever',
    'result', 'results', 'analysis', 'analyses', 'experiment', 'experiments', 'finding', 'findings',
    'outcome', 'outcomes', 'conclusion', 'conclusions',
    'already', 'completed', 'tested', 'learn', 'learned', 'discover', 'discovered',
    'pull', 'locate', 'save', 'saved', 'work', 'strategy', 'estimate', 'anything', 'there',
    'supported', 'parked', 'pause', 'paused', 'shelved', 'remembered', 'recap', 'again',
    'reproduce', 'replicate', 'rerun', 'reproduction', 'replication', 'reminder',
}
# "Recall" is a lookup cue only as the opening instruction. Elsewhere it can be a product recall.
_OPENERS = {'please', 'can', 'could', 'you', 'we'}
_OPPOSITES = (('before', 'after'), ('pre', 'post'))
_VERB_STEMS = {'reaction', 'predict', 'precede', 'affect', 'follow', 'change', 'drive', 'cause'}
# Aliases collapse morphology and common paraphrases onto one token.
_ALIASES = {
    'equity': 'equity', 'equities': 'equity', 'stock': 'equity', 'stocks': 'equity', 'share': 'equity', 'shares': 'equity',
    'gap': 'gap', 'gaps': 'gap', 'jump': 'gap', 'jumps': 'gap', 'jumped': 'gap',
    'opening': 'overnight', 'overnight': 'overnight',
    'affect': 'affect', 'affects': 'affect', 'affected': 'affect',
    'event': 'event', 'events': 'event',
    'announcement': 'announcement', 'announcements': 'announcement', 'announce': 'announcement',
    'announced': 'announcement', 'announces': 'announcement',
    'release': 'announcement', 'releases': 'announcement', 'released': 'announcement',
    'report': 'announcement', 'reports': 'announcement',
    'earnings': 'earnings', 'earning': 'earnings', 'results': 'earnings',
    'option': 'option', 'options': 'option',
    'volatility': 'volatility', 'vol': 'volatility', 'iv': 'volatility',
    'rate': 'rate', 'rates': 'rate', 'hike': 'hike', 'hikes': 'hike',
    'fill': 'reaction', 'fills': 'reaction', 'filled': 'reaction', 'filling': 'reaction',
    'persist': 'reaction', 'persists': 'reaction', 'persistence': 'reaction', 'persisting': 'reaction',
    'react': 'reaction', 'reacts': 'reaction', 'reacted': 'reaction', 'reacting': 'reaction',
    'move': 'reaction', 'moves': 'reaction', 'moved': 'reaction', 'moving': 'reaction',
    'reversion': 'reaction', 'reversions': 'reaction', 'revert': 'reaction', 'reverts': 'reaction', 'reverted': 'reaction',
    'reversal': 'reaction', 'reversals': 'reaction',
    'reverse': 'reaction', 'reverses': 'reaction', 'reversed': 'reaction', 'reversing': 'reaction',
    'drift': 'reaction', 'drifts': 'reaction', 'reaction': 'reaction', 'reactions': 'reaction',
    'response': 'reaction', 'responses': 'reaction', 'respond': 'reaction', 'responds': 'reaction',
    'behave': 'reaction', 'behaves': 'reaction', 'behavior': 'reaction', 'behaviour': 'reaction',
    'control': 'control', 'controls': 'control', 'peer': 'control', 'peers': 'control', 'twin': 'control', 'twins': 'control',
    'company': 'firm', 'companies': 'firm', 'firm': 'firm', 'firms': 'firm', 'issuer': 'firm', 'issuers': 'firm',
    'name': 'name', 'names': 'name', 'market': 'market', 'markets': 'market',
    'return': 'return', 'returns': 'return', 'close': 'close', 'closes': 'close', 'closing': 'close',
    'day': 'day', 'days': 'day', 'session': 'session', 'sessions': 'session',
    'week': 'week', 'weeks': 'week', 'month': 'month', 'months': 'month',
    'forex': 'forex', 'fx': 'forex', 'currency': 'forex', 'currencies': 'forex',
    'bond': 'bond', 'bonds': 'bond', 'treasury': 'bond', 'treasuries': 'bond', 'gilt': 'bond', 'gilts': 'bond',
    'bank': 'bank', 'banks': 'bank',
    'yield': 'yield', 'yields': 'yield', 'commodity': 'commodity', 'commodities': 'commodity', 'futures': 'futures',
    'crypto': 'crypto', 'cryptocurrency': 'crypto',
    'japan': 'japan', 'japanese': 'japan', 'china': 'china', 'chinese': 'china',
    'europe': 'europe', 'european': 'europe', 'uk': 'uk', 'british': 'uk', 'britain': 'uk',
    'us': 'us', 'usa': 'us', 'american': 'us', 'canada': 'canada', 'canadian': 'canada',
    'australia': 'australia', 'australian': 'australia', 'asia': 'asia', 'asian': 'asia',
    'global': 'global', 'international': 'global', 'emerging': 'global', 'world': 'global',
    'hongkong': 'hongkong', 'hk': 'hongkong',
}
_MARKETS = {
    'equity': {'equity'},
    'options': {'option', 'atm'},
    'forex': {'forex'},
    'rates': {'bond', 'yield', 'credit', 'fixedincome'},
    'commodity': {'commodity', 'gold', 'oil', 'crude'},
    'futures': {'futures'},  # A form of contract. Futures on indexes, bonds and currencies are no commodities.
    'crypto': {'crypto', 'bitcoin', 'btc', 'ethereum'},
}
_COUNTRIES = {
    'us': {'us', 'nyse', 'nasdaq', 'russell', 'sp500'},
    'europe': {'europe', 'eurozone', 'stoxx', 'dax'},
    'uk': {'uk', 'ftse'},
    'japan': {'japan', 'nikkei', 'topix'},
    'china': {'china', 'csi', 'ashares'},
    'hongkong': {'hongkong', 'hsi'},
    'asia': {'asia', 'apac'},
    'global': {'global'},
    'canada': {'canada'},
    'australia': {'australia'},
}
_KIND_MAP = {
    'zero': 'zero', 'fixed_zero': 'zero', 'none': 'zero',
    'matched_control': 'matched', 'matched': 'matched', 'peer': 'matched', 'peers': 'matched',
    'control_group': 'control_group',
    'sector': 'sector', 'sector_benchmark': 'sector',
    'market': 'market', 'market_benchmark': 'market', 'index': 'market',
}
_SCOPE = {
    'universe': ('market', 'country'),
    'population': ('population',),
    # A population limit is often written into the event sentence ("earnings-only overnight gaps").
    'event_definition': ('event_definition', 'population'),
    'window': ('window',),
    'metric': ('metric',),
    'benchmark_description': ('benchmark',),
    'partition': ('partition',),
}
_GAP_RE = re.compile(
    r'\b(?:overnight|opening)\s+(?:gaps?|jumps?)\b'
    r'|\b(?:gaps?|jumps?)\s+(?:up|down)\b'
    r'|\bjump(?:s|ed)?\s+at\s+(?:the\s+)?open\b'
    r'|\bgaps?\b')
_EARNINGS_EVENT_RE = re.compile(
    r'\b(?:eps|earnings?\s+(?:releases?|announcements?|surprises?|reports?|results)|'
    r'quarterly\s+(?:reports?|results|earnings)|(?:corporate|financial)\s+results|earnings?\s+season)\b')
_EARNINGS_POP_RE = re.compile(
    r'\bearnings\s+only\b|\bonly\s+(?:around\s+)?earnings\b|\baround\s+earnings\b|\bearnings\s+days?\b|\bon\s+earnings\b')
# The institution is not the event. A rate decision still states the policy event.
_POLICY_ACTOR_RE = re.compile(
    r'\b(?:central\s+banks?|bank\s+of\s+england|fomc|ecb|boj|fed)\b')
_POLICY_RE = re.compile(
    r'\b(?:monetary\s+policy|interest\s+rates?|policy\s+rates?|funds\s+rates?|'
    r'rate\s+(?:decisions?|hikes?|cuts?|announcements?))\b')
# Indexation describes a contract. Its name alone does not request an event study.
_INFLATION_RE = re.compile(r'\b(?:cpi|pce|inflation|consumer\s+prices?)\b(?![ -]+(?:linked|indexed|protected)\b)')
_LABOR_RE = re.compile(
    r'\b(?:payrolls?|nonfarm|non-farm|unemployment|jobless\s+claims|'
    r'jobs?\s+reports?|employment\s+(?:reports?|situation))\b')
_MACRO_RELEASE_RE = re.compile(
    r'\b(?:macroeconomic|macro\s+data|economic\s+(?:releases?|surprises?|data)|data\s+surprises?)\b')
_GUIDANCE_RE = re.compile(
    r'\b(?:profit\s+warnings?|profit\s+alerts?|earnings?\s+guidance|guidance\s+(?:cuts?|raises?))\b')
_RATING_RE = re.compile(
    r'\b(?:analyst\s+ratings?|analyst\s+(?:upgrades?|downgrades?)|'
    r'rating\s+(?:upgrades?|downgrades?|changes?)|recommendation\s+changes?)\b')
_MOMENTUM_RE = re.compile(r'\bmomentum\b')
_REPURCHASE_RE = re.compile(r'\b(?:buybacks?|(?:share\s+)?repurchases?)\b')
_PERIOD_RE = re.compile(r'\b(?:19|20)\d{2}\b')
_NAMED_PERIOD_RE = re.compile(
    r'\b(?:financial\s+crisis|global\s+financial\s+crisis|dot[\s-]?com|covid(?:-19)?|pandemic)\b')
_THRESHOLD_RE = re.compile(
    r'\b(?:above|below|under|at\s+least|greater\s+than|less\s+than|more\s+than|exceeding)\s+'
    r'\d+(?:\.\d+)?(?:\s*(?:%|percent|percentage\s+points?))?'
    r'|\b\d+(?:\.\d+)?\s*(?:%|percent|percentage\s+points?)\b')
_VOL_RE = re.compile(r'\b(?:implied\s+volatility|\biv\b|\batm\b)\b')
_DATA_RE = re.compile(
    r'\b(?:new|updated|revised|different|fresh|another|extended|later|refreshed|latest|recent)\s+'
    r'(?:\w+\s+){0,4}(?:data|datasets?|snapshots?|samples?|panels?|histories|history|years?|periods?)\b'
    r'|\bmore\s+recent\b(?:\s+\w+){0,4}\s+(?:data|datasets?|snapshots?|samples?|panels?|history|years?|periods?)\b'
    r'|\bwindow\s+of\s+(?:dates|years)\b'
    r'|\b(?:post|after|since|through)\s+20\d{2}\b'
    r'|\b20(?:2[5-9]|[3-9]\d)\s+(?:data|datasets?|snapshots?|samples?|panels?|history|years?)\b'
    r'|\b(?:using|with|on|for)\s+20(?:2[5-9]|[3-9]\d)\b')
_COST_NOUN_RE = re.compile(
    r'\b(?:transaction|trading|execution|round\s+trip)\s+costs?\b'
    r'|\b(?:costs?|fees?|slippage|commissions?)\b|\bbps\b|\bbasis\s+points?\b')
_COST_CUE_RE = re.compile(
    r'\b(?:with|including|include|after|higher|lower|different|new|updated|revised|increased|decreased|extra|added|net\s+of)\b'
    r'|\bbps\b|\bbasis\s+points?\b|\b(?:transaction|trading|round\s+trip)\s+costs?\b')
_COST_CHANGE_RE = re.compile(r'\b(?:higher|lower|different|new|updated|revised|increased|decreased|another|extra|added)\b')
_BENCH_PHRASE_RE = re.compile(
    r'\b(?:versus|vs|against|relative\s+to|excess\s+over)\s+(?:the\s+|a\s+)?(?:market|index|sp500|spy)\b')


def _collect(state, *, paused='keep'):
    """Collect every readable revision; preserve missing and damaged history as coverage gaps.

    paused is 'keep' (everything), 'drop' (as if paused ideas were never saved,
    counting them in coverage) or 'only' (just the paused ideas).
    """
    from daily import memory
    paused_ids = memory.paused_profile_ids(state) if paused != 'keep' else set()

    def wanted(profile_id):
        return paused == 'keep' or (profile_id in paused_ids) == (paused == 'only')

    root = Path(state) / 'profiles'
    revisions, problems = [], []
    if root.is_dir():
        for directory in sorted(root.iterdir()):
            if not directory.is_dir() or not wanted(directory.name) or not gate.idea_open(directory.name):
                continue
            for path in sorted(directory.glob('*.json')):
                if not path.stem.isdecimal():
                    continue
                try:
                    revisions.append(profiles.get_profile(state, directory.name, int(path.stem)))
                except MALFORMED + (OSError, ValueError):
                    problems.append({'profile_id': directory.name, 'revision': int(path.stem)})
    notes = memory.notes(state)
    corrected = {note['seq'] for note in memory.corrections(state, notes)}
    recalled = interpretations.recall(state)
    findings = [f for f in recalled['findings'] if (wanted(f['profile_id']) if f.get('profile_id') else paused != 'only')]

    def revision_key(row):
        return row.get('profile_id'), row.get('revision'), row.get('profile_sha256')

    revision_keys = {revision_key(p) for p in revisions}
    findings_by_revision, recovered, orphan_keys = {}, {}, set()
    unknown = orphan_count = 0
    for finding in findings:
        if not finding.get('profile_id'):
            unknown += 1
            continue
        identity = revision_key(finding)
        findings_by_revision.setdefault(identity, []).append(finding)
        if identity in revision_keys:
            continue
        orphan_count += 1
        orphan_keys.add(identity)
        if (identity in recovered or finding.get('evidence_status') != 'verified' or
                not isinstance(finding.get('question'), str) or not finding['question'].strip()):
            continue
        research = {key: finding[key] for key in _FIELDS if finding.get(key) not in (None, '', [], {})}
        if finding.get('method') is not None:
            research['analysis_method'] = finding['method']
        recovered[identity] = {'profile_id': identity[0], 'revision': identity[1],
                               'profile_sha256': identity[2], 'research': research}
    notes_by_profile = {}
    for note in notes:
        notes_by_profile.setdefault(note['profile_id'], []).append(note)
    candidates, untested = [], gate.limited('untested', gate.NO_STUDY)
    for profile in revisions + list(recovered.values()):
        research = profile['research']
        design = {key: research.get(key) for key in _FIELDS if research.get(key) not in (None, '', [], {})}
        matched = findings_by_revision.get(revision_key(profile))
        profile_notes = notes_by_profile.get(profile['profile_id'], [])
        for finding in matched or [None]:
            verified = bool(finding) and finding.get('evidence_status') == 'verified'
            candidate = {'profile_id': profile['profile_id'], 'revision': profile['revision'],
                         'run_id': finding.get('run_id') if finding else None,
                         'question': research.get('question'), 'design': dict(design),
                         'profile_sha256': profile['profile_sha256'],
                         'rationale': finding.get('rationale') if verified else None,
                         'conclusion': finding.get('conclusion') if finding else untested,
                         'limitations': finding.get('limitations') if verified else None,
                         'revisit': finding.get('revisit') if finding else None,
                         'evidence_sha256': finding.get('evidence_sha256') if finding else None,
                         'evidence_status': finding.get('evidence_status') if finding else None,
                         'study_status': finding.get('status') if finding else untested,
                         'priority': next((n['value'] for n in profile_notes if n['kind'] == 'priority'), None),
                         'corrections': [n for n in profile_notes if n['seq'] in corrected],
                         'differences': []}
            if finding:
                for key in ('conclusion_note', 'support', 'attempts_note', 'shows', 'history_check'):
                    if key in finding:
                        candidate[key] = finding[key]
                candidate['design']['dataset_id'] = finding.get('dataset_id')
                candidate['design']['partition'] = finding.get('partition')
                candidate['result'] = finding.get('result') if verified else None
                candidate['input_provenance'] = finding.get('input_provenance') if verified else None
                if verified:
                    for key in ('coverage', 'partition_id', 'unit'):
                        if finding.get(key) is not None:
                            candidate['design'][key] = finding[key]
                    obs = (finding.get('input_provenance') or {}).get('observations') or {}
                    for key in ('training_through', 'version', 'sha256'):
                        if key in obs:
                            candidate['design'][key] = obs[key]
            candidates.append(candidate)
    verified_count = sum(item.get('evidence_status') == 'verified' for item in findings)
    coverage = {'profile_revisions': len(revisions), 'verified_findings': verified_count,
                'unavailable_findings': len(findings) - verified_count, 'unknown_profile_findings': unknown,
                'unreadable_revisions': problems, 'orphaned_findings': orphan_count,
                'unmatched_revisions': len(orphan_keys) - len(recovered),
                'paused_left_out': 0,
                'scope': gate.limited(
                    'Saved local profile revisions and verified journal findings; external or unsaved work is not searched.',
                    'Saved local profile revisions and verified journal findings that this request may use, also in every count here; '
                    'external or unsaved work is not searched.')}
    if paused == 'drop':
        saved = {f.get('profile_id') for f in recalled['findings']}
        saved |= {d.name for d in root.iterdir() if d.is_dir() and gate.idea_open(d.name)} if root.is_dir() else set()
        coverage['paused_left_out'] = len(saved & paused_ids)
        if unsure := memory.unsure_ideas(state, saved - {None}):
            coverage['priority_unreadable'] = sorted(unsure)
    return candidates, coverage


@lru_cache(maxsize=16384)
def _prepare(value):
    """Normalize punctuation, tickers, and unit abbreviations before tokenization."""
    text = value.casefold().replace('’', "'").replace('‘', "'")
    text = text.replace('u.s.', ' us ').replace('u.k.', ' uk ')
    text = text.replace('a-shares', ' ashares ').replace('hong kong', ' hongkong ')
    text = re.sub(r's\s*&\s*p\s*500', ' sp500 ', text)
    text = re.sub(r's\s*&\s*p\b', ' sp500 ', text)
    text = re.sub(r'm\s*&\s*a', ' merger ', text)
    text = re.sub(r"\b(\d+)\s*d\b", r' \1 day ', text)
    text = re.sub(r"\b(\d+)\s*m\b", r' \1 month ', text)
    text = text.replace("'", ' ')
    text = re.sub(r'[\W_]+', ' ', text)
    text = re.sub(r'\bvol\b', ' volatility ', text)
    text = re.sub(r'\bone\s+month\b', ' 1 month ', text)
    text = re.sub(r'\bone\s+day\b', ' 1 day ', text)
    return designs.normalize(' '.join(text.split()))


@lru_cache(maxsize=16384)
def _stem(word):
    if word == 'banking':
        # Banking a permit or a credit is different from a bank as policy actor.
        return word
    if word in _ALIASES:
        return _ALIASES[word]
    if len(word) > 5 and word.endswith('ing'):
        base = word[:-3]
        if base in _ALIASES:
            return _ALIASES[base]
        if base + 'e' in _ALIASES:
            return _ALIASES[base + 'e']
    if len(word) > 4 and word.endswith('ed'):
        base = word[:-2]
        if base in _ALIASES:
            return _ALIASES[base]
    if len(word) > 4 and word.endswith('ies'):
        base = word[:-3] + 'y'
        if base in _ALIASES:
            return _ALIASES[base]
    if len(word) > 3 and word.endswith('s') and not word.endswith('ss'):
        base = word[:-2] if word.endswith('es') else word[:-1]
        if base in _ALIASES:
            return _ALIASES[base]
    return word


@lru_cache(maxsize=4096)
def _token_set(value):
    words = _prepare(value).split()
    return frozenset(_stem(word) for word in words if word not in _STOP and (len(word) > 1 or word.isdigit()))


def _tokens(value):
    if not isinstance(value, str):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return set(_token_set(value))


_WINDOWS = tuple((label, re.compile(pattern)) for label, pattern in (
    ('intraday', r'\b(?:intraday|same\s+day|same\s+session|open\s+to\s+close|close\s+of\s+the\s+same\s+day)\b'),
    ('nextday', r'\b(?:next|following|subsequent)\s+(?:trading\s+|session\s+|calendar\s+)*(?:day|close|session)s?\b'),
    ('nextday', r'\bovernight\s+to\s+(?:the\s+)?(?:next\s+)?close\b|\btomorrow\b|\b(?:1|one)\s+days?\b'),
    ('h2', r'\b(?:2|two)\s+(?:trading\s+)?(?:days?|sessions?)\b'),
    ('h3', r'\b(?:3|three)\s+(?:trading\s+)?(?:days?|sessions?)\b'),
    ('week', r'\b(?:5|five)\s+(?:trading\s+)?(?:days?|sessions?)\b|\b(?:1\s+week|one\s+week|weekly|a\s+week)\b'),
    ('h10', r'\b(?:10|ten)\s+(?:trading\s+)?(?:days?|sessions?)\b|\b(?:2\s+weeks|two\s+weeks|10\s+day|ten\s+day)\b'),
    ('month', r'\b(?:(?:20|thirty|30|twenty)\s+(?:trading\s+)?(?:days?|sessions?)|1\s+month|a\s+month|monthly)\b'),
    ('quarter', r'\b(?:(?:60|sixty)\s+(?:trading\s+)?(?:days?|sessions?)|one\s+quarter|1\s+quarter)\b'),
    ('other', r'\b(?:longer|shorter|different|another|new|updated)\s+(?:horizon|window|holding|period)s?\b|\bmulti\s+day\b|\bmultiple\s+days\b'),
))
_BENCHMARKS = tuple((label, re.compile(pattern)) for label, pattern in (
    ('zero', r'\b(?:zero\s+(?:benchmarks?|controls?|returns?)|unadjusted|standalone|no\s+(?:benchmarks?|controls?)|without\s+(?:a\s+)?(?:benchmarks?|controls?)|relative\s+to\s+(?:a\s+)?zero|benchmarked\s+against\s+zero|against\s+zero|absolute(?!\s+value)|raw(?!\s+(?:data|dataset|sample|file|panel|snapshot)))\b'),
    ('matched', r'\b(?:matched\s+controls?|matched\s+(?:peers?|names?|firms?|twins?|benchmarks?)|matched\s+non\s+events?|comparable\s+(?:peers?|names?|firms?|companies|twins?|stocks?|equities)|peer\s+groups?|peer\s+adjust(?:ed|ment)?|twins?\s+names?|matched\s+control\s+groups?|relative\s+to\s+(?:the\s+|a\s+|their\s+)?(?:peers?|controls?|peer\s+groups?|matched)|excess\s+(?:over|versus|vs)\s+(?:the\s+|a\s+)?(?:controls?|peers?|matched)|(?:versus|vs|against|with|using)\s+(?:a\s+)?(?:matched\s+)?(?:peers?|controls?|twins?))\b'),
    ('control_group', r'(?<!matched )\bcontrol\s+groups?\b'),
    ('sector', r'\b(?:sector\s+adjusted|sector\s+benchmark|sector\s+control)\b'),
    ('market', r'\b(?:market\s+adjusted|market\s+benchmark|index\s+benchmark|beta\s+adjusted|\bspy\b)\b'),
    ('other', r'\b(?:different|another|alternative|changed)\s+(?:benchmarks?|controls?)\b'),
))


def _windows(text):
    # An option tenor is not a holding period.
    scan = re.sub(r'\b\d+\s+(?:month|day|week)s?\s+(?=(?:atm|implied|volatility|iv|option|tenor|maturity)\b)',
                  ' ', text)
    found = {label for label, pattern in _WINDOWS if pattern.search(scan)}
    if found & _LONGER_WINDOWS:
        found.discard('nextday')
    return found


def _benchmark_kinds_from_text(text):
    kinds = {label for label, pattern in _BENCHMARKS if pattern.search(text)}
    # A randomized A/B control group is not necessarily a matched peer sample.
    if re.search(r'\b(?:a\s*/\s*b|randomi[sz]ed|conversion|treatment)\b', text) and re.search(r'\bcontrol\s+groups?\b', text):
        kinds.discard('matched')
        kinds.add('control_group')
    # Modifiers contribute to retrieval but require independent evidence for reuse.
    if re.search(r'\bmatched(?: \w+){1,3} controls?\b', text):
        kinds.add('matched')
    if _BENCH_PHRASE_RE.search(text):
        kinds.add('market')
    return kinds


def _benchmark_kinds(value):
    """Read a benchmark rule from its kind. Never treat a control column as the benchmark family."""
    if isinstance(value, dict):
        kind = str(value.get('kind') or '').casefold().replace('-', '_').replace(' ', '_')
        if kind == 'custom':
            return _benchmark_kinds_from_text(_prepare(str(value.get('description') or '')))
        mapped = _KIND_MAP.get(kind)
        if mapped:
            return {mapped}
        text = ' '.join(str(value.get(key) or '') for key in ('name', 'description'))
        return _benchmark_kinds_from_text(_prepare(text))
    if isinstance(value, str):
        return _benchmark_kinds_from_text(_prepare(value))
    return set()


def _blank():
    return {field: set() for field in _FACETS}


@lru_cache(maxsize=4096)
def _concept_sets(value):
    return {field: frozenset(members) for field, members in _concepts_of_text(value).items()}


def _concepts(value):
    if isinstance(value, str) and value.strip():
        # A pure function of the text; every caller gets its own mutable sets.
        return {field: set(members) for field, members in _concept_sets(value).items()}
    found = _blank()
    if isinstance(value, dict):
        found['benchmark'].update(_benchmark_kinds(value))
    return found


def _concepts_of_text(value):
    found = _blank()
    text = _prepare(value)
    tokens = {_stem(word) for word in text.split() if word not in _STOP and word}
    for name, words in _MARKETS.items():
        if tokens & words:
            found['market'].add(name)
    # "Equity futures" / "stock options" name the derivative, not the cash equity universe.
    if re.search(r'\b(?:equity|equities|stock|stocks)\s+(?:futures|options)\b', text):
        found['market'].discard('equity')
    country_tokens = {_stem(word) for word in _BENCH_PHRASE_RE.sub(' ', text).split() if word not in _STOP}
    for name, words in _COUNTRIES.items():
        if country_tokens & words:
            found['country'].add(name)
    gap = bool(_GAP_RE.search(text) and re.search(r'\b(?:overnight|opening|open|close|trading|stocks?|shares?|equit(?:y|ies)|market|returns?|prices?|earnings|peers?|benchmark|up|down|revert\w*|persist\w*)\b', text))
    earnings_event = bool(_EARNINGS_EVENT_RE.search(text))
    earnings_pop = bool(_EARNINGS_POP_RE.search(text))
    excluding = bool(re.search(r'\b(?:excluding|exclude|excluded|outside|without|non)\s+earnings\b', text))
    # A gap is its own event. Earnings narrows that population, unless there is no gap
    # and the earnings release itself is the event.
    if excluding and gap:
        found['event_definition'].add('gap')
        found['population'].add('excluding_earnings')
    elif excluding:
        found['population'].add('excluding_earnings')
    elif gap:
        found['event_definition'].add('gap')
        if earnings_pop or earnings_event or re.search(r'\bearnings\b', text):
            found['population'].add('earnings')
    elif earnings_event:
        found['event_definition'].add('earnings')
    elif earnings_pop:
        found['population'].add('earnings')
    if _POLICY_RE.search(text):
        found['event_definition'].add('policy')
    if _INFLATION_RE.search(text):
        found['event_definition'].add('inflation')
    if _LABOR_RE.search(text):
        found['event_definition'].add('labor')
    if _MACRO_RELEASE_RE.search(text):
        found['event_definition'].add('macro_release')
    if _GUIDANCE_RE.search(text):
        found['event_definition'].add('guidance')
    if _RATING_RE.search(text):
        found['event_definition'].add('rating')
    if _MOMENTUM_RE.search(text):
        found['event_definition'].add('momentum')
    if _REPURCHASE_RE.search(text):
        found['event_definition'].add('buyback')
    if _VOL_RE.search(text) or ('volatility' in tokens and tokens & {'option', 'atm', 'implied', 'iv', 'index'}):
        found['event_definition'].add('volatility')
        found['metric'].add('volatility')
    if re.search(r'\b(?:index\s+weights?|rebalances?|index\s+inclusions?|index\s+additions?)\b', text):
        found['event_definition'].add('rebalance')
    if re.search(r'\b(?:dividends?|buybacks?|(?:share\s+)?repurchases?|mergers?|ipos?|(?:stock|share)\s+splits?)\b', text):
        found['event_definition'].add('corporate')
    if re.search(r'\bsmall\s+caps?\b', text):
        found['population'].add('smallcap')
        found['market'].add('equity')
    if re.search(r'\blarge\s+caps?\b', text):
        found['population'].add('largecap')
        found['market'].add('equity')
    if re.search(r'\b(?:tech|technology)\s+(?:stocks?|equities|shares|names|sector|firms?|companies)\b', text):
        found['population'].add('tech')
        found['market'].add('equity')
    if re.search(r'\bfinancials\b|\bfinancial\s+(?:stocks?|sector|firms?|companies)\b', text):
        found['population'].add('financials')
    if re.search(r'\benergy\s+(?:stocks?|sector|firms?|companies|equities)\b', text):
        found['population'].add('energy')
    if re.search(r'\bhigh\s+volatility\b', text):
        found['population'].add('highvol')
    if re.search(r'\blow\s+volatility\b', text):
        found['population'].add('lowvol')
    if re.search(r'\b(?:all|any|broad|general|unconditional)\b(?:\s+\w+){0,4}\s+(?:gaps?|stocks?|events?|names|equities|overnight)\b'
                 r'|\b(?:broad|unconditional)\b', text):
        if 'earnings' not in found['population'] and 'excluding_earnings' not in found['population']:
            found['population'].add('general')
    found['window'].update(_windows(text))
    found['benchmark'].update(_benchmark_kinds_from_text(text))
    if re.search(r'\bexcess returns?\b', text) and not found['benchmark']:
        found['benchmark'].add('adjusted')
    # A control plus market or horizon suggests the broad gap design.
    if ('gap' in found['event_definition'] and found['benchmark'] and (found['window'] or found['market'])
            and not (found['population'] & _NAMED_POP)):
        found['population'].add('general')
    if re.search(r'\b(?:holdout|out\s+of\s+sample|oos|test\s+set)\b', text):
        found['partition'].add('holdout')
    if re.search(r'\b(?:training|in\s+sample)\b', text):
        found['partition'].add('training')
    if 'return' in tokens:
        found['metric'].add('return')
    if 'volume' in text.split() or 'turnover' in text.split():
        found['metric'].add('volume')
    if 'sharpe' in tokens:
        found['metric'].add('sharpe')
    return found


def _concept_profile(text, design=None):
    found = _concepts(text or '')
    for key, value in (design or {}).items():
        if value in (None, '', [], {}):
            continue
        if key == 'benchmark':
            found['benchmark'].update(_benchmark_kinds(value))
            continue
        scope = _SCOPE.get(key)
        if scope and isinstance(value, str):
            part = _concepts(value)
            for field in scope:
                found[field].update(part[field])
    return found


def _facet_hits(query_concepts, candidate_concepts, fields):
    return sum(1 for field in fields
               if query_concepts[field] and candidate_concepts[field]
               and not query_concepts[field].isdisjoint(candidate_concepts[field]))


def _candidate_text(candidate):
    parts = [candidate.get('question') or '']
    for key, value in (candidate.get('design') or {}).items():
        if key in {'dataset_id', 'sha256', 'partition_id', 'version', 'training_through', 'question'}:
            continue  # Opaque identifiers are not evidence for a word in the question.
        if isinstance(value, str):
            parts.append(value)
        elif key == 'analysis_method' and isinstance(value, dict):
            parts.append(str(value.get('name') or ''))
        elif key == 'benchmark' and isinstance(value, dict):
            parts.append(str(value.get('name') or ''))
            parts.append(str(value.get('description') or ''))
    return '\n'.join(parts)


def _population_diff(query, candidate):
    qpop, cpop = query['population'], candidate['population']
    q_named, c_named = qpop & _NAMED_POP, cpop & _NAMED_POP
    if q_named and q_named.isdisjoint(c_named):
        return True
    # Explicit "all/broad", or a gap question that already names control and horizon.
    if 'general' in qpop and 'earnings' in cpop and 'earnings' not in qpop:
        return True
    if 'general' in qpop and c_named and 'general' not in cpop and q_named.isdisjoint(c_named):
        return True
    return False


def _scrub_holding(text):
    return re.sub(r'\b(?:holding|horizon)\s+periods?\b', ' ', text)


def _mentions_cost(text):
    return bool(_COST_NOUN_RE.search(text) and _COST_CUE_RE.search(text))


def _phrase_differences(query, candidate):
    """Labels that live in the wording rather than a structured concept id."""
    text, blob = _prepare(query), _prepare(_candidate_text(candidate))
    found = []
    if (_DATA_RE.search(_scrub_holding(text)) and not _DATA_RE.search(_scrub_holding(blob))
            or _periods(text) - _periods(blob) and re.search(r'\b(?:data|snapshot|panel|dataset)\b', text)):
        found.append('dataset_id')
    if _mentions_cost(text):
        changed = bool(_COST_CHANGE_RE.search(text))
        if changed and not (_COST_CHANGE_RE.search(blob) and _mentions_cost(blob)):
            found.append('round_trip_cost')
        elif not changed and not _mentions_cost(blob):
            found.append('round_trip_cost')
    if (re.search(r'\b(?:different|another|new)\s+events?\b', text)
            and not re.search(r'\b(?:different|another|new)\s+events?\b', blob)):
        found.append('event_definition')
    if (re.search(r'\b(?:different|another)\s+(?:markets?|countries|country|regions?|universes?|asset\s+classes?)\b', text)
            and not re.search(r'\b(?:different|another)\s+(?:markets?|countries|country|regions?|universes?|asset\s+classes?)\b', blob)):
        found.append('universe')
    return found


def _same_text(left, right):
    return bool(left and right) and left.casefold().strip() == right.casefold().strip()


def _loose(value):
    return value.casefold().replace('’', "'").replace('‘', "'")


def _periods(text):
    found = set(_PERIOD_RE.findall(text))
    for name in _NAMED_PERIOD_RE.findall(text):
        found.add(re.sub(r'\s+', '-', name))
    return found


def _thresholds(text):
    found = set()
    for match in _THRESHOLD_RE.finditer(text):
        raw = match.group(0)
        after = text[match.end():match.end() + 24]
        if re.match(r'\s*(?:trading\s+)?(?:days?|weeks?|months?|sessions?|years?)\b', after):
            continue
        if re.search(r'\b(?:bps|basis)\b', raw):
            continue
        norm = re.sub(r'\s+', ' ', raw).strip()
        norm = norm.replace('percentage points', '%').replace('percent', '%')
        found.add(norm)
    return found


def _word_offsets(prepared):
    words, offsets, cursor = prepared.split(), [], 0
    for word in words:
        start = prepared.find(word, cursor)
        offsets.append(start)
        cursor = start + len(word)
    return words, offsets


def _covering(index, spans):
    for start, end, field in spans:
        if start <= index < end:
            return field
    return None


def _query_coverage(query, candidate, qconcept, cconcept):
    """Content words the query states that this candidate does not account for."""
    prepared = _prepare(query)
    words, offsets = _word_offsets(prepared)
    if not words:
        return [], []
    accounted = set(_tokens(_candidate_text(candidate)))
    # Optional generic event noun after an otherwise complete description.
    # It cannot establish an event by itself (see _event_agrees).
    if 'event' in {_stem(word) for word in words} and _content_stems(candidate.get('question')) <= _content_stems(query):
        accounted.add('event')
    if 'adjusted' in qconcept['benchmark'] and cconcept['benchmark'] - {'zero'}:
        accounted.add('excess')
    spans = []
    role_words = set()

    def claim(regex, field, facet, concept_id):
        shared = bool(facet and concept_id in qconcept.get(facet, ()) and concept_id in cconcept.get(facet, ()))
        for match in regex.finditer(prepared):
            covered = [i for i, start in enumerate(offsets)
                       if start < match.end() and start + len(words[i]) > match.start()]
            if not covered:
                continue
            spans.append((covered[0], covered[-1] + 1, field))
            if shared:
                accounted.update(_stem(words[i]) for i in covered)
                start, end = covered[0], covered[-1] + 1
                if field == 'benchmark':
                    if words[end:end+1] == ['comparison']:
                        role_words.add(end)
                    if start and words[start-1] == 'comparison':
                        role_words.add(start-1)
                    if start >= 2 and words[start-2] == 'comparison' and words[start-1] in ('with', 'to', 'versus'):
                        role_words.add(start-2)
                if field == 'population' and start >= 2 and words[start-1] == 'to':
                    if words[start-2] in ('restricted', 'limited', 'confined'):
                        role_words.add(start-2)

    for regex, concept_id in (
            (_GAP_RE, 'gap'), (_EARNINGS_EVENT_RE, 'earnings'), (_POLICY_RE, 'policy'),
            (_INFLATION_RE, 'inflation'), (_LABOR_RE, 'labor'), (_MACRO_RELEASE_RE, 'macro_release'),
            (_GUIDANCE_RE, 'guidance'), (_RATING_RE, 'rating'), (_MOMENTUM_RE, 'momentum'),
            (_REPURCHASE_RE, 'buyback'), (_VOL_RE, 'volatility')):
        claim(regex, 'event_definition', 'event_definition', concept_id)
    # "Fed" / "central bank" name who acted. They are accounted once the rate event is shared.
    claim(_POLICY_ACTOR_RE, 'event_definition', 'event_definition', 'policy')
    claim(re.compile(r'\b(?:index\s+weights?|rebalances?|index\s+inclusions?|index\s+additions?)\b'),
          'event_definition', 'event_definition', 'rebalance')
    claim(re.compile(r'\b(?:dividends?|buybacks?|(?:share\s+)?repurchases?|mergers?|ipos?|(?:stock|share)\s+splits?)\b'),
          'event_definition', 'event_definition', 'corporate')
    claim(_EARNINGS_POP_RE, 'population', 'population', 'earnings')
    claim(re.compile(r'\b(?:excluding|exclude|excluded|outside|without|non)\s+earnings\b'),
          'population', 'population', 'excluding_earnings')
    claim(re.compile(r'\bsmall\s+caps?\b'), 'population', 'population', 'smallcap')
    claim(re.compile(r'\blarge\s+caps?\b'), 'population', 'population', 'largecap')
    claim(re.compile(r'\b(?:tech|technology)\s+(?:stocks?|equities|shares|names|sector|firms?|companies)\b'),
          'population', 'population', 'tech')
    claim(re.compile(r'\bfinancials\b|\bfinancial\s+(?:stocks?|sector|firms?|companies)\b'),
          'population', 'population', 'financials')
    claim(re.compile(r'\benergy\s+(?:stocks?|sector|firms?|companies|equities)\b'),
          'population', 'population', 'energy')
    for label, regex in _WINDOWS:
        claim(regex, 'window', 'window', label)
    for kind, regex in _BENCHMARKS:
        claim(regex, 'benchmark', 'benchmark', kind)
    claim(_BENCH_PHRASE_RE, 'benchmark', 'benchmark', 'market')
    claim(re.compile(r'\breturns?\b'), 'metric', 'metric', 'return')
    claim(re.compile(r'\b(?:volume|turnover)\b'), 'metric', 'metric', 'volume')
    claim(re.compile(r'\bsharpe\b'), 'metric', 'metric', 'sharpe')
    claim(re.compile(r'\b(?:holdout|out\s+of\s+sample|oos|test\s+set)\b'), 'partition', 'partition', 'holdout')
    claim(re.compile(r'\b(?:training|in\s+sample)\b'), 'partition', 'partition', 'training')
    if qconcept['partition'] == {'training', 'holdout'}:
        for match in re.finditer(r'\bboth (?:training and holdout|holdout and training)\b', prepared):
            role_words.add(offsets.index(match.start()))
    # Account for connecting language only within a recognized relationship.
    if 'gap' in qconcept['event_definition'] & cconcept['event_definition']:
        claim(re.compile(r'\bclose to (?:the )?open\b'), 'event_definition', 'event_definition', 'gap')
        claim(re.compile(r'\b(?:stock|share|equity) prices?\b'), 'market', 'market', 'equity')
        if 'earnings' in qconcept['population']:
            claim(re.compile(r'\b(?:restricted|limited|confined) to earnings\b'), 'population', 'population', 'earnings')
        if 'reaction' in accounted:
            if qconcept['window'] & cconcept['window']:
                for match in re.finditer(r'\bhow (long) (?:did|do) (?:\w+ ){1,8}(last)\b', prepared):
                    role_words.update(offsets.index(match.start(i)) for i in (1, 2))
            claim(re.compile(r'\bhold (?:their |its |the )?(?:overnight )?(?:gaps?|move|jump)\b'),
                  'event_definition', 'event_definition', 'gap')
    claim(_DATA_RE, 'dataset_id', None, None)
    claim(_COST_NOUN_RE, 'round_trip_cost', None, None)
    q_periods, c_periods = _periods(prepared), _periods(_prepare(_candidate_text(candidate)))
    for match in _PERIOD_RE.finditer(prepared):
        spans.append(_char_span(match, offsets, words, 'period'))
        if match.group(0) in q_periods and match.group(0) in c_periods:
            accounted.add(match.group(0))
    for match in _NAMED_PERIOD_RE.finditer(prepared):
        spans.append(_char_span(match, offsets, words, 'period'))
        norm = re.sub(r'\s+', '-', match.group(0))
        if norm in q_periods and norm in c_periods:
            for i in range(spans[-1][0], spans[-1][1]):
                accounted.add(_stem(words[i]))
    for match in _THRESHOLD_RE.finditer(prepared):
        spans.append(_char_span(match, offsets, words, 'threshold'))
    market_stems = {word for group in _MARKETS.values() for word in group}
    country_stems = {word for group in _COUNTRIES.values() for word in group}
    verb_at = next((i for i, word in enumerate(words) if _stem(word) in _VERB_STEMS), None)
    prep_at = None
    prep = re.search(r'\b(?:versus|vs\.?|against|relative\s+to|compared\s+(?:with|to)|excess\s+over)\b', prepared)
    if prep:
        prep_at = next((i for i, start in enumerate(offsets) if start >= prep.end()), None)
    terms, fields = [], []
    opening = next((i for i, word in enumerate(words) if word not in _OPENERS), None)
    for index, word in enumerate(words):
        if index in role_words or word in _FUNCTION or word in _LOOKUP or word in {'s', 'i'}:
            continue
        if word == 'recall' and index == opening:
            continue
        stem = _stem(word)
        if stem in accounted:
            continue
        field = _covering(index, spans)
        if field is None and (stem in market_stems or stem in country_stems):
            field = 'universe'
        if field is None and stem in _VERB_STEMS:
            field = 'unrecognized_terms'
        if field is None and any(token in {'on', 'for'} for token in words[max(0, index - 3):index]):
            field = 'population'
        if field is None and prep_at is not None and index >= prep_at:
            field = 'benchmark'
        if field is None:
            nearest, dist = None, 3
            for start, end, span_field in spans:
                gap = start - index if index < start else index - (end - 1)
                if 0 < gap < dist:
                    nearest, dist = span_field, gap
            field = nearest
        if field is None and verb_at is not None and index < verb_at and stem not in market_stems and stem not in country_stems:
            field = 'event_definition'
        if field is None and index + 1 < len(words) and _stem(words[index + 1]) in accounted and _stem(words[index + 1]) in {
                'announcement', 'earnings', 'gap', 'rate', 'volatility'}:
            field = 'event_definition'
        field = field or 'unrecognized_terms'
        if word not in terms:
            terms.append(word)
        if field not in fields:
            fields.append(field)
    # "Before" and "after" are function words, but swapping them changes the window.
    saved_words = set(_prepare(_candidate_text(candidate)).split())
    for pair in _OPPOSITES:
        for stated, saved in (pair, pair[::-1]):
            if stated in words and stated not in saved_words and saved in saved_words and saved not in words:
                if stated not in terms:
                    terms.append(stated)
                if 'window' not in fields:
                    fields.append('window')
    fields.extend(designs.residual_fields(words, terms))
    return terms, fields


def _char_span(match, offsets, words, field):
    covered = [i for i, start in enumerate(offsets) if start < match.end() and start + len(words[i]) > match.start()]
    if not covered:
        return (0, 0, field)
    return (covered[0], covered[-1] + 1, field)


# These name an event only together with a distinctive word. Alone they do not state one.
_EVENT_GENERIC = {'announcement', 'event', 'return', 'reaction', 'change', 'price', 'prices'}
_EVENT_MODIFIER = {
    'all', 'any', 'only', 'broad', 'general', 'unconditional', 'synthetic',
    'day', 'close', 'session', 'week', 'month', 'quarter', 'horizon', 'date', 'dates',
}
_REBALANCE_EVENT_RE = re.compile(
    r'\b(?:index\s+weights?|rebalances?|index\s+inclusions?|index\s+additions?)\b')
_CORPORATE_EVENT_RE = re.compile(
    r'\b(?:dividends?|buybacks?|(?:share\s+)?repurchases?|mergers?|ipos?|(?:stock|share)\s+splits?)\b')
_EVENT_RES = (
    _GAP_RE, _EARNINGS_EVENT_RE, _POLICY_RE, _INFLATION_RE, _LABOR_RE, _MACRO_RELEASE_RE,
    _GUIDANCE_RE, _RATING_RE, _MOMENTUM_RE, _REPURCHASE_RE, _VOL_RE,
    _REBALANCE_EVENT_RE, _CORPORATE_EVENT_RE,
)


def _content_stems(text):
    """Design words in text, after the same lookup and function skipping as coverage."""
    words = _prepare(text or '').split()
    opening = next((i for i, word in enumerate(words) if word not in _OPENERS), None)
    stems = set()
    for index, word in enumerate(words):
        if word in _FUNCTION or word in _LOOKUP or word in {'s', 'i'}:
            continue
        if word == 'recall' and index == opening:
            continue
        stems.add(_stem(word))
    return stems


def _matched_event_stems(text):
    prepared = _prepare(text or '')
    stems = set()
    for regex in _EVENT_RES:
        for match in regex.finditer(prepared):
            for word in match.group(0).split():
                if word in _FUNCTION or word in _LOOKUP:
                    continue
                stems.add(_stem(word))
    return stems


def _distinctive_event_terms(candidate):
    """Event words that set this study apart. Generic event nouns do not."""
    design = candidate.get('design') or {}
    event = design.get('event_definition')
    if isinstance(event, str) and event.strip():
        stems = _content_stems(event)
    else:
        stems = _matched_event_stems(candidate.get('question') or '')
    drop = set(_EVENT_GENERIC) | set(_EVENT_MODIFIER)
    drop |= {word for group in _MARKETS.values() for word in group}
    drop |= {word for group in _COUNTRIES.values() for word in group}
    return {stem for stem in stems if stem not in drop and not stem.isdigit()
            and stem not in _FUNCTION and stem not in _LOOKUP}


def _event_agrees(query, candidate, qconcept, cconcept):
    """The query states this candidate's event and the two agree."""
    if _same_text(query, candidate.get('question')):
        return True
    qev = qconcept.get('event_definition') or set()
    cev = cconcept.get('event_definition') or set()
    if qev and cev and not qev.isdisjoint(cev):
        return True
    distinctive = _distinctive_event_terms(candidate)
    if distinctive and distinctive <= _content_stems(query):
        return True
    # Without a recognized event or structured definition, a few shared
    # words cannot establish identity. Require the saved content as a whole.
    required = _content_stems(candidate.get('question')) - _EVENT_GENERIC
    return not cev and not distinctive and bool(required) and required <= _content_stems(query)


def _unstated_event(query, candidate, qconcept, cconcept):
    """Distinctive event terms the request never stated. Empty when it stated some event."""
    if _event_agrees(query, candidate, qconcept, cconcept):
        return []
    if qconcept.get('event_definition'):
        return []
    terms = sorted(_distinctive_event_terms(candidate))
    return terms or ['event']


@dataclass(frozen=True)
class _Fingerprint:
    text: str
    fields: dict
    facets: dict
    tokens: set

    @classmethod
    def build(cls, text, fields=None, *, historical=False):
        fields = fields or {}
        facets = _concept_profile(text, fields)
        if historical:
            # A title can describe the planned holdout even on a training run.
            # Use the actual run and control, never the union with a stale title.
            if fields.get('partition') in ('training', 'holdout', 'confirmation'):
                facets['partition'] = {fields['partition']}
            kinds = _benchmark_kinds(fields.get('benchmark'))
            if kinds:
                facets['benchmark'] = kinds
        return cls(text, fields, facets, _tokens(text))

    def describe(self):
        return {field: sorted(values) for field, values in self.facets.items() if values}


def _request(query, design, candidates):
    # A saved title can itself contain what looks like a lookup instruction.
    # Keep verbatim titles intact, including punctuation.
    if not any(_same_text(query, row.get('question')) for row in candidates):
        query = designs.research_text(query)
    return _Fingerprint.build(query, design)


def _assessment(request, candidate, saved):
    query, design = request.text, request.fields
    question = saved.text
    requested, terms = request.tokens, _tokens(_candidate_text(candidate))
    overlap = len(requested & terms)
    score = overlap / max(1, len(requested | terms))
    score += .35 * overlap / max(1, len(requested))
    qconcept, cconcept = request.facets, saved.facets
    differences = []
    qev, cev = qconcept['event_definition'], cconcept['event_definition']
    if qev and not qev <= cev:
        differences.append('event_definition')
    for field in ('market', 'country'):
        if qconcept[field] and cconcept[field] and qconcept[field] - cconcept[field]:
            differences.append('universe')
            break
    if _population_diff(qconcept, cconcept):
        differences.append('population')
        if qconcept['population'] & {'smallcap', 'largecap', 'tech', 'energy', 'financials'}:
            differences.append('universe')
        if ('earnings' in qconcept['population'] and 'gap' in qev
                and 'general' not in _concepts(candidate.get('design', {}).get('population'))['population']):
            # An eligibility rule embedded only in the event changes that definition too.
            differences.append('event_definition')
    qw, cw = qconcept['window'], cconcept['window']
    if qw - cw:
        differences.append('window')
    qb, cb = qconcept['benchmark'], cconcept['benchmark']
    if qb == {'adjusted'}:
        if not cb or 'zero' in cb:
            differences.append('benchmark')
    elif qb and qb != cb:
        differences.append('benchmark')
    qp, cp = qconcept['partition'], cconcept['partition']
    if qp - cp:
        differences.append('partition')
    qm, cm = qconcept['metric'], cconcept['metric']
    if qm and not qm <= cm:
        differences.append('metric')
    qtext, ctext = _loose(query), _loose(_candidate_text(candidate))
    if not _same_text(query, question):
        for field, pattern in (
            ('round_trip_cost', r'(?<!\w)[+-]?\d+(?:\.\d+)?\s*(?:bps?|basis points?)\b'),
            ('threshold', r'(?<!\w)[+-]?\d+(?:\.\d+)?\s*%'),
            ('window', r'\b(?:pre|post|before|after)[ -]+(?:event|announcement|release|earnings|close|open)\b'),
        ):
            if set(re.findall(pattern, qtext)) - set(re.findall(pattern, ctext)):
                if field != 'window' or re.search(pattern, ctext):
                    differences.append(field)
    if _periods(qtext) and not _periods(qtext) <= _periods(ctext):
        differences.append('period')
    if _thresholds(qtext) and not _thresholds(qtext) <= _thresholds(ctext):
        differences.append('threshold')
    differences.extend(_phrase_differences(query, candidate))
    if not _same_text(query, question):
        differences.extend(designs.contrasts(_prepare(query), _prepare(_candidate_text(candidate)),
                                             _prepare(str(saved.fields.get('hypothesis') or ''))))
    matched_fields = []
    for field, value in design.items():
        if not designs.agrees(field, value, saved.fields.get(field)):
            differences.append(field)
        else:
            matched_fields.append(field)
            score += .15
    for field in _FACETS:
        if qconcept[field] and cconcept[field] and not qconcept[field].isdisjoint(cconcept[field]):
            score += .12
    if qev and cev and not qev.isdisjoint(cev):
        score += .35
    conflicts = sorted(set(differences))
    unresolved = []
    if not _same_text(query, question):
        unresolved, extra_fields = _query_coverage(query, candidate, qconcept, cconcept)
        differences.extend(extra_fields)
        if not _event_agrees(query, candidate, qconcept, cconcept):
            differences.append('event_definition')
    differences = sorted(set(differences))
    score -= .08 * len(differences)
    if _same_text(query, question):
        score = 2.0
    elif score > 1.99:
        score = 1.99
    # Recognizing a historical question does not resolve an unspecified
    # comparator or prove which trading session the researcher had in mind.
    confirm = []
    if qb == {'adjusted'} and 'benchmark' not in matched_fields:
        confirm.append('benchmark')
    if ('window' not in matched_fields and re.search(r'\b(?:one|1)[ -]+(?:trading[ -]+)?session\b', qtext)
            and not re.search(r'\b(?:next|following|subsequent|same|intraday)\b', qtext)):
        confirm.append('window')
    return score, differences, overlap, {
        'saved_facets': saved.describe(),
        'unspecified_fields': [key for key in _FACETS
                               if cconcept[key] and (not qconcept[key] or
                                  (key == 'benchmark' and qb == {'adjusted'}))],
        'matched_fields': sorted(matched_fields),
        'confirm_before_reuse': confirm,
        'conflicts': conflicts,
        'unresolved_fields': sorted(set(differences) - set(conflicts)),
        'unaccounted_terms': unresolved,
        'unstated_event': _unstated_event(query, candidate, qconcept, cconcept),
    }


def _request_for_candidate(request, candidate):
    """Interpret an unspecified gap as a financial event only for a financial candidate."""
    question = candidate.get('question') or ''
    if (not re.search(r'\bgaps?\b', request.text, re.I)
            or not re.search(r'\b(?:equity|equities|stocks?|shares?|market|trading|returns?|prices?)\b', question, re.I)):
        return request
    facets = {key: set(values) for key, values in request.facets.items()}
    facets['event_definition'].add('gap')
    return replace(request, facets=facets)


def _compare(query, design, candidate):
    request = _request_for_candidate(_request(query, design, [candidate]), candidate)
    saved = _Fingerprint.build(candidate.get('question') or '', candidate.get('design'), historical=True)
    return _assessment(request, candidate, saved)[:3]


def _relevant(query, candidate, score, query_concepts, candidate_concepts):
    if _same_text(query, candidate.get('question')):
        return True
    qev, cev = query_concepts['event_definition'], candidate_concepts['event_definition']
    shared_event = bool(qev and cev and not qev.isdisjoint(cev))
    disjoint_event = bool(qev and cev and qev.isdisjoint(cev))
    disjoint_market = bool(query_concepts['market'] and candidate_concepts['market']
                           and query_concepts['market'].isdisjoint(candidate_concepts['market']))
    disjoint_country = bool(query_concepts['country'] and candidate_concepts['country']
                            and query_concepts['country'].isdisjoint(candidate_concepts['country']))
    specific = (_tokens(query) & _tokens(_candidate_text(candidate))) - _GENERIC
    shared_domain = _facet_hits(query_concepts, candidate_concepts, ('market', 'country')) >= 1
    # Different macro prints are related studies, not a second copy of a rate decision.
    if (qev & _MACRO_EVENTS) and (cev & _MACRO_EVENTS) and not disjoint_market and not disjoint_country:
        return True
    # A different asset or country with a different event is a new idea, not a related design.
    if disjoint_event and (disjoint_market or disjoint_country) and len(specific) < 2:
        return False
    if not shared_event and (disjoint_market or disjoint_country) and len(specific) < 3:
        return False
    if not shared_event and not specific and not shared_domain:
        return False
    # Same event is enough when the query does not name a conflicting market or country.
    if shared_event and not disjoint_market and not disjoint_country:
        return True
    if shared_event and (shared_domain or specific):
        return True
    if disjoint_event and shared_domain and specific:
        return True
    # Naming no event is a difference, not a different subject, when the question itself overlaps.
    if not qev and cev and not disjoint_market and not disjoint_country:
        question_terms = _tokens(candidate.get('question') or '')
        if (specific & question_terms) - _distinctive_event_terms(candidate):
            return True
    return len(specific) >= 3 and score >= .18


def _partition_rank(snapshot):
    part = (snapshot.get('design') or {}).get('partition')
    return {'confirmation': 3, 'holdout': 2, 'training': 1}.get(part, 0)  # The strongest evidence of a design first.


def _ok_run(snapshot):
    return bool(snapshot.get('run_id')) and snapshot.get('study_status') == 'ok'


def _result_signature(snapshot):
    result = snapshot.get('result')
    if isinstance(result, (dict, list)):
        result = json.dumps(result, sort_keys=True, default=str)
    return (snapshot.get('conclusion'), result)


def _conflict_ids(rows):
    buckets = {}
    for _score, _hits, snapshot in rows:
        if not _ok_run(snapshot) or snapshot.get('result') is None:
            continue
        if 'evidence_status' in snapshot and snapshot['evidence_status'] != 'verified':
            continue
        part = (snapshot.get('design') or {}).get('partition')
        buckets.setdefault((snapshot.get('revision'), part), []).append(snapshot)
    found = []
    for group in buckets.values():
        if len(group) < 2:
            continue
        if len({_result_signature(item) for item in group}) > 1:
            found.extend(item.get('run_id') for item in group)
    return list(dict.fromkeys(found))


def _sibling(snapshot):
    return {'run_id': snapshot.get('run_id'), 'revision': snapshot.get('revision'),
            'dataset_id': (snapshot.get('design') or {}).get('dataset_id'),
            'evidence_sha256': snapshot.get('evidence_sha256'),
            'partition': (snapshot.get('design') or {}).get('partition'),
            'study_status': snapshot.get('study_status'), 'conclusion': snapshot.get('conclusion'),
            **({'history_check': snapshot['history_check']} if 'history_check' in snapshot else {}),
            **({'support': snapshot['support']} if 'support' in snapshot else {}),
            'evidence_status': snapshot.get('evidence_status'),
            **({'attempts_note': snapshot['attempts_note']} if 'attempts_note' in snapshot else {}),
            'differences': list(snapshot.get('differences') or [])}


def _evidence_scope(best, rows, request):
    """Index verified results for this revision and data snapshot, before collapsing runs."""
    requested = request.facets['partition']

    def snapshot(row):
        design = row['design']
        return (row.get('profile_id'), row.get('revision'), row.get('profile_sha256'),
                design.get('dataset_id'), design.get('version'), design.get('sha256'),
                design.get('training_through'))

    anchor = snapshot(best)
    # Without provenance, keep other runs visible as siblings but do not
    # assume they used the same inputs. A run ID still identifies itself.
    identifiable = all(anchor[:4]) and bool(anchor[5])
    verified = []
    for _, _, row in rows:
        if not _ok_run(row) or row.get('evidence_status') != 'verified' or row.get('result') is None:
            continue
        if row is not best and (not identifiable or snapshot(row) != anchor):
            continue
        design = row['design']
        if requested and design.get('partition') not in requested:
            continue
        if any(key in request.fields and not designs.agrees(key, request.fields[key], design.get(key))
               for key in ('partition', 'partition_id', 'coverage', 'dataset_id', 'sha256',
                           'version', 'training_through')):
            continue
        verified.append({'run_id': row['run_id'], 'partition': design.get('partition'),
                         'partition_id': design.get('partition_id'), 'coverage': design.get('coverage')})
    missing = requested - {item['partition'] for item in verified}
    return {'requested_partitions': sorted(requested), 'verified_runs': verified,
            'missing_partitions': sorted(missing)}


def _collapse(scored, request):
    """One row per idea. Other runs and revisions stay attached, not as rival ideas."""
    grouped = {}
    for row in scored:
        grouped.setdefault(row[2].get('profile_id'), []).append(row)
    collapsed = []
    for rows in grouped.values():
        rows.sort(key=lambda row: (
            len(row[2].get('differences') or []),
            0 if _ok_run(row[2]) else 1,
            -(row[2].get('revision') or 0),
            -_partition_rank(row[2]),
            row[2].get('evidence_status') != 'verified',
            -row[0],
            row[2].get('run_id') or '',
        ))
        score, hits, best = rows[0]
        scope = _evidence_scope(best, rows, request)
        best = dict(best, evidence_scope=scope)
        # A conjunction can be satisfied by two verified runs of the same
        # snapshot. A switch, exclusion or disjunction cannot establish that.
        if (best['differences'] == ['partition'] and not scope['missing_partitions']
                and set(best['unaccounted_terms']) <= {'training', 'holdout'}
                and len(scope['requested_partitions']) == 2
                and any(item['run_id'] == best['run_id'] for item in scope['verified_runs'])
                and re.search(r'\b(?:training and holdout|holdout and training)\b', _prepare(request.text))
                and not re.search(r'\b(?:not|without|excluding|except|instead|never)\b', request.text, re.I)):
            best.update(differences=[], conflicts=[], unresolved_fields=[], unaccounted_terms=[])
        best['design'] = dict(best.get('design') or {})
        best['sibling_runs'] = [_sibling(row[2]) for row in rows[1:]]
        conflict = _conflict_ids(rows)
        best['result_conflict'] = bool(conflict)
        best['conflict_run_ids'] = conflict
        collapsed.append((score, hits, best))
    return collapsed


def _leader_class(query, _design, leaders):
    """One completed idea is a match. Extra runs of that idea are not a tie."""
    if len(leaders) > 1:
        return 'ambiguous'
    score, _hits, winner = leaders[0]
    if not _ok_run(winner):
        return 'ambiguous'
    if _same_text(query, winner.get('question')):
        return 'exact'
    return 'equivalent'


def _ambiguous_event(related):
    """A reference to a common event can leave several variants equally plausible.

    A missing event by itself still counts as a difference. Ask only when the same
    event is the sole unresolved field of different otherwise compatible designs.
    """
    eligible = [c for _, _, c in related if c['differences'] == ['event_definition']
                and not c['conflicts'] and not c['unaccounted_terms'] and c['unstated_event'] and _ok_run(c)]
    if len(eligible) < 2 or eligible[0] is not related[0][2]:
        return False
    event = eligible[0]['saved_facets'].get('event_definition')
    return bool(event and any(c['saved_facets'].get('event_definition') == event
                              and c['profile_id'] != eligible[0]['profile_id']
                              and c['design'] != eligible[0]['design'] for c in eligible[1:]))


_RESPONSES = {
    'reproduction': 'A prior design is available for the requested reproduction.',
    'ambiguous': 'Compare the candidate designs and evidence before deciding whether they are the same study.',
    'related': 'Compare the requested design with the saved study. Unresolved wording may describe the same work.',
    'exact': 'A matching completed study is available.',
    'equivalent': 'A potentially equivalent completed study is available; check its design and evidence.',
    'new': 'No supported match found in the searched history.',
}


def _warnings(coverage):
    warnings = []
    unavailable = coverage.get('unavailable_findings') or 0
    if unavailable:
        warnings.append(f'{unavailable} finding(s) are not verified; their results stay withheld.')
    if unsure := coverage.get('priority_unreadable'):
        warnings.append(f"A note about priority cannot be read or names an idea that is not here, so these ideas may be paused: {', '.join(unsure[:5])}{', and more' if len(unsure) > 5 else ''}. Ask the researcher.")
    unread = coverage.get('unreadable_revisions') or []
    if unread:
        warnings.append(f'{len(unread)} profile revision(s) could not be read.')
    orphaned = coverage.get('orphaned_findings') or 0
    if orphaned:
        warnings.append(f'{orphaned} finding(s) reference missing or mismatched profile revisions; only verified saved details can be searched.')
    unknown = coverage.get('unknown_profile_findings') or 0
    if unknown:
        warnings.append(f'{unknown} finding(s) have no profile_id and cannot be matched to a saved idea.')
    return warnings


def _rank(request, candidates):
    scored = []
    for candidate in candidates:
        saved = _Fingerprint.build(candidate.get('question') or '', candidate.get('design'), historical=True)
        candidate_concepts = saved.facets
        candidate_request = _request_for_candidate(request, candidate)
        candidate_query_concepts = candidate_request.facets
        score, differences, _overlap, comparison = _assessment(candidate_request, candidate, saved)
        if not _relevant(candidate_request.text, candidate, score, candidate_query_concepts, candidate_concepts):
            continue
        snapshot = dict(candidate)
        snapshot['design'] = dict(candidate.get('design') or {})
        snapshot['differences'] = differences
        snapshot.update(comparison)
        hits = _facet_hits(candidate_query_concepts, candidate_concepts, _HIT_FIELDS)
        scored.append((score, hits, snapshot))
    return _collapse(scored, request)


def _paused_pointers(candidates, query, design):
    """Paused ideas that would have matched: identity, question and conclusion only.

    `candidates` are the collected paused ideas. Computed apart from the real search;
    nothing here reaches classification.
    """
    rows = _rank(_request(query, design, candidates), candidates)
    rows.sort(key=lambda row: (-row[0], row[2].get('profile_id') or ''))
    pointers = []
    for _score_value, _hits, row in rows[:10]:
        verified = row.get('evidence_status') == 'verified'
        conclusion = row.get('conclusion') if verified else (gate.limited('untested', gate.NO_STUDY) if not row.get('run_id') else row['conclusion'] if row.get('evidence_status') in standing.HELD else 'unverified')
        pointers.append({'profile_id': row.get('profile_id'), 'question': row.get('question'),
                         'conclusion': conclusion, **({'attempts_note': row['attempts_note']} if 'attempts_note' in row else {})})
    return pointers


def search(state, *, query, design=None, reproduce=False, include_paused=False):
    if not isinstance(query, str) or not query.strip():
        raise coded("request_invalid", 'Supply a nonblank research query.')
    if design is not None and not isinstance(design, dict):
        raise coded("request_invalid", 'Design must be an object.')
    if not isinstance(reproduce, bool):
        raise coded("request_invalid", 'Reproduce must be a boolean.')
    if not isinstance(include_paused, bool):
        raise coded("request_invalid", 'include_paused must be a boolean.')
    with warm.scope():
        candidates, coverage = _collect(state, paused='keep' if include_paused else 'drop')
        # The pointers come from a second collection, of the paused ideas only. It exists only when
        # a paused idea was left out, and it is part of the memo key like everything else read here.
        paused_candidates = []
        if not include_paused and coverage.get('paused_left_out'):
            paused_candidates, _ = _collect(state, paused='only')
        key = None
        if warm.enabled():
            # Include paused candidates even when the visible list is unchanged.
            key = warm.digest("search", query, design, reproduce, include_paused,
                              candidates, coverage, paused_candidates)
            if gate.governed():
                key = warm.digest("limited", key)  # The words differ under a policy.
            hit = warm.get(key)
            if hit is not None:
                gate.cached()  # The key holds the findings this request may see. This asks that it still may.
                return hit
        result = _answer(query, design, reproduce, include_paused, candidates, coverage, paused_candidates)
        if key:
            warm.put(key, result)
        return result


def _answer(query, design, reproduce, include_paused, candidates, coverage, paused_candidates):
    request = _request(query, design, candidates)
    scored = _rank(request, candidates)
    compatible = [row for row in scored if not row[2]['differences']]
    related = [row for row in scored if row[2]['differences']]
    if compatible:
        best_hits = max(row[1] for row in compatible)
        leaders = [row for row in compatible if row[1] == best_hits]
        weaker = [row for row in compatible if row[1] < best_hits]
    else:
        leaders, weaker = [], []
    # A compatible design outranks a higher raw score with more material differences.
    # Difference labels are taken from that compatible design, or from the closest
    # related design — never by intersecting the two pools.
    leaders.sort(key=lambda row: (-row[0], row[2].get('profile_id') or '', -(row[2].get('revision') or 0)))
    weaker.sort(key=lambda row: (-row[1], -row[0], row[2].get('profile_id') or ''))
    related.sort(key=lambda row: (-row[0], len(row[2]['differences']), row[2].get('profile_id') or '', -(row[2].get('revision') or 0)))
    selected, seen = [], set()
    for _score, _hits, snapshot in (*leaders, *weaker, *related):
        identity = snapshot.get('profile_id')
        if identity in seen:
            continue
        seen.add(identity)
        selected.append(snapshot)
        if len(selected) == 10:
            break
    warnings = _warnings(coverage)
    unknown = coverage.get('unknown_profile_findings') or 0
    none_found = gate.limited('no saved matching design was found.', 'no matching design that this request may use was found.')
    if not selected:
        match = 'new'
        differences = []
        response = gate.limited(_RESPONSES['new'], 'No supported match found in the history that this request may use.')
        next_step = 'Continue research intake; ' + none_found
    else:
        differences = [] if leaders else list(related[0][2]['differences'])
        match = _leader_class(query, design, leaders) if leaders else 'related'
        if not leaders and _ambiguous_event(related):
            match = 'ambiguous'
        response = _RESPONSES[match]
        next_step = ('Review the candidate sources and resolve material differences before reuse.'
                     if match in ('ambiguous', 'related')
                     else 'Review the prior result and its limitations before deciding the next step.')
    if match == 'new' and coverage.get('unmatched_revisions'):
        match = 'ambiguous'
        response = 'Missing or mismatched profile revisions prevent confirming that this idea is new.'
        next_step = 'Recover the missing profile revisions before treating the idea as new.'
    if match == 'new' and unknown:
        match = 'ambiguous'
        response = f'{unknown} finding(s) have no profile_id, so this search cannot confirm the idea is new.'
        next_step = 'Repair or rebuild those unlinked findings before treating the idea as new.'
    if match == 'related' and not selected[0]['conflicts']:
        next_step = ('Compare the unresolved wording against this candidate and its siblings. '
                     'Recall the source run before reusing a finding. Clarify any remaining material uncertainty.')
    if reproduce and match in ('exact', 'equivalent'):
        match = 'reproduction'
        response = _RESPONSES['reproduction']
    elif warnings and match == 'new':
        next_step = 'Review coverage warnings, then continue research intake; ' + none_found
    elif warnings:
        next_step = next_step + ' Review coverage warnings before relying on a withheld result.'
    if selected and match in ('exact', 'equivalent', 'reproduction'):
        if selected[0].get('evidence_status') in standing.HELD:
            next_step = 'Design match only. This idea was studied, and that study is not in good standing. Do not rely on its result.'
        elif selected[0].get('evidence_status') != 'verified':
            next_step = 'Design match only. Recover and verify the source before relying on a result.'
        elif selected[0].get('result_conflict'):
            next_step = 'Recall all conflicting runs. Report their scopes separately before drawing a conclusion.'
        elif selected[0]['confirm_before_reuse']:
            fields = ', '.join(selected[0]['confirm_before_reuse'])
            next_step = f'Confirm the saved {fields} before treating the request as the same design.'
    if selected:
        basis = [r.get('support') for r in (selected[0], *selected[0].get('sibling_runs', []))]
        if any(item and item.get('status') == 'suspended' for item in basis):
            next_step = 'Pause the dependent recommendation. Check the corrected supporting evidence before reusing this result.'
        next_step += (' Compare the original request with the saved design. For a match, call '
                      'jarvis_recall by profile_id and check evidence_scope. Report separate results '
                      'for each requested partition, or all matching partitions if unspecified. '
                      'Identify missing evidence and keep revisions and datasets separate.')
    if reproduce:
        # Intent survives ambiguity, missing evidence and conflict warnings.
        # Finding a candidate is never an authorization to execute.
        next_step = ('Acknowledge the reproduction request explicitly. Identify the prior design '
                     'and verified source runs if available. No reproduction has been executed '
                     'or authorized by this lookup. ' + next_step)
        if match != 'reproduction':
            response = 'Reproduction requested. The source design still needs confirmation. ' + response
    result = {'match_class': match, 'candidates': selected, 'differences': differences,
              'requested_facets': request.describe(), 'reproduction_requested': reproduce,
              'response': response, 'next_step': next_step, 'warnings': warnings, 'coverage': coverage}
    if not include_paused:
        # Honesty only: parked work is pointed at, never classified or ranked.
        left_out = coverage.get('paused_left_out') or 0
        pointers = _paused_pointers(paused_candidates, query, design) if left_out else []
        result['coverage'] = dict(coverage, paused_left_out=left_out)
        result['paused_matches'] = pointers
        if left_out:
            result['warnings'] = warnings + [
                f'{left_out} paused idea(s) left out of this search; {len(pointers)} would have matched. '
                'Pass include_paused=true to include them, or recall one by profile_id.']
            if any(item['conclusion'] == 'validated' for item in pointers):
                result['warnings'].append(exposure.HISTORY_SCOPE)
    return result
