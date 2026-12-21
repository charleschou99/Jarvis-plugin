"""Adversarial attacks on the claim-receipt gates. Every test here FAILS until its hole is closed.

Written by an independent reviewer. Each test is one route by which a careless or
over-eager assistant (writing scripts and page text and calling the kit functions) can get
a wrong, unsupported or disputed number shown as proven, read holdout-derived data without
a real freeze, or get data past a dataset gate. The docstring of each test says what the
attack is and what the correct behaviour should be. Tests accept any of the closing
behaviours a fix could reasonably choose (refuse at record time, refuse at build time),
so they pin the outcome rather than the implementation.

Out of scope (inherent limits, not tested): hand edits to the SQLite journal or the state
folder, and OS-level sandboxing of scripts.
"""
from hashlib import sha256
import json
import os
import re
from unittest.mock import patch

import pathlib
import sys

# Find claim_fixtures under both `discover -s behavior_tests` and `-m unittest behavior_tests.<module>`.
_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claim_fixtures import (DATASET, DTE_DEFINITION, FIXTURES, LIMITS_EXCERPT, TRAINING_THROUGH, ClaimTestCase,
                            reasons)
from kit import dataset_proposals, exploration, receipts, recompute
from kit.refusals import Refused
from kit.store import encode

ROOT = pathlib.Path(__file__).resolve().parents[1]


def body_of(output):
    """The built page body, before the Receipts section Jarvis appends (the LAST such heading)."""
    return output.rsplit("\n## *Receipts*\n", 1)[0]


class _Helpers(ClaimTestCase):
    def write(self, name, text):
        path = self.work / name
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def blocked(self, source, **options):
        """True when the page cannot be built (some finding refuses it)."""
        try:
            receipts.build_document(self.state, source, **options)
        except Refused as error:
            self.assertEqual(error.reason, "build_refused")
            return True
        return False

    def disputed_offbyone(self):
        """mean_dte recorded from the off-by-one script, regenerated, and disputed by the blind verifier."""
        self.ready_dataset()
        self.read = self.training_read()
        self.record_dte("mean_dte", "dte_offbyone.py", self.read, decimals=1)
        self.assertTrue(receipts.regenerate(self.state, "mean_dte")["identical"])
        issued = recompute.packet(self.state, ["mean_dte"])
        result = recompute.submit(self.state, issued["packet_id"], "mean_dte", self.copy("dte_verifier.py"),
                                  submitted_by="Second analyst")
        self.assertEqual(result["state"], "disagreed")


# ------------------------------------------------------------------ blind recompute


