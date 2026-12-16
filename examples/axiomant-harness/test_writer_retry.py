import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from harness import Agent, CoderProgressEscalation, ModelError, ModelOutputLimit, WritePathDenied, operator_question_tool, tool


def patch_call(call_id, text):
    return {"tool_calls": [{"id": call_id, "function": {
        "name": "apply_patch", "arguments": '{"patch":"' + text + '"}'}}]}


class WriterRetryTest(unittest.TestCase):
    def test_test_reviewer_last_call_can_only_submit_verdict(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            agent = Agent("fixture", Path(directory) / "trace.jsonl", plain=True, model_call_budget=2)
            verdicts = []
            tools = {
                "read_diff": (tool("read_diff", "Read diff"), lambda: "test diff"),
                "submit_verdict": (tool("submit_verdict", "Submit verdict", "decision"), lambda decision: verdicts.append(decision)),
            }
            def request(role, turn, body):
                if turn == 1:
                    return {"tool_calls": [{"id": "1", "function": {"name": "read_diff", "arguments": "{}"}}]}
                self.assertEqual([item["function"]["name"] for item in body["tools"]], ["submit_verdict"])
                self.assertEqual(body["tool_choice"]["function"]["name"], "submit_verdict")
                return {"tool_calls": [{"id": "2", "function": {"name": "submit_verdict",
                                                                "arguments": '{"decision":"approve"}'}}]}
            with patch.object(agent, "request", side_effect=request):
                agent.run("test-reviewer", {}, tools, stop_after="submit_verdict")
            self.assertEqual(verdicts, ["approve"])

    def test_writer_retries_once_without_replaying_completed_tool_calls(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}
        ), contextlib.redirect_stdout(io.StringIO()):
            agent = Agent("fixture", Path(directory) / "trace.jsonl", plain=True)
            sent_system_prompts = []
            recoveries = []
            replies = iter([patch_call("one", "first"), ModelOutputLimit("length"),
                            patch_call("two", "second"), {"content": "done"}])
            patches = []

            def request(role, turn, body):
                sent_system_prompts.append(body["messages"][0]["content"])
                if "tool_choice" in body:
                    recoveries.append(body)
                reply = next(replies)
                if isinstance(reply, Exception):
                    raise reply
                return reply

            agent.request = request
            tools = {"apply_patch": (tool("apply_patch", "Write a patch", "patch"),
                                     lambda patch: patches.append(patch) or "applied")}
            self.assertEqual(agent.run("coder", {}, tools), "done")
            self.assertEqual(patches, ["first", "second"])
            self.assertNotIn("cut off", sent_system_prompts[1])
            self.assertIn("one small, complete change", sent_system_prompts[2])
            self.assertEqual(len(recoveries), 1)
            self.assertEqual(recoveries[0]["tool_choice"]["function"]["name"], "apply_patch")
            self.assertEqual(recoveries[0]["reasoning_effort"], "none")

    def test_test_engineer_gets_redirected_after_write_scope_denial(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            agent = Agent("fixture", Path(directory) / "trace.jsonl", plain=True)

            def denied(patch):
                raise WritePathDenied("Path gate denied lib/engine.js")

            def request(role, turn, body):
                if turn == 1:
                    self.assertIn("product implementation may be absent", body["messages"][0]["content"])
                    return patch_call("one", "outside scope")
                result = json.loads(body["messages"][-1]["content"])
                self.assertEqual(result["error"], "Path gate denied lib/engine.js")
                self.assertIn("Missing product code is expected", result["nextAction"])
                self.assertIn("do not try another product path", result["nextAction"])
                return {"content": "done"}

            agent.request = request
            tools = {"apply_patch": (tool("apply_patch", "Write a patch", "patch"), denied)}
            self.assertEqual(agent.run("test-engineer", {"allowedPaths": ["tests"]}, tools), "done")

    def test_recovery_stops_after_three_rejected_decisions(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            agent = Agent("fixture", Path(directory) / "trace.jsonl", plain=True)
            answers = []
            ask = operator_question_tool(answers.append)
            self.assertEqual(ask[0]["function"]["parameters"]["properties"]["options"]["type"], "array")
            ask[1](question="Next step?", options=["Retry once", "Pause"])
            self.assertEqual(answers[0]["options"], ["Retry once", "Pause"])
            with patch.object(agent, "request", return_value={"tool_calls": [{"id": "choice", "function": {
                "name": "ask_operator", "arguments": json.dumps({"question": "Next step?", "options": ["a" * 401]}),
            }}]}) as request:
                with self.assertRaisesRegex(ModelError, "three rejected decision calls.*Option 1 has 401"):
                    agent.run("planner-recovery", {}, {"ask_operator": ask}, stop_after=("ask_operator",))
            self.assertEqual(request.call_count, 3)
            self.assertEqual(len(answers), 1)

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

    def test_test_engineer_forces_append_in_each_recovery_and_resumes_normal_tools(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}
        ), contextlib.redirect_stdout(io.StringIO()):
            agent = Agent("fixture", Path(directory) / "trace.jsonl", plain=True)
            sent = []
            appended = []

            def append_call(call_id, text=None):
                return {"tool_calls": [{"id": call_id, "function": {"name": "append_test",
                        "arguments": json.dumps({"path": "tests/t.js", "text": text or call_id})}}]}

            larger_section = "ä" * 601
            replies = iter([ModelOutputLimit("length"), append_call("first"), ModelOutputLimit("length"),
                            append_call("second"), ModelOutputLimit("length"),
                            append_call("oversized-recovery", larger_section),
                            append_call("regular", larger_section), {"content": "done"}])

            def request(role, turn, body):
                sent.append(body)
                reply = next(replies)
                if isinstance(reply, Exception):
                    raise reply
                return reply

            agent.request = request
            tools = {
                "apply_patch": (tool("apply_patch", "Write patch", "patch"), lambda patch: self.fail()),
                "append_test": (tool("append_test", "Append test", "path", "text"),
                                lambda path, text: appended.append(text) or "appended"),
            }
            self.assertEqual(agent.run("test-engineer", {}, tools), "done")
            self.assertEqual(appended, ["first", "second", larger_section])
            for index in (1, 3, 5):
                self.assertEqual(sent[index]["reasoning_effort"], "none")
                self.assertEqual(sent[index]["tool_choice"]["function"]["name"], "append_test")
                self.assertEqual([item["function"]["name"] for item in sent[index]["tools"]], ["append_test"])
            self.assertNotIn("tool_choice", sent[-1])

    def test_model_call_budget_is_enforced_and_reported(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}
        ), contextlib.redirect_stdout(io.StringIO()):
            agent = Agent("fixture", Path(directory) / "trace.jsonl", plain=True, model_call_budget=2)
            tools = {"apply_patch": (tool("apply_patch", "Write a patch", "patch"), lambda patch: "applied")}
            with patch.object(agent, "request", side_effect=[patch_call("one", "first"), patch_call("two", "second")]) as request:
                with self.assertRaisesRegex(RuntimeError, "used all 2 model calls"):
                    agent.run("coder", {}, tools)
            self.assertEqual(request.call_count, 2)

    def test_progress_callback_can_extend_coder_once_without_replaying_patches(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}
        ), contextlib.redirect_stdout(io.StringIO()):
            agent = Agent("fixture", Path(directory) / "trace.jsonl", plain=True, model_call_budget=2)
            patches = []
            checkpoints = []
            tools = {"apply_patch": (tool("apply_patch", "Write patch", "patch"),
                                     lambda patch: patches.append(patch) or "applied")}

            def decide(recent, extra):
                checkpoints.append((recent, extra))
                self.assertEqual(patches, ["one", "two"])
                self.assertEqual(recent[-1]["toolResults"][0]["tool"], "apply_patch")
                self.assertEqual(extra, 2)
                return None

            responses = [patch_call("1", "one"), patch_call("2", "two"), {"content": "done"}]
            with patch.object(agent, "request", side_effect=responses):
                self.assertEqual(agent.run("coder", {}, tools, on_call_limit=decide), "done")
            self.assertEqual(len(checkpoints), 1)
            self.assertEqual(patches, ["one", "two"])

    def test_progress_escalation_stops_before_requesting_extra_call(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}
        ), contextlib.redirect_stdout(io.StringIO()):
            agent = Agent("fixture", Path(directory) / "trace.jsonl", plain=True, model_call_budget=1)
            tools = {"apply_patch": (tool("apply_patch", "Write patch", "patch"), lambda patch: "applied")}
            with patch.object(agent, "request", return_value=patch_call("1", "one")) as request:
                with self.assertRaisesRegex(CoderProgressEscalation, "repeated same failure"):
                    agent.run("coder", {}, tools, on_call_limit=lambda *_: "repeated same failure")
            self.assertEqual(request.call_count, 1)

    def test_unrecoverable_length_triggers_progress_review_before_budget_end(self):
        for outcome in ("resume", "declined", "truncated again"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as directory, patch.dict(
                os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}
            ), contextlib.redirect_stdout(io.StringIO()):
                agent = Agent("fixture", Path(directory) / "trace.jsonl", plain=True, model_call_budget=24)
                patches = []
                tools = {"apply_patch": (tool("apply_patch", "Write patch", "patch"),
                                         lambda patch: patches.append(patch) or "applied")}
                responses = [patch_call("1", "first"), ModelOutputLimit("length"), ModelOutputLimit("length")]
                if outcome == "resume":
                    responses.extend([patch_call("2", "second"), {"content": "done"}])
                elif outcome == "truncated again":
                    responses.append(ModelOutputLimit("length"))

                with patch.object(agent, "request", side_effect=responses) as request:
                    def decide(recent, extra):
                        self.assertEqual(request.call_count, 3)
                        self.assertEqual(extra, 6)
                        self.assertEqual(patches, ["first"])
                        self.assertEqual(recent[0]["toolResults"][0]["tool"], "apply_patch")
                        self.assertTrue(all(call["truncated"] for call in recent[1:]))
                        return "No evidence of progress" if outcome == "declined" else None

                    if outcome == "resume":
                        self.assertEqual(agent.run("coder", {}, tools, on_call_limit=decide), "done")
                        self.assertEqual(patches, ["first", "second"])
                    else:
                        error = "No evidence of progress" if outcome == "declined" else "during its extension"
                        with self.assertRaisesRegex(CoderProgressEscalation, error):
                            agent.run("coder", {}, tools, on_call_limit=decide)
                        self.assertEqual(patches, ["first"])

                    self.assertEqual(request.call_count, len(responses))
                    if outcome != "declined":
                        body = request.call_args_list[3].args[2]
                        self.assertEqual(body["tool_choice"]["function"]["name"], "apply_patch")
                        self.assertEqual(body["reasoning_effort"], "none")

    def test_progress_extension_retries_interrupted_edit_with_shorter_context(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}
        ), contextlib.redirect_stdout(io.StringIO()):
            agent = Agent("fixture", Path(directory) / "trace.jsonl", plain=True)
            edit = {"tool_calls": [{"id": "edit", "function": {
                "name": "edit_text", "arguments": json.dumps({"path": "index.html", "old_text": "",
                                                             "new_text": "<!doctype html>"})
            }}]}
            writes = []
            tools = {
                "apply_patch": (tool("apply_patch", "Apply patch", "patch"), lambda patch: "applied"),
                "edit_text": (tool("edit_text", "Edit file", "path", "old_text", "new_text"),
                              lambda path, old_text, new_text: writes.append(path) or "applied"),
            }
            responses = [patch_call("one", "first"), *[ModelOutputLimit("length")] * 3, edit, {"content": "done"}]
            with patch.object(agent, "request", side_effect=responses) as request:
                self.assertEqual(agent.run("coder", {"ticket": {"id": "PAC-1"}}, tools,
                                           on_call_limit=lambda *_: None), "done")
                compact = request.call_args_list[4].args[2]
                self.assertEqual(compact["tool_choice"]["function"]["name"], "edit_text")
                self.assertEqual(compact["reasoning_effort"], "none")
                self.assertIn("PAC-1", compact["messages"][1]["content"])
                self.assertIn("only a small scaffold", compact["messages"][2]["content"])
                self.assertNotIn("tool", [item["role"] for item in compact["messages"]])
                resumed = request.call_args_list[5].args[2]
                self.assertIn("tool", [item["role"] for item in resumed["messages"]])
            self.assertEqual(writes, ["index.html"])

    def test_test_engineer_can_submit_after_writing_on_the_last_regular_call(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}
        ), contextlib.redirect_stdout(io.StringIO()):
            agent = Agent("fixture", Path(directory) / "trace.jsonl", plain=True, model_call_budget=1)
            outcomes = []
            tools = {
                "apply_patch": (tool("apply_patch", "Write test", "patch"), lambda patch: outcomes.append(patch)),
                "submit_work": (tool("submit_work", "Submit work", "summary"), lambda summary: outcomes.append(summary)),
            }
            submit = {"tool_calls": [{"id": "submit", "function": {
                "name": "submit_work", "arguments": '{"summary":"ready for the red gate"}',
            }}]}

            def extend(calls, extra):
                self.assertEqual(outcomes, ["test code"])
                self.assertEqual(extra, 1)
                return None

            with patch.object(agent, "request", side_effect=[patch_call("one", "test code"), submit]) as request:
                agent.run("test-engineer", {}, tools, stop_after="submit_work", on_call_limit=extend)
                self.assertEqual(request.call_count, 2)
            self.assertEqual(outcomes, ["test code", "ready for the red gate"])
