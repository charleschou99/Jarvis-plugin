"""Claim grades are new and separate: existing study evidence keeps its meaning.

Runs the whole receipt chain in the same state directory as a verified demo study and
checks that the study's findings, including ``evidence_status: verified``, are unchanged.
"""
import pathlib
import sys

# Find claim_fixtures under both `discover -s behavior_tests` and `-m unittest behavior_tests.<module>`.
_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claim_fixtures import DATASET, TRAINING_THROUGH, ClaimTestCase
from demo import demo
from kit import dataset_proposals, exploration, outcomes, receipts


class EvidenceStatusUnchangedTests(ClaimTestCase):
    def test_receipt_work_leaves_verified_study_findings_unchanged(self):
        run_id = demo("index-options", str(self.state))["study"]["run_id"]
        before = outcomes.findings(str(self.state), run_id=run_id)
        self.assertEqual(before[0]["evidence_status"], "verified")

        proposal = dataset_proposals.propose(
            self.state, dataset_id=DATASET, kind="observations", source="Synthetic agent pull", version="1",
            path=self.copy("contracts_clean.csv"), checks=[{"check": "unique_key", "columns": ["contract_id", "date"]}])
        dataset_proposals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                                  reviewer="TEST ONLY")
        exploration.split(self.state, DATASET, training_through=TRAINING_THROUGH)
        self.catalog = dataset_proposals.catalog(self.state)
        self.record_dte("mean_dte", read=self.training_read(), decimals=1)
        self.confirm(["mean_dte"])
        built = receipts.build_document(self.state, "# Synthetic note\n\nMean time to expiry is {{mean_dte}} days.\n")
        self.assertEqual([{key: item[key] for key in ("claim_id", "kind", "grade")} for item in built["claims"]],
                         [{"claim_id": "mean_dte", "kind": "computed", "grade": "recalculated"}])

        self.assertEqual(outcomes.findings(str(self.state), run_id=run_id), before)
        self.assertEqual(outcomes.findings(str(self.state), run_id=run_id)[0]["evidence_status"], "verified")
