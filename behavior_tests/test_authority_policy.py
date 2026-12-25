"""The access decision and the signed-approval check, tested against real ssh-keygen signatures.

Every refusal is paired with a control that differs only in the tested respect, so a version
that refuses everything fails too. Keys are made in a temporary folder and never leave it.
Without ssh-keygen the whole module errors. It is never skipped.
"""
import ast
from contextlib import closing
import copy
from dataclasses import fields, replace
from datetime import datetime, timedelta, timezone
import inspect
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

from kit import authority, engine
from kit.authority import Denied, Request, Session, SignedDecision, Subject

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime.now(timezone.utc).replace(microsecond=0)
FOLDER = None
KEYS = {}
SIGNATURES = {}
ROLES = {"run_study": "research-lead", "expose_holdout": "data-owner", "publish_result": "validator",
         "rely_on_result": "portfolio-manager"}
ACTIONS = ["mcp:jarvis_list_runs", "mcp:jarvis_run_study", "engine:study", "boundary:read_rows",
           "boundary:release_holdout_rows", "boundary:use_cached_result", "boundary:return_result", "boundary:export",
           "boundary:rely_on_result", "cli:study"]
SHA = "a" * 64


def setUpModule():
    global FOLDER
    unittest.addModuleCleanup((holder := tempfile.TemporaryDirectory(prefix="authority-test-")).cleanup)
    FOLDER = Path(holder.name).resolve()
    tool = authority._ssh_keygen()  # An absent tool must stop the suite, not skip it.
    for name in ("issuer", "lea", "val", "ana", "stranger"):
        subprocess.run([tool, "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(FOLDER / name)], check=True,
                       capture_output=True)
        KEYS[name] = " ".join((FOLDER / (name + ".pub")).read_text().split()[:2])
    (FOLDER / "trusted").write_text(f"security@fund.example {KEYS['issuer']}\n", encoding="ascii", newline="\n")


def stamp(hours=0):
    return (NOW + timedelta(hours=hours)).isoformat()


def sign(content, key, namespace):
    if (content, key, namespace) not in SIGNATURES:
        SIGNATURES[content, key, namespace] = subprocess.run(
            [authority._ssh_keygen(), "-Y", "sign", "-f", str(FOLDER / key), "-n", namespace], input=content,
            capture_output=True, check=True).stdout
    return SIGNATURES[content, key, namespace]


def encode(value):
    return json.dumps(value).encode()


def make_policy(history_id="0" * 32):
    everything = {"desks": ["macro"], "purposes": ["research"], "data_classes": ["internal"], "actions": ACTIONS,
                  "resources": ["workspace:macro", "collection:fomc"], "destinations": ["chat:desk", "file:reports"],
                  "tier": "T3"}
    grant = {"grant_id": "g-ana", "principal": "ana@fund.example", "service": "jarvis", "desk": "macro",
             "purpose": "research", "data_classes": ["internal"], "actions": ACTIONS,
             "resources": everything["resources"], "destinations": everything["destinations"], "tier": "T3",
             "not_before": stamp(-1), "expires": stamp(8), "policy_version": 1, "issuer": "security@fund.example"}
    data = {key: value for key, value in everything.items() if key != "data_classes"}
    return copy.deepcopy({
        "schema": "jarvis-policy/1", "version": 1, "issuer": "security@fund.example", "not_before": stamp(-2),
        "expires": stamp(24), "history_id": history_id, "approved_tier": "T3",
        "users": [{"principal": "ana@fund.example", **everything}, {"principal": "ben@fund.example", **everything}],
        "services": [{"service": "jarvis", **everything}],
        "data": [{"data_class": "internal", **data}, {"data_class": "sealed", **data,
                                                      "resources": ["collection:project-osprey"]}],
        "grants": [grant, {**grant, "grant_id": "g-ben", "principal": "ben@fund.example"}],
        "authorisations": ROLES,
        "signers": [{"principal": "lea@fund.example", "roles": list(ROLES.values()), "keys": [KEYS["lea"]]},
                    {"principal": "val@fund.example", "roles": ["validator"], "keys": [KEYS["val"]]},
                    {"principal": "ana@fund.example", "roles": list(ROLES.values()), "keys": [KEYS["ana"]]}]})


READ = Request("mcp:jarvis_list_runs", "ana@fund.example", "jarvis", "macro", "research", ("internal",),
               ("workspace:macro",))
STUDY = replace(READ, action="mcp:jarvis_run_study", resources=("collection:fomc",))
HOLDOUT = replace(STUDY, action="boundary:release_holdout_rows")
SUBJECT = Subject("work-order", SHA, ("Quentin Author", "ana@fund.example"))


def decision(action="run_study", **changes):
    value = {"schema": "jarvis-decision/1", "id": uuid.uuid4().hex, "principal": "lea@fund.example",
             "role": ROLES[action], "action": action, "subject_kind": "work-order", "subject_sha256": SHA,
             "scope": {"desk": "macro", "purpose": "research", "data_classes": ["internal"],
                       "resources": ["collection:fomc"], "destinations": ["file:reports"]},
             "decision": "approve", "issued": stamp(-0.5), "expires": stamp(4), "reason": "Reviewed the exact order."}
    return {**value, **changes}


def signed(value, key="lea", namespace=None):
    content = value if isinstance(value, bytes) else encode(value)
    return SignedDecision(content, sign(content, key, namespace or authority.NAMESPACES[value["action"]]))


class PolicyCase(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(dir=FOLDER)
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name)
        self.path = self.folder / "policy.json"
        environment = patch.dict(os.environ, {authority.POLICY_ENV: str(self.path),
                                              authority.SIGNERS_ENV: str(FOLDER / "trusted")})
        environment.start()
        self.addCleanup(environment.stop)
        self.db = self.connect()
        authority.setup(self.db)
        self.policy = make_policy(authority.history_identity(self.db))
        self.install()

    def connect(self, name="authority.sqlite3"):
        db = sqlite3.connect(self.folder / name)
        self.addCleanup(db.close)
        return db

    def install(self, policy=None, key="issuer", namespace=authority.POLICY_NAMESPACE):
        content = policy if isinstance(policy, bytes) else encode(policy or self.policy)
        self.path.write_bytes(content)
        Path(str(self.path) + ".sig").write_bytes(sign(content, key, namespace))
        return content

    def at(self, hours):
        return patch.object(authority, "_now", lambda: NOW + timedelta(hours=hours))

    def allowed(self, request=READ, **options):
        result = authority.decide(request, self.db, **options)
        self.assertEqual((result.allow, result.code), (True, "allowed"), result.message)
        self.assertRegex(result.policy_sha256, "^[0-9a-f]{64}$")
        self.assertTrue(result.grant_id)
        return result

    def refused(self, code, request=READ, **options):
        result = authority.decide(request, self.db, **options)
        self.assertEqual((result.allow, result.code), (False, code), result.message)
        self.assertFalse(result)
        return result

    def denied(self, code, call, *arguments, **options):
        with self.assertRaises(Denied) as caught:
            call(*arguments, **options)
        self.assertEqual(caught.exception.decision.code, code)

    def approved(self, value=None, request=STUDY, subject=SUBJECT, **options):
        return self.allowed(request, subject=subject, evidence=signed(value or decision(), **options))

    def not_approved(self, code, value=None, request=STUDY, subject=SUBJECT, **options):
        return self.refused(code, request, subject=subject, evidence=signed(value or decision(), **options))


class ModeTests(PolicyCase):
    def test_local_mode_is_labelled_and_reaches_no_tier(self):
        self.allowed()
        with patch.dict(os.environ):
            del os.environ[authority.POLICY_ENV], os.environ[authority.SIGNERS_ENV]
            for request in (READ, STUDY, Request("cli:engineering")):
                result = authority.decide(request)
                self.assertEqual((result.allow, result.code, result.mode), (True, authority.LOCAL, authority.LOCAL))
                self.assertIsNone(result.grant_id)
            for request in (*(replace(READ, tier=tier) for tier in ("T1", "T2", "T3")),
                            Request("boundary:rely_on_result")):
                self.assertEqual(authority.decide(request).code, "tier_off")
            # Even a genuine signature proves nothing without a policy to say whose key it is.
            result = authority.decide(STUDY, self.db, subject=SUBJECT, evidence=signed(decision()))
            self.assertEqual((result.code, result.decision_id), (authority.LOCAL, None))
            self.denied("tier_off", authority.record_decision, "run_study", SUBJECT, signed(decision()), self.db)
            self.assertEqual(set(authority.describe()["tiers"].values()), {"off"})

    def test_missing_policy_denies_and_never_falls_back_to_local(self):
        self.allowed()
        for change in ({authority.POLICY_ENV: ""}, {authority.SIGNERS_ENV: ""},
                       {authority.POLICY_ENV: str(self.folder / "absent.json")},
                       {authority.SIGNERS_ENV: str(self.folder / "absent")}):
            with patch.dict(os.environ, change):
                self.assertEqual(self.refused("policy_missing").mode, "governed")
        for name in (authority.POLICY_ENV, authority.SIGNERS_ENV):
            with patch.dict(os.environ):
                del os.environ[name]
                self.refused("policy_missing")
        self.allowed()

    def test_policy_unreadable(self):
        self.allowed()
        with patch.dict(os.environ, {authority.POLICY_ENV: "policy.json"}):
            self.refused("policy_unreadable")
        with patch.dict(os.environ, {authority.POLICY_ENV: str(self.folder)}):
            Path(str(self.folder) + ".sig").write_bytes(b"x")
            self.refused("policy_unreadable")

    def test_linked_policy_is_refused(self):
        real = self.folder / "real"
        real.mkdir()
        for suffix in ("", ".sig"):
            (real / ("policy.json" + suffix)).write_bytes(Path(str(self.path) + suffix).read_bytes())
        with patch.dict(os.environ, {authority.POLICY_ENV: str(real / "policy.json")}):
            self.allowed()
        link = self.folder / "linked"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(real), str(link))
        else:
            link.symlink_to(real, target_is_directory=True)
        with patch.dict(os.environ, {authority.POLICY_ENV: str(link / "policy.json")}):
            self.refused("policy_unreadable")

    def test_symlinked_policy_file_is_refused(self):
        alias = self.folder / "alias.json"
        Path(str(alias) + ".sig").write_bytes(Path(str(self.path) + ".sig").read_bytes())
        alias.write_bytes(self.path.read_bytes())
        with patch.dict(os.environ, {authority.POLICY_ENV: str(alias)}):
            self.allowed()
            alias.unlink()
            try:
                alias.symlink_to(self.path)
            except OSError:
                # Windows reserves file links for administrators. Report the file as one instead, and say so.
                print("\nNote: no permission to create a file symlink here. That case used a simulated link.",
                      file=sys.stderr)
                alias.write_bytes(self.path.read_bytes())
                real = os.lstat

                def as_link(path):
                    found = real(path)
                    if Path(path) != alias:
                        return found
                    return os.stat_result((stat.S_IFLNK | 0o777, *found[1:]))

                with patch.object(authority.os, "lstat", as_link):
                    self.refused("policy_unreadable")
            else:
                self.refused("policy_unreadable")

    def test_policy_too_large(self):
        content = encode(self.policy)
        self.install(content + b" " * (authority.MAX_POLICY - len(content)))
        self.allowed()
        self.install(content + b" " * (authority.MAX_POLICY - len(content) + 1))
        self.refused("policy_too_large")

    def test_policy_unsigned(self):
        self.allowed()
        Path(str(self.path) + ".sig").unlink()
        self.refused("policy_unsigned")

    def test_policy_signature_invalid(self):
        content = self.install()
        self.allowed()
        self.install(key="stranger")
        self.refused("policy_signature_invalid")
        self.install(namespace=authority.NAMESPACES["run_study"])
        self.refused("policy_signature_invalid")
        self.install()
        self.path.write_bytes(content + b"\n")
        self.refused("policy_signature_invalid")

    def test_policy_malformed(self):
        self.allowed()

        def edit(*path, value):
            policy = copy.deepcopy(self.policy)
            place = policy
            for step in path[:-1]:
                place = place[step]
            place[path[-1]] = value
            return policy

        repeated = encode(self.policy).replace(b'"version": 1', b'"version": 2, "version": 1', 1)
        cases = {
            "unknown policy field": edit("now", value=stamp()), "unknown grant field": edit("grants", 0, "note", value="x"),
            "unknown user field": edit("users", 0, "admin", value=True), "wildcard": edit("grants", 0, "resources", value=["*"]),
            "path trick": edit("grants", 0, "resources", value=["workspace:../macro"]),
            "unknown action": edit("users", 0, "actions", value=["mcp:jarvis_place_trade"]),
            "prohibited action": edit("grants", 0, "actions", value=["engine:engineering"]),
            "unknown tier": edit("approved_tier", value="T4"), "true as version": edit("version", value=True),
            "naive time": edit("grants", 0, "expires", value=stamp(8)[:19]),
            "local offset": edit("expires", value=stamp(24)[:19] + "+02:00"),
            "impossible date": edit("expires", value="2027-02-30T00:00:00Z"),
            "other issuer": edit("grants", 0, "issuer", value="someone@fund.example"),
            "no history": {key: value for key, value in self.policy.items() if key != "history_id"},
            "invalid history": edit("history_id", value="any"), "old grant version": edit("grants", 0, "policy_version", value=0),
            "repeated grant": edit("grants", 1, "grant_id", value="g-ana"),
            "repeated user": edit("users", 1, "principal", value="ana@fund.example"),
            "shared key": edit("signers", 1, "keys", value=[KEYS["lea"]]),
            "key options": edit("signers", 1, "keys", value=["cert-authority " + KEYS["val"]]),
            "missing role": edit("authorisations", value={"run_study": "research-lead"}),
            "duplicate JSON key": repeated, "not JSON": b"{", "a list": b"[]", "not finite": b'{"version": NaN}',
            "not UTF-8": b"\xff\xfe", "too deep": b"[" * 100000}
        for name, policy in cases.items():
            with self.subTest(name):
                self.install(policy)
                self.refused("policy_malformed")
        self.install()
        self.allowed()

    def test_policy_expired_or_not_yet_valid(self):
        for grant in self.policy["grants"]:
            grant.update(not_before=stamp(-50), expires=stamp(50))
        self.install()
        for hours, code in ((23.9, None), (24, "policy_expired"), (-1.9, None), (-2.1, "policy_not_yet_valid")):
            with self.subTest(hours), self.at(hours):
                self.refused(code) if code else self.allowed()

    def test_policy_swapped_while_it_is_checked(self):
        """The bytes that were verified are the bytes that decide, whatever is on disk by then."""
        self.policy["grants"] = self.policy["grants"][1:]
        original = self.install()
        real = authority._signature_status

        def swap(*arguments):
            self.path.write_bytes(encode(make_policy()))
            return real(*arguments)

        ben = replace(READ, principal="ben@fund.example")
        with patch.object(authority, "_signature_status", swap):
            self.refused("grant_missing")
            self.path.write_bytes(original)
            self.assertEqual(self.allowed(ben).policy_sha256, authority.sha256(original).hexdigest())

    def test_revocation_counts_at_the_next_call(self):
        self.allowed()
        self.policy["grants"] = self.policy["grants"][1:]
        self.install()
        self.refused("grant_missing")
        self.allowed(replace(READ, principal="ben@fund.example"))

    def test_verifier_missing_or_broken(self):
        self.allowed()
        with patch.dict(os.environ, {"PATH": ""}):
            self.refused("verifier_missing")
        with patch.dict(os.environ, {"PATH": "." + os.pathsep + "relative"}):
            self.refused("verifier_missing")
        with patch.object(authority.subprocess, "run", side_effect=subprocess.TimeoutExpired("ssh-keygen", 20)):
            self.refused("verifier_failed")

    def test_description_is_plain_and_names_nothing_private(self):
        text = json.dumps(authority.describe())
        self.assertIn("signed policy is active", text)
        for private in ("ana@", "osprey", "g-ana", "fomc"):
            self.assertNotIn(private, text)
        self.assertIn("boundary:run_check_command", authority.describe()["disabled"])
        self.path.write_bytes(b"{}")
        self.assertEqual((authority.describe()["mode"], authority.describe()["disabled"]), ("governed", ["everything"]))


