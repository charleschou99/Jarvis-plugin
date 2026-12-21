"""Blind independent recompute (kit/recompute.py) and its effect on grades and builds.

Planted error: the primary script counts days to expiry with an off-by-one. Rerunning it
regenerates the wrong value identically; only the blind recompute, written from the
definition, disagrees, and the build is blocked.
"""
from hashlib import sha256
import json

import pathlib
import sys

# Find claim_fixtures under both `discover -s behavior_tests` and `-m unittest behavior_tests.<module>`.
_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claim_fixtures import PRIMARY_VALUES, ClaimTestCase, reasons, subjects
from kit import receipts, recompute
from kit.refusals import Refused

FORBIDDEN_KEYS = {"value", "value_key", "script", "script_path", "script_sha256", "receipt_sha256", "read_id"}


def keys(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from keys(item)


def leaves(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from leaves(item)
    else:
        yield value


class BlindRecomputeTests(ClaimTestCase):
    def refused(self, reason, call, *args, **kwargs):
        with self.assertRaises(Refused) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.reason, reason)
        return caught.exception

    def test_packet_carries_definitions_and_inputs_but_no_primary_result(self):
        self.record_page_claims()
        issued = recompute.packet(self.state, ["contract_count", "mean_dte"])
        self.assertEqual(recompute.get_packet(self.state, issued["packet_id"]), issued)
        self.assertEqual(set(keys(issued)) & FORBIDDEN_KEYS, set())
        self.assertNotIn(PRIMARY_VALUES["mean_dte"], list(leaves(issued)))
        # The issue timestamp is left out of the text check: its digits could match by chance.
        text = json.dumps({key: item for key, item in issued.items() if key != "issued_at"}, sort_keys=True)
        primary = receipts.claim(self.state, "mean_dte")
        for hidden in (primary["script_sha256"], primary["receipt_sha256"], "dte_primary",
                       primary["inputs"]["contracts"]["read_id"], repr(PRIMARY_VALUES["mean_dte"]),
                       receipts.claim(self.state, "contract_count")["receipt_sha256"]):
            self.assertNotIn(hidden, text)
        by_id = {item["claim_id"]: item for item in issued["claims"]}
        self.assertEqual(by_id["mean_dte"]["definition"], primary["definition"])
        self.assertEqual(by_id["mean_dte"]["tolerance"], primary["tolerance"])
        contracts = by_id["mean_dte"]["inputs"]["contracts"]
        self.assertEqual((contracts["partition_id"], contracts["sha256"], contracts["role"]),
                         (primary["inputs"]["contracts"]["partition_id"], primary["inputs"]["contracts"]["sha256"],
                          "training"))
        self.assertEqual(contracts["row_count"], 8)

    def test_packet_accepts_computed_claims_only(self):
        self.record_page_claims()
        self.refused("not_computed", recompute.packet, self.state, ["listing_notice"])
        self.refused("unknown_claim", recompute.packet, self.state, ["vendor_report"])
        self.refused("empty_packet", recompute.packet, self.state, [])

    def test_a_submission_reusing_the_primary_script_is_refused(self):
        self.record_page_claims()
        issued = recompute.packet(self.state, ["mean_dte"])
        primary = self.work / "dte_primary.py"
        error = self.refused("primary_script_reused", recompute.submit, self.state, issued["packet_id"],
                             "mean_dte", primary, submitted_by="Second analyst")
        self.assertEqual(error.subject, "mean_dte")
        disguised = self.copy("dte_primary.py", "my_independent_check.py")
        self.refused("primary_script_reused", recompute.submit, self.state, issued["packet_id"], "mean_dte",
                     disguised, submitted_by="Second analyst")
        self.refused("claim_not_in_packet", recompute.submit, self.state, issued["packet_id"], "contract_count",
                     self.copy("dte_verifier.py"), submitted_by="Second analyst")
        self.refused("unknown_packet", recompute.submit, self.state, "0" * 32, "mean_dte",
                     self.copy("dte_verifier.py"), submitted_by="Second analyst")
        self.assertEqual(recompute.status(self.state, "mean_dte"),
                         {"claim_id": "mean_dte", "state": "pending", "attempts": []})

    def test_agreement_confirms_a_regenerated_claim(self):
        self.record_page_claims()
        issued = recompute.packet(self.state, ["mean_dte"])
        verifier = self.copy("dte_verifier.py")
        result = recompute.submit(self.state, issued["packet_id"], "mean_dte", verifier,
                                  submitted_by="Second analyst")
        self.assertEqual((result["attempt"], result["outcome"], result["state"]), (1, "agreed", "agreed"))
        self.assertEqual(result["script_sha256"], sha256(verifier.read_bytes()).hexdigest())
        # Confirmation sits above regeneration: an agreed but never regenerated claim stays "recorded".
        self.assertEqual(receipts.grade(self.state, "mean_dte"), "recorded")
        receipts.regenerate(self.state, "mean_dte")
        self.assertEqual(receipts.grade(self.state, "mean_dte"), "recalculated")

    def test_off_by_one_primary_is_caught_by_the_blind_recompute_and_blocks_the_build(self):
        self.record_page_claims(primary="dte_offbyone.py")
        outcomes = self.confirm()  # regeneration succeeds: the defect is deterministic
        self.assertEqual(outcomes["contract_count"]["outcome"], "agreed")
        self.assertEqual(outcomes["mean_dte"]["outcome"], "disagreed")
        self.assertEqual(recompute.status(self.state, "mean_dte")["state"], "disagreed")
        self.assertEqual(receipts.grade(self.state, "mean_dte"), "disputed")
        self.assertEqual(receipts.grade(self.state, "contract_count"), "recalculated")
        self.assertEqual(reasons(receipts.check_claim(self.state, "mean_dte")), {"recompute_disagreed"})
        # Even at the lowest minimum grade, a disagreement blocks the build.
        with self.assertRaises(Refused) as caught:
            receipts.build_document(self.state, self.clean_page(), require="recorded")
        findings = caught.exception.findings
        self.assertEqual(reasons(findings), {"recompute_disagreed"})
        self.assertEqual(subjects(findings, "recompute_disagreed"), {"mean_dte"})

    def test_the_first_submission_stands(self):
        self.record_page_claims()
        receipts.regenerate(self.state, "mean_dte")
        issued = recompute.packet(self.state, ["mean_dte"])
        careless = self.copy("dte_offbyone.py", "careless_check.py")
        first = recompute.submit(self.state, issued["packet_id"], "mean_dte", careless, submitted_by="Second analyst")
        self.assertEqual((first["attempt"], first["outcome"]), (1, "disagreed"))
        later = recompute.packet(self.state, ["mean_dte"])
        second = recompute.submit(self.state, later["packet_id"], "mean_dte", self.copy("dte_verifier.py"),
                                  submitted_by="Second analyst")
        self.assertEqual((second["attempt"], second["outcome"], second["state"]), (2, "agreed", "disagreed"))
        recorded = recompute.status(self.state, "mean_dte")
        self.assertEqual(recorded["state"], "disagreed")
        self.assertEqual([(item["attempt"], item["outcome"]) for item in recorded["attempts"]],
                         [(1, "disagreed"), (2, "agreed")])
        self.assertEqual(receipts.grade(self.state, "mean_dte"), "disputed")
