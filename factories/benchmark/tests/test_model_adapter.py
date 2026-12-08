import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from benchmark.model_adapter import serve


class AdapterTests(unittest.TestCase):
    def test_revision_tool_result_is_delivered_and_usage_is_provider_metadata(self):
        task = {"type": "task", "model_version": "test-version", "max_rounds": 2}
        messages = iter([task, {"type": "tool_result", "output": "revision answer"}])
        sent = []

        def fake(config, model, history):
            self.assertEqual(model, "test-version")
            self.assertNotIn("private-setting", str(history))
            if not sent:
                reply = {"type": "tool_call", "name": "jarvis_get_skill", "arguments": {}, "id": "1"}
            else:
                self.assertIn("revision answer", history[-1]["content"])
                reply = {"type": "final", "answer": {"decision": "missing_input"}, "usage": {"made_up": 123}}
            return reply, {"prompt_tokens": 7, "completion_tokens": 2}

        serve({"endpoint": "private-setting"}, lambda: next(messages), sent.append, fake)
        self.assertEqual(sent[-1]["usage"], {"prompt_tokens": 14, "completion_tokens": 4})