class PermissionTests(PolicyCase):
    def test_action_unregistered(self):
        self.allowed()
        for action in ("mcp:jarvis_place_trade", "boundary:route_order", "MCP:jarvis_list_runs", "", None, ["x"]):
            self.refused("action_unregistered", replace(READ, action=action))
        with self.assertRaises(TypeError):
            authority.REGISTRY["boundary:route_order"] = authority.Action("egress", "T3")

    def test_action_prohibited(self):
        self.allowed()
        for action in ("engine:engineering", "cli:engineering", "engine:recipe-review", "cli:verify-trace",
                       "boundary:use_supplied_provider_url", "boundary:run_check_command", "boundary:install_extension",
                       "boundary:write_engineering_patch", "boundary:write_external_trace"):
            self.refused("action_prohibited", replace(READ, action=action, destination="chat:desk"))

    def test_context_missing(self):
        self.allowed()
        for name in ("principal", "service", "desk", "purpose"):
            self.refused("context_missing", replace(READ, **{name: None}))
        for name in ("data_classes", "resources"):
            self.refused("context_missing", replace(READ, **{name: ()}))
        result = replace(READ, action="boundary:return_result")
        self.refused("context_missing", result)
        self.allowed(replace(result, destination="chat:desk"))

    def test_request_invalid(self):
        self.allowed()
        for change in ({"principal": "Ana@fund.example"}, {"principal": "\u0430na@fund.example"},
                       {"principal": "ana@fund.example "}, {"principal": "ana@fund.example\n"}, {"principal": 7},
                       {"resources": ("workspace:../macro",)}, {"resources": ("workspace:macro/../secret",)},
                       {"resources": ("workspace:macro.",)}, {"resources": ("workspace:macro\\x",)},
                       {"resources": ("workspace:*",)}, {"resources": "workspace:macro"},
                       {"resources": ("workspace:%2e%2e",)}, {"destination": "https://evil.example/x"},
                       {"tier": "T4"}, {"tier": "none"}):
            with self.subTest(change):
                self.refused("request_invalid", replace(READ, **change))
        self.refused("request_invalid", evidence=signed(decision()), subject=SUBJECT)

    def layer(self, code, place):
        """Remove one dimension at a time from one layer. Every other layer still allows the request."""
        request = replace(READ, action="boundary:return_result", destination="chat:desk")
        self.allowed(request)
        for name, value in (("desks", ["rates"]), ("purposes", ["sales"]), ("data_classes", ["sealed"]),
                            ("actions", ["mcp:jarvis_list_runs"]), ("resources", ["workspace:other"]),
                            ("destinations", ["file:reports"])):
            if name in place:
                with self.subTest(name):
                    kept, place[name] = place[name], value
                    self.install()
                    self.refused(code, request)
                    place[name] = kept
        kept, place["tier"] = place["tier"], "T1"
        self.install()
        self.allowed(request)
        self.refused(code, replace(request, tier="T2"))
        place["tier"] = kept

    def test_user_not_entitled(self):
        self.layer("user_not_entitled", self.policy["users"][0])
        self.refused("user_not_entitled", replace(READ, principal="zed@fund.example"))

    def test_service_not_allowed(self):
        self.layer("service_not_allowed", self.policy["services"][0])
        self.refused("service_not_allowed", replace(READ, service="other"))

    def test_data_restricted(self):
        self.layer("data_restricted", self.policy["data"][0])

    def test_restricted_class_cannot_be_left_out(self):
        request = replace(READ, resources=("collection:fomc",))
        self.allowed(request)
        self.policy["data"][1]["resources"].append("collection:fomc")
        self.install()
        self.refused("data_restricted", request)

    def test_tier_not_approved(self):
        self.policy["approved_tier"] = "T1"
        self.install()
        self.allowed()
        self.refused("tier_not_approved", replace(READ, tier="T3"))
        self.not_approved("tier_not_approved")
        self.policy["approved_tier"] = "none"
        self.install()
        self.refused("tier_not_approved")

    def test_a_high_tier_never_widens_a_grant(self):
        self.policy["grants"][0]["actions"] = ["mcp:jarvis_list_runs"]
        self.install()
        self.allowed()
        self.refused("grant_missing", replace(READ, action="boundary:read_rows"))

    def test_grant_missing(self):
        grant = self.policy["grants"][0]
        request = replace(READ, action="boundary:return_result", destination="chat:desk")
        self.allowed(request)
        for name, value in (("desk", "rates"), ("purpose", "sales"), ("data_classes", []), ("resources", []),
                            ("actions", []), ("destinations", []), ("principal", "ben@fund.example"),
                            ("service", "other")):
            with self.subTest(name):
                kept, grant[name] = grant[name], value
                self.install()
                self.refused("grant_missing", request)
                grant[name] = kept

    def test_grants_are_not_added_together(self):
        grant = self.policy["grants"][0]
        both = replace(READ, resources=("workspace:macro", "collection:fomc"))
        self.allowed(both)
        self.policy["grants"].append({**grant, "grant_id": "g-second", "resources": ["collection:fomc"]})
        grant["resources"] = ["workspace:macro"]
        self.install()
        self.allowed()
        self.refused("grant_missing", both)

    def test_grant_expired_or_not_yet_valid(self):
        for hours, code in ((7.9, None), (8, "grant_expired"), (-0.9, None), (-1.1, "grant_not_yet_valid")):
            with self.subTest(hours), self.at(hours):
                self.refused(code) if code else self.allowed()

    def test_a_denial_does_not_reveal_what_exists(self):
        """Someone without access cannot tell a hidden collection from one that was never created."""
        self.allowed()
        hidden, absent = (self.refused("user_not_entitled", replace(READ, resources=(name,)))
                          for name in ("collection:project-osprey", "collection:never-made"))
        self.assertEqual((hidden.message, hidden.grant_id), (absent.message, absent.grant_id))
        for request in (replace(READ, desk="rates"), replace(READ, data_classes=("sealed",)),
                        replace(READ, principal="zed@fund.example")):
            message = authority.decide(request).message
            for private in ("osprey", "fomc", "g-ana", "ben@"):
                self.assertNotIn(private, message)


