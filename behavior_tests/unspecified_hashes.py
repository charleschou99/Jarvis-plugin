"""Hashes of every record made without a specification. Run against an older checkout to make the fixture:

    python -B behavior_tests/unspecified_hashes.py PATH_TO_OLDER_CHECKOUT > tests/fixtures/unspecified-hashes.json
"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ADDED = ("evidence_rules", "design_sha256", "notice")  # What 0.8.1 adds to a new approval, and what it says about a draft without an evidence plan.


def collect(root):
    from kit import engine, profiles
    from kit.store import digest, read
    found = {}
    index = read(Path(root) / "examples/index-request.json")
    cases = {
        "index": ("index-options", index, "synthetic-index-events"),
        "equity": ("equity-events", read(Path(root) / "examples/equity-request.json"), "synthetic-equity-events"),
        "range-gap": ("equity-events", {**read(Path(root) / "examples/range-gap-request.json"),
                      "analysis_method": read(Path(root) / "recipes/daily-range-gap.json")}, "synthetic-range-gap"),
        "every-optional-field": ("index-options", {**index, "event_definition": "Published weights", "round_trip_cost": "0.30",
                                 "market": ["listed-options"], "risk": "Gaps", "clarifications": ["Daily closes."],
                                 "validation_criteria": {"min_sample_size": 2, "mean_excess_above": "0.5"}}, "synthetic-index-events"),
    }
    for name, (topic, request, dataset) in cases.items():
        with TemporaryDirectory() as state:
            def op(action, **options):
                result = engine.operate(state, action, bundled_only=True, **options)
                assert result.get("status", "ok") == "ok", result
                return result
            draft = op("framing", request=request, topic=topic, operation_id="fixed-" + name)
            approved = op("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="Fixed")
            order = op("order", parent=approved["run_id"])
            op("split-dataset", dataset_id=dataset, training_through="2026-06-04")
            study = op("study", parent=order["run_id"], dataset_id=dataset)
            study["output"].pop("exposure", None)  # It says what was looked at before, and older checkouts do not have it.
            revised = profiles.revise_profile(state, draft["output"]["profile_id"], {"risk": "Changed"}, 1, "fixed-revision")
            found[name] = {
                "profile": draft["output"]["profile_sha256"], "brief": draft["output"]["brief_sha256"], "draft": digest({key: value for key, value in draft["output"].items() if key not in ADDED}),
                "approval": digest({key: value for key, value in approved["output"].items() if key not in ("draft_id", *ADDED)}),
                "order": digest(order["output"]), "study": digest(study["output"]), "revision": revised["profile_sha256"],
                "revised_brief": profiles.frame(revised)["brief_sha256"]}
    return found


if __name__ == "__main__":
    sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
    print(json.dumps(collect(sys.argv[1]), indent=2))
