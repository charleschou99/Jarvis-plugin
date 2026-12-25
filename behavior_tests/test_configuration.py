"""The configuration fingerprint: complete, honest about what it cannot see, and kept with model-produced work."""
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kit import configuration, engine, research
from kit.model import ModelProvider
from kit.store import Journal, read

STATED = {"model": "scripted-1", "model_revision": "scripted-1-20260101", "provider": "http://127.0.0.1/v1",
          "routing": "direct", "fallback": "none", "sampling": {"temperature": 0, "max_tokens": 100},
          "system_prompts": {"lead": "Act as a reviewer.\nBe exact."}, "task_prompts": "Answer the task.",
          "examples": ["One example.\nTwo lines."], "skills": {"study": "Read the brief.\n" * 30, "outsmart": "Challenge it.\n" * 30},
          "tools": {"jarvis_recall": {"description": "Read findings.", "inputSchema": {"type": "object"}},
                    "jarvis_get_run": {"description": "Read a run. " * 30}},
          "server_instructions": "Use Jarvis.\nCite evidence.", "retrieval_policy": {"kit/retrieval.py": "FLOOR = 1\n"},
          "client": "scripted-client", "client_version": "1.0"}
PACKET = read(ROOT / "examples/packet.json")
REPLAY = read(ROOT / "examples/discovery-replay.json")


