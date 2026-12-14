import contextlib
from email.message import Message
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from harness import Agent


class ThinkingLevelTest(unittest.TestCase):
    def test_wire_requests_use_low_by_default_and_allow_provider_setting(self):
        requests = []
        response_body = b'{"choices":[{"message":{"content":"done"}}]}'

        def open_request(request, timeout):
            requests.append(json.loads(request.data))
            response = io.BytesIO(response_body)
            response.status = 200
            response.headers = Message()
            response.headers["Content-Type"] = "application/json"
            return response

        with tempfile.TemporaryDirectory() as output, patch.dict(
            "os.environ", {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}
        ), patch("harness.urlopen", side_effect=open_request), contextlib.redirect_stdout(io.StringIO()):
            agent = Agent("fixture", Path(output) / "trace.jsonl", stream=False, plain=True)
            body = {"model": "fixture", "messages": [{"role": "user", "content": "question"}]}
            agent.request("planner", 1, body.copy())
            agent.reasoning_budget = 8192
            agent.thinking_level = "high"
            agent.request("planner-compaction", 1, body.copy())
            agent.request("planner-compaction", 2, {**body, "reasoning_effort": "none"})
            agent.thinking_level = "provider"
            agent.request("security", 1, body.copy())

        self.assertEqual(requests[0]["reasoning_effort"], "low")
        self.assertEqual(requests[0]["max_tokens"], 65536)
        self.assertEqual(agent.budget.window, 131072)
        self.assertEqual(requests[1]["reasoning_effort"], "high")
        self.assertEqual(requests[1]["thinking_budget_tokens"], 8192)
        self.assertEqual(requests[2]["thinking_budget_tokens"], 0)
        self.assertEqual(requests[2]["reasoning_effort"], "none")
        self.assertEqual(requests[2]["max_tokens"], agent.budget.reserve)
        self.assertNotIn("reasoning_effort", requests[3])