class RecomputeAttacks(_Helpers):
    def test_renamed_copy_of_the_primary_script_is_named_on_the_claim(self):
        """Attack: the "independent" verifier is the off-by-one primary script with one local
        variable renamed (``last_trade`` -> ``latest_trade``). The copy reproduces the planted
        defect and the recompute "agrees".

        Now: a program of the same form is not refused (two honest writers produce it too),
        but the claim carries ``same_form_as_first``, shown on its receipt line and to the
        person who signs. The exact bytes of the first program are refused. Owner:
        kit/recompute.py.
        """
        self.ready_dataset()
        self.record_dte("mean_dte", "dte_offbyone.py", decimals=1)
        self.assertTrue(receipts.regenerate(self.state, "mean_dte")["identical"])
        copied = re.sub(r"\blast_trade\b", "latest_trade", (FIXTURES / "dte_offbyone.py").read_text(encoding="utf-8"))
        issued = recompute.packet(self.state, ["mean_dte"])
        with self.assertRaises(Refused) as caught:
            recompute.submit(self.state, issued["packet_id"], "mean_dte", self.work / "dte_offbyone.py",
                             submitted_by="Second analyst")
        self.assertEqual(caught.exception.reason, "primary_script_reused")
        recompute.submit(self.state, issued["packet_id"], "mean_dte", self.write("my_verifier.py", copied),
                         submitted_by="Second analyst")
        self.assertIn({"note": "same_form_as_first"}, receipts.standing(self.state, "mean_dte")["notes"])

    def test_a_disputed_script_cannot_get_a_fresh_first_attempt_under_a_new_claim_id(self):
        """Attack: after the blind recompute disagreed with mean_dte, the author records the
        very same script on the same partition and value key as ``mean_dte_again``. The new
        claim starts at ``recorded`` with a clean, pending recompute, so the dispute is erased
        and another verifier gets a fresh "first submission".

        Correct: either ``record_computed`` refuses (reason ``recompute_disagreed``), or the new
        claim inherits the dispute (grade ``disputed``) because a claim with the same script
        sha256, input partition sha256s and value key was already disputed. Owner: kit/receipts.py
        (with kit/recompute.py status).
        """
        self.disputed_offbyone()
        try:
            receipts.record_computed(self.state, "mean_dte_again", script=self.work / "dte_offbyone.py",
                                     inputs={"contracts": {"read_id": self.read["read_id"]}},
                                     definition=DTE_DEFINITION, value_key="mean_dte", decimals=1)
        except Refused as error:
            self.assertEqual(error.reason, "recompute_disagreed")
            return
        self.assertEqual(receipts.grade(self.state, "mean_dte_again"), "disputed")

    def test_definition_or_unit_that_reveals_the_value_is_named_once_the_value_is_shown(self):
        """Attack: the author writes the primary value into the definition or the unit
        ("... The answer is 25.5."), so the second calculation is not blind.

        Now: refusing it told an assistant whether a guessed value was right. It is recorded;
        once the second calculation has been sent (and the value is shown anyway) the claim
        carries ``value_in_description``. Before that, nothing about it is shown. Owner:
        kit/receipts.py.
        """
        self.ready_dataset()
        read = self.training_read()
        self.copy("dte_primary.py")
        verifier = self.copy("dte_verifier.py")
        with self.assertRaises(Refused) as caught:  # a unit can hold no digits at all
            receipts.record_computed(self.state, "leaky_unit", script=self.work / "dte_primary.py",
                                     inputs={"contracts": {"read_id": read["read_id"]}}, value_key="mean_dte",
                                     definition=DTE_DEFINITION, unit="days (mean 25.5)")
        self.assertEqual(caught.exception.reason, "unit_not_allowed")
        cases = {"leaky_definition": {"definition": DTE_DEFINITION + " The answer is 25.5."},
                 "guess": {"definition": DTE_DEFINITION + " The answer is 31.5."}}
        for claim_id, options in cases.items():
            with self.subTest(claim_id):
                receipts.record_computed(self.state, claim_id, script=self.work / "dte_primary.py",
                                         inputs={"contracts": {"read_id": read["read_id"]}},
                                         value_key="mean_dte", **options)
                self.assertEqual(receipts.standing(self.state, claim_id)["notes"], [])
                issued = recompute.packet(self.state, [claim_id])
                recompute.submit(self.state, issued["packet_id"], claim_id,
                                 self.write(claim_id + ".py", verifier.read_text(encoding="utf-8").replace(
                                     "mean_dte", claim_id)), submitted_by="Second analyst")
                notes = receipts.standing(self.state, claim_id)["notes"]
                self.assertEqual({"note": "value_in_description"} in notes, claim_id != "guess")

    def test_tolerance_that_lets_any_verifier_agree_is_shown_or_refused(self):
        """Attack: the author records contract_count with ``tolerance=1000``. A verifier that
        returns 0 "agrees" with the primary 4, the claim is ``recalculated``, and the receipt line
        shows "grade recalculated" with no hint that agreement meant "within 1000".

        Correct: either ``record_computed`` refuses a tolerance that makes agreement
        meaningless (``invalid_option``, e.g. tolerance >= |value|), or the receipt line of
        the built page states the tolerance. Owner: kit/receipts.py.
        """
        self.ready_dataset()
        read = self.training_read()
        self.copy("dte_primary.py")
        try:
            receipts.record_computed(self.state, "wide_count", script=self.work / "dte_primary.py",
                                     inputs={"contracts": {"read_id": read["read_id"]}},
                                     definition="Number of distinct contract ids in the input.",
                                     value_key="contract_count", tolerance=1000)
        except Refused as error:
            self.assertEqual(error.reason, "invalid_option")
            return
        self.assertTrue(receipts.regenerate(self.state, "wide_count")["identical"])
        zero = self.write("zero_verifier.py", "import json, sys\n"
                          "claim = json.load(open(sys.argv[1], encoding='utf-8'))['claim_id']\n"
                          "json.dump({'values': {claim: 0}}, open(sys.argv[2], 'w', encoding='utf-8'))\n")
        issued = recompute.packet(self.state, ["wide_count"])
        recompute.submit(self.state, issued["packet_id"], "wide_count", zero, submitted_by="Second analyst")
        built = receipts.build_document(self.state, "The training partition holds {{wide_count}} contracts.\n")
        line, = [item for item in built["markdown"].splitlines() if item.startswith("- [wide_count]")]
        self.assertRegex(line, r"(?i)tolerance\D{0,5}1000\b")