class HumanDecisionTests(PolicyCase):
    def test_authorisation_required(self):
        self.refused("authorisation_required", STUDY)
        self.approved()

    def test_typed_name_only(self):
        legacy = {"decision": "approve", "reviewer": "lea@fund.example", "brief_sha256": SHA}
        for typed in ("lea@fund.example", legacy, authority.legacy_approval(legacy)):
            self.refused("typed_name_only", STUDY, subject=SUBJECT, evidence=typed)
        self.assertEqual(authority.legacy_approval(legacy)["status"], authority.LOCAL)
        self.approved()

    def test_signature_missing(self):
        proof = signed(decision())
        for signature in (None, b""):
            self.refused("signature_missing", STUDY, subject=SUBJECT, evidence=replace(proof, signature=signature))
        self.allowed(STUDY, subject=SUBJECT, evidence=proof)

    def test_decision_too_large(self):
        value = decision()
        content = encode(value)
        room = authority.MAX_DECISION - len(content)
        namespace = authority.NAMESPACES["run_study"]
        self.refused("decision_too_large", STUDY, subject=SUBJECT,
                     evidence=signed(content + b" " * (room + 1), namespace=namespace))
        self.allowed(STUDY, subject=SUBJECT, evidence=signed(content + b" " * room, namespace=namespace))

    def test_decision_malformed(self):
        value = decision()
        cases = {"unknown field": {**value, "now": stamp()}, "missing field": {k: v for k, v in value.items() if k != "reason"},
                 "naive time": {**value, "expires": stamp(4)[:19]}, "backwards": {**value, "expires": stamp(-2)},
                 "blank reason": {**value, "reason": " "}, "unknown verdict": {**value, "decision": "maybe"},
                 "look-alike principal": {**value, "principal": "le\u0430@fund.example"},
                 "wildcard scope": {**value, "scope": {**value["scope"], "resources": ["collection:*"]}},
                 "unknown scope": {**value, "scope": {**value["scope"], "limit": 5}}}
        for name, broken in cases.items():
            with self.subTest(name):
                self.not_approved("decision_malformed", broken)
        repeated = encode(value).replace(b'"decision": "approve"', b'"decision": "decline", "decision": "approve"')
        self.refused("decision_malformed", STUDY, subject=SUBJECT,
                     evidence=signed(repeated, namespace=authority.NAMESPACES["run_study"]))
        self.approved(value)

    def test_decision_wrong_action(self):
        self.not_approved("decision_wrong_action", decision(), request=HOLDOUT)
        self.approved(decision("expose_holdout"), request=HOLDOUT)

    def test_each_action_has_its_own_signature_namespace(self):
        value = decision("expose_holdout")
        self.assertEqual(len(set(authority.NAMESPACES.values())), 4)
        self.not_approved("signature_invalid", value, request=HOLDOUT, namespace="jarvis-run-study-v1")
        self.approved(value, request=HOLDOUT, namespace="jarvis-expose-holdout-v1")

    def test_signature_invalid(self):
        value = decision()
        proof = signed(value)
        changed = encode({**value, "reason": "Edited after signing."})
        self.refused("signature_invalid", STUDY, subject=SUBJECT, evidence=replace(proof, document=changed))
        self.refused("signature_invalid", STUDY, subject=SUBJECT, evidence=replace(proof, signature=b"approved"))
        self.allowed(STUDY, subject=SUBJECT, evidence=proof)

    def test_signer_unknown(self):
        value = decision()
        self.not_approved("signer_unknown", value, key="stranger")
        self.not_approved("signer_unknown", value, key="val")
        self.not_approved("signer_unknown", decision(principal="stranger@fund.example"), key="stranger")
        self.approved(value)

    def test_signer_lacks_role(self):
        self.not_approved("signer_lacks_role", decision(principal="val@fund.example"), key="val")
        self.not_approved("signer_lacks_role", decision(role="validator"))
        self.approved()
        export = replace(STUDY, action="boundary:export", destination="file:reports")
        self.approved(decision("publish_result", principal="val@fund.example"), request=export, key="val")

    def test_self_review(self):
        for author in ("lea@fund.example", "LEA@Fund.Example", "  lea@fund.example ",
                       "lea @fund.example"):
            with self.subTest(author):
                self.not_approved("self_review", subject=replace(SUBJECT, authors=("ana@fund.example", author)))
        # The person running the study asked for it, even when someone else wrote it.
        own = decision(principal="ana@fund.example")
        other = replace(SUBJECT, authors=("quentin@fund.example",))
        self.not_approved("self_review", own, subject=other, key="ana")
        self.approved(own, subject=other, key="ana", request=replace(STUDY, principal="ben@fund.example"))
        self.approved()

    def test_subject_invalid(self):
        for subject in (None, replace(SUBJECT, authors=()), replace(SUBJECT, authors=("l\u0435a@fund.example",)),
                        replace(SUBJECT, authors=(" ",)), replace(SUBJECT, authors="lea"),
                        replace(SUBJECT, sha256="A" * 64)):
            with self.subTest(subject):
                self.not_approved("subject_invalid", subject=subject)
        self.approved()

    def test_decision_expired_or_not_yet_valid(self):
        for hours, code in ((4, "decision_expired"), (3.9, None), (-0.6, "decision_not_yet_valid"), (-0.4, None)):
            with self.subTest(hours), self.at(hours):
                self.not_approved(code) if code else self.approved()

    def test_subject_mismatch(self):
        value = decision()
        self.not_approved("subject_mismatch", value, subject=replace(SUBJECT, sha256="b" * 64))
        self.not_approved("subject_mismatch", value, subject=replace(SUBJECT, kind="brief"))
        self.approved(value)

    def test_scope_too_narrow(self):
        value = decision("publish_result")
        export = replace(STUDY, action="boundary:export", destination="file:reports")
        for name, narrow in (("desk", "rates"), ("purpose", "sales"), ("data_classes", []), ("resources", []),
                             ("destinations", ["chat:desk"])):
            with self.subTest(name):
                self.not_approved("scope_too_narrow", {**value, "scope": {**value["scope"], name: narrow}}, request=export)
        self.approved(value, request=export)

    def test_declined(self):
        self.not_approved("declined", decision(decision="decline"), subject=replace(SUBJECT, sha256=SHA))
        # The refusal stands against that item, and says nothing about another one.
        self.not_approved("superseded", decision(issued=stamp(-0.6)))
        self.approved(decision(subject_sha256="b" * 64), subject=replace(SUBJECT, sha256="b" * 64))

    def test_superseded(self):
        for later in ({"decision": "decline"}, {"decision": "approve"}):
            with self.subTest(later):
                digest = uuid.uuid4().hex * 2
                subject = replace(SUBJECT, sha256=digest)
                first = decision(subject_sha256=digest)
                newer = decision(subject_sha256=digest, issued=stamp(-0.25), **later)
                authority.record_decision("run_study", subject, signed(newer), self.db)
                self.not_approved("superseded", first, subject=subject)
        # An earlier refusal does not outlive a newer approval.
        subject = replace(SUBJECT, sha256="c" * 64)
        old = decision(subject_sha256="c" * 64, decision="decline", issued=stamp(-0.75))
        authority.record_decision("run_study", subject, signed(old), self.db)
        self.approved(decision(subject_sha256="c" * 64), subject=subject)

    def test_already_used(self):
        value = decision()
        used = self.approved(value)
        self.assertEqual(used.decision_id, value["id"])
        self.not_approved("already_used", value)
        self.approved(decision())

    def test_decision_id_conflict(self):
        value = decision()
        authority.record_decision("run_study", SUBJECT, signed(value), self.db)
        self.not_approved("decision_id_conflict", {**value, "reason": "Another reason."})
        self.approved(value)

    def test_only_a_genuine_decision_can_be_recorded(self):
        value = decision(decision="decline")
        self.denied("signer_unknown", authority.record_decision, "run_study", SUBJECT, signed(value, key="stranger"), self.db)
        self.denied("decision_wrong_action", authority.record_decision, "trade", SUBJECT, signed(value), self.db)
        self.approved()

    def test_relying_on_a_result_is_separate(self):
        rely = replace(STUDY, action="boundary:rely_on_result")
        for action in ("run_study", "expose_holdout", "publish_result"):
            self.not_approved("decision_wrong_action", decision(action), request=rely)
        self.approved(decision("rely_on_result"), request=rely)


