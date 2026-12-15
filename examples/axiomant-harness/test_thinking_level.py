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

    def test_role_profile_routes_the_request_without_logging_its_key(self):
        requests = []
        response_body = b'{"choices":[{"message":{"content":"done"}}]}'

        def open_request(request, timeout):
            requests.append((request.full_url, request.get_header("Authorization"), json.loads(request.data)))
            response = io.BytesIO(response_body)
            response.status = 200
            response.headers = Message()
            response.headers["Content-Type"] = "application/json"
            return response

        with tempfile.TemporaryDirectory() as output, patch.dict(
            "os.environ", {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1", "TEST_ROLE_MODEL_KEY": "role-secret"}
        ), patch("harness.urlopen", side_effect=open_request), contextlib.redirect_stdout(io.StringIO()):
            trace = Path(output) / "trace.jsonl"
            agent = Agent("qwen4", trace, stream=False, plain=True, reasoning_budget=8192)
            agent.model_profiles["review"] = {"model": "review-model", "endpoint": "https://example.com/v1/chat/completions",
                                             "keyEnv": "TEST_ROLE_MODEL_KEY"}
            agent.role_profiles["reviewer"] = "review"
            body = {"model": "qwen4", "messages": [{"role": "user", "content": "question"}]}
            agent.request("reviewer", 1, body.copy())
            agent.request("coder", 1, body.copy())
            self.assertNotIn("role-secret", trace.read_text(encoding="utf-8"))
        self.assertEqual(requests[0][:2], ("https://example.com/v1/chat/completions", "Bearer role-secret"))
        self.assertEqual(requests[0][2]["model"], "review-model")
        self.assertNotIn("thinking_budget_tokens", requests[0][2])
        self.assertEqual(requests[1][0], "http://127.0.0.1:1")
        self.assertEqual(requests[1][2]["model"], "qwen4")
