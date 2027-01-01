"""One place that decides whether Jarvis may do something, and whether a person signed for it.

What this is not: code running as the same operating system user cannot prove who a person
is, and cannot stop that user from editing files, changing environment variables or skipping
this module. What it does: it checks statements signed OUTSIDE Jarvis with keys Jarvis never
holds, denies when anything is missing, and gives every action a single decision point.
Isolation, key custody and the identity provider belong to the host and the fund. The principal
and service named in a request are claims the host must supply, never the model.

Two modes. With no policy configured, `local`: today's single-user workflow, with every answer
labelled `unauthenticated_local` and tiers T1 to T3 off. With a policy configured, `governed`:
everything is denied unless a current grant covers it. A broken policy denies everything.
See docs/authority.md for the file formats.

One approval, one use, holds only inside the one history file the signed policy names. A byte
copy or a restored backup of that file keeps its identity and forgets later uses. Nothing here
can detect that. Only a store outside the Jarvis user's control can.
"""
import base64
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import subprocess
import tempfile
from types import MappingProxyType

from .store import digest

POLICY_ENV = "JARVIS_POLICY_FILE"
SIGNERS_ENV = "JARVIS_POLICY_SIGNERS"
LOCAL = "unauthenticated_local"
POLICY_NAMESPACE = "jarvis-policy-v1"
# A separate signature namespace per action: a run approval cannot be replayed as a holdout approval.
NAMESPACES = MappingProxyType({
    "run_study": "jarvis-run-study-v1", "expose_holdout": "jarvis-expose-holdout-v1",
    "publish_result": "jarvis-publish-result-v1", "rely_on_result": "jarvis-rely-on-result-v1"})
TIERS = ("none", "T1", "T2", "T3")
MAX_POLICY, MAX_DECISION, MAX_SIGNATURE = 1024 * 1024, 64 * 1024, 16 * 1024

# Exact lowercase ASCII only. Look-alike letters, wildcards, paths and trailing dots cannot match.
NAME = r"[a-z0-9](?:[a-z0-9_-]|\.(?=[a-z0-9])){0,127}"
PRINCIPAL = r"[a-z0-9][a-z0-9._@+-]{0,127}"
RESOURCE = r"(?:workspace|collection):[A-Za-z0-9](?:[A-Za-z0-9_-]|\.(?=[A-Za-z0-9])){0,127}"
DESTINATION = r"[a-z0-9](?:[a-z0-9_-]|[.:](?=[a-z0-9])){0,127}"
SHA256 = r"[0-9a-f]{64}"
HISTORY_ID = r"[0-9a-f]{32}"
PUBLIC_KEY = (r"(?:ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)|sk-ssh-ed25519@openssh\.com"
              r"|sk-ecdsa-sha2-nistp256@openssh\.com) [A-Za-z0-9+/]+={0,2}")
UTC = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)"

REASONS = MappingProxyType({
    "allowed": "A current grant covers this request.",
    LOCAL: "No policy is configured, so this is the single-user workflow on this machine. Nobody was authenticated.",
    "action_unregistered": "Jarvis has no registered action with that name.",
    "action_prohibited": "This action is always switched off when a policy is configured.",
    "tier_off": "Tiers and signed approvals are off because no policy is configured.",
    "request_invalid": "A name in the request is malformed. Use exact lowercase IDs, never paths or patterns.",
    "context_missing": "The request does not say who, which service, desk, purpose, data class, resource or destination.",
    "policy_missing": "A policy is configured but the policy or its trusted signers cannot be found.",
    "policy_unreadable": "The policy files must be ordinary files at absolute paths, reached without links.",
    "policy_too_large": "A policy file is larger than allowed.",
    "policy_unsigned": "The policy has no signature file beside it.",
    "policy_signature_invalid": "The policy signature does not come from its trusted issuer or covers different content.",
    "policy_malformed": "The policy has a missing, unknown, duplicate or invalid entry.",
    "policy_expired": "The policy has expired.",
    "policy_not_yet_valid": "The policy is not in force yet.",
    "verifier_missing": "ssh-keygen is not installed, so no signature can be checked.",
    "verifier_failed": "ssh-keygen could not be run, so no signature was checked.",
    "mode_changed": "The policy setting changed during this operation. Start it again.",
    "user_not_entitled": "The user's entitlements do not cover this request.",
    "service_not_allowed": "The service's grants do not cover this request.",
    "data_restricted": "The data restrictions do not permit this request.",
    "tier_not_approved": "The use tier this needs has not been approved.",
    "grant_missing": "No task grant covers this request.",
    "grant_expired": "The task grant for this request has expired.",
    "grant_not_yet_valid": "The task grant for this request is not in force yet.",
    "authorisation_required": "This needs a decision signed by an authorised person.",
    "typed_name_only": "A typed name is not an approval. A signed decision is required.",
    "signature_missing": "The decision is not signed.",
    "decision_too_large": "The decision or its signature is larger than allowed.",
    "decision_malformed": "The decision has a missing, unknown, duplicate or invalid entry.",
    "decision_wrong_action": "The decision authorises a different action.",
    "signature_invalid": "The signature does not cover exactly this decision for this action.",
    "signer_unknown": "The decision was not signed by a key the policy lists for that person.",
    "signer_lacks_role": "The signer does not hold the role this action requires.",
    "decision_expired": "The decision has expired.",
    "decision_not_yet_valid": "The decision is dated in the future.",
    "subject_invalid": "The item, or who wrote and requested it, is not identified well enough to check independence.",
    "subject_mismatch": "The decision is for a different item or an earlier version of it.",
    "self_review": "The signer wrote or requested this item, so the review is not independent.",
    "scope_too_narrow": "The decision covers less than this request asks for.",
    "declined": "The authorised person declined.",
    "superseded": "A later decision replaced this one.",
    "already_used": "This decision has already been used once.",
    "decision_id_conflict": "This decision ID was already recorded with different content.",
    "history_not_accepted": "This decision history is not the one the policy names, so earlier uses may be unknown.",
    "store_unavailable": "The decision history is unavailable, so single use cannot be guaranteed.",
    "log_unavailable": "The decision could not be recorded, so the action is denied.",
})


