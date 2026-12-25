"""Run in a temporary copy with a separately installed and cataloged market recipe."""
import hashlib
import json
import os
from pathlib import Path
import tempfile

RECIPE = r'''"""Compute the average quoted bid-ask spread.

Report the arithmetic mean.
"""
from decimal import Decimal

REVIEW_CALCULATION = {
    "quantity": "Mean quoted spread", "latex": r"\bar{x}=\sum_i x_i/n",
    "symbols": {"x_i": "Quoted spread in basis points", "n": "Number of sessions"},
    "explanation": "Sum the quoted spreads and divide by the number of sessions.",
    "grouping": "All sessions", "aggregation": "Arithmetic mean",
}

def evaluate(order, rows):
    mean = sum(Decimal(row["spread_bps"]) for row in rows) / len(rows)
    return {"question": order["question"], "unit": "basis points", "n": len(rows),
            "metrics": [{"key": "mean", "label": "Mean quoted spread", "value": str(mean), "unit": "basis points"}],
            "limitations": ["Descriptive sample"]}
'''

with tempfile.TemporaryDirectory() as directory:
    os.environ["JARVIS_STATE_DIR"] = directory
    import server

    root = Path.cwd()
    (root / "recipes" / "spread_tmp.py").write_text(RECIPE, encoding="utf-8")
    rows = Path(directory) / "quotes.csv"
    rows.write_text("date,spread_bps\n2026-01-01,4\n2026-01-02,6\n2026-01-03,5\n2026-01-04,7\n", encoding="utf-8")
    manifest = Path(directory) / "datasets.json"
    manifest.write_text(json.dumps({"quotes": {
        "kind": "observations", "path": str(rows), "source": "Synthetic quotes", "version": "1",
        "evidence": "synthetic", "sha256": hashlib.sha256(rows.read_bytes()).hexdigest(),
    }}), encoding="utf-8")
    os.environ["JARVIS_DATASETS_FILE"] = str(manifest)
    method = {"id": "quoted-spread", "module": "spread_tmp", "measure": "quoted bid-ask spread",
              "benchmark": None, "required_inputs": ["date", "spread_bps"], "session_column": "date",
              "checks": ["Check sample"]}
    request = {"question": "What is the mean quoted bid-ask spread of the listed stock?", "hypothesis": "The quoted bid-ask spread varies by session.",
               "population": "Sessions of one listed stock", "universe": "Sessions of one listed stock", "window": "January 2026",
               "metric": "quoted bid-ask spread", "benchmark": None, "test": "Calculate the mean quoted spread.",
               "risk": "Sample coverage", "deliverable": "Mean quoted spread", "unit": "basis points",
               "analysis_method": method}
    # An installed recipe is not enough. New work needs the reviewed version in the catalog.
    from kit import profiles, scope
    try:
        server.jarvis_frame_brief(request=server.ResearchRequest(**request), topic="equity-events")
        raise AssertionError("An uncataloged method was accepted.")
    except server.ToolError as exc:
        assert "not in the catalog" in str(exc), exc
    scope.METHODS["spread_tmp"] = {
        **scope.METHODS["paired_event_change"], "id": "quoted-spread", "name": "mean quoted spread",
        "implementations": (profiles.implementation(method)["implementation_sha256"],),
        "families": ("spread",), "roles": ("spread_bps",), "column_roles": ("session_column",)}
    draft = server.jarvis_frame_brief(request=server.ResearchRequest(**request), topic="equity-events")
    assert draft["output"]["readiness"] == "review" and draft["output"]["execution_readiness"] == "ready"
    approval = server.jarvis_approve_brief(draft["run_id"], draft["output"]["brief_sha256"], reviewer="SYNTHETIC TEST")
    order = server.jarvis_create_work_order(approval["approval_id"])
    server.jarvis_split_dataset("quotes", training_through="2026-01-02")
    run = server.jarvis_run_study(order["run_id"], "quotes")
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
    # source between two calls must invalidate the earlier verified verdict. The
    # study is then checked with the archived source, never with the edited one.
    (root / "recipes" / "spread_tmp.py").write_text(RECIPE + "\n# changed", encoding="utf-8")
    changed = server.jarvis_recall(run_id=run["run_id"])["findings"][0]
    assert changed["evidence_status"] == "verified" and changed["result"] == run["output"]
    assert changed["replay"] == {"runtime": "archived", "archive": "study"}
    os.environ["JARVIS_ARCHIVED_REPLAY"] = "0"
    withheld = server.jarvis_recall(run_id=run["run_id"])["findings"][0]
    assert withheld["evidence_status"] == "unavailable" and withheld["result"] is None
