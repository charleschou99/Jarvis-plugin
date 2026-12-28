"""A made-up fund for tests: throwaway keys, a signed policy, signed decisions and labelled data in a temporary folder.

Real ssh-keygen signs everything. Without it these tests error. They are never skipped.
"""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, Path(__file__).resolve().parent):
    if str(folder) not in sys.path:
        sys.path.append(str(folder))
from evidence_support import ready  # noqa: E402
from holdout_fixtures import csv_bytes, known  # noqa: E402
from kit import authority, engine, gate, outcomes  # noqa: E402
from spec_support import approve_earlier, specified  # noqa: E402
import run  # noqa: E402

CUTOFF = "2025-01-31"
ANA, BEN, LEA, ISSUER = "ana@fund.example", "ben@fund.example", "lea@fund.example", "security@fund.example"
ROLES = {"run_study": "research-lead", "expose_holdout": "data-owner", "publish_result": "validator",
         "rely_on_result": "portfolio-manager"}
OPEN = {name for name, entry in authority.REGISTRY.items()
        if entry.tier in ("T1", "T2") and name != "boundary:run_archived_code"}
WORKSPACE, OPEN_DATA, SEALED_DATA = "workspace:macro", "collection:fomc", "collection:project-osprey"
# Words and amounts of the sealed data that occur nowhere else.
SECRETS = ("quagga", "7391", "8002", "osprey", "sealed")
_KEYS, _SIGNED = {}, {}
_HOLDER = None