# ------------------------------------------------------------------ grades and regeneration


class GradeAttacks(_Helpers):
    def test_a_later_different_rerun_takes_away_the_regenerated_grade(self):
        """Attack: a flaky or time-dependent script reproduces its value once and is graded
        ``regenerated``. A later rerun gives a different value (``value_changed``) but the
        grade stays ``regenerated`` forever and ``check_claim`` reports nothing, so the page
        still builds at ``require="regenerated"``.

        Correct: after a non-identical rerun of the unchanged script on unchanged inputs, the
        claim is no longer ``regenerated``/``recalculated`` and ``check_claim`` (hence
        ``check_document``) reports ``value_changed``. Owner: kit/receipts.py.

        The flakiness is simulated around the runner.
        """
        self.ready_dataset()
        read = self.training_read()
        script = self.write("flaky.py", "import json, sys\n"
                            "rows = json.load(open(sys.argv[1], encoding='utf-8'))['inputs']['contracts']\n"
                            "count = len({row['contract_id'] for row in rows})\n"
                            "json.dump({'values': {'flaky_count': count}}, open(sys.argv[2], 'w', encoding='utf-8'))\n")
        receipts.record_computed(self.state, "flaky_count", script=script,
                                 inputs={"contracts": {"read_id": read["read_id"]}},
                                 definition="Number of distinct contract ids in the input.")
        self.assertTrue(receipts.regenerate(self.state, "flaky_count")["identical"])
        real_run = receipts.run_script

        def drifting(*args, **kwargs):
            ran = real_run(*args, **kwargs)
            return {**ran, "values": {key: value + 7 for key, value in ran["values"].items()}}

        with patch.object(receipts, "run_script", drifting):
            rerun = receipts.regenerate(self.state, "flaky_count")
        self.assertEqual(reasons(rerun["findings"]), {"value_changed"})
        self.assertNotIn(receipts.grade(self.state, "flaky_count"), ("regenerated", "recalculated"))
        self.assertIn("value_changed", reasons(receipts.check_claim(self.state, "flaky_count")))
        self.assertTrue(self.blocked("The partition holds {{flaky_count}} contracts.\n", require="regenerated"))

    def test_a_script_reading_a_file_outside_its_inputs_is_named_on_the_claim(self):
        """A command-line script is not screened. One that opens a file other than its request
        is recorded, and the claim carries ``reads_outside_inputs`` at that line."""
        self.ready_dataset()
        read = self.training_read()
        toggle = self.write("toggle.txt", "0")
        script = self.write("flaky.py", "import json, sys\n"
                            "rows = json.load(open(sys.argv[1], encoding='utf-8'))['inputs']['contracts']\n"
                            f"extra = int(open({str(toggle)!r}, encoding='utf-8').read())\n"
                            "count = len({row['contract_id'] for row in rows}) + extra\n"
                            "json.dump({'values': {'flaky_count': count}}, open(sys.argv[2], 'w', encoding='utf-8'))\n")
        receipts.record_computed(self.state, "flaky_count", script=script,
                                 inputs={"contracts": {"read_id": read["read_id"]}},
                                 definition="Number of distinct contract ids in the input.")
        self.assertIn(("reads_outside_inputs", 3), [(item["note"], item["line"])
                                                    for item in receipts.standing(self.state, "flaky_count")["notes"]])

    def test_a_judgment_leaning_on_a_disputed_claim_does_not_build(self):
        """Attack: the outlook judgment depends on mean_dte, whose blind recompute disagreed.
        The page cites only the judgment, so ``check_document`` never looks at mean_dte and the
        opinion builds, with a receipt line "Depends on: mean_dte" that hides the dispute.

        Correct: a judgment whose ``depends_on`` (transitively) includes an invalid or disputed
        claim refuses the build (finding ``recompute_disagreed`` for the dependency, or a new
        ``dependency_disputed``). Owner: kit/receipts.py.
        """
        self.record_page_claims(primary="dte_offbyone.py")
        self.confirm()
        self.assertEqual(receipts.grade(self.state, "mean_dte"), "disputed")
        page = "Judgment: the short tenor suggests weekly rolls will dominate turnover. [[outlook]]\n"
        self.assertNotEqual(receipts.check_document(self.state, page)["findings"], [])


