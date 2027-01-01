"""A small synthetic workspace with research and personal memory, made by the real tools, and the contract fixtures from it.

    python tests/graph_fixture.py docs/graph-contract
"""
import asyncio
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.lab_fixture import HOSTILE, Stub  # noqa: E402


def as_08_recorded():
    """Before 0.8.1 a person could call any result promising, also one on training data. Such conclusions stay readable, and what shows them has to handle them."""
    return patch("kit.validation.require_promising", lambda state, run_id: None)


SOURCE = {"chat": "Morning talk", "date": "2026-12-20"}


def workspace(state, registry):
    """Studies that disagree, a withdrawn one, a holdout, ideas without a study, and a research job. Returns the run IDs."""
    os.environ.update({"JARVIS_STATE_DIR": str(state), "JARVIS_PRINCIPAL": "ana", "JARVIS_WORKSPACE": "synthetic-lab", "JARVIS_CLIENT": "claude", "JARVIS_MODEL": "scripted-model",
                       "JARVIS_MODEL_CUTOFF": "2026-01-31"})
    from tests.outcome_fixtures import PLAN, packet_opened, packet_registry, packet_studies
    os.environ["JARVIS_DATASETS_FILE"] = str(packet_registry(registry)[0])
    from mcp import Client
    from kit import standing
    from lab import service as jobs
    import server
    from tests.check_mcp import call

    async def studies():
        async with Client(server.mcp) as session:
            # Two earlier attempts were external. The three local training
            # studies and the final study have their own journal entries.
            plan = {**PLAN, "attempts_elsewhere": {"count": 2, "note": "Two pilot runs before this workspace was created."}}
            found = [report["run_id"] for report in await packet_studies(session, plan=plan)]
            opened = await packet_opened(session, found[0])
            shown = await call(session, "jarvis_get_run", {"run_id": found[0]})
            await call(session, "jarvis_record_conclusion", {"operation_id": "c-1", "run_id": found[0], "evidence_sha256": shown["evidence_sha256"], "conclusion": "inconclusive",
                                                             "rationale": "Three pairs are too few.", "revisit": "When more events are in the data."})
            found.append((await call(session, "jarvis_run_study", {"order_id": opened["order_id"], "dataset_id": "packet-v1", "partition": "holdout"}))["run_id"])
            gaps = {"question": "Do opening gaps of large companies close on the same day?", "hypothesis": "Gaps after no news close more often.", "market": ["equities"]}
            await call(session, "jarvis_create_profile", {"topic": "equity-events", "request": gaps, "operation_id": "p-1"})
            carry = {"question": "Does selling index volatility pay after a calm month?", "hypothesis": "Calm months are followed by overpaid options.", "market": ["listed-options"]}
            paused = await call(session, "jarvis_create_profile", {"topic": "index-options", "request": carry, "operation_id": "p-2"})
            await call(session, "jarvis_remember", {"operation_id": "p-3", "kind": "priority", "key": "priority", "value": "paused", "profile_id": paused["profile_id"]})
            return found
    runs = asyncio.run(studies())
    standing.withdraw(state, "run", runs[2], reason="The panel had a wrong date.", by="Ana Ortiz")
    stub = Stub(state)
    job = jobs.start(state, "j-1", "Does short-term momentum survive costs?", 3, evaluator=stub)["job"]["job_id"]
    jobs.propose(state, "j-2", job, "Buyers arrive late. Wrong if the mean is not above 0.", "$close/Ref($close,5)-1", evaluator=stub)
    jobs.propose(state, "j-3", job, "Calm coins pay. Its calculation fails.", "-Std($close,10)", evaluator=stub)
    jobs.propose(state, "j-4", job, HOSTILE, "$close/Mean($close,20)-1", evaluator=stub)
    return runs, job


