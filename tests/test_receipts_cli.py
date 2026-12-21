"""Black-box checks of the claim-receipt commands in run.py, driven as a subprocess.

Each test uses a temporary state folder and a copy of the synthetic fixtures in
behavior_tests/fixtures/receipts. With JARVIS_RECEIPTS unset every new command refuses.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "behavior_tests" / "fixtures" / "receipts"
DATASET = "desk-contracts"
COUNT_DEFINITION = "Number of distinct contract ids in the input."
DTE_DEFINITION = ("For each distinct contract, calendar days from its last trade date in the input to its "
                  "expiry date, not counting the trade date; the claim is the mean over contracts.")
TICK_EXCERPT = "The minimum price increment for ZEPH and QUOR weekly contracts is 0.05 from the 2031 listing cycle."

NEW_COMMANDS = (
    ["propose-dataset", "d", "--kind", "observations", "--source", "s", "--version", "1", "--path", "x.csv"],
    ["show-proposal", "p"],
    ["approve-proposal", "p", "--hash", "h", "--reviewer", "r"],
    ["read-partition", "d", "training", "--purpose", "p"],
    ["freeze-exploration", "d", "--choices", "{}", "--frozen-by", "r"],
    ["record-computed", "c", "--script", "s.py", "--input", "a=b", "--definition", "d"],
    ["propose-source", "x.txt", "--locator", "l"],
    ["show-source-proposal", "p"],
    ["approve-source", "p", "--hash", "h", "--reviewer", "r"],
    ["record-sourced", "c", "--locator", "l", "--excerpt", "e"],
    ["record-judgment", "c", "--rationale", "r"],
    ["list-claims"],
    ["regenerate-claim", "c"],
    ["recompute-packet", "c"],
    ["submit-verifier", "p", "c", "s.py", "--submitted-by", "r"],
    ["recompute-status", "c"],
    ["check-document", "d.md"],
    ["build-document", "d.md", "-o", "out.md"],
)


class ReceiptCliTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name) / "state"
        self.work = Path(temp.name) / "work"
        self.work.mkdir()
        for item in FIXTURES.iterdir():
            shutil.copyfile(item, self.work / item.name)

    def run_cli(self, *args, on=True):
        env = {key: value for key, value in os.environ.items() if key != "JARVIS_RECEIPTS"}
        if on:
            env["JARVIS_RECEIPTS"] = "1"
        return subprocess.run([sys.executable, "-B", str(ROOT / "run.py"), "--state", str(self.state), *map(str, args)],
                              cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)

    def ok(self, *args):
        done = self.run_cli(*args)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def refused(self, reason, *args):
        done = self.run_cli(*args)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn("refused: " + reason, done.stderr)
        return done

    def propose(self, fixture, dataset_id, *extra):
        return self.ok("propose-dataset", dataset_id, "--kind", "observations", "--source", "Synthetic fixture",
                       "--version", "1", "--path", self.work / fixture, *extra)

    def approved_split_read(self):
        proposal = self.propose("contracts_clean.csv", DATASET, "--unique-key", "contract_id,date")
        self.assertEqual(proposal["flags"], [])
        shown = self.ok("show-proposal", proposal["proposal_id"])
        self.assertEqual(shown["proposal_sha256"], proposal["proposal_sha256"])
        approval = self.ok("approve-proposal", proposal["proposal_id"], "--hash", proposal["proposal_sha256"],
                           "--reviewer", "Ada Reviewer")
        self.assertEqual(approval["evidence"], "proposal_approved")
        self.assertEqual(self.ok("show-proposal", proposal["proposal_id"])["status"], "approved")
        split = self.ok("split-dataset", DATASET, "--date-column", "date", "--training-through", "2031-03-06")
        self.assertEqual(split["partitions"]["training"]["row_count"], 8)
        rows_file = self.work / "training.csv"
        read = self.ok("read-partition", DATASET, "training", "--purpose", "desk note", "-o", rows_file)
        self.assertEqual(read["row_count"], 8)
        self.assertEqual(len(rows_file.read_text(encoding="utf-8").splitlines()), 9)
        return read["read_id"]

    def approve_source(self, name, locator):
        proposal = self.ok("propose-source", self.work / name, "--locator", locator, "--proposed-by", "agent")
        self.assertEqual(proposal["flags"], [])
        shown = self.ok("show-source-proposal", proposal["proposal_id"])
        self.assertEqual((shown["proposal_sha256"], shown["status"]), (proposal["proposal_sha256"], "proposed"))
        approval = self.ok("approve-source", proposal["proposal_id"], "--hash", proposal["proposal_sha256"],
                           "--reviewer", "Ada Reviewer")
        self.assertEqual(approval["locator"], locator)
        self.assertEqual(self.ok("show-source-proposal", proposal["proposal_id"])["status"], "approved")

    def record_claims(self, read_id, primary="dte_primary.py"):
        script = self.work / primary
        claim = self.ok("record-computed", "contract_count", "--script", script, "--input", "contracts=" + read_id,
                        "--definition", COUNT_DEFINITION)
        self.assertEqual(claim["value"], 4)
        claim = self.ok("record-computed", "mean_dte", "--script", script, "--input", "contracts=" + read_id,
                        "--definition", DTE_DEFINITION, "--decimals", "1")
        self.ok("record-sourced", "split_rule", "--locator", "jarvis:split/" + DATASET,
                "--excerpt", '"kind":"chronological"')
        self.refused("source_not_approved", "record-sourced", "listing_notice", "--locator",
                     "fixture://zephyr-quorum/circular", "--capture", self.work / "listing_notice.txt",
                     "--excerpt", "lists weekly contracts on ZEPH and QUOR")
        self.approve_source("listing_notice.txt", "fixture://zephyr-quorum/circular")
        self.approve_source("tick_notice.txt", "fixture://zephyr-quorum/parameters")
        self.ok("record-sourced", "listing_notice", "--locator", "fixture://zephyr-quorum/circular",
                "--capture", self.work / "listing_notice.txt", "--excerpt", "lists weekly contracts on ZEPH and QUOR")
        self.ok("record-sourced", "tick_notice", "--locator", "fixture://zephyr-quorum/parameters",
                "--capture", self.work / "tick_notice.txt", "--excerpt", TICK_EXCERPT)
        self.ok("record-judgment", "outlook", "--rationale", "Short tenors usually roll weekly.",
                "--depends-on", "mean_dte")
        return claim

    def grades(self):
        return {item["claim_id"]: item["grade"] for item in self.ok("list-claims")["claims"]}

    def test_every_new_command_refuses_with_the_switch_off(self):
        for command in NEW_COMMANDS:
            with self.subTest(command=command[0]):
                done = self.run_cli(*command, on=False)
                self.assertNotEqual(done.returncode, 0)
                self.assertEqual(done.stdout, "")
                self.assertEqual(len(done.stderr.strip().splitlines()), 1)
                self.assertIn("JARVIS_RECEIPTS=1", done.stderr)
        self.assertFalse(self.state.exists())

    def test_the_switch_is_on_only_for_one_or_true(self):
        """A settings toggle sends "true"; anything else, an unfilled placeholder included, is off."""
        def run(value):
            env = {**os.environ, "JARVIS_RECEIPTS": value}
            return subprocess.run([sys.executable, "-B", str(ROOT / "run.py"), "--state", str(self.state),
                                   "list-claims"], cwd=ROOT, env=env, capture_output=True, text=True,
                                  encoding="utf-8", timeout=60)

        for value in ("0", "false", "yes", "on", " ", "${user_config.receipts}"):
            with self.subTest(off=value):
                done = run(value)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("JARVIS_RECEIPTS=1", done.stderr)
        for value in ("1", "true", "TRUE", " true "):
            with self.subTest(on=value):
                done = run(value)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(json.loads(done.stdout), {"claims": []})

    def test_clean_path_builds_a_document_with_the_fixture_values(self):
        read_id = self.approved_split_read()
        self.record_claims(read_id)
        self.assertEqual(self.grades(), {"contract_count": "recorded", "mean_dte": "recorded",
                                         "split_rule": "excerpt_matched", "listing_notice": "excerpt_matched",
                                         "tick_notice": "excerpt_matched", "outlook": "judgment"})
        page = self.work / "page_clean.md"
        # Unconfirmed figures stop the check and the build.
        done = self.run_cli("check-document", page)
        self.assertEqual(done.returncode, 1)
        self.assertIn("grade_below_minimum subject=contract_count line=3", done.stderr)
        output = self.work / "built.md"
        self.run_cli("build-document", page, "-o", output)
        self.assertFalse(output.exists())

        for claim_id in ("contract_count", "mean_dte"):
            self.assertTrue(self.ok("regenerate-claim", claim_id)["identical"])
        packet = self.ok("recompute-packet", "contract_count", "mean_dte")
        # The time the packet was issued can hold the same digits by chance.
        shown = {key: value for key, value in packet.items() if key != "issued_at"}
        self.assertNotIn("25.5", json.dumps(shown))
        for claim_id in ("contract_count", "mean_dte"):
            submitted = self.ok("submit-verifier", packet["packet_id"], claim_id, self.work / "dte_verifier.py",
                                "--submitted-by", "Second analyst")
            self.assertEqual(submitted["outcome"], "agreed")
        self.assertEqual(self.ok("recompute-status", "mean_dte")["state"], "agreed")
        self.assertEqual(self.grades()["contract_count"], "recalculated")
        self.assertEqual(self.grades()["mean_dte"], "recalculated")

        checked = self.ok("check-document", page)
        self.assertEqual((checked["findings"], checked["standing"]["grade"]), ([], "recalculated"))
        built = self.ok("build-document", page, "-o", output)
        self.assertEqual(Path(built["output_file"]), output)
        text = output.read_text(encoding="utf-8")
        self.assertIn("The training partition holds **4** contracts.", text)
        self.assertIn("Their mean time to expiry is **25.5** days.", text)
        self.assertIn("**Judgment:** the short tenor", text)
        self.assertEqual(text.count("## *Receipts*"), 1)
        self.assertIn("- **&lsqb;mean&lowbar;dte&rsqb;** *Calculated value* **25.5**, *grade* recalculated", text)
        self.assertEqual(built["standing"]["grade"], "recalculated")

    def test_unacknowledged_flag_is_refused_at_approval(self):
        proposal = self.propose("prices_reused_id.csv", "desk-prices")
        self.assertTrue(proposal["flags"])
        args = ("approve-proposal", proposal["proposal_id"], "--hash", proposal["proposal_sha256"],
                "--reviewer", "Ada Reviewer")
        self.refused("unacknowledged_flag", *args)
        self.refused("hash_mismatch", "approve-proposal", proposal["proposal_id"], "--hash", "0" * 64,
                     "--reviewer", "Ada Reviewer")
        acks = []
        for flag in proposal["flags"]:
            acks += ["--ack", flag["flag_id"] + "=Checked against the vendor file; the shared rows are a re-list."]
        approval = self.ok(*args, *acks)
        self.assertEqual(sorted(approval["acknowledged_flags"]), sorted(f["flag_id"] for f in proposal["flags"]))

    def test_violated_declared_check_blocks_approval(self):
        proposal = self.propose("contracts_duplicate_key.csv", "desk-dupes", "--unique-key", "contract_id,date")
        self.refused("declared_check_violated", "approve-proposal", proposal["proposal_id"],
                     "--hash", proposal["proposal_sha256"], "--reviewer", "Ada Reviewer")

    def test_holdout_is_refused_until_the_choices_are_frozen(self):
        self.approved_split_read()
        self.refused("holdout_not_frozen", "read-partition", DATASET, "holdout", "--purpose", "final check")
        frozen = self.ok("freeze-exploration", DATASET, "--choices", '{"claims": ["mean_dte"]}',
                         "--frozen-by", "Ada Reviewer")
        self.assertEqual(frozen["choices"], {"claims": ["mean_dte"]})
        self.assertEqual(self.ok("read-partition", DATASET, "holdout", "--purpose", "final check")["row_count"], 8)

    def test_offbyone_script_disagreement_blocks_the_build(self):
        read_id = self.approved_split_read()
        self.record_claims(read_id, primary="dte_offbyone.py")
        for claim_id in ("contract_count", "mean_dte"):
            self.ok("regenerate-claim", claim_id)
        packet = self.ok("recompute-packet", "contract_count", "mean_dte")
        self.ok("submit-verifier", packet["packet_id"], "contract_count", self.work / "dte_verifier.py",
                "--submitted-by", "Second analyst")
        submitted = self.ok("submit-verifier", packet["packet_id"], "mean_dte", self.work / "dte_verifier.py",
                            "--submitted-by", "Second analyst")
        self.assertEqual(submitted["outcome"], "disagreed")
        self.assertEqual(self.grades()["mean_dte"], "disputed")
        output = self.work / "built.md"
        for require in ("recalculated", "recorded"):
            done = self.run_cli("build-document", self.work / "page_clean.md", "-o", output, "--require", require)
            self.assertEqual(done.returncode, 1)
            self.assertIn("refused: build_refused", done.stderr)
            self.assertIn("recompute_disagreed subject=mean_dte", done.stderr)
        self.assertFalse(output.exists())

    def test_verifier_reusing_the_primary_script_is_refused(self):
        read_id = self.approved_split_read()
        self.record_claims(read_id)
        packet = self.ok("recompute-packet", "mean_dte")
        self.refused("primary_script_reused", "submit-verifier", packet["packet_id"], "mean_dte",
                     self.work / "dte_primary.py", "--submitted-by", "Second analyst")

    def test_hand_typed_number_and_unreceipted_sentence_are_refused(self):
        read_id = self.approved_split_read()
        self.record_claims(read_id)
        for claim_id in ("contract_count", "mean_dte"):
            self.ok("regenerate-claim", claim_id)
        packet = self.ok("recompute-packet", "contract_count", "mean_dte")
        for claim_id in ("contract_count", "mean_dte"):
            self.ok("submit-verifier", packet["packet_id"], claim_id, self.work / "dte_verifier.py",
                    "--submitted-by", "Second analyst")
        clean = (self.work / "page_clean.md").read_text(encoding="utf-8")
        page = self.work / "typed.md"
        page.write_text(clean + "The book carries 12 open contracts. [[listing_notice]]\n"
                        "Volume will grow.\n", encoding="utf-8")
        done = self.run_cli("build-document", page, "-o", self.work / "built.md")
        self.assertEqual(done.returncode, 1)
        self.assertIn("refused: build_refused", done.stderr)
        self.assertIn("hand_typed_number subject=None line=9", done.stderr)
        self.assertIn("unreceipted_statement subject=None line=10", done.stderr)
        self.assertFalse((self.work / "built.md").exists())

    def test_a_source_with_warnings_needs_an_answer_to_each(self):
        export = self.work / "page_data.js"
        export.write_text('window.PAGE_DATA = {"share_above":80.3};\n', encoding="utf-8")
        proposal = self.ok("propose-source", export, "--locator", "file:reports/page_data.js")
        self.assertEqual({flag["check"] for flag in proposal["flags"]}, {"looks_like_code", "locator_is_local"})
        self.refused("unacknowledged_flag", "approve-source", proposal["proposal_id"], "--hash",
                     proposal["proposal_sha256"], "--reviewer", "Ada Reviewer")
        acks = [arg for flag in proposal["flags"] for arg in ("--ack", flag["flag_id"] + "=Checked by hand.")]
        approval = self.ok("approve-source", proposal["proposal_id"], "--hash", proposal["proposal_sha256"],
                           "--reviewer", "Ada Reviewer", *acks)
        self.assertEqual(set(approval["acknowledged_flags"]), {flag["flag_id"] for flag in proposal["flags"]})
        self.refused("unsupported_locator", "propose-source", self.work / "listing_notice.txt",
                     "--locator", "jarvis:split/" + DATASET)

    def test_citation_with_no_capture_is_refused(self):
        self.refused("capture_missing", "record-sourced", "orphan", "--locator", "fixture://nowhere",
                     "--excerpt", "anything")
        self.refused("capture_missing", "record-sourced", "orphan", "--locator", "fixture://nowhere",
                     "--excerpt", "anything", "--capture", self.work / "missing.txt")
        self.refused("excerpt_not_in_capture", "record-sourced", "orphan", "--locator", "fixture://nowhere",
                     "--excerpt", "text that is not there", "--capture", self.work / "listing_notice.txt")
        page = self.work / "cited.md"
        page.write_text("The exchange lists weekly contracts. [[orphan]]\n", encoding="utf-8")
        done = self.run_cli("check-document", page)
        self.assertEqual(done.returncode, 1)
        self.assertIn("unknown_claim subject=orphan line=1", done.stderr)


if __name__ == "__main__":
    unittest.main()
