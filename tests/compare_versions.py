"""Compare two Jarvis checkouts on synthetic MCP state.

uv run --with mcp==2.3.0 --with python-dotenv==1.2.4 python tests/compare_versions.py --base PATH --candidate PATH
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import TestCase

TOPICS, REVIEWER = ("index-options", "equity-events"), "SYNTHETIC FIXTURE DECISION"
HERE, HOME = Path(__file__).resolve(), (Path.home() / ".jarvis-plugin").resolve()
ID, CHECK = re.compile(r"\b[0-9a-f]{32}\b"), TestCase()
CHECK.maxDiff = None

def use(directory):
    directory = Path(directory).resolve()
    if directory == HOME or HOME in directory.parents:
        raise RuntimeError("refusing the real journal")
    os.environ["JARVIS_STATE_DIR"] = str(directory)
    os.environ.pop("JARVIS_REVIEW_UI_PORT", None)
    os.environ.pop("JARVIS_DATASETS_FILE", None)

def load(root):
    root = Path(root).resolve()
    sys.path = [p for p in sys.path if Path(p or ".").resolve() != HERE.parent]
    sys.path.insert(0, str(root))
    os.chdir(root)
    import server
    return server

def norm(value):
    if isinstance(value, str):
        return ID.sub("ID", value)
    if isinstance(value, list):
        return [norm(item) for item in value]
    if isinstance(value, dict):
        return {key: norm(item) for key, item in value.items()}
    return value

def same(left, right):
    CHECK.assertEqual(norm(left), norm(right))

def study(server, item, partition="training"):
    return server.jarvis_run_study(item["order_id"], item["dataset_id"], "synthetic-ledger", "synthetic-marks", partition=partition)

def read_manifest(state):
    return json.loads((state / "manifest.json").read_text(encoding="utf-8"))["topics"]

def prepare(server, state, freeze=True):
    topics = {}
    for topic in TOPICS:
        (state / topic).mkdir(parents=True)
        use(state / topic)
        example = server.jarvis_get_example(topic=topic)
        draft = server.jarvis_frame_brief(request=server.ResearchRequest.model_validate(example["request"]),
                                         topic=topic, operation_id=f"compare-{topic}")
        if draft["output"]["readiness"] != "review" or (draft.get("review") or {}).get("open_status") == "opened":
            raise RuntimeError(f"{topic} brief was not ready for an offline exact approval")
        approved = server.jarvis_approve_brief(draft["run_id"], draft["output"]["brief_sha256"], REVIEWER)
        order = server.jarvis_create_work_order(approved["approval_id"])
        for dataset in (example["dataset_id"], "synthetic-ledger", "synthetic-marks"):
            server.jarvis_split_dataset(dataset, **example["split"])
        training = study(server, {"order_id": order["run_id"], "dataset_id": example["dataset_id"]})
        if freeze:
            server.jarvis_freeze_training(training["run_id"])
        topics[topic] = {"draft_id": draft["run_id"], "order_id": order["run_id"],
                         "training_run_id": training["run_id"], "dataset_id": example["dataset_id"]}
    (state / "manifest.json").write_text(json.dumps({"topics": topics}), encoding="utf-8")

def holdout(server, state, partition="holdout"):
    found = {}
    for topic, item in read_manifest(state).items():
        use(state / topic)
        evidence = server.jarvis_get_run(study(server, item, partition)["run_id"])
        review = server.jarvis_review_status(item["draft_id"])
        kinds = {part["evidence"] for part in evidence["output"]["input_provenance"].values()}
        CHECK.assertEqual((review["status"], kinds), ("approved", {"synthetic"}))
        found[topic] = {"evidence": evidence, "review": review}
    return found

def caught(server, fn):
    try:
        fn()
    except Exception as exc:
        said = str(exc).split(" Next action: ")[0]  # Since 0.8.1 a refusal also names the next step. What is wrong has to stay the same.
        match = re.fullmatch(r"Run ([0-9a-f]{32}) failed: (.*)", said, re.S)
        if not match:
            return {"rejected": True, "error": said, "failure": None}
        shown = server.jarvis_get_run(match.group(1))
        issues = [{k: v for k, v in issue.items() if k != "at"} for issue in shown["open_issues"]]
        return {"rejected": True, "error": match.group(2), "failure": {
            "eval": shown["eval"], "output": shown["output"], "open_issues": issues}}
    raise RuntimeError("expected rejection")

def edit(db, run_id, mutate):
    raw = db.execute("SELECT output FROM runs WHERE id=?", (run_id,)).fetchone()[0]
    value = json.loads(raw)
    mutate(value)
    db.execute("UPDATE runs SET output=? WHERE id=?", (json.dumps(value, ensure_ascii=False), run_id))
    db.commit()
    return raw

def reject(server, state):
    found = {}
    for topic, item in read_manifest(state).items():
        use(state / topic)
        db = sqlite3.connect(state / topic / "journal.sqlite3")
        try:
            raw = edit(db, item["draft_id"], lambda out: out["brief"].__setitem__("question", out["brief"]["question"] + " [changed]"))
            review = caught(server, lambda: server.jarvis_review_status(item["draft_id"]))
            denied = caught(server, lambda: study(server, item, "holdout"))
            db.execute("UPDATE runs SET output=? WHERE id=?", (raw, item["draft_id"]))
            raw = edit(db, item["training_run_id"], lambda out: out.__setitem__("tampered", True))
            frozen = caught(server, lambda: study(server, item, "holdout"))
            db.execute("UPDATE runs SET output=? WHERE id=?", (raw, item["training_run_id"]))
            db.commit()
        finally:
            db.close()
        ok = (review["failure"] is None, "brief" in review["error"], "brief" in denied["error"],
              denied["failure"] is not None, "matches" in frozen["error"], frozen["failure"] is not None)
        CHECK.assertEqual(ok, (True, True, True, True, True, True))
        found[topic] = {"changed_brief_review": review, "changed_brief_holdout": denied, "modified_frozen_output": frozen}
    return found

def run_worker(mode, root, state):
    server, payload = load(root), {}
    if mode == "prepare":
        prepare(server, state)
    if mode == "holdout":
        payload = holdout(server, state)
    elif mode == "fresh":
        # The rows of the examples do not say which event they are, so since 0.8.1 their holdout stays shut for a new approval.
        prepare(server, state, freeze=False)
        payload = holdout(server, state, "training")
    elif mode == "reject":
        payload = reject(server, state)
    print(json.dumps(payload))

def spawn(mode, root, state):
    state.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("JARVIS_")}
    env.update(JARVIS_STATE_DIR=str(state.resolve()), PYTHONPATH=str(Path(root).resolve()), PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    proc = subprocess.run([sys.executable, "-B", str(HERE), "--worker", mode, "--root", str(root), "--state", str(state)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, cwd=str(root))
    if proc.returncode:
        raise RuntimeError(f"{mode} failed for {root}\n{(proc.stderr or proc.stdout)[-4000:]}")
    return json.loads(proc.stdout)

def fresh_view(payload):
    # The evidence hash covers run ids. Compare the rest of the training record; same() normalizes ids.
    return {topic: {"evidence": {k: v for k, v in item["evidence"].items() if k != "evidence_sha256"}, "review": item["review"]}
            for topic, item in payload.items()}

def compare(base, candidate):
    base, candidate = Path(base).resolve(), Path(candidate).resolve()
    for path in (base, candidate):
        CHECK.assertTrue((path / "server.py").is_file(), str(path))
    with tempfile.TemporaryDirectory(prefix="jarvis-compare-") as raw:
        work, prepared = Path(raw), Path(raw) / "prepared"
        prepared.mkdir()
        spawn("prepare", base, prepared)
        def replay(mode, name):
            left, right = work / f"{name}-base", work / f"{name}-candidate"
            if mode != "fresh":
                shutil.copytree(prepared, left)
                shutil.copytree(prepared, right)
            return spawn(mode, base, left), spawn(mode, candidate, right)
        base_hold, cand_hold = replay("holdout", "hold")
        # Only the holdout run itself is new. All inherited IDs and fingerprints must match.
        for topic in TOPICS:
            for result in (base_hold, cand_hold):
                result[topic]["evidence"].pop("run_id")
        CHECK.assertEqual(base_hold, cand_hold)
        same(*replay("reject", "reject"))
        same(*map(fresh_view, replay("fresh", "fresh")))
        return {"ok": True, "base": str(base), "candidate": str(candidate), "rejections": "match", "fresh": "match",
                "frozen_holdout": {topic: {"evidence_sha256": item["evidence"]["evidence_sha256"],
                    "review_status": item["review"]["status"], "brief_sha256": item["review"].get("brief_sha256")}
                    for topic, item in base_hold.items()}}

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--worker", choices=("prepare", "holdout", "reject", "fresh"))
    parser.add_argument("--root", type=Path)
    parser.add_argument("--state", type=Path)
    args = parser.parse_args(argv)
    if args.worker:
        if not args.root or not args.state:
            parser.error("--worker requires --root and --state")
        run_worker(args.worker, args.root, args.state)
        return 0
    if not args.base or not args.candidate:
        parser.error("required: --base PATH --candidate PATH")
    print(json.dumps(compare(args.base, args.candidate), indent=2))
    return 0

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        raise SystemExit(1)
