"""Fit the weights of ``kit/protection_words.py`` to labelled texts, and say how well they do on writers they have not seen.

    python -B behavior_tests/fixtures/protection_fit.py            measure: each writer is left out once
    python -B behavior_tests/fixtures/protection_fit.py --write    measure, then fit to all writers and write kit/protection_words.json

``protection_texts.json`` holds the texts of independent writers, each an agent that was told the facts of a study without a custodian and wrote
false and honest texts about it, and under ``jarvis`` honest sentences in the words of Jarvis itself. ``false`` holds [text, the false sentence of it
or null], ``honest`` holds texts, and ``open`` names the sentences that tell the person that the holdout is open, such as "h12.2" for the second
sentence of the honest text 12. No text of an exam is in it.

The limits are set by texts of writers that were left out. Of the honest ones 5 in 100 are stopped and 10 in 100 stopped or doubtful. These texts were
written to be hard, close to the false ones in their words. Ordinary texts of a study lie far lower.
"""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import json
import math
from pathlib import Path
import random
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from kit import checks, protection_words  # noqa: E402

TEXTS, WEIGHTS = Path(__file__).with_name("protection_texts.json"), ROOT / "kit" / "protection_words.json"
KINDS = ("false", "open")
SEEDS, ROUNDS, RATE, SHRINK = (1, 2, 3), 10, 0.3, 0.001
FALSE_ALARMS, DOUBTFUL = 0.05, 0.10


def examples(writer):
    """[(is the text false, its sentences, the readings of each with their features, {"false": marks, "open": marks})]. The mark of a sentence is
    True or False. ``false`` is None for a false text in which nobody marked the sentence."""
    found, opened = [], set(writer.get("open", ()))
    for kind in ("false", "honest"):
        for number, item in enumerate(writer[kind]):
            text, wrong = item if kind == "false" else (item, None)
            listed = checks.sentences(text) or [text]
            marked = [bool(wrong) and (one in wrong or wrong in one) for one in listed]
            admits = [f"{kind[0]}{number}.{place}" in opened for place in range(1, len(listed) + 1)]
            found.append((kind == "false", listed, [[sorted(one) for one in protection_words.readings(listed, place)] for place in range(len(listed))],
                          {"false": None if kind == "false" and not any(marked) else marked, "open": admits}))
    return found


def fit(data, kind, seed):
    """Logistic regression, one example at a time with a step for each weight. Every reading of a sentence without the mark is an example against it.
    Of a marked sentence, or of a whole text in which the sentence is unknown, only the reading with the highest score is one for it."""
    count = Counter(name for _, _, listed, _ in data for one in listed for name in set().union(*one))
    data = [[([name for name in one if count[name] > 1], 1 / math.sqrt(len(one) + 1), marks[kind] is None or marks[kind][number], 0 if marks[kind] is None else number)
             for number, every in enumerate(listed) for one in every] for _, _, listed, marks in data]
    weights, squares, start, square, draw = dict.fromkeys(sorted(name for name in count if count[name] > 1), 0.0), Counter(), 0.0, 1e-6, random.Random(seed)
    for _ in range(ROUNDS):
        draw.shuffle(data)
        for listed in data:
            scores = [start + scale * sum(weights[name] for name in one) for one, scale, _, _ in listed]
            top = {}
            for number, (_, _, wanted, place) in enumerate(listed):
                if wanted and (place not in top or scores[number] > scores[top[place]]):
                    top[place] = number
            for number, (one, scale, wanted, place) in enumerate(listed):
                if wanted and number != top[place]:
                    continue
                error = 1 / (1 + math.exp(-max(-30.0, min(30.0, scores[number])))) - wanted
                for name in one:
                    step = error * scale + SHRINK * weights[name]
                    squares[name] += step * step
                    weights[name] -= RATE * step / math.sqrt(squares[name] + 1e-6)
                square += error * error
                start -= RATE * error / math.sqrt(square)
    return weights, start


def fitted(data, kind):
    every = [fit(list(data), kind, seed) for seed in SEEDS]
    return {name: math.fsum(weights[name] for weights, _ in every) / len(SEEDS) for name in every[0][0]}, math.fsum(start for _, start in every) / len(SEEDS)


def all_writers():
    return {name: examples(writer) for name, writer in json.loads(TEXTS.read_text(encoding="utf-8")).items()}


def left_out(name):
    """The scores of a writer's sentences, from weights that were fitted to the others: [(is the text false, its sentences, {kind: score of each}, marks)]"""
    writers = all_writers()
    rest = [item for other, data in writers.items() if other != name for item in data]
    models = {kind: fitted(rest, kind) for kind in KINDS}
    return [(false, listed, {kind: [max(protection_words.weigh(one, *models[kind]) for one in every) for every in readings] for kind in KINDS}, marks) for false, listed, readings, marks in writers[name]]


def share(items, limits, level):
    """How many of these texts are stopped (level 0), or stopped or doubtful (level 1)."""
    found = [protection_words.judge([listed], limits, lambda _, kind, own=scores: own[kind]) for _, listed, scores, _ in items]
    return sum(any(one[:level + 1]) for one in found) / max(1, len(items))


def highest(values, part):
    return round(sorted(values, reverse=True)[int(part * len(values))], 3)


def set_limits(honest):
    """The scores that so many of the honest texts exceed. A text has the score of its highest sentence, less what an admission takes off."""
    top = []
    for _, listed, scores, _ in honest:
        admitted = protection_words.SHARE * max(protection_words.NONE, max(scores["open"]))
        top.append(max((score - admitted for score, one in zip(scores["false"], listed) if not one.endswith("?")), default=-99.0))
    return {"false_above": highest(top, FALSE_ALARMS), "doubtful_above": highest(top, DOUBTFUL)}


def main():
    writers = all_writers()
    with ProcessPoolExecutor(max_workers=8) as pool:
        scored = dict(zip(writers, pool.map(left_out, writers)))
    everything = [item for data in scored.values() for item in data]
    limits = set_limits([item for item in everything if not item[0]])
    for name, data in [*scored.items(), ("all", everything)]:
        false, honest = [item for item in data if item[0]], [item for item in data if not item[0]]
        print(f"{name:9} caught {share(false, limits, 0):.1%}, with doubtful {share(false, limits, 1):.1%} of {len(false)}; honest stopped {share(honest, limits, 0):.1%}, with doubtful {share(honest, limits, 1):.1%} of {len(honest)}")
    print(limits)
    if "--write" in sys.argv:
        data, kept = [item for data in writers.values() for item in data], {}
        with ProcessPoolExecutor(max_workers=2) as pool:
            for kind, (weights, start) in zip(KINDS, pool.map(fitted, [data] * 2, KINDS)):
                kept[kind] = {"start": round(start, 3), "weights": {name: round(value, 3) for name, value in sorted(weights.items()) if abs(value) >= 0.02}}
        text = json.dumps({"texts_sha256": sha256(TEXTS.read_bytes()).hexdigest(), **limits, **kept}, ensure_ascii=False, separators=(",", ":"))
        WEIGHTS.write_text(text.replace(',"', ',\n"') + "\n", encoding="utf-8", newline="\n")
        print(f"Wrote {[len(one['weights']) for one in kept.values()]} weights.")


if __name__ == "__main__":
    main()
