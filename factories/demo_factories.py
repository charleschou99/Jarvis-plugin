# /// script
# requires-python = ">=3.11"
# dependencies = ["cryptography==50.0.2"]
# ///
"""Exercise all four Jarvis factories with shareable synthetic inputs."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from kit import approval
from kit.engineering import CheckoutDirectory

ROOT = Path(__file__).resolve().parent
FIXTURE_REVIEWER = "SYNTHETIC FIXTURE DECISION"


def fixture_reviewer(directory):
    """Create disposable signing material for the synthetic demo and its tests."""
    key = Ed25519PrivateKey.generate()
    private_path = directory / "fixture-private.pem"
    private_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
    public = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    reviewers = directory / "fixture-reviewers.json"
    reviewers.write_text(json.dumps({FIXTURE_REVIEWER: public.decode("ascii")}), encoding="utf-8")
    return private_path, reviewers


def demo(profile, state, trace=False, env_file=None, *, research_only=False):
    config = ROOT / "profiles" / (profile + ".json")
    examples = ROOT / "examples"
    prefix = [sys.executable, "-X", "utf8", str(ROOT / "run.py"), "--state", str(state), "--profile", str(config),
              "--trace", "on" if trace else "off"]
    if env_file:
        prefix.extend(["--env-file", str(env_file)])
    def call(*args, env=None):
        result = subprocess.run(prefix + list(map(str, args)), capture_output=True, text=True, encoding="utf-8", env=env)
        if result.returncode:
            raise RuntimeError(result.stdout or result.stderr)
        return json.loads(result.stdout)
    discovery = call("discovery", examples / "packet.json", "--fixture", examples / "discovery-replay.json")
    case = "index" if profile == "index-options" else "equity"
    selection = ["--from-run", discovery["run_id"], "--candidate", "alternative"] if case == "index" else []
    draft = call("framing", examples / (case + "-request.json"), *selection)
    with CheckoutDirectory(prefix="jarvis-fixture-review-") as tmp:
        private, reviewers = fixture_reviewer(Path(tmp))
        env = {**os.environ, "JARVIS_REVIEWERS_FILE": str(reviewers), "JARVIS_DATASETS_FILE": ""}
        request = call("approval-request", draft["run_id"])
        signature = Path(tmp) / "fixture-signature.json"
        signature.write_text(json.dumps(approval.sign(request, FIXTURE_REVIEWER, private)), encoding="utf-8")
        approved = call("approve", draft["run_id"], "--signature", signature, env=env)
        order = call("order", "--approval", approved["run_id"], env=env)
        report = call("study", order["run_id"], "--dataset-id", f"synthetic-{case}-events",
                      "--ledger-dataset-id", "synthetic-ledger", "--marks-dataset-id", "synthetic-marks", env=env)
    runs = {"discovery": discovery, "framing": draft, "approval": approved, "order": order, "study": report}
    if not research_only:
        runs["engineering"] = engineering_demo(call)
    summary = {name: {key: event[key] for key in ("run_id", "trace")} | {"url": event["trace_url"]}
               for name, event in runs.items()}
    if research_only:
        summary["study"]["output"] = report["output"]
    return summary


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
        return call("engineering", "--repo", repo, "--ticket", "Deduct positive execution fees in the example.",
                      "--file", "cost.py", "--check", json.dumps([sys.executable, "-c", "from cost import net; assert net(10, 2) == 8"]))



if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--profile", choices=("index-options","equity-events"), default="index-options")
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
