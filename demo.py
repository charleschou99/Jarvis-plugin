# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Exercise Jarvis with synthetic inputs and a dedicated journal."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from kit.datasets import DEMO_CUTOFF
from kit.engine import operate
from kit.engineering import CheckoutDirectory

ROOT = Path(__file__).resolve().parent
FIXTURE_REVIEWER = "SYNTHETIC FIXTURE DECISION"


def demo(profile, state, trace=False, env_file=None, *, research_only=False):
    if profile == "software-ab":
        return software_ab_demo(state, trace)
    config = ROOT / "profiles" / (profile + ".json")
    examples = ROOT / "examples"
    if env_file or (trace and (ROOT / ".env").is_file()):
        from dotenv import load_dotenv
        if env_file and not Path(env_file).is_file():
            raise ValueError("Environment file unavailable.")
        load_dotenv(env_file or ROOT / ".env", override=False, interpolate=False)

    def call(action, **options):
        result = operate(state, action, profile=str(config), trace="on" if trace else "off",
                         bundled_only=True, **options)
        if result.get("status") == "failed":
            raise RuntimeError(json.dumps(result, ensure_ascii=False))
        return result

    discovery = call("discovery", packet=examples / "packet.json", fixture=examples / "discovery-replay.json")
    case = "index" if profile == "index-options" else "equity"
    selection = {"from_run": discovery["run_id"], "candidate": "alternative"} if case == "index" else {}
    draft = call("framing", request=examples / (case + "-request.json"), **selection)
    approved = call("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"],
                    reviewer=FIXTURE_REVIEWER)
    order = call("order", parent=approved["run_id"])
    for identifier in (f"synthetic-{case}-events", "synthetic-ledger", "synthetic-marks"):
        call("split-dataset", dataset_id=identifier, training_through=DEMO_CUTOFF)
    report = call("study", parent=order["run_id"], dataset_id=f"synthetic-{case}-events",
                  ledger_dataset_id="synthetic-ledger", marks_dataset_id="synthetic-marks")
    runs = {"discovery": discovery, "framing": draft, "approval": approved, "order": order, "study": report}
    if not research_only:
        runs["engineering"] = engineering_demo(call)
    summary = {name: {key: event[key] for key in ("run_id", "trace")} | {"url": event["trace_url"]}
               for name, event in runs.items()}
    if research_only:
        summary["study"]["output"] = report["output"]
    return summary


def software_ab_demo(state, trace=False):
    """Run the synthetic user-split example, including a frozen holdout."""

    def call(action, **options):
        result = operate(state, action, topic="software-ab", trace="on" if trace else "off",
                         bundled_only=True, **options)
        if result.get("status") == "failed":
            raise RuntimeError(json.dumps(result, ensure_ascii=False))
        return result

    draft = call("framing", request=ROOT / "examples/software-ab-request.json")
    approved = call("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"],
                    reviewer=FIXTURE_REVIEWER)
    split = call("split-dataset", dataset_id="synthetic-software-ab", user_column="user_id", training_percent=70)
    order = call("order", parent=approved["run_id"])
    training = call("study", parent=order["run_id"], dataset_id="synthetic-software-ab")
    frozen = call("freeze-training", run=training["run_id"])
    holdout = call("study", parent=order["run_id"], dataset_id="synthetic-software-ab", partition="holdout")
    return {"evidence": "synthetic", "framing": draft, "approval": approved, "split": split,
            "order": order, "training": training, "freeze": frozen, "holdout": holdout}


def engineering_demo(call):
    with CheckoutDirectory(prefix="jarvis-demo-") as tmp:
        repo = Path(tmp)
        def git(*args):
            subprocess.run(["git", "-C", tmp, *args], check=True, capture_output=True)
        git("init", "-q")
        module = repo / "cost.py"
        module.write_text("def net(gross, fee):\n    return gross + fee\n", encoding="utf-8")
        git("add", "cost.py")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "-qm", "Synthetic base")
        module.write_text("def net(gross, fee):\n    return gross - fee\n", encoding="utf-8")
        return call("engineering", repo=repo, ticket="Deduct positive execution fees in the example.",
                    file=["cost.py"], check=[sys.executable, "-c", "from cost import net; assert net(10, 2) == 8"])



if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--profile", choices=("index-options", "equity-events", "software-ab"), default="index-options")
    p.add_argument("--state", type=Path, help="Keep the demo journal in this directory")
    p.add_argument("--research-only", action="store_true",
                   help="Print the synthetic study result and skip the Git engineering example")
    p.add_argument("--trace-fixtures", action="store_true", help="Send these synthetic runs to the configured Langfuse destinations")
    p.add_argument("--env-file", type=Path)
    args = p.parse_args()
    if args.research_only and args.state is None:
        with CheckoutDirectory(prefix="jarvis-research-demo-") as tmp:
            result = demo(args.profile, Path(tmp), args.trace_fixtures, args.env_file, research_only=True)
    else:
        result = demo(args.profile, args.state or ROOT / "var/demo", args.trace_fixtures, args.env_file,
                      research_only=args.research_only)
    print(json.dumps(result, indent=2))
