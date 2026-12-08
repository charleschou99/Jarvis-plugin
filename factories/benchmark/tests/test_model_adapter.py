import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

FACTORIES = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(FACTORIES))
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


    def test_cli_round_trips_utf8_with_ascii_inherited_stdio(self):
        marker = "東京 🧪"
        launcher = textwrap.dedent("""\
            import io, json, runpy, sys, urllib.request

            def fake(request, timeout):
                user_message = json.loads(request.data)["messages"][-1]["content"]
                answer = {"echo": json.loads(user_message)["marker"]}
                response = {"type": "final", "answer": answer}
                choice = {"finish_reason": "stop", "message": {"content": json.dumps(response)}}
                return io.BytesIO(json.dumps({"choices": [choice]}).encode("utf-8"))

            urllib.request.urlopen = fake
            adapter, sys.argv = sys.argv[1], sys.argv[1:]
            runpy.run_path(adapter, run_name="__main__")
        """)
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "config.json"
            config.write_text('{"endpoint":"http://127.0.0.1/provider"}', encoding="utf-8")
            task = {"type": "task", "model_version": "fixture", "max_rounds": 0, "marker": marker}
            result = subprocess.run(
                [sys.executable, "-c", launcher, str(FACTORIES / "benchmark" / "model_adapter.py"), str(config)],
                input=(json.dumps(task, ensure_ascii=False) + "\n").encode("utf-8"),
                env={**os.environ, "PYTHONIOENCODING": "ascii"}, capture_output=True, timeout=5,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(marker.encode("utf-8"), result.stdout)
        self.assertEqual(json.loads(result.stdout)["answer"], {"echo": marker})
