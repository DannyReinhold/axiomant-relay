import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from harness import Agent, ModelOutputLimit, tool


def patch_call(call_id, text):
    return {"tool_calls": [{"id": call_id, "function": {
        "name": "apply_patch", "arguments": '{"patch":"' + text + '"}'}}]}


class WriterRetryTest(unittest.TestCase):
    def test_writer_retries_once_without_replaying_completed_tool_calls(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}
        ), contextlib.redirect_stdout(io.StringIO()):
            agent = Agent("fixture", Path(directory) / "trace.jsonl", plain=True)
            sent_system_prompts = []
            replies = iter([patch_call("one", "first"), ModelOutputLimit("length"),
                            patch_call("two", "second"), {"content": "done"}])
            patches = []

            def request(role, turn, body):
                sent_system_prompts.append(body["messages"][0]["content"])
                reply = next(replies)
                if isinstance(reply, Exception):
                    raise reply
                return reply

            agent.request = request
            tools = {"apply_patch": (tool("apply_patch", "Write a patch", "patch"),
                                     lambda patch: patches.append(patch) or "applied")}
            self.assertEqual(agent.run("test-engineer", {}, tools), "done")
            self.assertEqual(patches, ["first", "second"])
            self.assertNotIn("cut off", sent_system_prompts[1])
            self.assertIn("one small, complete change", sent_system_prompts[2])

    def test_second_length_stop_is_reported(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}
        ), contextlib.redirect_stdout(io.StringIO()):
            agent = Agent("fixture", Path(directory) / "trace.jsonl", plain=True)
            with patch.object(agent, "request", side_effect=ModelOutputLimit("length")) as request:
                tools = {"apply_patch": (tool("apply_patch", "Write a patch", "patch"), lambda patch: None)}
                with self.assertRaises(ModelOutputLimit):
                    agent.run("coder", {}, tools)
            self.assertEqual(request.call_count, 2)