def _keys():
    global _HOLDER
    if _HOLDER is None:
        _HOLDER = TemporaryDirectory(prefix="jarvis-fund-")
        unittest.addModuleCleanup(_forget)
        for name in (ISSUER, LEA, ANA, "stranger"):
            path = Path(_HOLDER.name).resolve() / name.partition("@")[0]
            subprocess.run([authority._ssh_keygen(), "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(path)],
                           check=True, capture_output=True)
            _KEYS[name] = path, " ".join(Path(str(path) + ".pub").read_text().split()[:2])
    return _KEYS


def _forget():
    global _HOLDER
    _HOLDER.cleanup()
    _HOLDER = None
    _KEYS.clear()
    _SIGNED.clear()


def sign(content, who, namespace):
    if (content, who, namespace) not in _SIGNED:
        _SIGNED[content, who, namespace] = subprocess.run(
            [authority._ssh_keygen(), "-Y", "sign", "-f", str(_keys()[who][0]), "-n", namespace], input=content,
            capture_output=True, check=True).stdout
    return _SIGNED[content, who, namespace]


def stamp(hours=0):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def stripped(environment):
    return {name: value for name, value in environment.items() if name not in gate.HOST_NAMES or name == "PATH"}


class FundCase(unittest.TestCase):
    """One workspace under a policy. `ana` writes and runs, `lea` signs, `ben` is an unrelated user."""

    def setUp(self):
        holder = TemporaryDirectory(prefix="jarvis-gate-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        for name in ("state", "data", "decisions", "reports", "register"):
            (self.root / name).mkdir()
        self.state, self.reports = self.root / "state", self.root / "reports"
        self.registry, self.policy_path = self.root / "data/datasets.json", self.root / "policy.json"
        (self.root / "trusted").write_text(f"{ISSUER} {_keys()[ISSUER][1]}\n", encoding="ascii", newline="\n")
        base = stripped(os.environ)
        self.local = {**base, "JARVIS_STATE_DIR": str(self.state), "JARVIS_DATASETS_FILE": str(self.registry),
                      "JARVIS_EXPOSURE_FILE": str(self.root / "register/shared.sqlite3"), "PYTHONDONTWRITEBYTECODE": "1"}
        self.enterContext(patch.dict(os.environ, self.local, clear=True))
        self.entries = {}
        self.register("fomc", known("AAA"), OPEN_DATA, "internal")
        self.register("hidden", known("quagga", iv_before=lambda *_: "7391.0", iv_after=lambda *_: "8002.5"), SEALED_DATA, "sealed")
        history = gate.setup(self.state)
        everything = {"desks": ["macro"], "purposes": ["research"], "data_classes": ["internal", "sealed", "synthetic"],
                      "actions": sorted(OPEN | {"boundary:run_archived_code"}),
                      "resources": [WORKSPACE, OPEN_DATA, SEALED_DATA, "collection:jarvis-examples"],
                      "destinations": ["chat:desk", "file:reports"], "tier": "T2"}
        rules = {name: value for name, value in everything.items() if name != "data_classes"}
        self.policy = json.loads(json.dumps({
            "schema": "jarvis-policy/1", "version": 1, "issuer": ISSUER, "not_before": stamp(-2), "expires": stamp(24),
            "history_id": history, "approved_tier": "T2",
            "users": [{"principal": who, **everything} for who in (ANA, BEN)],
            "services": [{"service": "jarvis", **everything}],
            # A collection listed under a class can be used only by a request that names this class.
            "data": [{"data_class": name, **rules, "resources": [WORKSPACE, *own]} for name, own in (
                ("internal", [OPEN_DATA, SEALED_DATA, "collection:jarvis-examples"]), ("sealed", [SEALED_DATA]),
                ("synthetic", ["collection:jarvis-examples"]))],
            "grants": [{**everything, "grant_id": "g-" + who[:3], "principal": who, "service": "jarvis", "desk": "macro",
                        "purpose": "research", "data_classes": ["internal", "synthetic"], "actions": sorted(OPEN),
                        "resources": [WORKSPACE, OPEN_DATA, "collection:jarvis-examples"], "not_before": stamp(-1),
                        "expires": stamp(8), "policy_version": 1, "issuer": ISSUER} for who in (ANA, BEN)],
            "authorisations": ROLES,
            "signers": [{"principal": who, "roles": list(ROLES.values()), "keys": [_keys()[who][1]]} for who in (LEA, ANA)]}))
        for grant in self.policy["grants"]:
            del grant["desks"], grant["purposes"]
        self.install()
        self.host = {**self.local, authority.POLICY_ENV: str(self.policy_path), authority.SIGNERS_ENV: str(self.root / "trusted"),
                     "JARVIS_PRINCIPAL": ANA, "JARVIS_SERVICE": "jarvis", "JARVIS_DESK": "macro", "JARVIS_PURPOSE": "research",
                     "JARVIS_WORKSPACE": "macro", "JARVIS_WORKSPACE_DATA_CLASS": "internal", "JARVIS_DESTINATION": "chat:desk",
                     "JARVIS_DECISIONS_DIR": str(self.root / "decisions"), "JARVIS_EXPORT_DIR": str(self.reports),
                     "JARVIS_EXPORT_DESTINATION": "file:reports"}
        os.environ.update(self.host)

    # ---------------------------------------------------------------- the host's side

    def register(self, name, rows, collection=None, data_class=None, **changes):
        content = csv_bytes(rows)
        (self.root / "data" / (name + ".csv")).write_bytes(content)
        entry = {"kind": "observations", "path": name + ".csv", "source": "Made-up panel", "version": "1",
                 "sha256": sha256(content).hexdigest(), "evidence": "synthetic", "asset_class": "listed-options", **changes}
        if collection:
            entry.update(collection=collection.removeprefix("collection:"), data_class=data_class)
        self.entries[name] = entry
        self.registry.write_text(json.dumps(self.entries), encoding="utf-8")

    def install(self, key=ISSUER):
        content = json.dumps(self.policy).encode()
        self.policy_path.write_bytes(content)
        Path(str(self.policy_path) + ".sig").write_bytes(sign(content, key, authority.POLICY_NAMESPACE))

    def grant(self, who=ANA):
        return next(item for item in self.policy["grants"] if item["principal"] == who)

    def revoke(self, *actions, who=ANA):
        """Take actions, or the whole grant, away from one person and sign the policy again."""
        grant = self.grant(who)
        if actions:
            grant["actions"] = [name for name in grant["actions"] if name not in actions]
        else:
            self.policy["grants"].remove(grant)
        self.install()

    def allow_sealed(self, who=ANA):
        self.grant(who)["data_classes"].append("sealed")
        self.grant(who)["resources"].append(SEALED_DATA)
        self.install()

    def decide(self, subject, *, who=LEA, stated=None, **changes):
        """Save a signed decision under the name Jarvis looks for. Returns its path."""
        authorisation, kind, sha = subject
        value = {"schema": "jarvis-decision/1", "id": uuid.uuid4().hex, "principal": who, "role": ROLES[authorisation],
                 "action": authorisation, "subject_kind": kind, "subject_sha256": stated or sha,
                 "scope": {"desk": "macro", "purpose": "research", "data_classes": ["internal", "sealed", "synthetic"],
                           "resources": [WORKSPACE, OPEN_DATA, SEALED_DATA, "collection:jarvis-examples"],
                           "destinations": ["file:reports"]},
                 "decision": "approve", "issued": stamp(-0.01), "expires": stamp(4), "reason": "Checked.", **changes}
        content = json.dumps(value).encode()
        path = self.root / "decisions" / f"{authorisation}-{sha}-{value['id']}.json"
        path.write_bytes(content)
        Path(str(path) + ".sig").write_bytes(sign(content, who, authority.NAMESPACES[authorisation]))
        return path

    def as_user(self, who):
        return patch.dict(os.environ, {"JARVIS_PRINCIPAL": who})

    @contextmanager
    def without_policy(self):
        """The folder as a program without the policy sees it once the person removed the mark. tests/test_policy_mark.py is about the mark."""
        (self.state / gate.MARK).unlink(missing_ok=True)
        with patch.dict(os.environ, self.local, clear=True):
            yield

    # ---------------------------------------------------------------- the user's side

    def cli(self, *arguments):
        """(exit code, everything printed) of one command, in this process. A function is called the way a tool calls it."""
        if callable(arguments[0]):
            try:
                return 0, json.dumps(self.inside(arguments[0], "cli:freeze-training"))
            except (OSError, ValueError) as refused:
                return 1, str(refused)
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = run.main(["--state", str(self.state), "--trace", "off", "--topic", "index-options", *map(str, arguments)])
        return code, out.getvalue()

    def ok(self, *arguments):
        code, text = self.cli(*arguments)
        self.assertEqual(code, 0, text)
        return json.loads(text) if text.lstrip().startswith(("{", "[")) else text

    def no(self, code, *arguments):
        """The refusal of one command, which must give this reason and nothing of the sealed data."""
        status, text = self.cli(*arguments)
        self.assertNotEqual(status, 0, text)
        self.assertIn(f"Reason code: {code}.", text)
        self.clean(text)
        return text

    def clean(self, text):
        text = re.sub(r"[0-9a-f]{32,}", "", text)  # A digest can hold any four digits by chance.
        for word in SECRETS:
            self.assertNotIn(word, text.casefold())

    @staticmethod
    def wanted(text):
        """What a refusal says a person must sign."""
        return re.search(r"action (\w+), subject_kind (\w+), subject_sha256 ([0-9a-f]{64})", text).groups()

    def signed(self, *arguments, **decision):
        """Run a command that needs signatures: read what is missing, have it signed, and try again."""
        for _ in range(3):
            code, text = self.cli(*arguments)
            if "Reason code: authorisation_required." not in text:
                break
            self.decide(self.wanted(text), **decision)
        self.assertEqual(code, 0, text)
        return json.loads(text) if text.lstrip().startswith("{") else text

    def draft(self, idea="first", earlier=0, **settings):
        """``earlier`` is the number of designs on record in the same family, which an honest plan states."""
        request = json.loads((ROOT / "examples/index-request.json").read_text(encoding="utf-8"))
        request.update(hypothesis=f"The {idea} idea predicts a change.", question=f"What does the {idea} idea show?",
                       validation_criteria={"min_sample_size": 1, "mean_excess_above": "0.1"}, round_trip_cost="0.10")
        path, request = self.root / f"request-{idea}.json", specified(request, CUTOFF)
        request["evidence_plan"]["attempts_elsewhere"]["count"] = earlier
        path.write_text(json.dumps({**request, **settings}), encoding="utf-8")
        return self.ok("framing", path, "--operation-id", "draft-" + idea)

    def order(self, idea="first", earlier=0):
        draft = self.draft(idea, earlier)
        approved = self.ok("approve", draft["run_id"], "--hash", draft["output"]["brief_sha256"], "--reviewer", "Typed Name")
        approve_earlier(self.state, approved)
        return self.ok("order", "--approval", approved["run_id"])["run_id"]

    def split(self, name="fomc"):
        return self.ok("split-dataset", name, "--training-through", CUTOFF)

    @staticmethod
    def study(order, name="fomc", partition="training"):
        return "study", order, "--dataset-id", name, "--partition", partition

    def opening(self, training):
        """The second decision about a training run: a function for ``signed``, ``ok`` and ``no``. What has to be there before it is done here."""
        options = self.inside(lambda: ready(self.state, training["run_id"]), "cli:freeze-training")
        return lambda: engine.operate(self.state, "freeze-training", session=gate.current(), run=training["run_id"], **options)

    def trained(self, idea="first", name="fomc"):
        order = self.order(idea)
        self.split(name)
        return order, self.signed(*self.study(order, name))

    def inside(self, call, action="mcp:jarvis_recall"):
        """Call product code the way a tool does."""
        return gate.run(self.state, action, call)

    @staticmethod
    def note(text):
        """The lines of an answer that say it may be incomplete, exactly as printed. The text of a tool has no lines, so its fields are taken."""
        return [line for line in text.replace(',"', '\n"').splitlines() if "Other records may exist" in line]

    def findings(self):
        return self.inside(lambda: outcomes.findings(self.state))

    def runs(self, **options):
        """Study runs as the journal has them, read without Jarvis."""
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect((self.state / "journal.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute("SELECT id, status, input, output FROM runs WHERE action='study' ORDER BY rowid").fetchall()

    def looks(self):
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.root / "register/shared.sqlite3")) as db:
            return db.execute("SELECT count(*) FROM looks").fetchone()[0]
