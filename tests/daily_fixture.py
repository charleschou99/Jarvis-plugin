"""Synthetic name-only method request for readiness and launcher tests."""

_METHOD = "HSTECH constituent overnight gap fills"
_REQUIREMENT = "Read synthetic constituent sessions and calculate prior-close fills and matched-control returns."
_QUESTION = (
    "How do synthetic HSTECH constituent overnight gaps fill, "
    "and how do hypothetical net returns compare with matched controls?"
)
_BENCHMARK = {
    "kind": "matched_control",
    "name": "Earlier synthetic same-constituent non-gap return",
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
        "universe": "Synthetic point-in-time HSTECH constituents",
        "window": "From the prior synthetic close through each follow-up horizon",
        "metric": "synthetic constituent gap fill and matched-control net return",
        "deliverable": "Fill counts and matched-control net returns, or the missing calculation",
        "hypothesis": (
            "Synthetic constituent gaps of at least 0.5 percent are associated with prior-close "
            "fills and with net returns versus earlier same-constituent non-gap controls."
        ),
        "test": (
            "Compare synthetic opening-gap fills and hypothetical net returns with earlier matched "
            "non-gap controls. A missing method is not a result."
        ),
    }