@dataclass(frozen=True)
class Action:
    effect: str
    tier: str | None  # None: never available in governed mode
    authorisation: str | None = None


def _registry():
    read, write, never = Action("read", "T1"), Action("write", "T2"), Action("execute", None)
    study = Action("execute", "T2", "run_study")
    groups = (
        ("mcp:jarvis_", read, "review_status list_desks list_topics list_profiles get_profile get_skill search_studies "
         "recall view_evidence investigate get_reflection list_lessons lesson_trial get_example list_datasets "
         "list_runs get_run assess_family monitoring check_study"),
        ("mcp:jarvis_", write, "submit_review approve_brief request_changes create_topic create_profile revise_profile "
         "record_conclusion rebuild_memory daily remember review_research restore_reflection review_lesson "
         "record_lesson_attempt replay_discovery frame_brief create_work_order split_dataset freeze_training "
         "attach_log review_packet submit_objections resolve_objection register_dataset blind_packet blind_compare blind_resolve"),
        ("mcp:jarvis_", Action("egress", "T2"), "discover"),
        ("mcp:jarvis_", study, "run_study"),
        ("mcp:jarvis_", never, "review_recipe start_research propose_experiment pause_research resume_research stop_research"),
        ("mcp:jarvis_", Action("write", None), "suggest_memory link_records decide_memory correct_memory forget_memory memory_settings"),
        ("mcp:jarvis_", Action("read", None), "research_status list_preferences research_report compare_experiments "
         "graph_search graph_expand graph_explain graph_connect research_gaps list_memory graph_view"),
        ("resource:", read, "jarvis_research_view"),
        ("resource:", Action("read", None), "jarvis_graph_view_page"),
        ("cli:", read, "trial-results show-lesson list-topics list-profiles get-profile approval-request list-datasets "
         "show journal row-trace assess-family standing preflight monitor check-study"),
        # trial-prompt, blind-packet and review-packet store a record of what they print, so they are writes despite their names.
        ("cli:", write, "trial-prompt trial-discovery trial-study draft-lesson approve-lesson adopt-lesson framing "
         "create-topic create-profile revise-profile approve split-dataset freeze-training order review issue resolve "
         "blind-packet blind-compare blind-resolve declare-attempts link-attempts note-attempt release-confirmation "
         "attach-log review-packet review-submit review-resolve register-dataset "
         "withdraw lift-standing record-alerts acknowledge-alert incident add-looks"),
        ("cli:", Action("egress", "T2"), "discovery"),
        ("cli:", study, "study"),
        # verify-trace runs a downloaded tool against an outside trace service.
        ("cli:", never, "engineering recipe-review verify-trace remove-policy-mark"),
        ("server:", read, "review configuration private-methods"),
        ("server:", write, "approve review-ui"),
        ("server:", never, "prepare-recipe"),
        ("engine:", read, "list-datasets show approval-request"),
        ("engine:", write, "framing approve order split-dataset freeze-training trial-discovery trial-study"),
        ("engine:", Action("egress", "T2"), "discovery"),
        ("engine:", study, "study"),
        ("engine:", never, "engineering recipe-review"),
        ("boundary:", read, "read_rows use_cached_result"),
        ("boundary:", Action("read", "T2", "expose_holdout"), "release_holdout_rows"),
        ("boundary:", Action("egress", "T1"), "return_result"),
        ("boundary:", Action("egress", "T2", "publish_result"), "export"),
        ("boundary:", Action("egress", "T2"), "call_model_provider"),
        # Only a signed decision ends a withdrawal. It is the same human decision as relying on a result, about a lift.
        ("boundary:", Action("write", "T2", "rely_on_result"), "lift_standing"),
        # No feature does this today. It gives the fourth human decision a place to be checked. Monitoring can block it.
        ("boundary:", Action("write", "T3", "rely_on_result"), "rely_on_result"),
        # Recall can run code saved in the journal. No policy gets that by granting recall.
        ("boundary:", Action("execute", "T2"), "run_archived_code"),
        ("boundary:", never, "run_check_command install_extension import_legacy_session run_demo run_colleague_preview"),
        ("boundary:", Action("write", None), "write_engineering_patch"),
        ("boundary:", Action("egress", None), "write_external_trace use_supplied_provider_url"),
    )
    return {prefix + name: entry for prefix, entry, names in groups for name in names.split()}


# Read-only, so nothing can add an effect at run time. Orders to trade do not exist and must never be added.
REGISTRY = MappingProxyType(_registry())


@dataclass(frozen=True)
class Request:
    """What is about to happen, stated by Jarvis code. `tier` states a higher use than the action's minimum."""
    action: str
    principal: str | None = None
    service: str | None = None
    desk: str | None = None
    purpose: str | None = None
    data_classes: tuple = ()
    resources: tuple = ()
    destination: str | None = None
    tier: str | None = None


