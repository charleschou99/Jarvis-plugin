"""Promises of docs/custody.md, docs/authority.md, docs/trusted-review.md and docs/release.md, each taken from its sentence and not from the code.

Every key, policy and custodian is made up in a temporary folder. No account is created and nothing outside that folder is changed.
"""
import argparse
import ast
from contextlib import closing, redirect_stderr, redirect_stdout
import copy
from datetime import date, timedelta
from html import escape
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from holdout_fixtures import CUTOFF, JournalCase, csv_bytes, dump, known
import policy_support
from policy_support import FundCase, stamp
import test_authority_policy as policy
import test_custody as custodian
import test_readiness
import test_register
from kit import approval, authority, custody, datasets, engine, gate, interpretations, outcomes, register
from kit.store import digest, encode
from release import checks, view_evidence
import review_http
from review_queue import ReviewQueue
from tests.test_view_evidence import valid_view

ROOT = Path(__file__).resolve().parents[1]
GUIDES = {name: (ROOT / "docs" / f"{name}.md").read_text(encoding="utf-8") for name in ("custody", "authority", "trusted-review", "release")}


def setUpModule():
    custodian.setUpModule()
    policy.setUpModule()


def printed(call, *arguments):
    """(exit code, standard output, error output) of a command in this process."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            code = call(*arguments)
        except SystemExit as ended:
            code = ended.code
    return code or 0, out.getvalue(), err.getvalue()


def _vault_permissions(held, user, groups):
    """Inspect only the failed temporary fixture. Report access categories, never identities or paths."""
    vault = held.parent
    labels = {False: "allowed", True: "denied", None: "unknown"}
    probes = (("list", vault, custody.READ), ("create", vault, custody.WRITE),
              ("change-permissions", vault, custody.TAKE_OVER[0]),
              ("file-read", held, custody.READ), ("file-write", held, custody.WRITE))
    summary = []
    for name, path, mask in probes:
        try:
            summary.append(f"{name}={labels[custody._refused(path, mask)]}")
        except Exception:
            summary.append(f"{name}=unknown")
    try:
        import ntsecuritycon as rights
        import win32security as security

        roles = {"S-1-5-20": "keeper", custody.SYSTEM: "system", custody.ALL_FILES[0]: "admin",
                 custody.ALL_FILES[1]: "backup", user: "self"}
        descriptor = security.GetFileSecurity(str(vault), security.DACL_SECURITY_INFORMATION | security.OWNER_SECURITY_INFORMATION)
        owner = security.ConvertSidToStringSid(descriptor.GetSecurityDescriptorOwner())
        summary.append("owner=" + roles.get(owner, "other"))
        acl = descriptor.GetSecurityDescriptorDacl()
        entries = []
        for index in range(acl.GetAceCount() if acl is not None else 0):
            (kind, flags), mask, *rest = acl.GetAce(index)
            if flags & security.INHERIT_ONLY_ACE or not mask & (rights.FILE_ADD_FILE | rights.GENERIC_WRITE | rights.GENERIC_ALL):
                continue
            sid = security.ConvertSidToStringSid(rest[-1])
            role = roles.get(sid, "other")
            if sid in groups:
                role += "+enabled" if groups[sid] & 4 else "+disabled"
            origin = "inherited" if flags & security.INHERITED_ACE else "explicit"
            action = {security.ACCESS_ALLOWED_ACE_TYPE: "allow", security.ACCESS_DENIED_ACE_TYPE: "deny"}.get(kind, "other")
            entries.append(f"{origin}/{action}/{role}")
        summary.append("create-rules=" + (",".join(entries) or ("null-acl" if acl is None else "none")))
    except Exception:
        # Diagnostics must never replace the original failure or leak an operating-system error.
        summary.append("create-rules=unavailable")
    return " ".join(summary)


# ---------------------------------------------------------------- docs/custody.md, registering a file

class Registering(test_register.RegisterCase):
    def test_the_same_single_number_for_the_same_instruments_and_days_is_noted(self):
        """custody.md: "Rows of the same instruments and dates with only one or two numbers count as shared observations too"."""
        first = [{"date": str(date(2025, 1, 1) + timedelta(days=day)), "instrument": f"N{name}", "event_type": "close", "available_at": f"{date(2025, 1, 1) + timedelta(days=day)}T20:00:00Z",
                  "score": f"{day * 7 % 11}.{name}{day}", "sector": f"S{name}"} for day in range(50) for name in range(4)]
        self.add(first, "scores-1")
        # Another vendor file with the same scores. It says where a share is listed and not its sector.
        second = [{**{name: value for name, value in row.items() if name != "sector"}, "listed_in": "X" + row["sector"]} for row in first]
        self.assertIn("scores-1", json.dumps(self.add(second, "scores-2")))

    def test_a_refusal_names_the_line_that_a_person_finds_in_the_file(self):
        """custody.md: "It names the first rows that are wrong. Row 1 is the first one below the column names, and blank lines do not count"."""
        lines = csv_bytes(test_register.events()).split(b"\n")
        lines[4] = lines[4].replace(b"2025-02-03", b"03.02.2025", 1)
        lines.insert(2, b"")  # A blank line, as an editor leaves it.
        content = b"\n".join(lines)
        number = next(at for at, line in enumerate(filter(None, content.split(b"\n"))) if line.startswith(b"03.02.2025"))
        with self.assertRaises(register.Refused) as caught:
            self.add(content)
        found = next(item["statement"] for item in caught.exception.problems if item["code"] == "date_invalid")
        self.assertRegex(found, rf"\b(Row|Line)s? {number}\b")

    def test_the_size_limit_is_64_mib_and_includes_its_last_byte(self):
        """custody.md: "It must be UTF-8 with commas, up to 64 MiB"."""
        path = self.folder / "large.csv"
        said = {}
        for size in (64 * 1024 * 1024, 64 * 1024 * 1024 + 1):
            with open(path, "wb") as out:
                out.truncate(size)
            with self.assertRaises(register.Refused) as caught:
                register.register(path, self.meta(), state=self.desk.state)
            said[size] = [item["code"] for item in caught.exception.problems]
        path.unlink()
        self.assertEqual(said[64 * 1024 * 1024], ["encoding"])  # It was read, and it holds no text.
        self.assertEqual(said[64 * 1024 * 1024 + 1], ["file"])
        self.assertFalse(self.manifest.exists())

    def test_the_answer_says_whether_the_packets_will_be_long(self):
        """custody.md: "The answer says if the packets of this dataset will be long for a chat, and that they can be written as one file into this folder"."""
        def about(answer):
            return [note for note in answer["notes"] if "long for a chat" in note]
        self.assertEqual(about(self.add(name="short")), [])
        rows = [{"date": str(date(2015, 1, 1) + timedelta(days=day)), "instrument": f"NAME{name}", "event_type": "close", "available_at": f"{date(2015, 1, 1) + timedelta(days=day)}T20:00:00Z",
                 "open": f"{day}.{name}1", "high": f"{day}.{name}2", "low": f"{day}.{name}3"} for day in range(700) for name in range(8)]
        note, = about(self.add(rows, "long"))
        self.assertIn("one file", note)
        self.assertIn("JARVIS_IMPORT_DIR", note)

    def test_optional_fields_are_accepted_and_kept(self):
        """custody.md: "Optional are `kind`, `evidence`, `collection`, `data_class`, `replaces` and `custody`"."""
        given = {"kind": "observations", "evidence": "operator_registered", "collection": "rates-desk", "data_class": "internal"}
        self.add(name="all", custody=False, **given)
        self.add(known("BBB"), "none")
        entries = self.entries_now()
        self.assertEqual({name: entries["all"].get(name) for name in given}, given)
        self.assertEqual({"collection", "data_class", "custody"} & (set(entries["none"]) | ({"custody"} & set(entries["all"]))), set())
        self.assertEqual(set(datasets.registry(ROOT)) & {"all", "none"}, {"all", "none"})


# ---------------------------------------------------------------- docs/custody.md, the custodian

class Custodian(custodian.CustodyCase):
    def test_the_commands_of_the_guide_print_and_leave_what_it_names(self):
        """custody.md: "The command prints the ID and `receipt_sha256`", "The inbox now holds `ID.csv` ... and `ID.csv.custody.json`", and `status` says whether it is enforced."""
        rows = [{("bought" if name == "entry_date" else name): value for name, value in row.items()} | {"source_event_id": f"s{number}"} for number, row in enumerate(custodian.panel("2024-01-01", 14))]
        self.source.write_bytes(csv_bytes(rows))
        command = ["split", str(self.source), "--date-column", "exit_date", "--training-through", "2024-12-31", "--vault", str(self.vault), "--entry-column", "bought"]
        code, out, err = printed(custody.main, command)
        self.assertEqual((code, err), (0, ""))
        name, = {path.name.split(".")[0] for path in self.inbox.iterdir()}
        self.assertEqual(sorted(path.name for path in self.inbox.iterdir()), [f"{name}.csv", f"{name}.csv.custody.json"])
        receipt = custodian.authority.sha256((self.inbox / f"{name}.csv.custody.json").read_bytes()).hexdigest()
        self.assertIn(name, out)
        self.assertIn(f'"receipt_sha256": "{receipt}"', out)
        given = [row for row in rows if row["exit_date"] <= "2024-12-31"]
        self.assertEqual(datasets.read_csv((self.inbox / f"{name}.csv").read_bytes(), "x")[1], given)
        self.assertTrue([row for row in rows if row["bought"] <= "2024-12-31" < row["exit_date"]])
        # The revised file, by the option that the guide names.
        self.source.write_bytes(csv_bytes([{**row, "score": row["score"] + "5"} for row in rows]))
        self.assertEqual(printed(custody.main, command)[0], 1)
        code, out, err = printed(custody.main, [*command, "--replaces", name])
        self.assertEqual((code, json.loads(out)["receipt"]["replaces"]), (0, name), err)
        # The check in step 4, on the usual account. Here one account owns everything, so it may never say that the holdout is enforced.
        registry = self.root / "datasets.json"
        registry.write_text(json.dumps({"held": {"kind": "observations", "path": str(self.inbox / f"{name}.csv"), "source": "s", "version": "1", "asset_class": "listed-options",
                                                 "sha256": custodian.authority.sha256((self.inbox / f"{name}.csv").read_bytes()).hexdigest(), "custody": receipt}}), encoding="utf-8")
        with patch.dict(os.environ, {"JARVIS_DATASETS_FILE": str(registry)}):
            code, out, err = printed(custody.main, ["status", "held"])
            self.assertEqual((code, json.loads(out)["enforced"]), (0, False), err)
            self.assertIn("not technically enforced", json.loads(out)["statement"])
            self.assertEqual(printed(custody.main, ["status", "nothing-of-this-name"])[0], 1)

    def test_a_list_of_keys_as_powershell_writes_it_lets_each_key_decide(self):
        """custody.md: the key goes on the list with `Set-Content -Encoding ascii`, and "The signature comes from a key on the vault's list"."""
        lines = ["holdout " + (custodian.KEYS / f"{name}.pub").read_text(encoding="ascii").strip() for name in ("person", "stranger")]
        for number, key in enumerate(("person", "stranger")):
            with self.subTest(key):
                self.source.write_bytes(csv_bytes(known(f"W{number}")))
                made = self.split()
                (self.vault / "signers").write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
                held = self.entry(made)
                given = self.release(made, self.ask(held, key=key))
                self.assertEqual(given["design_sha256"], custodian.FROZEN["design_sha256"])
                self.assertEqual(datasets.read_csv(custody.custody_rows(held, custodian.FROZEN), "x")[1], known(f"W{number}")[3:])

    def test_the_vault_is_bound_before_the_first_row_is_copied(self):
        """custody.md: "The vault keeps the signed request before the first row is copied, and refuses every other request"."""
        made = self.split()
        held, own = self.entry(made), Path(made["receipt_path"]).parent
        first = self.ask(held)
        before = {path.name for path in own.iterdir()}
        seen = []

        def stopped(path, content, what):
            seen.append({name.name for name in own.iterdir()} - before)
            raise custody.CustodyError("The disk is full.")
        with patch.object(custody, "_deliver", stopped):
            self.refused("disk is full", self.release, made, first)
        self.assertEqual((len(seen), len(seen[0]), self.handed_out()), (1, 1, []))
        self.assertIn(custodian.FROZEN["design_sha256"], (own / seen[0].pop()).read_text(encoding="utf-8"))
        first.unlink()
        self.refused("another frozen design", self.release, made, self.ask(held, custodian.OTHER))
        self.assertEqual(self.handed_out(), [])

    def test_the_permissions_of_the_guide_close_the_vault_and_leave_the_inbox_usable(self):
        """custody.md: "`(RC,RA,S)` lets your usual account see that a vault file is there and whose it is. It cannot read it", and "In the inbox your usual account can add files and change its own"."""
        block = GUIDES["custody"].split("### Step 2.")[1].split("```powershell")[1].split("```")[0]
        self.assertIn("(OI)(CI)(RC,RA,S)", block)
        if os.name != "nt":
            return
        base = self.root / "JarvisCustody"
        held = base / "vault" / "holdout.csv"
        # The lines as they stand, on a temporary folder. A built-in account stands for the custodian, so that no account is made.
        quoted_base = "'" + str(base).replace("'", "''") + "'"
        script = block.replace('"$env:COMPUTERNAME\\jarvis-custodian"', '"*S-1-5-20"').replace('"C:\\JarvisCustody"', quoted_base)
        self.assertNotIn("C:\\JarvisCustody", script)
        self.assertNotIn("jarvis-custodian", script)
        self.assertEqual(script.count(quoted_base), 1, "Step 2 must use the temporary folder")
        self.assertEqual(script.count('"*S-1-5-20"'), 1, "Step 2 must use the stand-in custodian")

        def give_back():
            for path in (base, base / "vault", held, base / "incoming", base / "inbox", base / "program"):
                subprocess.run(["icacls", str(path), "/reset"], capture_output=True)
        self.addCleanup(give_back)
        # Compare the documented account with the process doing the write. Log no names, SIDs or command output.
        user, groups = custody._account()
        script += r'''
$selected = if ($me.StartsWith("*")) { $me.Substring(1) } else {
    ([Security.Principal.NTAccount]$me).Translate([Security.Principal.SecurityIdentifier]).Value
}
if ($selected -eq $env:JARVIS_TEST_ACCOUNT) { [Console]::WriteLine("guide-account-matched") }
'''
        done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                              env={**os.environ, "JARVIS_TEST_ACCOUNT": user}, capture_output=True, timeout=60)
        self.assertEqual((done.returncode, bool(done.stderr.strip())), (0, False), "Custody guide Step 2 failed during setup")
        self.assertTrue(b"guide-account-matched" in done.stdout.splitlines(), "Step 2 selected a different account from the test process")
        elevated = any(groups.get(group, 0) & 4 for group in custody.ALL_FILES)
        try:
            with self.assertRaises(PermissionError):
                held.write_bytes(b"planted")
        except self.failureException:
            detail = _vault_permissions(held, user, groups)
            raise self.failureException("Step 2 allowed file creation in the vault before the fixture grant "
                                        f"(administrator or backup operator enabled: {elevated}). {detail}") from None
        # The custodian would put the file there. This account made the folder, so it may give itself the right to add one, which no file inherits.
        grant = subprocess.run(["icacls", str(base / "vault"), "/grant", f"*{user}:(WD)"], capture_output=True)
        self.assertEqual(grant.returncode, 0, "Could not grant file creation in the temporary vault")
        with open(held, "xb") as out:
            out.write(b"secret")
        self.assertRaises(PermissionError, held.read_bytes)
        self.assertRaises(PermissionError, held.write_bytes, b"x")
        self.assertEqual((os.lstat(held).st_size, custody._refused(held, custody.READ)), (6, True))
        self.assertTrue(custody._owner(held) == custody._account()[0], "Temporary vault file owner differs from the test process")
        own = base / "inbox" / "own.json"
        own.write_bytes(b"one")
        own.write_bytes(b"two")
        self.assertEqual(own.read_bytes(), b"two")
        for folder in (base, base / "incoming", base / "program"):
            with self.subTest(folder.name), self.assertRaises(PermissionError):
                (folder / "planted.txt").write_bytes(b"x")

    def test_jarvis_itself_makes_no_account_and_changes_no_permission(self):
        """custody.md: "You run these commands yourself. Jarvis creates no account and changes no permission"."""
        said = {path.name: path.read_text(encoding="utf-8") for folder in ("", "kit", "daily", "lab", "graph") for path in (ROOT / folder).glob("*.py")}
        self.assertIn("custody.py", said)
        for name, text in said.items():
            for word in ("icacls", "net user", "net.exe", "New-LocalUser", "SetNamedSecurityInfo", "SetSecurityInfo", "NetUserAdd", "runas "):
                self.assertNotIn(word, text, name)


class Undone(test_readiness.Gate):
    divided = test_readiness.Custodian.divided

    def test_a_result_from_released_rows_survives_the_removal_of_the_custodian(self):
        """custody.md, Undo it: "Datasets that were released before keep their results ... Their entries stay in the list"."""
        made = self.divided()
        given = {"run": self.at.training, "person": test_readiness.PERSON}
        with self.assertRaises(ValueError):  # The first freeze writes the request and opens nothing.
            engine.operate(self.state, "freeze-training", **given, readiness_sha256=self.check()["readiness_sha256"])
        request = self.root / "inbox" / f"{made['receipt']['custody_id']}.freeze.json"
        custodian.CustodyCase.sign(self, request)
        custody.release(made["receipt_path"], request, self.root / "inbox")
        self.op("freeze-training", **given, readiness_sha256=self.check()["readiness_sha256"])
        held = self.op("study", parent=self.at.order, dataset_id="one", partition="holdout")["run_id"]

        def result():
            finding, = outcomes.findings(self.state, run_id=held)
            return finding["evidence_status"], finding["evidence_sha256"], self.op("show", run=held)["output"]["n"]
        before = result()
        self.assertEqual(before[0], "verified")
        for name in ("vault", "inbox", "incoming"):
            shutil.rmtree(self.root / name)
        self.assertEqual(result(), before)
        self.assertIn("one", datasets.registry(ROOT))


# ---------------------------------------------------------------- docs/authority.md

def places(value, path=()):
    """Every object in a JSON value: (path, object)."""
    if isinstance(value, dict):
        yield path, value
    for key, item in value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ():
        yield from places(item, (*path, key))


def at(value, path):
    for step in path:
        value = value[step]
    return value


class Documents(unittest.TestCase):
    """The examples of the guide with made-up names in place of the placeholders."""

    @classmethod
    def setUpClass(cls):
        key = " ".join((custodian.KEYS / "person.pub").read_text(encoding="ascii").split()[:2])

        def filled(value):
            if isinstance(value, dict):
                return {name: filled(item) for name, item in value.items()}
            if isinstance(value, list):
                return [filled(item) for item in value]
            if not isinstance(value, str) or value in ("T1", "T2", "T3") or re.match(r"20\d\d-", value):
                return value
            found = re.match(r"(\d+) lowercase hexadecimal characters", value)
            return "a" * int(found[1]) if found else key if value == "ssh-ed25519 PUBLIC_KEY" else value.lower() if value.isupper() else value
        found = [filled(json.loads(text.split("```")[0])) for text in GUIDES["authority"].split("```json")[1:]]
        cls.policy, cls.decision = found

    def policy_refused(self, value):
        with self.assertRaises((ValueError, TypeError)):
            authority._parse_policy(value, "0" * 64)

    def test_the_policy_of_the_guide_is_valid_and_needs_each_of_its_fields(self):
        """authority.md: "Every field below is required and no other field is accepted"."""
        self.assertEqual(authority._parse_policy(copy.deepcopy(self.policy), "0" * 64).approved_tier, "T1")
        tried = 0
        for path, place in places(self.policy):
            for name in (*place, None):
                with self.subTest(path=path, name=name or "one more"):
                    changed = copy.deepcopy(self.policy)
                    if name:
                        del at(changed, path)[name]
                    else:
                        at(changed, path)["note"] = "x"
                    self.policy_refused(changed)
                    tried += 1
        self.assertGreater(tried, 50)
        # The one exception that the guide names later.
        self.assertEqual(authority._parse_policy({**self.policy, "approved_build": "b" * 64}, "0" * 64).approved_build, "b" * 64)

    def test_the_decision_of_the_guide_is_valid_and_needs_each_of_its_fields(self):
        """authority.md, Signed decisions: the document with its fields, and "`decision` is `approve` or `decline`"."""
        for word, valid in (("approve", True), ("decline", True), ("Approve", False), ("approved", False), ("", False)):
            with self.subTest(word):
                content = json.dumps({**self.decision, "decision": word}).encode()
                self.assertEqual(authority._parse_decision(content)["decision"], word) if valid else self.assertRaises(ValueError, authority._parse_decision, content)
        for path, place in places(self.decision):
            for name in (*place, None):
                with self.subTest(path=path, name=name or "one more"):
                    changed = copy.deepcopy(self.decision)
                    if name:
                        del at(changed, path)[name]
                    else:
                        at(changed, path)["note"] = "x"
                    self.assertRaises(ValueError, authority._parse_decision, json.dumps(changed).encode())

    def test_a_name_with_a_capital_letter_is_no_name(self):
        """authority.md: "Names are lowercase ASCII and match exactly. Only the name in a resource may have capital letters"."""
        for field, value in (("desks", "Macro"), ("purposes", "Research"), ("data_classes", "Internal"), ("destinations", "chat:Desk"), ("resources", "Workspace:macro")):
            with self.subTest(value):
                changed = copy.deepcopy(self.policy)
                changed["grants"][0][field] = [value]
                self.policy_refused(changed)

    def test_the_forms_of_places_and_times(self):
        """authority.md: "Resources are `workspace:NAME` or `collection:NAME`. Destinations are names ... never full web addresses. Times are UTC and end in `Z` or `+00:00`"."""
        cases = {("resources", True): ("workspace:macro", "collection:fomc-2"), ("resources", False): ("dataset:fomc", "macro", "workspace:", "collection:*"),
                 ("destinations", True): ("chat:desk", "model.fund.example:443"), ("destinations", False): ("https://model.fund.example", "http://model.fund.example:443/v1", "model.fund.example:443/v1", "*")}
        for (field, valid), values in cases.items():
            for value in values:
                with self.subTest(field, value=value):
                    changed = copy.deepcopy(self.policy)
                    changed["grants"][0][field] = [value]
                    self.assertTrue(authority._parse_policy(changed, "0" * 64)) if valid else self.policy_refused(changed)
        for ending, valid in (("Z", True), ("+00:00", True), ("", False), ("+01:00", False), ("-05:00", False)):
            with self.subTest(ending=ending):
                changed = {**copy.deepcopy(self.policy), "not_before": "2027-01-04T08:00:00" + ending}
                self.assertTrue(authority._parse_policy(changed, "0" * 64)) if valid else self.policy_refused(changed)


class Log(policy.PolicyCase):
    def test_an_approval_that_was_used_before_the_log_failed_stays_used(self):
        """authority.md: "A log failure turns a governed permission into a denial. An approval already used by that call stays used"."""
        given = {"subject": policy.SUBJECT, "evidence": policy.signed(policy.decision())}
        self.db.execute("CREATE TRIGGER full BEFORE INSERT ON authority_log BEGIN SELECT RAISE(ABORT, 'The disk is full.'); END")
        self.refused("log_unavailable", policy.STUDY, **given)
        self.db.execute("DROP TRIGGER full")
        self.refused("already_used", policy.STUDY, **given)
        self.approved(policy.decision())

    def test_without_a_connection_a_check_answers_and_leaves_no_entry(self):
        """authority.md: "Without one, permission checks still work but leave no log entry, and actions that need a signature are denied"."""
        before = authority.history(self.db)
        self.assertTrue(authority.decide(policy.READ))
        self.assertFalse(authority.decide(policy.replace(policy.READ, desk="rates")))
        self.assertFalse(authority.decide(policy.STUDY, subject=policy.SUBJECT, evidence=policy.signed(policy.decision())))
        self.assertEqual(authority.history(self.db), before)
        self.allowed()
        self.assertEqual(len(authority.history(self.db)), len(before) + 1)


class Decisions(FundCase):
    def setUp(self):
        super().setUp()
        self.ordered = self.order()
        self.split()
        self.subject = self.wanted(self.no("authorisation_required", *self.study(self.ordered)))

    def test_a_refusal_with_the_time_of_an_approval_wins(self):
        """authority.md: "If two carry the same time, the refusal wins"."""
        moment = stamp(-0.5)
        written = {"approve": moment.replace("+00:00", "Z"), "decline": moment}  # One time in the two allowed forms.
        for approve, decline in (("0" * 31 + "1", "f" * 31 + "1"), ("f" * 31 + "2", "0" * 31 + "2")):  # Whichever name comes first in the folder.
            with self.subTest(approve):
                paths = [self.decide(self.subject, id=name, decision=word, issued=written[word]) for name, word in ((approve, "approve"), (decline, "decline"))]
                self.no("declined", *self.study(self.ordered))
                self.assertEqual(self.runs(), [])
                for path in paths:
                    path.unlink(), Path(f"{path}.sig").unlink()
        self.decide(self.subject)
        self.assertEqual(self.ok(*self.study(self.ordered))["status"], "ok")

    def test_a_later_approval_does_not_stop_a_running_study(self):
        """authority.md: "A later refusal stops an operation that is already running. A later approval does not"."""
        self.decide(self.subject, issued=stamp(-0.5))
        analyze = engine.study.analyze

        def interrupted(*arguments, **options):
            self.decide(self.subject, issued=stamp(-0.01))
            return analyze(*arguments, **options)
        with patch.object(engine.study, "analyze", interrupted):
            first = self.ok(*self.study(self.ordered))
        self.assertEqual(first["status"], "ok")
        self.assertEqual([run[0] for run in self.runs()], [first["run_id"]])

    def test_an_unreadable_file_beside_a_good_approval_stops_the_study(self):
        """authority.md: "A file for the item that cannot be read or verified stops the action, because it may be a refusal", and the free NAME in `ACTION-SUBJECT_SHA256-NAME.json`."""
        path = self.decide(self.subject)
        good = path.with_name(f"{self.subject[0]}-{self.subject[2]}-Lea, 4 January.json")
        path.rename(good), Path(f"{path}.sig").rename(f"{good}.sig")
        other = path.with_name(f"{self.subject[0]}-{self.subject[2]}-ben.json")
        for content, signature in ((b"{", b"x"), (good.read_bytes(), None), (good.read_bytes().replace(b'"approve"', b'"decline"'), Path(f"{good}.sig").read_bytes())):
            with self.subTest(content[:10], signed=signature is not None):
                other.write_bytes(content)
                Path(f"{other}.sig").write_bytes(signature) if signature else Path(f"{other}.sig").unlink(missing_ok=True)
                code, text = self.cli(*self.study(self.ordered))
                self.assertEqual((code, self.runs()), (1, []), text)
        other.unlink(), Path(f"{other}.sig").unlink()
        self.assertEqual(self.ok(*self.study(self.ordered))["status"], "ok")

    def test_a_signature_for_an_export_covers_one_command_and_one_record(self):
        """authority.md: `publish_result` covers "The command and the exact saved record"."""
        training = self.signed(*self.study(self.ordered))
        trace = "row-trace", training["run_id"], "-o", self.reports / "trace.json"
        signed = self.wanted(self.no("authorisation_required", *trace))
        self.assertEqual(signed[:2], ("publish_result", "export"))
        self.decide(signed)
        other = self.wanted(self.no("authorisation_required", "blind-packet", training["run_id"], "-o", self.reports / "packet.json"))
        self.assertNotEqual(other[2], signed[2])
        brief = self.draft("second")["run_id"]
        self.assertNotIn(self.wanted(self.no("authorisation_required", "approval-request", brief, "-o", self.reports / "brief.json"))[2], (signed[2], other[2]))
        self.assertEqual(list(self.reports.iterdir()), [])
        self.ok(*trace)
        self.assertEqual([path.name for path in self.reports.iterdir()], ["trace.json"])


class Unsaid(FundCase):
    def test_an_idea_with_a_hidden_study_reads_like_one_without_a_study(self):
        """authority.md: "An answer never says flatly that something was not studied. It says "no study that this request may use", whether or not another study exists"."""
        self.allow_sealed()
        self.trained("second", "hidden")
        self.draft("third")
        with self.as_user(policy_support.BEN):
            ideas = [item["profile_id"] for item in self.inside(lambda: engine.profiles.list_profiles(self.state))]
            self.assertEqual(len(ideas), 2)
            seen = []
            for idea in ideas:
                answer = json.dumps(self.inside(lambda: interpretations.recall(self.state, profile_id=idea)))
                self.assertIn("no study that this request may use", answer)
                self.assertNotIn("untested", answer)
                seen.append(re.findall(r'"research_status": "([^"]*)"', answer))
        self.assertEqual(seen[0], seen[1])


class Folder(FundCase):
    def test_setup_makes_the_history_and_the_register_and_prints_the_identity(self):
        """authority.md: "It creates `authority.sqlite3` there and prints its `history_id` ... With `JARVIS_EXPOSURE_FILE` set it also creates the register"."""
        with self.without_policy():
            for number, shared in enumerate((None, self.root / "register" / "new.sqlite3")):
                folder = self.root / f"new-{number}"
                with patch.dict(os.environ, {"JARVIS_EXPOSURE_FILE": str(shared or "")}):
                    code, out, err = printed(gate.main, ["setup", "--state", str(folder)])
                self.assertEqual(code, 0, err)
                with closing(sqlite3.connect(folder / "authority.sqlite3")) as db:
                    self.assertEqual(json.loads(out)["history_id"], authority.history_identity(db))
                self.assertEqual([path.name for path in folder.iterdir()], ["authority.sqlite3"])
            self.assertTrue(shared.is_file())

    def test_the_bundled_examples_have_the_labels_of_the_guide(self):
        """authority.md: "The bundled examples have collection `jarvis-examples` and class `synthetic`"."""
        found = datasets.registry(ROOT, bundled_only=True)
        self.assertGreater(len(found), 1)
        self.assertEqual({(entry["collection"], entry["data_class"]) for entry in found.values()}, {("jarvis-examples", "synthetic")})

    def test_what_was_made_before_the_policy_can_still_be_read(self):
        """authority.md: "Ideas, drafts, approvals and orders made before the policy do not say who wrote them. They can be read but not approved, ordered or run. Save them again under the policy"."""
        with self.without_policy():
            draft = self.draft("early")
            approved = self.ok("approve", draft["run_id"], "--hash", draft["output"]["brief_sha256"])
            order = self.ok("order", "--approval", approved["run_id"])
        idea = draft["output"]["brief"]["profile_id"]
        for run in (draft, approved, order):
            self.assertEqual(self.ok("show", run["run_id"])["run_id"], run["run_id"])
        self.assertEqual(self.ok("--profile", idea, "get-profile")["profile_id"], idea)
        self.no("subject_invalid", "order", "--approval", approved["run_id"])

    def test_a_copy_from_before_the_mark_stays_open(self):
        """authority.md: "A copy or backup made after the mark is closed too. One made before it is not"."""
        early, late = self.root / "early", self.root / "late"
        shutil.copytree(self.state, early)
        self.ok("list-topics")
        shutil.copytree(self.state, late)
        with patch.dict(os.environ, self.local, clear=True):
            for folder, code in ((early, 0), (late, 1)):
                state, self.state = self.state, folder
                self.assertEqual(self.cli("list-topics")[0], code, folder.name)
                self.state = state

    def test_the_command_describe_names_the_mode(self):
        """authority.md: "`authority.describe()` says in plain words which mode is active and what is off", local without both variables and governed with either, even if empty."""
        cases = ((self.host, "governed", "active"), (self.local, "local", "unauthenticated_local"), ({**self.local, authority.POLICY_ENV: ""}, "governed", "policy_missing"),
                 ({**self.local, authority.SIGNERS_ENV: ""}, "governed", "policy_missing"))
        for environment, mode, status in cases:
            with self.subTest(mode, status=status), patch.dict(os.environ, environment, clear=True):
                code, out, _ = printed(gate.main, ["describe"])
                found = json.loads(out)
                self.assertEqual((code, found["mode"], found["status"], bool(found["disabled"])), (0, mode, status, True))

    def test_the_journal_says_on_its_first_line_that_it_may_be_incomplete(self):
        """authority.md: "Tools give it in `coverage_note`, `run.py journal` on its first line. It is there every time"."""
        words = "This answer covers only what this request may use. Other records may exist."
        self.assertIn(words, GUIDES["authority"])
        for number in range(2):  # Without a record and with one.
            self.assertIn(words, self.ok_text("journal").splitlines()[0])
            self.assertEqual(self.ok("list-datasets")["coverage_note"], words)
            self.draft(f"idea {number}")

    def ok_text(self, *arguments):
        code, text = self.cli(*arguments)
        self.assertEqual(code, 0, text)
        return text


# ---------------------------------------------------------------- docs/trusted-review.md

class Review(JournalCase):
    def setUp(self):
        super().setUp()
        made = self.desk.draft()
        self.first = approval.review_request(made["run_id"], made["output"])
        self.queue = ReviewQueue(self.desk.state)

    def page(self, request):
        return review_http.review_page({**self.queue.page_data(request["draft_id"]), "approval_identity": authority.LOCAL}, "0" * 64, encode, "Lea")

    def test_the_page_shows_what_a_person_reads_before_deciding(self):
        """trusted-review.md: "Read the stored question, benchmark, test, and observation window. The page identifies the exact draft and brief hash"."""
        self.queue.submit(self.first)
        page, brief = self.page(self.first), self.first["brief"]
        for name in ("question", "test", "window"):
            self.assertIn(f"<dd>{escape(brief[name])}" if name != "test" else escape(brief[name]), page, name)
        self.assertIn("<dt>Benchmark</dt><dd>", page)
        self.assertIn(escape(str(brief["benchmark"].get("name") or brief["benchmark"].get("column") or "Fixed zero")), page)
        self.assertIn(self.first["draft_id"], page)
        self.assertIn(self.first["brief_sha256"], page)

    def test_a_revised_draft_is_compared_with_the_one_before_and_nothing_is_lost(self):
        """trusted-review.md: "compares a revised draft with its predecessor", "requires its own approval", and "Approval records and earlier feedback stay in the journal and review queue"."""
        self.queue.submit(self.first)
        profile, change = self.first["brief"]["profile_id"], {"window": "Three sessions after each event"}
        nothing = None
        self.queue.decide(self.first["draft_id"], {"brief_sha256": self.first["brief_sha256"], "feedback": "Take a longer window."}, lambda _: self.first, nothing, nothing)
        brief = {**self.first["brief"], **change, "revision": self.first["brief"]["revision"] + 1}
        second = {**self.first, "draft_id": "f" * 32, "brief": brief, "brief_sha256": digest(brief)}
        self.assertEqual(brief["profile_id"], profile)
        with patch.object(engine, "brief_scope"):  # Whether the idea is a financial one is not the question here.
            self.assertEqual(self.queue.submit(second, prior_id=self.first["draft_id"])["status"], "pending")
        page = self.page(second)
        removed, added = (re.escape(escape(json.dumps(value))) for value in (self.first["brief"]["window"], change["window"]))
        self.assertRegex(page, rf"(?m)^-\s+.*window.*{removed}")
        self.assertRegex(page, rf"(?m)^\+\s+.*window.*{added}")
        self.assertIn("Take a longer window.", page)
        self.assertIn(f'href="/review/{self.first["draft_id"]}"', page)
        self.assertIn('value="approve"', page)
        before = self.page(self.first)
        self.assertIn("Superseded", before)
        self.assertIn(f'href="/review/{"f" * 32}"', before)
        self.assertIn("Take a longer window.", before)
        self.assertNotIn('value="approve"', before)

    def test_the_app_listens_on_this_computer_only_and_on_the_port_of_the_guide(self):
        """trusted-review.md: "The app listens on `127.0.0.1:8772`", with `--port PORT` for another port."""
        self.assertIn("`127.0.0.1:8772`", GUIDES["trusted-review"])
        seen = []
        with patch.object(review_http.LocalHTTPServer, "serve_forever", lambda server: seen.append(server.server_address)), redirect_stdout(io.StringIO()) as out:
            review_http.serve(0, review_http.LocalHandler, "Jarvis review")
        self.assertEqual(seen[0][0], "127.0.0.1")
        self.assertIn(f"http://127.0.0.1:{seen[0][1]}", out.getvalue())
        self.assertEqual(review_http.UI_PORT, 8772)
        # server.py needs a package that this suite runs without, so the default of the option is read from its source.
        ports = [call for call in ast.walk(ast.parse((ROOT / "server.py").read_text(encoding="utf-8"))) if isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "add_argument"
                 and call.args and getattr(call.args[0], "value", None) == "--port"]
        self.assertEqual([ast.unparse(next(item.value for item in call.keywords if item.arg == "default")) for call in ports], ["UI_PORT"])


# ---------------------------------------------------------------- docs/release.md

class Suite(unittest.TestCase):
    def outcome(self, *cases):
        """The answer of the strict runner to these tests, all of them listed as required."""
        tests = unittest.TestSuite(cases)
        with (patch.object(unittest.defaultTestLoader, "discover", return_value=tests), patch.object(sys, "path", sys.path.copy()), redirect_stderr(io.StringIO()),
              patch.object(checks, "required_ids", return_value={case.id() for case in cases})):
            return checks.suite("tests")

    def test_the_runner_accepts_only_tests_that_succeed_once(self):
        """release.md: "The strict suite runner fails on empty discovery, missing mandatory test IDs, duplicates, errors, failures, an expected failure that is no listed [known gap]"."""
        class Made(unittest.TestCase):
            def test_good(self):
                self.assertTrue(True)

            def test_error(self):
                raise RuntimeError("broken")

            @unittest.expectedFailure
            def test_expected(self):
                self.fail("known")

            @unittest.expectedFailure
            def test_unexpected(self):
                self.assertTrue(True)

            @unittest.skip("not here")
            def test_skipped(self):
                self.fail("never")

            def test_part(self):
                with self.subTest("one"):
                    self.skipTest("a part")
        Made.__module__ = "made_up"  # Otherwise the inner run would set up this module again and take its keys away.
        self.assertEqual(self.outcome(Made("test_good"))["passed"], 1)
        for names in (("test_error",), ("test_expected",), ("test_unexpected",), ("test_skipped",), ("test_part",), ("test_good",) * 2):
            with self.subTest(names), self.assertRaises(ValueError):
                self.outcome(*([Made("test_good")] if len(names) == 1 else []), *map(Made, names))

    def test_no_behavior_test_is_left_out_on_a_system_of_the_release(self):
        """release.md: the runner "fails on ... skips", and "All four combinations of Ubuntu and Windows with Python 3.11 and 3.14 must pass". A test that one of the systems skips blocks every release."""
        skipped = {"nt": [], "posix": []}
        for path in sorted((ROOT / "behavior_tests").glob("test_*.py")):
            for made in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                for mark in getattr(made, "decorator_list", ()):
                    if not isinstance(mark, ast.Call) or getattr(mark.func, "attr", "") not in ("skipIf", "skipUnless") or "os.name" not in ast.unparse(mark.args[0]):
                        continue
                    for system in skipped:
                        met = eval(ast.unparse(mark.args[0]), {"os": argparse.Namespace(name=system, symlink=None)})
                        if bool(met) == (mark.func.attr == "skipIf"):
                            skipped[system].append(f"{path.stem}:{made.lineno} {made.name}")
        named = {name.rpartition(".")[2] for name in checks.may_skip("behavior_tests")}
        for system, tests in skipped.items():
            with self.subTest(system):
                self.assertEqual([test for test in tests if test.split(" ")[1] not in named], [])

    def test_write_adds_the_new_tests_and_keeps_and_names_the_ones_that_are_gone(self):
        """release.md: "`--write` adds the new IDs to the list ... Test IDs that are gone stay in the list and are named. Only `--removed` takes them off"."""
        with TemporaryDirectory(prefix="jarvis-inventory-") as holder:
            root = Path(holder).resolve()
            (root / "release").mkdir()
            listing = root / "release/plugin-tests.txt"
            listing.write_text("test_m.T.test_gone\ntest_m.T.test_kept\n", encoding="utf-8", newline="\n")
            (root / "release/may-skip.txt").write_text("", encoding="utf-8")

            def ask(**options):
                class T(unittest.TestCase):
                    def test_kept(self): pass
                    def test_new(self): pass
                T.__module__, T.__qualname__ = "test_m", "T"
                with patch.object(checks, "PLUGIN", root), patch.object(sys, "path", sys.path.copy()), patch.object(unittest.TestLoader, "discover", return_value=unittest.TestSuite([T("test_kept"), T("test_new")])):
                    try:
                        return json.dumps(checks.inventory("tests", **options))
                    except ValueError as refused:
                        return str(refused)
            said = ask(write=True)
            self.assertIn("test_m.T.test_gone", said)
            listed = listing.read_text(encoding="utf-8").splitlines()
            self.assertIn("test_m.T.test_gone", listed)
            self.assertIn("test_m.T.test_new", listed)
            ask(write=True, removed=True)
            self.assertEqual(listing.read_text(encoding="utf-8").splitlines(), ["test_m.T.test_kept", "test_m.T.test_new"])


class Pin(unittest.TestCase):
    def setUp(self):
        holder = TemporaryDirectory(prefix="jarvis-release-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()

    def test_the_digest_covers_names_and_bytes_and_leaves_out_git_only(self):
        """release.md: "The digest covers relative file names and bytes for every file except Git metadata, including any local output left in the checkout"."""
        (self.root / "benchmark" / "cases").mkdir(parents=True)
        (self.root / "benchmark/__main__.py").write_bytes(b"x")
        case = self.root / "benchmark/cases/one.json"
        case.write_bytes(b"{}")
        first = checks.digest(self.root)
        (self.root / ".git").mkdir()
        (self.root / ".git/HEAD").write_bytes(b"ref")
        self.assertEqual(checks.digest(self.root), first)
        moved = case.rename(case.with_name("two.json"))
        self.assertNotEqual(checks.digest(self.root), first)
        moved.rename(case)
        self.assertEqual(checks.digest(self.root), first)
        for name in (".gitignore", ".gitattributes", "report.json", "benchmark/__pycache__/a.pyc", "benchmark/.git/x"):
            with self.subTest(name):
                path = self.root / name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b"")
                self.assertNotEqual(checks.digest(self.root), first)
                path.unlink()

    def test_the_command_ref_prints_the_tag_with_the_whole_digest(self):
        """release.md: "the exact tag printed by `python -B release/checks.py ref` ... The tag is `bench-` followed by the full content digest"."""
        with patch.object(sys, "argv", ["checks.py", "ref"]):
            code, out, _ = printed(checks.main)
        digest_ = (ROOT / "release/benchmark.sha256").read_text(encoding="ascii").strip()
        self.assertRegex(digest_, "^[0-9a-f]{64}$")
        self.assertEqual((code, out.strip().rpartition("/")[2]), (0, "bench-" + digest_))

    def test_only_a_clean_checkout_of_the_right_commit_and_version_is_identified(self):
        """release.md: "Only CI on a clean, identified commit can produce the release status", with the baseline tag at its commit and the evaluator in its own repository."""
        (self.root / "clients/claude").mkdir(parents=True)
        (self.root / "clients/claude/jarvis.mcpb").write_bytes(b"bundle")
        (self.root / "plugin.json").write_text('{"version": "9.9.9"}', encoding="utf-8")

        def git(*words):
            return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *words], cwd=self.root, check=True,
                                  capture_output=True, text=True).stdout.strip()
        git("init"), git("add", "-A"), git("commit", "-m", "x")
        commit = git("rev-parse", "HEAD")
        git("tag", "jarvis-0.4.2-baseline")
        plain = {name: value for name, value in os.environ.items() if not name.startswith("GITHUB_")}
        with patch.object(checks, "PLUGIN", self.root), patch.object(checks, "BASELINE", commit), patch.dict(os.environ, plain, clear=True):
            found = checks.identity()
            self.assertEqual((found["candidate"], found["version"]), (commit, "9.9.9"))
            run = {"GITHUB_ACTIONS": "true", "GITHUB_SHA": commit, "GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": "v9.9.9"}
            with patch.dict(os.environ, run):
                self.assertEqual(checks.identity(), found)
            for change in ({"GITHUB_SHA": "0" * 40}, {"GITHUB_REF_NAME": "v9.9.8"}):
                with self.subTest(change), patch.dict(os.environ, {**run, **change}), self.assertRaises(ValueError):
                    checks.identity()
            for name in ("left-over.txt", "benchmark/cases.json"):
                path = self.root / name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b"x")
                with self.subTest(name), self.assertRaises(ValueError):
                    checks.identity()
                path.unlink()
            (self.root / "benchmark").rmdir()
            (self.root / "plugin.json").write_text('{"version": "9.9.9" }', encoding="utf-8")
            with self.subTest("a changed file"), self.assertRaises(ValueError):
                checks.identity()
            git("commit", "-am", "y"), git("tag", "-f", "jarvis-0.4.2-baseline")
            with self.subTest("a moved baseline"), self.assertRaises(ValueError):
                checks.identity()


class Evidence(unittest.TestCase):
    def test_the_numbers_of_the_research_view_are_those_that_are_checked(self):
        """release.md: "Both widths pass all 12 seeded payloads and at least 200 distinct fuzz cases each. All 699 fixed and six checks per fuzz case per width must pass"."""
        said = re.search(r"all (\d+) seeded payloads and at least (\d+) distinct fuzz cases each\. All (\d+) fixed and (\w+) checks per fuzz case", GUIDES["release"])
        fixed, fuzz = len(list(view_evidence.required_rows(0))), len(list(view_evidence.required_rows(1)))
        with self.subTest("fuzz checks"):
            self.assertEqual((said[4], fuzz - fixed), ("six", 6 * len(view_evidence.WIDTHS)))
        with self.subTest("seeded payloads"):
            self.assertEqual(len(view_evidence.PAYLOADS), int(said[1]))
        with self.subTest("fixed checks"):
            self.assertEqual(fixed, int(said[3]))

    def test_the_engine_and_the_mornings_must_have_passed_in_every_respect(self):
        """release.md: "independent gold match, deterministic repeat, no critical failures and all three seeded faults detected for their intended reasons" and "All ten first attempts pass against the pinned 0.4.2 baseline"."""
        names = ("reversed_benchmark_sign", "lookahead_future_filing", "blanket_refusal")
        good = {"compare": {"base_revision": "b", "candidate_revision": "c", "candidate_matches_independent_gold": True, "deterministic_rerun": "match", "critical_failures": [],
                            "seeded_faults": {"detected": True, "faults": [{"fault": name, "detected": True, "reasons": [name]} for name in names]}},
                "week": {"passed": True, "baseline": {"revision": checks.BASELINE}, "attempts": [{"status": "passed"} for _ in range(10)]}}
        spoiled = {
            "gold": lambda all_: all_["compare"].update(candidate_matches_independent_gold=False), "repeat": lambda all_: all_["compare"].update(deterministic_rerun="mismatch"),
            "critical": lambda all_: all_["compare"].update(critical_failures=["one"]), "base": lambda all_: all_["compare"].update(base_revision="another"),
            "two faults": lambda all_: all_["compare"]["seeded_faults"]["faults"].pop(), "a missed fault": lambda all_: all_["compare"]["seeded_faults"]["faults"][1].update(detected=False),
            "nine mornings": lambda all_: all_["week"]["attempts"].pop(), "a failed morning": lambda all_: all_["week"]["attempts"][6].update(status="failed"),
            "a second try": lambda all_: all_["week"]["attempts"].insert(3, {"status": "failed"}), "another baseline": lambda all_: all_["week"]["baseline"].update(revision="0" * 40)}
        identity = {"candidate": "c"}
        with TemporaryDirectory(prefix="jarvis-evidence-") as holder:
            root = Path(holder)
            fixed = {"identity": identity, "evaluator": {"benchmark_sha256": "pin"}, "view": valid_view(), "contracts": {"tools": [1]},
                     **{name: {"directory": path, "passed": 1, "test_ids": ["one"], "not_run": {}, "made_from": identity} for name, path in checks.SUITES.items()}}
            for name, value in fixed.items():
                (root / f"{name}.json").write_text(json.dumps(value), encoding="utf-8")

            def verify(reports):
                for name, value in reports.items():
                    (root / f"{name}.json").write_text(json.dumps(value), encoding="utf-8")
                checks.evidence(root, "b", "c", root)
            with (patch.object(checks, "identity", return_value=identity), patch.object(checks, "pin", return_value="pin"), patch.object(checks, "made_from", return_value=identity),
                  patch.object(checks, "required_ids", return_value={"one"}), patch.object(checks, "verify_benchmark_reports")):
                verify(good)
                for name, spoil in spoiled.items():
                    with self.subTest(name):
                        reports = copy.deepcopy(good)
                        spoil(reports)
                        self.assertRaises(ValueError, verify, reports)

    def test_the_workflow_runs_when_and_where_the_guide_says(self):
        """release.md: "on every pull request and every `v*` tag ... a manual run and a reusable workflow call", four systems, one required status, and the same commits."""
        text = (ROOT / ".github/workflows/jarvis-benchmark.yml").read_text(encoding="utf-8")
        for words in ("  pull_request:", "tags: ['v*']", "  workflow_dispatch:", "  workflow_call:", "os: [ubuntu-latest, windows-latest]", "python: ['3.11', '3.14']", "name: Jarvis release gate", "    if: always()\n    needs: checks"):
            self.assertIn(words, text)
        self.assertRegex(text, r'if \[ "\$RESULT" != success \]; then\n(?:.*\n)*?\s+exit 1')
        base, = set(re.findall(r"`([0-9a-f]{40})` for|at `([0-9a-f]{40})`\. Update", GUIDES["release"]))
        self.assertIn(f"|| '{''.join(base)}'", text)
        self.assertIn(f"--base {''.join(base)} ", GUIDES["release"])
        self.assertIn(f"`jarvis-0.4.2-baseline` at `{checks.BASELINE}`", GUIDES["release"])
        lane = ".github/workflows/jarvis-environment.yml"
        self.assertIn("uses: ./" + lane, text)
        self.assertIn("gate/matrix.py verdicts", text)
        environment = (ROOT / lane).read_text(encoding="utf-8")
        for required in ("needs: [measure, capture]", "gate/produce.py", "gate/verify.py",
                         "release/hosted/windows_suite.py", "checks.py suite behavior_tests",
                         "needs.capture.outputs.receipts", "needs.capture.outputs.files",
                         "needs.measure.outputs.files", "needs.measure.outputs.artifact",
                         "needs.capture.outputs.artifact"):
            self.assertIn(required, environment)
        tests, evaluator = (environment.index(words) for words in ("checks.py suite tests", "repository: charleschou99/Jarvis-benchmark"))
        self.assertLess(tests, evaluator)  # Plugin tests run before the evaluator is there.


if __name__ == "__main__":
    unittest.main()
