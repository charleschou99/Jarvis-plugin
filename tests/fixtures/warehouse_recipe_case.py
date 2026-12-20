"""Run in a temporary copy with a separately installed generic recipe."""
import hashlib
import json
import os
from pathlib import Path
import tempfile

RECIPE = r'''"""Compute average processing time.

Report the arithmetic mean.
"""
from decimal import Decimal

REVIEW_CALCULATION = {
    "quantity": "Mean processing time", "latex": r"\bar{x}=\sum_i x_i/n",
    "symbols": {"x_i": "Processing minutes", "n": "Number of jobs"},
    "explanation": "Sum processing minutes and divide by the number of jobs.",
    "grouping": "All jobs", "aggregation": "Arithmetic mean",
}

def evaluate(order, rows):
    mean = sum(Decimal(row["minutes"]) for row in rows) / len(rows)
    return {"question": order["question"], "unit": "minutes", "n": len(rows),
            "metrics": [{"key": "mean", "label": "Mean processing time", "value": str(mean), "unit": "minutes"}],
            "limitations": ["Descriptive sample"]}
'''

with tempfile.TemporaryDirectory() as directory:
    os.environ["JARVIS_STATE_DIR"] = directory
    import server

    root = Path.cwd()
    (root / "recipes" / "warehouse_tmp.py").write_text(RECIPE, encoding="utf-8")
    rows = Path(directory) / "warehouse.csv"
    rows.write_text("date,minutes\n2026-01-01,4\n2026-01-02,6\n2026-01-03,5\n2026-01-04,7\n", encoding="utf-8")
    manifest = Path(directory) / "datasets.json"
    manifest.write_text(json.dumps({"warehouse": {
        "kind": "observations", "path": str(rows), "source": "Synthetic warehouse", "version": "1",
        "evidence": "synthetic", "sha256": hashlib.sha256(rows.read_bytes()).hexdigest(),
    }}), encoding="utf-8")
    os.environ["JARVIS_DATASETS_FILE"] = str(manifest)
    method = {"id": "warehouse-time", "module": "warehouse_tmp", "measure": "processing time",
              "benchmark": None, "required_inputs": ["date", "minutes"], "session_column": "date",
              "checks": ["Check sample"]}
    request = {"question": "What is the mean warehouse processing time?", "hypothesis": "Processing time varies.",
               "population": "Warehouse jobs", "universe": "Warehouse jobs", "window": "January 2026",
               "metric": "processing time", "benchmark": None, "test": "Calculate mean processing time.",
               "risk": "Sample coverage", "deliverable": "Mean processing time", "unit": "minutes",
               "analysis_method": method}
    draft = server.jarvis_frame_brief(request=server.ResearchRequest(**request), topic="general")
    assert draft["output"]["readiness"] == "review" and draft["output"]["execution_readiness"] == "ready"
    approval = server.jarvis_approve_brief(draft["run_id"], draft["output"]["brief_sha256"], reviewer="SYNTHETIC TEST")
    order = server.jarvis_create_work_order(approval["approval_id"])
    server.jarvis_split_dataset("warehouse", training_through="2026-01-02")
    run = server.jarvis_run_study(order["run_id"], "warehouse")
    assert run["output"]["metrics"][0]["value"] == "5"
    assert server.jarvis_recall(run_id=run["run_id"])["findings"][0]["evidence_status"] == "verified"
    from kit import validation, outcomes
    from unittest.mock import patch
    with patch.object(outcomes, "_recompute_verdict", wraps=outcomes._recompute_verdict) as check:
        assert server.jarvis_recall(run_id=run["run_id"])["findings"][0]["evidence_status"] == "verified"
        assert check.called, "Custom methods must always be reverified"
    from kit.store import Journal
    db = Journal.reader(directory)
    try:
        assert validation._identities(db, db.get(run["run_id"])) == set()
    finally:
        db.db.close()
    view = server.jarvis_view_evidence(run_ids=[run["run_id"]])
    assert view.structured_content["selected_view"] == "generic_metrics"
    assert view.structured_content["reconciliation"]["verified"]

    # A custom implementation may read data outside the journal. Editing its
    # source between two calls must invalidate the earlier verified verdict.
    (root / "recipes" / "warehouse_tmp.py").write_text(RECIPE + "\n# changed", encoding="utf-8")
    changed = server.jarvis_recall(run_id=run["run_id"])["findings"][0]
    assert changed["evidence_status"] == "unverifiable" and changed["result"] is None