@dataclass(frozen=True)
class Subject:
    """The exact item a person decides on. `authors` names everyone who wrote or requested it."""
    kind: str
    sha256: str
    authors: tuple


@dataclass(frozen=True)
class SignedDecision:
    document: bytes
    signature: bytes | None


@dataclass(frozen=True)
class Decision:
    allow: bool
    code: str
    message: str
    action: str
    mode: str
    policy_sha256: str | None = None
    grant_id: str | None = None
    decision_id: str | None = None

    def __bool__(self):
        # Without this, `if decide(...)` would be true for a denial.
        return self.allow


class Denied(ValueError):
    def __init__(self, decision):
        super().__init__(decision.message)
        self.decision = decision


class _Refused(Exception):
    def __init__(self, code, detail=""):
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class _Permit:
    desks: tuple
    purposes: tuple
    data_classes: tuple
    actions: tuple
    resources: tuple
    destinations: tuple
    tier: str


@dataclass(frozen=True)
class _Policy:
    sha256: str
    version: int
    not_before: datetime
    expires: datetime
    history_id: str
    approved_tier: str
    users: dict
    services: dict
    data: dict
    grants: tuple
    authorisations: dict
    signers: dict
    approved_build: str | None = None


def _now():
    # The only clock. It is not a parameter anywhere, so no caller can choose the time.
    return datetime.now(timezone.utc)


# Reading and checking signed files