def payloads(folder):
    for name in [name for name in os.environ if name.startswith("JARVIS_")]:
        del os.environ[name]
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)

    def save(name, found, error=None):
        assert (found["error"] or {}).get("code") == error, (name, found["error"])
        (folder / f"{name}.json").write_text(json.dumps(found, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        return found

    held = tempfile.mkdtemp()
    try:
        state = Path(held) / "state"
        state.mkdir()
        (first, second, bad, holdout), job = workspace(state, Path(held) / "data")
        from graph import service
        study = "study:" + first
        idea = next(one for one in service.expand(state, [study])["graph"]["nodes"] if one["kind"] == "idea")["id"]
        gap = service.search(state, "opening gaps", kinds=["idea"])["graph"]["nodes"][0]["id"]
        momentum = f"experiment:{job}/1"
        save("connect-none", service.connect(state, gap, momentum))
        save("research-only", service.search(state, limit=200))
        language = save("suggested", service.suggest(state, "m-1", "preference", "language", "Answer in German."))["item"]
        save("confirmed", service.decide(state, "m-2", language["item_id"], language["version"], "confirm"))
        question = service.suggest(state, "m-3", "question", "costs", "What if costs double?", about=[study])["item"]
        question = service.decide(state, "m-4", question["item_id"], question["version"], "confirm", at_host=True)["item"]
        excerpt = service.suggest(state, "m-5", "excerpt", "", HOSTILE, about=[momentum], source=SOURCE)["item"]
        save("corrected", service.correct(state, "m-6", question["item_id"], question["version"], "What if costs are three times as high?"))
        save("explain-corrected", service.explain(state, question["item_id"]))
        opinion = save("linked", service.link(state, "m-7", idea, momentum, "may_explain", "Both could be late buyers.", "person"))["item"]
        save("link-suggested", service.link(state, "m-8", gap, idea, "related_to", "Both are about events.", "model"))
        note = service.suggest(state, "m-17", "question", "", "Is this one still needed?")["item"]
        service.link(state, "m-9", gap, note["item_id"], "follow_up_of", "", "person")
        service.forget(state, "m-18", note["item_id"], note["version"])
        save("link-gone", service.expand(state, [gap]))
        save("link-unknown", service.link(state, "m-19", gap, "study:" + "f" * 32, "follow_up_of", "", "person"), "unknown_item")
        save("search", service.search(state, limit=200))
        save("search-words", service.search(state, "momentum"))
        save("search-none", service.search(state, "zebra"))
        save("search-cut", service.search(state, kinds=["study"], states=["current"], limit=1))
        save("expand", service.expand(state, [idea], depth=2, limit=200))
        save("explain-study", service.explain(state, study))
        save("explain-withdrawn", service.explain(state, "study:" + bad))
        save("explain-holdout", service.explain(state, "study:" + holdout))
        save("explain-link", service.explain(state, opinion["item_id"]))
        save("explain-memory", service.explain(state, excerpt["item_id"]))
        save("connect-records", service.connect(state, "study:" + second, "study:" + bad, limit=1))
        save("connect-withdrawn", service.connect(state, "study:" + bad, "dataset:packet-v2-early", limit=1))
        save("connect-link", service.connect(state, idea, momentum, limit=1))
        save("connect-suggested", service.connect(state, gap, momentum, limit=2))
        save("gaps", service.gaps(state, limit=200))
        save("items", service.items(state))
        save("items-next", service.items(state, limit=1, before=service.items(state, limit=1)["items"][0]["item_id"]))
        save("saved-by-person", service.suggest(state, "m-21", "question", "calm", "Does calm pay?", about=[study], said_by="person"))
        save("layout-saved", service.save_layout(state, "m-10", {"positions": {idea: {"x": 10, "y": 20, "pinned": True}, excerpt["item_id"]: {"x": 30, "y": 40, "pinned": False}}, "filters": {"kinds": ["idea", "study"]}, "view": {"x": 0, "y": 0, "zoom": 1.5}}, "morning"))
        save("changed", service.forget(state, "m-11", question["item_id"], question["version"]), "changed")
        save("forgotten", service.forget(state, "m-12", excerpt["item_id"], excerpt["version"]))
        save("forgotten-again", service.suggest(state, "m-5", "excerpt", "", HOSTILE, about=[momentum], source=SOURCE), "forgotten")
        save("layout", service.layout(state, "morning"))
        save("layouts", service.layouts(state))
        save("layout-deleted", service.delete_layout(state, "m-20", "morning"))
        save("operation-conflict", service.suggest(state, "m-3", "question", "costs", "Something else?"), "operation_conflict")
        save("unknown-id", service.explain(state, excerpt["item_id"]), "unknown_id")
        save("invalid-request", service.search(state, limit=0), "invalid_request")
        save("mode-too-high", service.set_mode(state, "m-13", "automatic"), "mode_too_high")
        save("settings", service.set_mode(state, "m-14", "manual"))
        save("mode-refuses", service.suggest(state, "m-15", "question", "x", "May I?"), "mode_refuses")
        service.set_mode(state, "m-16", "temporary")
        save("temporary-search", service.search(state, limit=200))
        save("temporary-items", service.items(state))
        os.environ["JARVIS_WORKSPACE"] = "other"
        save("other-workspace", service.items(state))
        os.environ[service.SWITCH] = "off"
        save("switched-off", service.search(state), "switched_off")
        del os.environ[service.SWITCH]
        save("empty", service.search(Path(held) / "nothing"))
        incompatible = {**service.search(Path(held) / "nothing"), "contract": "jarvis.memory/2"}
        save("incompatible", incompatible)
        from kit import gate
        governed = Path(held) / "governed"
        governed.mkdir()
        (governed / gate.MARK).write_text("{}", encoding="utf-8")
        save("policy-required", service.search(governed), "policy_required")
    finally:
        shutil.rmtree(held, ignore_errors=True)


if __name__ == "__main__":
    payloads(sys.argv[1])
