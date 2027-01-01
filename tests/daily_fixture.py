"""Synthetic name-only method request for readiness and launcher tests."""

_METHOD = "Meridian 30 dividend cut recovery"
_REQUIREMENT = "Read synthetic dividend cuts and calculate recoveries and matched-control returns."
_QUESTION = (
    "How often do shares of the invented Meridian 30 index recover within ten sessions of a dividend cut, "
    "and how do hypothetical net returns compare with matched controls?"
)
_BENCHMARK = {
    "kind": "matched_control",
    "name": "Earlier synthetic return of the same share without a cut",
    "column": "control_net_return",
}

def _request(equity):
    if not isinstance(equity, dict):
        raise ValueError("examples/equity-request.json is not a profile request.")
    return {
        **equity,
        "question": _QUESTION,
        "analysis_method": {"name": _METHOD},
        "benchmark": dict(_BENCHMARK),
        "implementation_requirements": [_REQUIREMENT],
        "universe": "Synthetic listed equities, the point-in-time members of the invented Meridian 30 stock index",
        "window": "From the synthetic close before the cut through each follow-up horizon",
        "metric": "synthetic share price recovery and matched-control net return",
        "deliverable": "Recovery counts and matched-control net returns, or the missing calculation",
        "hypothesis": (
            "Synthetic dividend cuts of at least a fifth are followed by a recovery to the close before the cut "
            "and by net returns above those of the same share without a cut."
        ),
        "test": (
            "Compare synthetic recoveries and hypothetical net returns with earlier matched "
            "controls without a cut. A missing method is not a result."
        ),
    }