def _strict_json(content):
    def unique(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("duplicate field")
        return value

    def refuse(token):
        raise ValueError("number is not finite")

    try:
        return json.loads(content.decode("utf-8"), object_pairs_hook=unique, parse_constant=refuse)
    except RecursionError:
        raise ValueError("nested too deeply") from None


def _fields(value, names, where):
    if not isinstance(value, dict) or set(value) != set(names):
        raise ValueError(f"the fields of {where}")
    return value


def _text(value, pattern, where):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(where)
    return value


def _list(value, pattern, where):
    if not isinstance(value, list) or len({_text(item, pattern, where) for item in value}) != len(value):
        raise ValueError(where)
    return tuple(value)


def _time(value, where):
    return datetime.fromisoformat(_text(value, UTC, where + ", which must be UTC with an explicit offset"))


def _period(value, start, where):
    begins, ends = _time(value[start], start + where), _time(value["expires"], "expires" + where)
    if begins >= ends:
        raise ValueError("the dates" + where)
    return begins, ends


def _read_plain(path, limit, missing):
    """Read an ordinary file once. Everything later uses these bytes, never the path again."""
    try:
        path = Path(path)
        if not path.is_absolute():
            raise _Refused("policy_unreadable")
        for part in (path, *path.parents):
            found = os.lstat(part)
            if (stat.S_ISLNK(found.st_mode)
                    or getattr(found, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)):
                raise _Refused("policy_unreadable")
        expected = os.lstat(path)
        if not stat.S_ISREG(expected.st_mode):
            raise _Refused("policy_unreadable")
        with path.open("rb") as source:
            if not os.path.samestat(os.fstat(source.fileno()), expected):
                raise _Refused("policy_unreadable")
            content = source.read(limit + 1)
    except FileNotFoundError:
        raise _Refused(missing) from None
    except (OSError, ValueError):
        raise _Refused("policy_unreadable") from None
    if len(content) > limit:
        raise _Refused("policy_too_large")
    return content


def _ssh_keygen():
    # shutil.which also looks in the current folder on Windows, where a workspace could plant a program.
    name = "ssh-keygen.exe" if os.name == "nt" else "ssh-keygen"
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        tool = os.path.join(folder, name)
        if os.path.isabs(folder) and os.path.isfile(tool) and os.access(tool, os.X_OK):
            return tool
    raise _Refused("verifier_missing")


def _signature_status(content, signature, signers, identity, namespace):
    """Return `valid`, `wrong_signer` or `invalid` for exactly these bytes. ssh-keygen does the cryptography."""
    tool = _ssh_keygen()
    try:
        with tempfile.TemporaryDirectory(prefix="jarvis-authority-") as folder:
            files = {"signature": signature, "signers": signers}
            for name, value in files.items():
                files[name] = Path(folder) / name
                files[name].write_bytes(value)

            def run(*arguments):
                return subprocess.run([tool, "-Y", *arguments, "-n", namespace, "-s", str(files["signature"])],
                                      input=content, capture_output=True, timeout=20,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode

            if run("verify", "-f", str(files["signers"]), "-I", identity) == 0:
                return "valid"
            return "invalid" if run("check-novalidate") else "wrong_signer"
    except (OSError, subprocess.SubprocessError):
        raise _Refused("verifier_failed") from None


# The policy

def _permit(value, where, *, desks=None, purposes=None, data_classes=None):
    actions = _list(value["actions"], r"[a-z]+:[a-z0-9_-]+", "actions" + where)
    # A misspelt, retired or prohibited action is a mistake to correct, not a line to skip.
    if any(action not in REGISTRY or REGISTRY[action].tier is None for action in actions):
        raise ValueError("actions" + where)
    if value["tier"] not in TIERS[1:]:
        raise ValueError("tier" + where)
    return _Permit(desks or _list(value["desks"], NAME, "desks" + where),
                   purposes or _list(value["purposes"], NAME, "purposes" + where),
                   data_classes or _list(value["data_classes"], NAME, "data_classes" + where), actions,
                   _list(value["resources"], RESOURCE, "resources" + where),
                   _list(value["destinations"], DESTINATION, "destinations" + where), value["tier"])


def _permits(entries, key, pattern, where, omit=()):
    if not isinstance(entries, list):
        raise ValueError(where)
    found = {}
    for value in entries:
        _fields(value, {key, *_Permit.__dataclass_fields__} - set(omit), where)
        name = _text(value[key], pattern, key)
        if name in found:
            raise ValueError("a repeated " + key)
        found[name] = _permit(value, " in " + where, data_classes=(name,) if omit else None)
    return found


def _grants(entries, version, issuer):
    if not isinstance(entries, list):
        raise ValueError("grants")
    grants = {}
    for value in entries:
        _fields(value, ("grant_id", "principal", "service", "desk", "purpose", "data_classes", "actions", "resources",
                        "destinations", "tier", "not_before", "expires", "policy_version", "issuer"), "a grant")
        grant_id = _text(value["grant_id"], NAME, "grant_id")
        if grant_id in grants:
            raise ValueError("a repeated grant_id")
        # The policy signature is what makes a grant genuine, so a grant cannot name another issuer or version.
        if type(value["policy_version"]) is not int or (value["policy_version"], value["issuer"]) != (version, issuer):
            raise ValueError("policy_version or issuer in a grant")
        permit = _permit(value, " in a grant", desks=(_text(value["desk"], NAME, "desk in a grant"),),
                         purposes=(_text(value["purpose"], NAME, "purpose in a grant"),))
        grants[grant_id] = (grant_id, _text(value["principal"], PRINCIPAL, "principal in a grant"),
                            _text(value["service"], PRINCIPAL, "service in a grant"), permit,
                            *_period(value, "not_before", " in a grant"))
    return tuple(grants[key] for key in sorted(grants))


def _signers(entries):
    if not isinstance(entries, list):
        raise ValueError("signers")
    signers, seen = {}, set()
    for value in entries:
        _fields(value, ("principal", "roles", "keys"), "a signer")
        principal = _text(value["principal"], PRINCIPAL, "principal in a signer")
        keys = _list(value["keys"], PUBLIC_KEY, "keys in a signer")
        material = [base64.b64decode(key.split()[1], validate=True) for key in keys]
        # One key under two names would let an author sign as their own independent reviewer.
        if principal in signers or not keys or len(set(material)) != len(material) or seen & set(material):
            raise ValueError("a repeated or missing signer or key")
        seen.update(material)
        signers[principal] = (_list(value["roles"], NAME, "roles in a signer"), keys)
    return signers


def _parse_policy(value, fingerprint):
    _fields(value, ("schema", "version", "issuer", "not_before", "expires", "history_id", "approved_tier", "users", "services",
                    "data", "grants", "authorisations", "signers", *({"approved_build"} & set(value))), "the policy")
    if value["schema"] != "jarvis-policy/1" or type(value["version"]) is not int or value["version"] < 1:
        raise ValueError("schema or version")
    if value["approved_tier"] not in TIERS:
        raise ValueError("approved_tier")
    roles = _fields(value["authorisations"], NAMESPACES, "authorisations")
    return _Policy(fingerprint, value["version"], *_period(value, "not_before", ""),
                   _text(value["history_id"], HISTORY_ID, "history_id"), value["approved_tier"],
                   _permits(value["users"], "principal", PRINCIPAL, "a user"),
                   _permits(value["services"], "service", PRINCIPAL, "a service"),
                   _permits(value["data"], "data_class", NAME, "a data restriction", omit=("data_classes",)),
                   _grants(value["grants"], value["version"], value["issuer"]),
                   {action: _text(role, NAME, "authorisations") for action, role in roles.items()},
                   _signers(value["signers"]),
                   _text(value["approved_build"], SHA256, "approved_build") if "approved_build" in value else None)


def _load_policy(moment):
    """Return None only when nothing is configured. Never cached, so a revocation counts at the next call."""
    location, anchor = os.environ.get(POLICY_ENV), os.environ.get(SIGNERS_ENV)
    if location is None and anchor is None:
        return None
    if not location or not anchor:
        # Half a configuration is a broken policy, not a reason to fall back to local mode.
        raise _Refused("policy_missing")
    content = _read_plain(location, MAX_POLICY, "policy_missing")
    signature = _read_plain(location + ".sig", MAX_SIGNATURE, "policy_unsigned")
    trusted = _read_plain(anchor, MAX_POLICY, "policy_missing")
    try:
        value = _strict_json(content)
        issuer = _text(value.get("issuer") if isinstance(value, dict) else None, PRINCIPAL, "issuer")
    except ValueError as exc:
        raise _Refused("policy_malformed", "" if isinstance(exc, UnicodeError) else str(exc)) from None
    if _signature_status(content, signature, trusted, issuer, POLICY_NAMESPACE) != "valid":
        raise _Refused("policy_signature_invalid")
    try:
        policy = _parse_policy(value, sha256(content).hexdigest())
    except (ValueError, TypeError) as exc:
        raise _Refused("policy_malformed", f"Check {exc}.") from None
    if moment >= policy.expires:
        raise _Refused("policy_expired")
    if moment < policy.not_before:
        raise _Refused("policy_not_yet_valid")
    return policy


# Permission

def _check_context(request, entry):
    """Refuse malformed names before they are compared, echoed or logged."""
    single = ((request.principal, PRINCIPAL), (request.service, PRINCIPAL), (request.desk, NAME),
              (request.purpose, NAME))
    many = ((request.data_classes, NAME), (request.resources, RESOURCE))
    if (any(value is None for value, _ in single) or any(value in (None, ()) for value, _ in many)
            or (entry.effect == "egress" and request.destination is None)):
        raise _Refused("context_missing")
    optional = ((request.destination, DESTINATION),) if request.destination is not None else ()
    try:
        for value, pattern in (*single, *optional):
            _text(value, pattern, "")
        for values, pattern in many:
            _list(list(values) if isinstance(values, tuple) else None, pattern, "")
        if request.tier is not None:
            TIERS[1:].index(request.tier)
    except ValueError:
        raise _Refused("request_invalid") from None


def _gap(permit, request, tier):
    """Name the first part of the request this permit does not cover, or None."""
    checks = (("desk", {request.desk}, permit.desks), ("purpose", {request.purpose}, permit.purposes),
              ("action", {request.action}, permit.actions), ("data class", set(request.data_classes), permit.data_classes),
              ("resource", set(request.resources), permit.resources),
              ("destination", {request.destination} - {None}, permit.destinations))
    for name, wanted, held in checks:
        if not wanted <= set(held):
            return name
    return "tier" if TIERS.index(tier) > TIERS.index(permit.tier) else None


def _permitted(policy, request, moment):
    """Intersect entitlements, service grants, data restrictions, approved tier and one task grant.

    The user's own entitlements come first, so someone without access gets the same answer
    whether or not a resource exists.
    """
    entry = REGISTRY[request.action]
    if entry.tier is None:
        raise _Refused("action_prohibited")
    _check_context(request, entry)
    tier = max(entry.tier, request.tier or entry.tier, key=TIERS.index)
    for permits, name, code in ((policy.users, request.principal, "user_not_entitled"),
                                (policy.services, request.service, "service_not_allowed")):
        gap = _gap(permits[name], request, tier) if name in permits else "identity"
        if gap:
            raise _Refused(code, f"Not covered: the {gap} requested.")
    for data_class in request.data_classes:
        permit = policy.data.get(data_class)
        if permit is None or _gap(replace(permit, data_classes=request.data_classes), request, tier):
            raise _Refused("data_restricted")
    # A collection's restricted class cannot be avoided by leaving it out of the request.
    collections = {name for name in request.resources if name.startswith("collection:")}
    if any(collections & set(permit.resources) and name not in request.data_classes
           for name, permit in policy.data.items()):
        raise _Refused("data_restricted")
    if TIERS.index(tier) > TIERS.index(policy.approved_tier):
        raise _Refused("tier_not_approved")
    code = "grant_missing"
    for grant_id, principal, service, permit, begins, ends in policy.grants:
        if (principal, service) != (request.principal, request.service) or _gap(permit, request, tier):
            continue
        if begins <= moment < ends:
            return grant_id
        code = "grant_expired" if moment >= ends else "grant_not_yet_valid"
    raise _Refused(code)


# Human decisions

def _same_person(name):
    return "".join(name.split()).casefold()


def _parse_decision(content):
    value = _fields(_strict_json(content), ("schema", "id", "principal", "role", "action", "subject_kind",
                    "subject_sha256", "scope", "decision", "issued", "expires", "reason"), "the decision")
    scope = _fields(value["scope"], ("desk", "purpose", "data_classes", "resources", "destinations"), "scope")
    if value["schema"] != "jarvis-decision/1" or value["decision"] not in ("approve", "decline"):
        raise ValueError("schema or decision")
    if not isinstance(value["reason"], str) or not 1 <= len(value["reason"].strip()) <= 2000:
        raise ValueError("reason")
    for name, pattern in (("id", r"[0-9a-f]{32}"), ("principal", PRINCIPAL), ("role", NAME), ("action", NAME),
                          ("subject_kind", NAME), ("subject_sha256", SHA256)):
        _text(value[name], pattern, name)
    for name, pattern in (("desk", NAME), ("purpose", NAME)):
        _text(scope[name], pattern, name)
    for name, pattern in (("data_classes", NAME), ("resources", RESOURCE), ("destinations", DESTINATION)):
        _list(scope[name], pattern, name)
    value["issued"], value["expires"] = _period(value, "issued", "")
    return value


def _check_subject(subject):
    try:
        if not isinstance(subject, Subject) or not isinstance(subject.authors, tuple) or not subject.authors:
            raise ValueError
        _text(subject.kind, NAME, "")
        _text(subject.sha256, SHA256, "")
        for author in subject.authors:
            # A look-alike letter would defeat the comparison, so names outside ASCII cannot show independence.
            _text(author, r"[ -~]*[!-~][ -~]*", "")
    except ValueError:
        raise _Refused("subject_invalid") from None


def _verified(policy, authorisation, subject, evidence, moment, request=None):
    """Return the signed decision once every check that needs no history has passed."""
    if evidence is None:
        raise _Refused("authorisation_required")
    if not isinstance(evidence, SignedDecision):
        raise _Refused("typed_name_only")
    if not evidence.signature:
        raise _Refused("signature_missing")
    if not isinstance(evidence.document, bytes) or not isinstance(evidence.signature, bytes):
        raise _Refused("decision_malformed")
    if len(evidence.document) > MAX_DECISION or len(evidence.signature) > MAX_SIGNATURE:
        raise _Refused("decision_too_large")
    try:
        found = _parse_decision(evidence.document)
    except (ValueError, TypeError):
        raise _Refused("decision_malformed") from None
    if found["action"] != authorisation:
        raise _Refused("decision_wrong_action")
    if found["principal"] not in policy.signers:
        raise _Refused("signer_unknown")
    roles, keys = policy.signers[found["principal"]]
    namespace = NAMESPACES[authorisation]
    # A fixed identity keeps names out of the signers file, where some characters are patterns.
    trusted = "".join(f'signer namespaces="{namespace}" {key}\n' for key in keys).encode("ascii")
    status = _signature_status(evidence.document, evidence.signature, trusted, "signer", namespace)
    if status != "valid":
        raise _Refused("signer_unknown" if status == "wrong_signer" else "signature_invalid")
    if found["role"] != policy.authorisations[authorisation] or found["role"] not in roles:
        raise _Refused("signer_lacks_role")
    if moment >= found["expires"]:
        raise _Refused("decision_expired")
    if moment < found["issued"]:
        raise _Refused("decision_not_yet_valid")
    _check_subject(subject)
    if (found["subject_kind"], found["subject_sha256"]) != (subject.kind, subject.sha256):
        raise _Refused("subject_mismatch")
    # Whoever runs the action requested it, so they cannot be their own reviewer either.
    involved = subject.authors + ((request.principal,) if request else ())
    if _same_person(found["principal"]) in map(_same_person, involved):
        raise _Refused("self_review")
    if request:
        scope = found["scope"]
        if ((scope["desk"], scope["purpose"]) != (request.desk, request.purpose)
                or not set(request.data_classes) <= set(scope["data_classes"])
                or not set(request.resources) <= set(scope["resources"])
                or not {request.destination} - {None} <= set(scope["destinations"])):
            raise _Refused("scope_too_narrow")
    return found


# History. A writer calls setup() once; nothing else creates anything.

_TABLES = {
    "authority_identity": ("only", "only INTEGER PRIMARY KEY CHECK (only=1), id TEXT NOT NULL, created TEXT NOT NULL"),
    "authority_decisions": ("id", "id TEXT PRIMARY KEY, action TEXT NOT NULL, subject_kind TEXT NOT NULL, "
                            "subject_sha256 TEXT NOT NULL, principal TEXT NOT NULL, decision TEXT NOT NULL, "
                            "issued TEXT NOT NULL, document_sha256 TEXT NOT NULL, recorded TEXT NOT NULL"),
    "authority_consumed": ("decision_id", "decision_id TEXT PRIMARY KEY, at TEXT NOT NULL"),
    "authority_log": ("seq", "seq INTEGER PRIMARY KEY, at TEXT NOT NULL, mode TEXT NOT NULL, action TEXT NOT NULL, "
                      "principal TEXT, service TEXT, request_sha256 TEXT, allow INTEGER NOT NULL, code TEXT NOT NULL, "
                      "policy_sha256 TEXT, grant_id TEXT, decision_id TEXT, subject_sha256 TEXT"),
}


def setup(db):
    """Create the append-only tables and give this history its random identity, once.

    The triggers stop mistakes, not a user who edits the file.
    """
    if db.in_transaction:
        raise ValueError("Finish the open transaction before setting up the decision history.")
    with db:
        db.execute("BEGIN IMMEDIATE")
        found = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")} & set(_TABLES)
        if found and found != set(_TABLES):
            # Recreating a lost table would keep the identity but forget which approvals were used.
            raise ValueError("The decision history is incomplete. Restore it, or start a new one and update the policy.")
        for table, (key, columns) in _TABLES.items():
            db.execute(f"CREATE TABLE IF NOT EXISTS {table} ({columns})")
            abort = f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END"
            for change in ("UPDATE", "DELETE"):
                db.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_{change.lower()} BEFORE {change} ON {table} {abort}")
            # INSERT OR REPLACE deletes the old row without firing the DELETE trigger.
            db.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_replace BEFORE INSERT ON {table} "
                       f"WHEN EXISTS (SELECT 1 FROM {table} WHERE {key}=NEW.{key}) {abort}")
        if not found:
            db.execute("INSERT INTO authority_identity VALUES (1,?,?)", (secrets.token_hex(16), _stamp(_now())))


def history_identity(db):
    """Return the identity the fund puts in the policy as `history_id`, or None if setup() never ran."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='authority_identity'").fetchone() is None:
        return None
    row = db.execute("SELECT id FROM authority_identity").fetchone()
    return row[0] if row else None


def history(db, limit=100):
    """Read the newest log entries first. A database without the log simply has none."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='authority_log'").fetchone() is None:
        return []
    with closing(db.execute("SELECT * FROM authority_log ORDER BY seq DESC LIMIT ?", (limit,))) as rows:
        names = [column[0] for column in rows.description]
        return [dict(zip(names, row)) for row in rows]