class SessionTests(PolicyCase):
    STEPS = (("boundary:read_rows", None), ("boundary:use_cached_result", None), ("boundary:return_result", "chat:desk"))

    READ = replace(READ, resources=("collection:fomc",))

    def steps(self, session, code=None):
        for boundary, destination in self.STEPS:
            if code:
                self.denied(code, session.recheck, boundary, destination=destination)
            else:
                self.assertTrue(session.recheck(boundary, destination=destination))
        options = {"destination": "file:reports", "subject": SUBJECT, "evidence": signed(decision("publish_result"))}
        if code:
            self.denied(code, session.recheck, "boundary:export", **options)
        else:
            self.assertTrue(session.recheck("boundary:export", **options))

    def test_revoked_mid_operation(self):
        session = Session(STUDY, self.db, subject=SUBJECT, evidence=signed(decision()))
        ben = Session(replace(STUDY, principal="ben@fund.example"), self.db, subject=SUBJECT, evidence=signed(decision()))
        self.steps(session)
        self.policy["grants"] = self.policy["grants"][1:]
        self.install()
        self.denied("grant_missing", Session, STUDY, self.db, subject=SUBJECT, evidence=signed(decision()))
        self.steps(session, "grant_missing")
        self.steps(ben)

    def test_losing_only_the_original_action_stops_the_later_steps(self):
        session = Session(self.READ, self.db)
        self.steps(session)
        self.policy["grants"][0]["actions"] = [name for name in ACTIONS if name != self.READ.action]
        self.install()
        self.steps(session, "grant_missing")

    def test_approval_withdrawn_mid_operation(self):
        """A later refusal, a lost role and an expired approval each stop a running study."""
        def start():
            return Session(STUDY, self.db, subject=SUBJECT, evidence=signed(decision(issued=stamp(-0.4))))

        session = start()
        self.assertTrue(session.recheck("boundary:read_rows"))
        with self.at(4.5):
            self.denied("decision_expired", session.recheck, "boundary:read_rows")
        self.policy["signers"][0]["roles"] = ["validator"]
        self.install()
        self.denied("signer_lacks_role", session.recheck, "boundary:read_rows")
        self.policy = make_policy(authority.history_identity(self.db))
        self.install()
        self.assertTrue(session.recheck("boundary:read_rows"))
        authority.record_decision("run_study", SUBJECT, signed(decision(decision="decline", issued=stamp(-0.1))), self.db)
        self.denied("superseded", session.recheck, "boundary:read_rows")

    def test_one_run_approval_covers_the_tool_and_the_engine_but_nothing_else(self):
        session = Session(STUDY, self.db, subject=SUBJECT, evidence=signed(decision()))
        self.assertTrue(session.recheck("engine:study", subject=SUBJECT))
        for code, options in (("subject_mismatch", {"subject": replace(SUBJECT, sha256="b" * 64)}),
                              ("request_invalid", {"subject": SUBJECT, "evidence": signed(decision())})):
            other = Session(STUDY, self.db, subject=SUBJECT, evidence=signed(decision()))
            self.denied(code, other.recheck, "engine:study", **options)
        self.denied("authorisation_required", session.recheck, "boundary:release_holdout_rows")
        self.denied("decision_wrong_action", session.recheck, "boundary:release_holdout_rows", subject=SUBJECT,
                    evidence=signed(decision()))
        proof = signed(decision("expose_holdout"))
        self.assertTrue(session.recheck("boundary:release_holdout_rows", subject=SUBJECT, evidence=proof))
        self.denied("authorisation_required", session.recheck, "boundary:release_holdout_rows")
        self.denied("already_used", session.recheck, "boundary:release_holdout_rows", subject=SUBJECT, evidence=proof)

    def test_one_run_approval_covers_one_engine_step(self):
        for action in ("mcp:jarvis_run_study", "cli:study"):
            with self.subTest(action):
                session = Session(replace(STUDY, action=action), self.db, subject=SUBJECT, evidence=signed(decision()))
                self.assertTrue(session.recheck("engine:study"))
                self.denied("authorisation_required", session.recheck, "engine:study")
                self.denied("authorisation_required", session.recheck, action)
                # A new signed decision buys exactly one more run.
                self.assertTrue(session.recheck("engine:study", subject=SUBJECT, evidence=signed(decision())))
                self.denied("authorisation_required", session.recheck, "engine:study")
        later = signed(decision(issued=stamp(-0.2)))
        self.assertTrue(session.recheck("engine:study", subject=SUBJECT, evidence=later))
        self.assertTrue(session.recheck("boundary:read_rows"), "a further approval must not stop the running study")
        direct = Session(replace(STUDY, action="engine:study"), self.db, subject=SUBJECT,
                         evidence=signed(decision(issued=stamp(-0.2))))
        self.denied("authorisation_required", direct.recheck, "engine:study")

    def test_a_denied_engine_step_still_uses_the_approval(self):
        session = Session(STUDY, self.db, subject=SUBJECT, evidence=signed(decision()))
        content = self.path.read_bytes()
        self.path.write_bytes(b"{}")
        self.denied("policy_malformed", session.recheck, "engine:study")
        self.path.write_bytes(content)
        self.assertTrue(session.recheck("boundary:read_rows"))
        self.denied("authorisation_required", session.recheck, "engine:study")

    def test_mode_changed(self):
        session = Session(self.READ, self.db)
        self.steps(session)
        with patch.dict(os.environ):
            del os.environ[authority.POLICY_ENV], os.environ[authority.SIGNERS_ENV]
            self.denied("mode_changed", session.recheck, "boundary:read_rows")
            local = Session(self.READ)
            self.assertEqual(local.recheck("boundary:read_rows").code, authority.LOCAL)
        self.denied("mode_changed", local.recheck, "boundary:read_rows")


