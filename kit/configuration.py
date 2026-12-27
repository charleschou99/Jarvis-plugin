"""One fingerprint for everything that shapes a model's answer: the model, how it is reached, and every
instruction it is given.

Each part is `known`, `not_used` or `unknown`. A part Jarvis cannot see is listed as unknown with the reason.
It is never left out, because a missing part would let two different configurations look the same. A
configuration with an unknown part cannot qualify.

The digest shows that two configurations differ and which part differs. It does not show that a provider
really ran the model it named. Line endings are ignored, every other character counts.
"""
from datetime import datetime
from pathlib import Path
import re
from urllib.parse import urlsplit

from .store import coded, digest, encode

ROOT = Path(__file__).resolve().parents[1]
FORMAT = "jarvis-configuration/v1"
PARTS = ("model", "model_revision", "provider", "routing", "fallback", "sampling", "system_prompts", "task_prompts",
         "examples", "skills", "tools", "server_instructions", "retrieval_policy", "client", "client_version")
SHOWN = 200  # Longer values are listed by name and hash.
RETRIEVAL = ("kit/retrieval.py", "kit/interpretations.py")
EXAMPLES = ("examples/index-request.json", "examples/equity-request.json")


class Unknown:
    """A part Jarvis cannot see. `seen` keeps whatever it does know, so a change there still shows."""
    def __init__(self, reason, seen=None):
        self.reason, self.seen = reason, seen


class NotUsed:
    """A part this configuration does not have. Say so explicitly, an empty value counts as unknown."""


def plain(value):
    """The value with LF line endings throughout."""
    if isinstance(value, str):
        return value.replace("\r\n", "\n").replace("\r", "\n")
    if isinstance(value, dict):
        return {plain(key): plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value


def exact_revision(name):
    """Whether a model name fixes one revision: it carries a release date or a content hash."""
    if not isinstance(name, str):
        return False
    if re.search(r"@(?:sha256:)?[0-9a-f]{12,64}$", name):
        return True
    for found in re.findall(r"(?<![0-9])(20\d\d-?\d\d-?\d\d)(?![0-9])", name):
        try:
            datetime.strptime(found.replace("-", ""), "%Y%m%d")
            return True
        except ValueError:
            continue
    return False


def revision(requested, served=()):
    """The exact revision, from the requested name and the names the provider put in its answers."""
    served = set(served)
    if exact_revision(requested):
        if served - {requested}:
            return Unknown(f"unknown revision: {requested} was requested and the provider answered as {', '.join(sorted(map(str, served)))}.",
                           seen=sorted(map(str, served)))
        return requested
    if len(served) == 1 and exact_revision(next(iter(served))):
        return served.pop()
    return Unknown(f"unknown revision: {requested} is an alias that the provider can point to another model.",
                   seen=sorted(map(str, served)) or None)


def _part(value):
    if value is NotUsed:
        return {"state": "not_used"}
    if value is None or value in ("", {}, []) or isinstance(value, str) and not value.strip():
        value = Unknown("Nobody stated this part.")
    if isinstance(value, Unknown):
        return {"state": "unknown", "reason": value.reason, **({} if value.seen is None else _known(value.seen))}
    return {"state": "known", **_known(value)}


def _known(value):
    value = plain(value)
    found = {"sha256": digest(value)}
    if len(encode(value)) <= SHOWN:
        found["value"] = value
    elif isinstance(value, dict):
        found["items"] = {name: digest(item) for name, item in value.items()}
    else:
        found["length"] = len(value)
    return found


def fingerprint(parts):
    """One digest and the list of parts. Any part that was not supplied is listed as unknown."""
    if extra := set(parts) - set(PARTS):
        raise coded("configuration_invalid", f"Unknown configuration part: {', '.join(sorted(extra))}.")
    listed = {name: _part(parts.get(name)) for name in PARTS}
    counted = {name: [part["state"], part.get("sha256")] for name, part in listed.items()}
    missing = [name for name, part in listed.items() if part["state"] == "unknown"]
    return {"format": FORMAT, "sha256": digest({"format": FORMAT, "parts": counted}), "parts": listed,
            "unknown": missing, "can_qualify": not missing}


def changed(old, new):
    """Name each part that differs between two fingerprints, with the item where one can be named."""
    names = []
    for part in PARTS:
        one, two = old["parts"][part], new["parts"][part]
        if (one["state"], one.get("sha256")) == (two["state"], two.get("sha256")):
            continue
        before, after = one.get("items"), two.get("items")
        items = sorted(name for name in {*before, *after} if before.get(name) != after.get(name)) if before and after else ()
        names += [f"{part}: {item}" for item in items] or [part]
    return names


def receipt(found):
    """What a run keeps: enough to recognise the configuration and name a changed part, without its texts."""
    return {"format": FORMAT, "sha256": found["sha256"], "unknown": found["unknown"], "can_qualify": found["can_qualify"],
            "parts": {name: part.get("sha256", part["state"]) for name, part in found["parts"].items()}}


def texts(names, root=ROOT):
    return {name: (root / name).read_text(encoding="utf-8") for name in names}


def skill_texts(names=None, root=ROOT):
    names = names or sorted(path.parent.name for path in (root / "skills").glob("*/SKILL.md"))
    return {name: (root / "skills" / name / "SKILL.md").read_text(encoding="utf-8") for name in names}


def _address(url):
    # Never the whole URL: it could hold a user name and password.
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.hostname}{f':{parts.port}' if parts.port else ''}{parts.path}"


def version():
    # The bundle has a manifest instead of plugin.json.
    path = next(ROOT / name for name in ("plugin.json", "manifest.json") if (ROOT / name).is_file())
    return re.search(r'"version":\s*"([^"]+)"', path.read_text(encoding="utf-8"))[1]


def provider_call(model, system_prompts, skills=NotUsed):
    """A call Jarvis makes itself with the operator's provider. `model` is None when none is configured."""
    def stated(attribute, kind, default=None):
        value = getattr(model, attribute, default)
        return value if isinstance(value, kind) else default

    name, url = stated("model", str), stated("url", str)
    absent = Unknown("No model is configured for Jarvis's own calls.")
    return fingerprint({
        "model": name or absent, "model_revision": revision(name, stated("served", list, ())) if name else absent,
        "provider": _address(url) if url else absent,
        "routing": Unknown("The provider decides which deployment answers and does not report it."),
        "fallback": Unknown("The provider may switch models and does not report it.", seen="Jarvis neither retries nor switches."),
        "sampling": Unknown("Jarvis sends no temperature, top_p or seed, so the provider's own defaults apply.",
                            seen=stated("SETTINGS", dict)),
        "system_prompts": system_prompts,
        "task_prompts": "No fixed text. Each call sends the run's own input, which is stored with the run.",
        "examples": NotUsed, "skills": skills, "tools": NotUsed, "server_instructions": NotUsed,
        "retrieval_policy": NotUsed, "client": "jarvis", "client_version": version()})


def host(tools, instructions):
    """A chat client that uses the Jarvis tools. Jarvis sees what it serves, not the model or its own prompts."""
    client = "The chat client chooses this and does not tell Jarvis."
    return fingerprint({
        **{name: Unknown(client) for name in ("model", "model_revision", "provider", "routing", "fallback", "sampling",
                                              "system_prompts", "task_prompts", "client", "client_version")},
        "examples": Unknown("The client may add examples of its own.", seen=texts(EXAMPLES)),
        "skills": skill_texts(), "tools": {tool["name"]: tool for tool in tools}, "server_instructions": instructions,
        "retrieval_policy": texts(RETRIEVAL)})