def _stamp(moment):
    # One fixed width, so the database can compare times as text.
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _superseded(db, found, *, in_use=False):
    """Has a later decision replaced this one? Once in use, only a refusal stops it, not a further approval."""
    issued = _stamp(found["issued"])
    # When two decisions carry the same time, the refusal wins.
    return db.execute("SELECT 1 FROM authority_decisions WHERE action=? AND subject_kind=? AND subject_sha256=? "
                      "AND id<>? AND (issued>? OR (issued=? AND decision='decline')) AND (decision='decline' OR ?)",
                      (found["action"], found["subject_kind"], found["subject_sha256"], found["id"], issued, issued,
                       not in_use)
                      ).fetchone() is not None


def _enter(db, history_id, found, document, moment, *, spend):
    """Record a verified decision and, if asked, use it up. One transaction, so only one caller can win."""
    if db is None or db.in_transaction:
        # Inside someone else's transaction a later rollback would make the decision usable again.
        raise _Refused("store_unavailable")
    fingerprint = sha256(document).hexdigest()
    try:
        db.execute("BEGIN IMMEDIATE")
        try:
            if history_identity(db) != history_id:
                raise _Refused("history_not_accepted")
            known = db.execute("SELECT document_sha256 FROM authority_decisions WHERE id=?", (found["id"],)).fetchone()
            if known is None:
                db.execute("INSERT INTO authority_decisions VALUES (?,?,?,?,?,?,?,?,?)",
                           (found["id"], found["action"], found["subject_kind"], found["subject_sha256"],
                            found["principal"], found["decision"], _stamp(found["issued"]), fingerprint, _stamp(moment)))
            code = None
            if known is not None and known[0] != fingerprint:
                code = "decision_id_conflict"
            elif spend and found["decision"] == "decline":
                code = "declined"
            elif spend and db.execute("SELECT 1 FROM authority_consumed WHERE decision_id=?", (found["id"],)).fetchone():
                code = "already_used"
            elif spend and _superseded(db, found):
                code = "superseded"
            elif spend:
                db.execute("INSERT INTO authority_consumed VALUES (?,?)", (found["id"], _stamp(moment)))
            db.execute("COMMIT")
        finally:
            if db.in_transaction:
                db.execute("ROLLBACK")
    except sqlite3.Error:
        raise _Refused("store_unavailable") from None
    if code:
        raise _Refused(code)