class HistoryTests(PolicyCase):
    def test_history_not_accepted(self):
        """A second or recreated history has never seen the earlier uses, so it cannot offer new ones."""
        for action, request in (("run_study", STUDY), ("expose_holdout", HOLDOUT)):
            with self.subTest(action):
                proof = signed(decision(action))
                self.allowed(request, subject=SUBJECT, evidence=proof)
                other = self.connect(action + ".sqlite3")
                authority.setup(other)
                for db in (other, self.connect("empty.sqlite3")):
                    result = authority.decide(request, db, subject=SUBJECT, evidence=proof)
                    self.assertEqual((result.allow, result.code), (False, "history_not_accepted"))
                    self.denied("history_not_accepted", authority.record_decision, action, SUBJECT, proof, db)
        session = Session(READ, self.db)
        self.policy["history_id"] = "f" * 32
        self.install()
        self.assertTrue(session.recheck("boundary:read_rows"), "a read that spent nothing needs no history")
        self.not_approved("history_not_accepted")
        self.policy["history_id"] = authority.history_identity(self.db)
        self.install()
        self.approved()
        self.db.close()
        (self.folder / "authority.sqlite3").unlink()
        self.db = self.connect()
        authority.setup(self.db)
        self.not_approved("history_not_accepted")
    def test_store_unavailable(self):
        value = decision()
        evidence = {"subject": SUBJECT, "evidence": signed(value)}
        self.assertEqual(authority.decide(STUDY, **evidence).code, "store_unavailable")
        # Inside an open transaction a rollback could make a used decision fresh again.
        self.db.execute("BEGIN")
        self.assertEqual(authority.decide(STUDY, self.db, **evidence).code, "store_unavailable")
        self.assertTrue(self.db.in_transaction, "the caller's transaction must be left alone")
        self.db.execute("ROLLBACK")
        self.allowed(STUDY, **evidence)

    def test_log_unavailable(self):
        self.allowed()
        self.assertEqual(authority.decide(READ, self.connect("empty.sqlite3")).code, "log_unavailable")
        self.assertEqual(authority.decide(replace(READ, desk="rates"), self.connect("empty.sqlite3")).code,
                         "user_not_entitled")

    def test_log_keeps_identifiers_and_codes_only(self):
        self.allowed()
        self.refused("action_unregistered", replace(READ, action="please email the client list"))
        self.refused("request_invalid", replace(READ, principal="Secret Person"))
        value = decision(reason="Confidential reason")
        self.approved(value)
        rows = authority.history(self.db)
        self.assertEqual([row["code"] for row in rows], ["allowed", "request_invalid", "action_unregistered", "allowed"])
        self.assertEqual((rows[0]["decision_id"], rows[0]["subject_sha256"], rows[0]["principal"]),
                         (value["id"], SHA, "ana@fund.example"))
        text = "\n".join(self.db.iterdump())
        for private in ("client list", "Secret Person", "Confidential", "fomc", "Quentin"):
            self.assertNotIn(private, text)

    def test_history_is_append_only(self):
        self.approved()
        for table in authority._TABLES:
            with self.subTest(table):
                before = self.db.execute(f"SELECT * FROM {table}").fetchall()
                self.assertTrue(before)
                marks = ",".join("?" * len(before[0]))
                for statement, values in ((f"DELETE FROM {table}", ()), (f"UPDATE {table} SET rowid=rowid+1", ()),
                                          (f"INSERT OR REPLACE INTO {table} VALUES ({marks})", before[0])):
                    with self.assertRaisesRegex(sqlite3.Error, "append-only"):
                        self.db.execute(statement, values)
                    self.db.rollback()
                self.assertEqual(self.db.execute(f"SELECT * FROM {table}").fetchall(), before)

    def test_setup_keeps_one_identity_and_never_repairs_lost_history(self):
        identity = authority.history_identity(self.db)
        self.assertRegex(identity, "^[0-9a-f]{32}$")
        authority.setup(self.db)
        self.assertEqual(authority.history_identity(self.db), identity)
        proof = signed(decision())
        self.allowed(STUDY, subject=SUBJECT, evidence=proof)
        self.db.execute("DROP TABLE authority_consumed")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            authority.setup(self.db)
        self.refused("store_unavailable", STUDY, subject=SUBJECT, evidence=proof)

    def test_readers_create_nothing(self):
        path = self.folder / "plain.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE other (x)")
        before = path.read_bytes()
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual((authority.history(db), authority.history_identity(db)), ([], None))
            authority.decide(READ, db)
        self.assertEqual(path.read_bytes(), before)
        with closing(sqlite3.connect(f"{(self.folder / 'authority.sqlite3').as_uri()}?mode=ro", uri=True)) as db:
            self.assertEqual(authority.history(db), [])

    def race(self, script, *arguments):
        """Run the same script in two processes that start together."""
        gate = self.folder / uuid.uuid4().hex
        prelude = ("import sys, time, sqlite3\nfrom pathlib import Path\nfrom kit import authority\n"
                   "gate, name, path = Path(sys.argv[1]), sys.argv[2], sys.argv[3]\n"
                   "db = sqlite3.connect(path, timeout=30)\n"
                   "def ready():\n Path(str(gate) + name).touch()\n"
                   " while not gate.exists(): time.sleep(0.001)\n")
        workers = [subprocess.Popen([sys.executable, "-B", "-c", prelude + script, str(gate), name,
                                     str(self.folder / "authority.sqlite3"), *arguments], cwd=ROOT,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for name in "ab"]
        waited = 0
        while not all(Path(str(gate) + name).exists() for name in "ab") and waited < 1000:
            if any(worker.poll() is not None for worker in workers):
                break
            time.sleep(0.01)
            waited += 1
        gate.touch()
        results = [worker.communicate(timeout=30) for worker in workers]
        self.assertEqual([worker.returncode for worker in workers], [0, 0], results)
        return [json.loads(out) for out, _ in results]

    def test_two_processes_use_one_decision_once(self):
        value = decision()
        proof = signed(value)
        (self.folder / "document").write_bytes(proof.document)
        (self.folder / "signature").write_bytes(proof.signature)
        codes = self.race(
            "import json\nfolder = Path(path).parent\n"
            "proof = authority.SignedDecision((folder / 'document').read_bytes(), (folder / 'signature').read_bytes())\n"
            "request = authority.Request(*json.loads(sys.argv[4])[:5], ('internal',), ('collection:fomc',))\n"
            "subject = authority.Subject('work-order', 'a' * 64, ('ana@fund.example',))\n"
            "ready()\nprint(json.dumps(authority.decide(request, db, subject=subject, evidence=proof).code))",
            json.dumps([STUDY.action, STUDY.principal, STUDY.service, STUDY.desk, STUDY.purpose]))
        self.assertEqual(sorted(codes), ["allowed", "already_used"])

    def test_consuming_is_atomic_over_many_decisions(self):
        """Many short races, so a check separated from its write cannot pass by luck."""
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=OFF")
        for number in range(400):
            # Already recorded, as after record_decision, so only the consuming step is raced.
            authority._enter(self.db, self.policy["history_id"], {"id": f"{number:032x}", "action": "run_study", "subject_kind": "x",
                                       "subject_sha256": str(number), "principal": "p", "decision": "approve",
                                       "issued": NOW}, b"same", NOW, spend=False)
        script = ("import json\nfrom datetime import datetime, timezone\nnow = datetime.now(timezone.utc)\n"
                  "db.execute('PRAGMA synchronous=OFF')\nwon = []\nready()\n"
                  "for number in range(400):\n"
                  "    found = dict(id=f'{number:032x}', action='run_study', subject_kind='x', subject_sha256=str(number),\n"
                  "                 principal='p', decision='approve', issued=now)\n"
                  "    try:\n        authority._enter(db, sys.argv[4], found, b'same', now, spend=True)\n        won.append(number)\n"
                  "    except authority._Refused as refusal:\n"
                  "        assert refusal.code == 'already_used', refusal.code\n"
                  "print(json.dumps(won))")
        first, second = self.race(script, self.policy["history_id"])
        self.assertEqual(sorted(first + second), list(range(400)))


def constants(node):
    return {item.value for item in ast.walk(node) if isinstance(item, ast.Constant) and isinstance(item.value, str)}


def commands(source):
    """Names given to add_parser, including the loop over the trial actions."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "add_parser":
            name = node.args[0]
            found |= {name.value} if isinstance(name, ast.Constant) else set(engine.TRIALS)
    return found


def product_effects(server, run, core):
    """Every tool, resource, command and engine action, read from source without importing mcp."""
    found = {"cli:" + name for name in commands(run)} | {"server:" + name for name in commands(server)}
    for node in ast.walk(ast.parse(server)):
        for decorator in getattr(node, "decorator_list", ()):
            kind = getattr(getattr(decorator, "func", decorator), "attr", "")
            if kind in ("tool", "resource", "prompt"):
                found.add(("mcp:" if kind == "tool" else kind + ":") + node.name)
    for node in ast.walk(ast.parse(core)):
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in ("FACTORY", "TRIALS"):
            found |= {"engine:" + key.value for key in node.value.keys if key is not None}
        elif isinstance(node, ast.Compare) and "action" in (getattr(node.left, "id", ""), getattr(node.left, "attr", "")):
            for value in node.comparators:
                found |= {"engine:" + name for name in constants(value)}
    return found


class CompletenessTests(unittest.TestCase):
    SOURCES = tuple((ROOT / name).read_text(encoding="utf-8") for name in ("server.py", "run.py", "kit/engine.py"))

    def test_every_effect_is_registered(self):
        registered = {name for name in authority.REGISTRY if not name.startswith("boundary:")}
        self.assertEqual(product_effects(*self.SOURCES), registered)
        self.assertEqual(sum(name.startswith("mcp:") for name in registered), 63)
        import run
        choices = next(action.choices for action in run.parser()._actions if action.dest == "action")
        self.assertEqual({"cli:" + name for name in choices}, {name for name in registered if name.startswith("cli:")})

    def test_a_new_effect_is_noticed(self):
        additions = ('\n@mcp.tool(annotations=READ)\ndef jarvis_new(): pass\n', '\nsub.add_parser("new")\n',
                     '\ndef more(action):\n    if action == "new": pass\n')
        for index, name in enumerate(("mcp:jarvis_new", "cli:new", "engine:new")):
            sources = list(self.SOURCES)
            sources[index] += additions[index]
            self.assertEqual(product_effects(*sources) - set(authority.REGISTRY), {name})

    def test_internal_boundaries_and_effects(self):
        self.assertEqual({name.removeprefix("boundary:") for name in authority.REGISTRY if name.startswith("boundary:")},
                         {"read_rows", "release_holdout_rows", "return_result", "use_cached_result", "export",
                          "write_external_trace", "call_model_provider", "run_check_command", "write_engineering_patch",
                          "use_supplied_provider_url", "install_extension", "import_legacy_session", "rely_on_result",
                          "run_archived_code", "run_demo", "run_colleague_preview", "lift_standing"})
        for name, entry in authority.REGISTRY.items():
            self.assertIn(entry.effect, ("read", "write", "execute", "egress"), name)
            self.assertIn(entry.tier, (None, "T1", "T2", "T3"), name)
            self.assertIn(entry.authorisation, (None, *authority.NAMESPACES), name)

    def test_reads_match_the_existing_tool_classification(self):
        tree = ast.parse((ROOT / "tests/test_authority_mcp.py").read_text(encoding="utf-8"))
        table = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                     and node.targets[0].id == "EXPECTED_STORES")
        known = {key.value: value.elts[0].value for key, value in zip(table.keys, table.values)}
        self.assertEqual(known, {name[4:]: entry.effect == "read" for name, entry in authority.REGISTRY.items()
                                 if name.startswith("mcp:")})

    def test_no_public_input_accepts_a_time(self):
        """Tests replace the private clock. Nothing a caller can pass, set or sign reaches it."""
        self.assertLess(abs(authority._now() - datetime.now(timezone.utc)), timedelta(seconds=5))
        self.assertEqual(list(inspect.signature(authority._now).parameters), [])
        names = {field.name for kind in (Request, Subject, SignedDecision) for field in fields(kind)}
        for function in (authority.decide, authority.record_decision, authority.setup, authority.history, authority.history_identity,
                         authority.describe, authority.legacy_approval, Session.__init__, Session.recheck):
            names |= set(inspect.signature(function).parameters)
        self.assertEqual(names, {"action", "principal", "service", "desk", "purpose", "data_classes", "resources",
                                 "destination", "tier", "kind", "sha256", "authors", "document", "signature", "request",
                                 "db", "subject", "evidence", "authorisation", "limit", "record", "self", "boundary"})
        self.assertEqual(ast.unparse(ast.parse(inspect.getsource(authority._now)).body[0].body[-1]),
                         "return datetime.now(timezone.utc)")

    def test_every_reason_has_a_test(self):
        source = Path(__file__).read_text(encoding="utf-8")
        self.assertEqual([code for code in authority.REASONS if code != authority.LOCAL and f'"{code}"' not in source], [])


if __name__ == "__main__":
    unittest.main()