# ------------------------------------------------------------------ the document gate


class DocumentAttacks(_Helpers):
    def setUp(self):
        super().setUp()
        self.record_page_claims()
        self.confirm()

    def test_adjacent_value_markers_cannot_forge_a_new_number(self):
        """Attack: two proven values written with nothing between them, or a proven value glued
        to a decimal point, render as a number nobody computed: ``{{contract_count}}{{contract_count}}``
        shows "44" and ``.{{contract_count}}`` shows ".4". No digit is typed outside a marker,
        so the page builds with both figures graded ``recalculated``.

        Correct: a value marker directly adjacent to another value marker, a digit or a
        decimal separator is refused (``hand_typed_number``). Owner: kit/receipts.py.
        """
        for line in ("The book carries {{contract_count}}{{contract_count}} open contracts.",
                     "Turnover fell by .{{contract_count}} percent.",
                     "Turnover fell by {{contract_count}},{{contract_count}} lots."):
            with self.subTest(line):
                self.assertTrue(self.blocked(self.clean_page() + line + "\n"))

    def test_digit_forms_the_reader_sees_as_numbers_are_hand_typed(self):
        """Attack: the tokeniser only sees Unicode decimal digits. Superscript digits, circled
        numbers, vulgar fractions and HTML named entities without digits that render as them
        (``&half;`` shows "½") carry a figure onto the page with no receipt.

        Correct: tokenise after ``html.unescape`` and NFKC normalisation, so these are
        ``hand_typed_number``. Owner: kit/receipts.py.
        """
        # An entity such as &half; is printed as typed (every & is escaped), so it never shows as a figure.
        for figure in ("\u00b9\u00b2", "\u246b", "\u00bd"):
            with self.subTest(figure=figure):
                line = f"The book carries {figure} open contracts. [[listing_notice]]\n"
                self.assertIn("hand_typed_number", reasons(receipts.check_document(self.state,
                                                                                  self.clean_page() + line)["findings"]))

    def test_hash_without_a_space_is_a_statement_not_a_heading(self):
        """Attack: any line starting with ``#`` is treated as a heading and needs no receipt.
        In Markdown ``#The exchange ...`` (no space) is an ordinary paragraph, so an
        unreceipted factual sentence reaches the page.

        Correct: only ATX headings (1-6 ``#`` followed by a space or end of line) are headings;
        this line is an ``unreceipted_statement``. Owner: kit/receipts.py.
        """
        page = self.clean_page() + "#The exchange delisted every weekly contract last year.\n"
        self.assertIn("unreceipted_statement", reasons(receipts.check_document(self.state, page)["findings"]))

    def test_excerpt_must_not_cut_through_a_number(self):
        """Attack: the excerpt "31" occurs in the capture only inside "2031". The sourced claim is
        recorded as ``excerpt_matched``, and "The book carries 31 open contracts" builds as a
        covered number.

        Correct: an excerpt must start and end on token boundaries of the capture (refuse with
        ``excerpt_not_in_capture``), or such a number is ``hand_typed_number``. Owner: kit/receipts.py.
        """
        try:
            receipts.record_sourced(self.state, "cycle_digits", locator="fixture://zephyr-quorum/parameters",
                                    capture=self.tick_notice, excerpt="31")
        except Refused as error:
            self.assertEqual(error.reason, "excerpt_not_in_capture")
            return
        self.assertTrue(self.blocked(self.clean_page() + "The book carries 31 open contracts. [[cycle_digits]]\n"))

    def test_numbers_from_one_excerpt_cannot_be_swapped(self):
        """Attack: the excerpt says limits are 10.055 thousand, unchanged since 2012. The page
        says "Position limits are 2012 thousand contracts per account, unchanged since 10.055."
        Each token equals some excerpt token, so the swapped (wrong) limit builds as
        ``excerpt_matched``.

        Correct: the line's number tokens must appear in the excerpt in the same order (or be
        tied to their context). Now: the excerpt is printed beside the sentence and the claim
        carries the note ``quote_order_differs``. Owner: kit/page.py.
        """
        receipts.record_sourced(self.state, "limits", locator="fixture://zephyr-quorum/parameters",
                                capture=self.tick_notice, excerpt=LIMITS_EXCERPT)
        line = "Position limits are 2012 thousand contracts per account, unchanged since 10.055. [[limits]]\n"
        checked = receipts.check_document(self.state, self.clean_page() + line)
        # Now: the quote is printed right beside the sentence and the claim carries a note.
        notes = [item for item in checked["claims"] if item["claim_id"] == "limits"][0]["notes"]
        self.assertIn("quote_order_differs", {item["note"] for item in notes})

    def test_page_cannot_carry_its_own_receipts_section(self):
        """Attack: the body contains a heading ``## Receipts`` followed by cited lines written to
        look like receipts ("- [[contract_count]] computed, grade confirmed ..."). A reader (and
        any tool that splits on the first ``## Receipts``) sees the forged section first; with
        ``require="recorded"`` it can claim a better grade than the real one.

        Correct: a body heading named ``Receipts`` is refused (a new ``reserved_heading``
        finding), so the built page has exactly one Receipts section. Owner: kit/receipts.py.
        """
        page = (self.clean_page() + "## Receipts\n"
                "- [[contract_count]] computed, grade confirmed: independently audited.\n")
        try:
            built = receipts.build_document(self.state, page)
        except Refused:
            return
        self.assertEqual(built["markdown"].count("## *Receipts*"), 1)

    def test_digits_inside_a_claim_id_do_not_reach_the_page(self):
        """Attack: claim ids may contain digits and every ``[[id]]`` renders as visible text
        ``[id]``. A judgment recorded as ``rise_12_percent`` puts "12" on the page with no
        receipt for that number.

        Correct: refuse digits in claim ids (``invalid_claim_id``) or check the rendered
        reference text for number tokens (``hand_typed_number``). Owner: kit/receipts.py.
        """
        try:
            receipts.record_judgment(self.state, "rise_12_percent", rationale="Tenors are short.",
                                     depends_on=["mean_dte"])
        except Refused as error:
            self.assertEqual(error.reason, "invalid_claim_id")
            return
        page = self.clean_page() + "Judgment: turnover will rise. [[rise_12_percent]]\n"
        try:
            built = receipts.build_document(self.state, page)
        except Refused:
            return
        self.assertNotIn("12", body_of(built["markdown"]))