def _log(db, request, decision, subject, moment):
    """Keep identifiers, digests, codes and time. Text that is not a plain identifier is never stored."""
    def plain(value):
        return value if isinstance(value, str) and re.fullmatch(PRINCIPAL, value) else None

    try:
        fingerprint = digest(asdict(request))
    except (TypeError, ValueError):
        fingerprint = None
    subject_sha = getattr(subject, "sha256", None)
    if db.in_transaction:
        # Committing here would also commit the caller's unfinished work.
        raise sqlite3.OperationalError("The log needs its own transaction.")
    with db:
        db.execute("INSERT INTO authority_log(at,mode,action,principal,service,request_sha256,allow,code,policy_sha256,"
                   "grant_id,decision_id,subject_sha256) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (_stamp(moment), decision.mode, decision.action, plain(request.principal), plain(request.service),
                    fingerprint, int(decision.allow), decision.code, decision.policy_sha256, decision.grant_id,
                    decision.decision_id,
                    subject_sha if isinstance(subject_sha, str) and re.fullmatch(SHA256, subject_sha) else None))


# The decision point

def _answer(request, db, subject, evidence, session=None, held=None):
    moment = _now()
    known = isinstance(request.action, str) and request.action in REGISTRY
    action = request.action if known else "unregistered"
    mode, policy, grant_id, found = "governed", None, None, None
    try:
        if not known:
            raise _Refused("action_unregistered")
        needs = REGISTRY[action].authorisation
        policy = _load_policy(moment)
        mode = "governed" if policy else "local"
        if session and session.mode not in (None, mode):
            raise _Refused("mode_changed")
        if policy is None:
            if request.tier is not None or needs == "rely_on_result":
                raise _Refused("tier_off")
            code = LOCAL
        else:
            if session and session.mode:
                session.still_allowed(policy, moment)
            grant_id = _permitted(policy, request, moment)
            if session and session.needs_history:
                _check_history(db, policy)
            if evidence is not None and (needs is None or held):
                raise _Refused("request_invalid", "This action takes no further signed decision.")
            if held:
                if subject not in (None, held[2]):
                    raise _Refused("subject_mismatch")
                _verified(policy, needs, held[2], held[3], moment, request)
            elif needs:
                found = _verified(policy, needs, subject, evidence, moment, request)
                _enter(db, policy.history_id, found, evidence.document, moment, spend=True)
            code = "allowed"
        detail = ""
    except _Refused as refusal:
        code, detail = refusal.code, refusal.detail
    allow = code in ("allowed", LOCAL)
    message = " ".join(filter(None, (f"{'Allowed' if allow else 'Denied'}: {action}.", REASONS[code], detail)))
    decision = Decision(allow, code, message, action, mode if mode == "governed" else LOCAL,
                        policy.sha256 if policy else None, grant_id, found["id"] if found else None)
    if db is not None:
        try:
            _log(db, request, decision, subject, moment)
        except sqlite3.Error:
            if policy and allow:
                decision = replace(decision, allow=False, code="log_unavailable",
                                   message=f"Denied: {action}. {REASONS['log_unavailable']}")
    return decision


