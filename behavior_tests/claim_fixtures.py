"""Shared synthetic fixtures for the claim-receipt behaviour tests (test_claim_*.py).

Everything here is invented: tickers, prices, dates and text. Fixture files are copied
into a temporary work folder so tests can edit them without touching the checkout.
"""
from hashlib import sha256
import html
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from kit import exploration, receipts, recompute, source_approvals
from kit.store import Journal


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "receipts"
DATASET = "desk-contracts"
TRAINING_THROUGH = "2031-03-06"
COUNT_DEFINITION = "Number of distinct contract ids in the input."
DTE_DEFINITION = ("For each distinct contract, calendar days from its last trade date in the input to its "
                  "expiry date, not counting the trade date; the claim is the mean over contracts.")
PRIMARY_VALUES = {"contract_count": 4, "mean_dte": 25.5}
NOTICE_EXCERPT = "lists weekly contracts on ZEPH and QUOR"
TICK_EXCERPT = "The minimum price increment for ZEPH and QUOR weekly contracts is 0.05 from the 2031 listing cycle."
LIMITS_EXCERPT = "Position limits are 10.055 thousand contracts per account, unchanged since 2012."


def reasons(findings):
    return {item["reason"] for item in findings}


def reader(markdown):
    """A built page as a reader sees it: Jarvis's bold and italic marks and escapes gone."""
    return html.unescape(markdown.replace("**", "").replace("\\-", "-").replace("\\~", "~"))


def receipt_line(markdown, claim_id):
    """The one Receipts line Jarvis printed for ``claim_id`` on a built page."""
    head = "- **&lsqb;" + claim_id.replace("_", "&lowbar;") + "&rsqb;**"
    line, = [item for item in markdown.splitlines() if item.startswith(head)]
    return line


def body(markdown):
    """A built page without its banner and its Receipts section."""
    return markdown.split("\n## *Receipts*", 1)[0].split("\n\n", 1)[1]


def subjects(findings, reason):
    return {item["subject"] for item in findings if item["reason"] == reason}


class ClaimTestCase(unittest.TestCase):
    """Temporary state and work folders plus helpers that build the clean fixture."""

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name) / "state"
        self.work = Path(temp.name) / "work"
        self.state.mkdir()
        self.work.mkdir()

    def copy(self, name, as_name=None):
        target = self.work / (as_name or name)
        shutil.copyfile(FIXTURES / name, target)
        return target

    def approve_source(self, path, locator, expect_flags=()):
        """Propose a saved source and approve it as the researcher would, answering every warning.

        ``expect_flags`` lists the warning checks the proposal must raise, exactly: a genuine
        saved outside source raises none.
        """
        proposal = source_approvals.propose(self.state, path=path, locator=locator, proposed_by="agent")
        self.assertEqual(sorted(flag["check"] for flag in proposal["flags"]), sorted(expect_flags), proposal["flags"])
        return source_approvals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                                        reviewer="Ada Reviewer",
                                        acknowledged_flags={flag["flag_id"]: "Compared with the original."
                                                            for flag in proposal["flags"]})

    def operator_catalog(self, dataset_id=DATASET, fixture="contracts_clean.csv"):
        """A catalog entry in the exact ``datasets.registry`` shape, as an operator would register it."""
        path = self.copy(fixture, dataset_id + ".csv")
        return {dataset_id: {"kind": "observations", "path": path, "source": "Synthetic operator fixture",
                             "version": "1", "sha256": sha256(path.read_bytes()).hexdigest(),
                             "evidence": "operator_registered"}}

    def ready_dataset(self, dataset_id=DATASET, fixture="contracts_clean.csv"):
        self.catalog = self.operator_catalog(dataset_id, fixture)
        self.split = exploration.split(self.state, dataset_id, training_through=TRAINING_THROUGH,
                                       catalog=self.catalog)
        return self.catalog

    def training_read(self, dataset_id=DATASET):
        return exploration.read_partition(self.state, dataset_id, "training", purpose="desk note",
                                          catalog=self.catalog)

    def record_dte(self, claim_id, script="dte_primary.py", read=None, decimals=None):
        if not hasattr(self, "catalog"):
            self.ready_dataset()
        read = read or self.training_read()
        script_path = self.work / script
        if not script_path.exists():
            self.copy(script)
        definition = COUNT_DEFINITION if claim_id == "contract_count" else DTE_DEFINITION
        return receipts.record_computed(self.state, claim_id, script=script_path,
                                        inputs={"contracts": {"read_id": read["read_id"]}},
                                        definition=definition, decimals=decimals)

    def record_page_claims(self, primary="dte_primary.py"):
        """Record every claim the clean page uses, without regenerating or recomputing."""
        self.ready_dataset()
        read = self.training_read()
        self.record_dte("contract_count", primary, read)
        self.record_dte("mean_dte", primary, read, decimals=1)
        self.notice = self.copy("listing_notice.txt")
        self.approve_source(self.notice, "fixture://zephyr-quorum/circular")
        receipts.record_sourced(self.state, "split_rule", locator="jarvis:split/" + DATASET,
                                excerpt='"kind":"chronological"')
        receipts.record_sourced(self.state, "listing_notice", locator="fixture://zephyr-quorum/circular",
                                capture=self.notice, excerpt=NOTICE_EXCERPT)
        self.tick_notice = self.copy("tick_notice.txt")
        self.approve_source(self.tick_notice, "fixture://zephyr-quorum/parameters")
        receipts.record_sourced(self.state, "tick_notice", locator="fixture://zephyr-quorum/parameters",
                                capture=self.tick_notice, excerpt=TICK_EXCERPT)
        receipts.record_judgment(self.state, "outlook", rationale="Short tenors usually roll weekly.",
                                 depends_on=["mean_dte"])

    def confirm(self, claim_ids=("contract_count", "mean_dte"), verifier="dte_verifier.py"):
        """Regenerate each computed claim, then submit the independent verifier blind."""
        for claim_id in claim_ids:
            self.assertTrue(receipts.regenerate(self.state, claim_id)["identical"])
        issued = recompute.packet(self.state, list(claim_ids))
        script = self.copy(verifier)
        return {claim_id: recompute.submit(self.state, issued["packet_id"], claim_id, script,
                                           submitted_by="Second analyst")
                for claim_id in claim_ids}

    def clean_page(self):
        return (FIXTURES / "page_clean.md").read_text(encoding="utf-8")

    def execute(self, sql, params=()):
        db = Journal(self.state)
        try:
            with db.db:
                db.db.execute(sql, params)
        finally:
            db.db.close()