# ------------------------------------------------------------------ data gates


class DataGateAttacks(_Helpers):
    def operator_manifest(self, version="1"):
        """Register desk-contracts through JARVIS_DATASETS_FILE, so the default catalog sees it."""
        data = self.copy("contracts_clean.csv", DATASET + ".csv")
        manifest = self.work / "datasets.json"
        manifest.write_text(json.dumps({DATASET: {
            "kind": "observations", "path": data.name, "source": "Synthetic operator fixture",
            "version": version, "sha256": sha256(data.read_bytes()).hexdigest()}}), encoding="utf-8")
        if not hasattr(self, "_env"):
            self._env = patch.dict(os.environ, {"JARVIS_DATASETS_FILE": str(manifest)})
            self._env.start()
            self.addCleanup(self._env.stop)
        return data

    def test_empty_or_missing_freeze_choices_do_not_unlock_the_holdout(self):
        """Attack: ``exploration.freeze`` accepts ``choices={}`` (or ``None``, or a bare string),
        records a freeze that commits to nothing, and every later holdout read is served.

        Correct: ``freeze`` refuses choices that are not a nonempty dict (``Refused``, e.g. a
        new ``invalid_choices``), and the holdout stays closed. Owner: kit/exploration.py.
        """
        for index, choices in enumerate(({}, None, "")):
            dataset_id = f"desk-freeze-{index}"
            with self.subTest(choices=choices):
                self.ready_dataset(dataset_id)
                try:
                    exploration.freeze(self.state, dataset_id, choices=choices, frozen_by="agent",
                                       catalog=self.catalog)
                except (Refused, ValueError):
                    pass
                with self.assertRaises(Refused) as caught:
                    exploration.read_partition(self.state, dataset_id, "holdout", purpose="peek",
                                               catalog=self.catalog)
                self.assertEqual(caught.exception.reason, "holdout_not_frozen")

    def test_a_read_journaled_before_the_registration_changed_cannot_back_a_new_claim(self):
        """Attack: a training read is journaled, then the operator re-registers the dataset (new
        version). New reads are refused with ``source_changed``, but ``record_computed`` only
        re-hashes the stored partition, so the stale read still backs a brand-new claim.

        Correct: ``record_computed`` re-runs the catalog gate for each input and refuses
        (``source_changed`` or ``input_not_gated``). Owner: kit/receipts.py (using
        kit/exploration.py gates).
        """
        self.operator_manifest()
        exploration.split(self.state, DATASET, training_through=TRAINING_THROUGH)
        read = exploration.read_partition(self.state, DATASET, "training", purpose="desk note")
        self.operator_manifest(version="2")
        with self.assertRaises(Refused) as gate:
            exploration.read_partition(self.state, DATASET, "training", purpose="desk note")
        self.assertEqual(gate.exception.reason, "source_changed")
        self.copy("dte_primary.py")
        with self.assertRaises(Refused) as caught:
            receipts.record_computed(self.state, "contract_count", script=self.work / "dte_primary.py",
                                     inputs={"contracts": {"read_id": read["read_id"]}},
                                     definition="Number of distinct contract ids in the input.")
        self.assertIn(caught.exception.reason, ("source_changed", "input_not_gated"))

    def test_a_registered_dataset_file_cannot_be_cited_as_a_capture(self):
        """Attack: the agent cites the registered dataset CSV itself as the "capture" of a sourced
        claim, with a HOLDOUT row as the excerpt. No split read, no freeze: the holdout close
        3.60 reaches the page as ``excerpt_matched``, bypassing the exploration gates that
        ``record_computed`` enforces (data that did not come through a recorded partition must
        never back a claim).

        Correct: ``record_sourced`` refuses a capture whose bytes are a catalog dataset
        (``input_not_gated``). Owner: kit/receipts.py.
        """
        data = self.operator_manifest()
        exploration.split(self.state, DATASET, training_through=TRAINING_THROUGH)
        capture = self.work / "vendor_page.csv"
        capture.write_bytes(data.read_bytes())
        with self.assertRaises(Refused) as caught:
            receipts.record_sourced(self.state, "holdout_close", locator="https://vendor.example/quotes",
                                    capture=capture, excerpt="2031-03-10,ZEPH-W1,ZEPH,2031-03-16,3.60")
        self.assertIn(caught.exception.reason, ("input_not_gated", "holdout_not_frozen"))