def decide(request, db=None, *, subject=None, evidence=None):
    """Decide one action now. Pass `subject` and `evidence` when the action needs a person's signature.

    An allowed signed decision is used up by this call. Give `db` a connection prepared with
    setup() to keep the log; actions that need a signature are denied without one.
    """
    return _answer(request, db, subject, evidence)


def _check_history(db, policy):
    try:
        if db is None or history_identity(db) != policy.history_id:
            raise _Refused("history_not_accepted")
    except sqlite3.Error:
        raise _Refused("store_unavailable") from None


class Session:
    """One long operation. It remembers what was asked, never that it was allowed.

    Each recheck asks again about the original action, any signature it relied on, and the next
    boundary. The people stay those of the original request. Data classes and resources can only be
    added, so a later step cannot understate them. Every method raises Denied instead of returning a refusal.
    """
    # The product sets this, so every step has a log that the policy knows. A bare session needs it for signatures only.
    needs_history = False

    def __init__(self, request, db=None, *, subject=None, evidence=None):
        self.request, self.db = request, db
        self.mode, self.relied_on, self.engine_step = None, [], []
        self.decision = self._step(request, subject, evidence)

    def recheck(self, boundary, *, destination=None, subject=None, evidence=None, data_classes=(), resources=()):
        """Call before releasing rows, using a cached result, returning and exporting.

        `data_classes` and `resources` name data this step touches for the first time. Once allowed they stay
        with the session, so the answer needs permission for everything that was read. A refusal adds nothing.
        """
        before = self.request
        self.request = replace(before, data_classes=tuple(dict.fromkeys((*before.data_classes, *data_classes))),
                               resources=tuple(dict.fromkeys((*before.resources, *resources))))
        try:
            return self._step(replace(self.request, action=boundary, destination=destination), subject, evidence)
        except Denied:
            self.request = before
            raise

    def still_allowed(self, policy, moment):
        _permitted(policy, self.request, moment)
        for authorisation, request, subject, evidence in self.relied_on:
            # An approval must also cover data that was added after it was used.
            request = replace(request, data_classes=self.request.data_classes, resources=self.request.resources)
            found = _verified(policy, authorisation, subject, evidence, moment, request)
            _check_history(self.db, policy)
            try:
                if _superseded(self.db, found, in_use=True):
                    raise _Refused("superseded")
            except sqlite3.Error:
                raise _Refused("store_unavailable") from None

    def _step(self, request, subject, evidence):
        # A study passes through a tool or command and then the engine, so one run approval covers one of
        # each. It is taken before anything is checked, so a denied or failed step never returns it, and
        # pop() lets only one of two threads have it.
        try:
            held = self.engine_step.pop() if request.action == "engine:study" else None
        except IndexError:
            held = None
        decision = _answer(request, self.db, subject, evidence, self, held)
        if not decision:
            raise Denied(decision)
        self.mode = "governed" if decision.mode == "governed" else "local"
        if decision.decision_id:
            entry = (REGISTRY[request.action].authorisation, request, subject, evidence)
            self.relied_on.append(entry)
            if entry[0] == "run_study" and request.action != "engine:study":
                self.engine_step.append(entry)
        return decision