def leaves(value, path=()):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from leaves(item, (*path, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from leaves(item, (*path, index))
    else:
        yield path, value


def replaced(value, path, new):
    if not path:
        return new
    copy = value.copy()
    copy[path[0]] = replaced(value[path[0]], path[1:], new)
    return copy


class FingerprintTests(unittest.TestCase):
    def test_one_character_in_any_part_changes_the_digest_and_names_the_part(self):
        self.assertEqual(set(STATED), set(configuration.PARTS))
        before = configuration.fingerprint(STATED)
        self.assertTrue(before["can_qualify"])
        for path, value in leaves(STATED):
            with self.subTest(path=path):
                new = value + 1 if isinstance(value, int) else value[:-1] + ("x" if value[-1] != "x" else "y")
                after = configuration.fingerprint(replaced(STATED, path, new))
                self.assertNotEqual(after["sha256"], before["sha256"])
                self.assertEqual([name.partition(":")[0] for name in configuration.changed(before, after)], [path[0]])
        after = configuration.fingerprint(replaced(STATED, ("skills", "study"), STATED["skills"]["study"] + "x"))
        self.assertEqual(configuration.changed(before, after), ["skills: study"])
        after = configuration.fingerprint(replaced(STATED, ("client",), STATED["client"] + " "))
        self.assertEqual(configuration.changed(before, after), ["client"])

    def test_line_endings_do_not_count(self):
        for ending in ("\r\n", "\r"):
            other = json.loads(json.dumps(STATED).replace("\\n", json.dumps(ending)[1:-1]))
            self.assertNotEqual(other, STATED)
            self.assertEqual(configuration.fingerprint(other), configuration.fingerprint(STATED))

    def test_a_part_nobody_stated_is_listed_as_unknown(self):
        whole = configuration.fingerprint(STATED)
        for part in configuration.PARTS:
            for missing in ({key: value for key, value in STATED.items() if key != part}, {**STATED, part: None},
                            {**STATED, part: " "}, {**STATED, part: {}}):
                found = configuration.fingerprint(missing)
                self.assertEqual((found["parts"][part]["state"], found["unknown"], found["can_qualify"]), ("unknown", [part], False))
                self.assertNotEqual(found["sha256"], whole["sha256"])
        found = configuration.fingerprint({**STATED, "tools": configuration.NotUsed})
        self.assertTrue(found["can_qualify"])
        self.assertNotIn(found["sha256"], (whole["sha256"], configuration.fingerprint({**STATED, "tools": None})["sha256"]))
        with self.assertRaisesRegex(ValueError, "temperature"):
            configuration.fingerprint({**STATED, "temperature": 0})

    def test_only_a_date_or_a_content_hash_fixes_a_revision(self):
        for name in ("gpt-5-2025-08-07", "claude-sonnet-4-20250514", "llama3@sha256:" + "a" * 64, "model@" + "b" * 12):
            self.assertTrue(configuration.exact_revision(name), name)
        for name in ("gpt-5", "claude-latest", "gpt-4-0613", "model-20261399", "model-120250514", "model@main", "", None, 5):
            self.assertFalse(configuration.exact_revision(name), name)
        unknown = configuration.Unknown
        self.assertEqual(configuration.revision("gpt-5", ["gpt-5-2025-08-07"] * 2), "gpt-5-2025-08-07")
        self.assertEqual(configuration.revision("gpt-5-2025-08-07"), "gpt-5-2025-08-07")
        for requested, served in (("gpt-5", ()), ("gpt-5", ["gpt-5"]), ("gpt-5", ["gpt-5-2025-08-07", "gpt-5-2025-09-01"]),
                                  ("gpt-5-2025-08-07", ["gpt-5-2025-09-01"])):
            found = configuration.revision(requested, served)
            self.assertIsInstance(found, unknown)
            self.assertIn("unknown revision", found.reason)


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)

    def discover(self, model="gpt-5", served="gpt-5-2025-08-07", answers=None):
        """A scripted provider. Nothing leaves this process."""
        answers = iter(answers or (REPLAY["lead"], REPLAY["challenge"]))

        def opener(request, timeout):
            choice = {"finish_reason": "stop", "message": {"content": json.dumps(next(answers))}}
            return io.BytesIO(json.dumps({"choices": [choice], **({"model": served} if served else {})}).encode())

        provider = ModelProvider("", model, url="http://user:hidden@127.0.0.1:1/v1", opener=opener)
        with patch.object(research, "provider", return_value=provider):
            result = engine.operate(self.state, "discovery", packet=PACKET, fixture=None, topic="index-options")
        db = Journal(self.state)
        self.addCleanup(db.db.close)
        return result, db.get(result["run_id"])

    def test_model_produced_discovery_keeps_its_configuration(self):
        result, stored = self.discover()
        self.assertEqual(result["status"], "ok", result["output"])
        kept = stored["output"].get("configuration")
        self.assertIsNotNone(kept, "The discovery does not say which configuration produced it.")
        self.assertEqual(stored["telemetry"]["configuration"], kept)
        self.assertNotIn("model_revision", kept["unknown"])
        self.assertIn("routing", kept["unknown"])
        self.assertFalse(kept["can_qualify"])
        self.assertNotIn("hidden", json.dumps(stored))
        again, _ = self.discover()
        self.assertEqual(again["output"]["configuration"]["sha256"], kept["sha256"])

    def test_a_silent_alias_change_shows(self):
        first = self.discover()[0]["output"]["configuration"]
        moved = self.discover(served="gpt-5-2025-09-01")[0]["output"]["configuration"]
        self.assertNotEqual(first["sha256"], moved["sha256"])
        self.assertEqual([name for name in first["parts"] if first["parts"][name] != moved["parts"][name]], ["model_revision"])
        for model, served in (("gpt-5", None), ("gpt-5", "gpt-5"), ("gpt-5-2025-08-07", "gpt-5-2025-09-01")):
            self.assertIn("model_revision", self.discover(model, served)[0]["output"]["configuration"]["unknown"])

    def test_a_failed_call_still_names_its_configuration(self):
        result, stored = self.discover(answers=({"thesis": ""}, {"assessment": "", "alternative": None}))
        self.assertEqual(result["status"], "failed")
        self.assertIn("configuration", stored["telemetry"])

    def test_a_skill_edited_during_the_calls_does_not_change_what_was_sent(self):
        before = self.discover()[0]["output"]["configuration"]
        original, reads = Path.read_text, []

        def edited(path, *args, **kwargs):
            text = original(path, *args, **kwargs)
            reads.append(path)
            # Each guide is read twice before the first call. Any later read sees the edit.
            return text + "x" if path.name == "SKILL.md" and reads.count(path) > 2 else text

        with patch.object(Path, "read_text", edited):
            self.assertEqual(self.discover()[0]["output"]["configuration"], before)

    def test_a_changed_skill_is_named(self):
        provider = ModelProvider("", "gpt-5-2025-08-07", url="http://127.0.0.1:1/v1")
        before = research.discovery_configuration(provider)
        original = Path.read_text

        def edited(path, *args, **kwargs):
            text = original(path, *args, **kwargs)
            return text + "x" if path.parent.name == "outsmart" else text

        with patch.object(Path, "read_text", edited):
            after = research.discovery_configuration(provider)
        self.assertEqual(configuration.changed(before, after), ["system_prompts: outsmart", "skills: outsmart"])

    def test_a_changed_setting_is_named(self):
        provider = ModelProvider("", "gpt-5-2025-08-07", url="http://127.0.0.1:1/v1")
        before = research.discovery_configuration(provider)
        with patch.object(ModelProvider, "SETTINGS", {**ModelProvider.SETTINGS, "max_tokens": 6001}):
            self.assertEqual(configuration.changed(before, research.discovery_configuration(provider)), ["sampling"])

    def test_a_replay_claims_no_model_configuration(self):
        result = engine.operate(self.state, "discovery", packet=PACKET, fixture=ROOT / "examples/discovery-replay.json",
                                topic="index-options")
        self.assertEqual(result["status"], "ok")
        self.assertNotIn("configuration", result["output"])


if __name__ == "__main__":
    unittest.main()