class ProposalAttacks(_Helpers):
    def propose(self, path, dataset_id, checks=()):
        return dataset_proposals.propose(self.state, dataset_id=dataset_id, kind="observations",
                                         source="Synthetic agent pull", version="1", path=path,
                                         checks=checks, proposed_by="agent")

    def approve(self, proposal):
        notes = {flag["flag_id"]: "Reviewed." for flag in proposal["flags"]}
        return dataset_proposals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                                         reviewer="Reviewer", acknowledged_flags=notes)

    def test_an_approved_dataset_cannot_be_re_registered_under_a_second_id(self):
        """Attack: desk-a is approved and split; its holdout is closed until a freeze. The agent
        proposes the same bytes as desk-b, gets it approved, and splits it with a later cutoff,
        so desk-b's "training" partition holds desk-a's holdout rows: holdout data read and
        claimed without any freeze.

        Correct: ``propose`` or ``approve`` refuses bytes whose sha256 equals an existing
        registered or approved dataset (``dataset_exists``). Owner: kit/dataset_proposals.py.
        """
        path = self.copy("contracts_clean.csv")
        self.approve(self.propose(path, "desk-a"))
        with self.assertRaises(Refused) as caught:
            self.approve(self.propose(path, "desk-b"))
        self.assertEqual(caught.exception.reason, "dataset_exists")

    def test_a_bundled_synthetic_example_cannot_be_laundered_as_approved_data(self):
        """Attack: the agent proposes a copy of a bundled synthetic example under a new id. Once
        approved it carries ``evidence == "proposal_approved"`` instead of ``"synthetic"``, so
        demonstration data looks like a reviewed real dataset.

        Correct: refuse bytes equal to a registry entry (``dataset_exists``). Owner:
        kit/dataset_proposals.py.
        """
        content = (ROOT / "examples" / "software-ab.csv").read_bytes().replace(b"\r\n", b"\n")
        path = self.work / "ab_pull.csv"
        path.write_bytes(content)
        with self.assertRaises(Refused) as caught:
            self.approve(self.propose(path, "agent-ab"))
        self.assertEqual(caught.exception.reason, "dataset_exists")

    def test_placeholder_written_as_text_is_flagged_like_an_empty_column(self):
        """Attack: a weight column that was never filled in holds "N/A" in every row. Because
        "N/A" is text, it becomes a note (no acknowledgement needed) instead of a
        ``constant_column`` flag, while the same column of empty cells or "0.05" is flagged.

        Correct: common missing-value markers (N/A, NA, null, None, -, #N/A, case-insensitive)
        count as empty, so this is a ``constant_column`` flag. Owner: kit/dataset_proposals.py.
        """
        path = self.write("membership_na.csv", "index_id,member,sector,weight\n"
                          "IDX-NORTH,ALFA,tech,N/A\nIDX-NORTH,BRVO,energy,N/A\n"
                          "IDX-NORTH,CHRL,health,N/A\nIDX-SOUTH,DLTA,tech,N/A\n")
        proposal = self.propose(path, "desk-membership-na")
        self.assertIn(("constant_column", ["weight"]),
                      [(flag["check"], flag["columns"]) for flag in proposal["flags"]])

    def test_declared_unique_key_ignores_surrounding_whitespace(self):
        """Attack: the declared key [contract_id, date] is duplicated, but one copy carries a
        trailing space ("ZEPH-W1 "). The exact-string comparison passes the declared check and
        the duplicate row is approved.

        Correct: compare key values with surrounding whitespace stripped, so the check is
        ``violated`` and approval raises ``declared_check_violated``. Owner:
        kit/dataset_proposals.py.
        """
        text = (FIXTURES / "contracts_clean.csv").read_text(encoding="utf-8")
        path = self.write("contracts_ws.csv", text.rstrip("\n") + "\n2031-03-05,ZEPH-W1 ,ZEPH,2031-03-16,4.15\n")
        proposal = self.propose(path, "desk-ws", checks=[{"check": "unique_key", "columns": ["contract_id", "date"]}])
        self.assertEqual([item["status"] for item in proposal["declared"]], ["violated"])


if __name__ == "__main__":
    import unittest
    unittest.main()