def record_decision(authorisation, subject, evidence, db):
    """Store a signed decision without using it, so a later refusal replaces an earlier approval.

    Returns the decision ID. Raises Denied when the decision does not verify.
    """
    moment, policy = _now(), None
    try:
        policy = _load_policy(moment)
        if policy is None:
            raise _Refused("tier_off")
        if authorisation not in NAMESPACES:
            raise _Refused("decision_wrong_action")
        found = _verified(policy, authorisation, subject, evidence, moment)
        _enter(db, policy.history_id, found, evidence.document, moment, spend=False)
        return found["id"]
    except _Refused as refusal:
        raise Denied(Decision(False, refusal.code, f"Not recorded. {REASONS[refusal.code]}", "record_decision",
                              "governed" if policy or refusal.code != "tier_off" else LOCAL,
                              policy.sha256 if policy else None)) from None


def approved_build():
    """The digest of the only build the policy allows for new studies and conclusions, or None when it names none."""
    policy = _load_policy(_now())
    return policy.approved_build if policy else None


def legacy_approval(record):
    """Label an old typed approval for display. No function here accepts one as a signed decision."""
    return {"status": LOCAL, "reviewer": str(record.get("reviewer", "")), "brief_sha256": record.get("brief_sha256"),
            "note": "A typed name. Nobody was authenticated, and it authorises nothing under a policy."}


def describe():
    """Say in plain words which mode is active and what is switched off. Lists no users, grants or resources."""
    prohibited = sorted(name for name, entry in REGISTRY.items() if entry.tier is None)
    try:
        policy = _load_policy(_now())
    except _Refused as refusal:
        return {"mode": "governed", "status": refusal.code, "tiers": dict.fromkeys(TIERS[1:], "off"),
                "disabled": ["everything"], "summary": "A policy is configured but cannot be used, so every action is "
                f"denied. {REASONS[refusal.code]} {refusal.detail}".strip()}
    if policy is None:
        return {"mode": "local", "status": LOCAL, "tiers": dict.fromkeys(TIERS[1:], "off"),
                "disabled": ["tiers T1 to T3", "signed approvals", "relying on a result for a position"],
                "summary": "Single-user mode on this machine. Names typed as reviewers are labels, not proof of who "
                "approved. Reading, research and position tiers T1 to T3 are off."}
    approved = TIERS.index(policy.approved_tier)
    return {"mode": "governed", "status": "active", "policy_version": policy.version, "policy_sha256": policy.sha256,
            "policy_expires": policy.expires.isoformat(),
            "tiers": {tier: "approved, each action still needs a grant" if index <= approved else "off"
                      for index, tier in enumerate(TIERS) if index},
            "disabled": prohibited,
            "summary": "A signed policy is active. Everything is denied unless a current grant covers it. Running a "
            "study, exposing a holdout, publishing a result and relying on it each need their own signed decision. "
            f"Highest approved tier: {policy.approved_tier}."}
