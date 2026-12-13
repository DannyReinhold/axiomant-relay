import subprocess
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from harness import VerificationEnvironmentError, Workspace, implementation


class VerificationTest(unittest.TestCase):
    def setUp(self):
        self.workspace = Workspace(Path("workspace"), "node:22-bookworm-slim", ["node", "--test", "tests/game.test.js"])

    def test_preflight_missing_node_stops_before_agent_call(self):
        agent = Mock()
        result = subprocess.CompletedProcess([], 127, stdout="", stderr="relay-verifier-missing\n")
        with patch("harness.subprocess.run", return_value=result) as run:
            with self.assertRaisesRegex(VerificationEnvironmentError, "'node' is unavailable in node:22-bookworm-slim"):
                implementation(agent, self.workspace, "base", {"owners": {"game": {}}}, {"owner": "game"})
        agent.run.assert_not_called()
        agent.event.assert_called_once()
        args = run.call_args.args[0]
        self.assertIn("node:22-bookworm-slim", args)
        self.assertNotIn("--mount", args)
        self.assertEqual(args[-2:], ["relay-verify", "node"])

    def test_preflight_passes_exact_settings_to_first_role(self):
        agent = Mock()
        agent.run.side_effect = RuntimeError("stop after inspecting role input")
        with patch("harness.subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout="", stderr="")):
            with self.assertRaisesRegex(RuntimeError, "inspecting role input"):
                implementation(agent, self.workspace, "base",
                               {"owners": {"game": {"tests": ["tests/game.test.js"]}}}, {"owner": "game"})
        role, context, _ = agent.run.call_args.args
        self.assertEqual(role, "test-engineer")
        self.assertEqual(context["verification"], {"image": "node:22-bookworm-slim", "preflight": "passed",
                                                   "command": ["node", "--test", "tests/game.test.js"],
                                                   "network": "disabled"})

    def test_ordinary_red_test_is_returned_to_agent(self):
        result = subprocess.CompletedProcess([], 1, stdout="assertion failed", stderr="")
        with patch("harness.subprocess.run", return_value=result) as run:
            self.assertEqual(self.workspace.verify(), {"exitCode": 1, "log": "assertion failed"})
        args = run.call_args.args[0]
        self.assertIn("--mount", args)
        self.assertEqual(args[-3:], ["node", "--test", "tests/game.test.js"])


class CoderGateTest(unittest.TestCase):
    def setUp(self):
        self.agent = Mock()
        self.workspace = Mock()
        self.workspace.verification_settings.return_value = {"image": "fixture", "command": ["test"], "network": "disabled"}
        self.workspace.preflight.return_value = {"status": "passed"}
        self.workspace.changes.return_value = ["fixture"]
        self.workspace.git.side_effect = lambda *args: "commit" if args == ("rev-parse", "HEAD") else ""
        self.roles = []
        self.feedback = []

    def implementation(self, codes, *, rerun=False):
        self.workspace.verify.side_effect = [{"exitCode": code, "log": f"log {code}"} for code in codes]

        def run(role, context, tools):
            self.roles.append(role)
            if role in ("test-reviewer", "reviewer"):
                self.assertIn("verify", tools)
                self.assertNotIn("apply_patch", tools)
                if role == "reviewer":
                    self.assertEqual(context["verificationGate"]["exitCode"], 0)
                    if rerun and self.roles.count("reviewer") == 1:
                        self.assertEqual(tools["verify"][1]()["exitCode"], 1)
                        return ""
                tools["submit_verdict"][1](decision="approve", findings="OK")
            if role == "coder":
                self.feedback.append(context["feedback"])
            return "finished"

        self.agent.run.side_effect = run
        return implementation(self.agent, self.workspace, "base",
                              {"owners": {"game": {"tests": ["tests"], "implementation": ["index.html"]}}},
                              {"id": "TICKET-1", "owner": "game"})

    def test_red_gate_returns_log_to_coder_before_reviewer_runs(self):
        self.assertEqual(self.implementation([1, 0]), "commit")
        self.assertEqual(self.roles, ["test-engineer", "test-reviewer", "coder", "coder", "reviewer"])
        self.assertEqual(self.feedback[1], {"source": "verificationGate", "exitCode": 1, "log": "log 1"})
        self.assertEqual(self.workspace.verify.call_count, 2)

    def test_persistently_red_gate_stops_after_two_repairs(self):
        with self.assertRaisesRegex(ValueError, "still failing after three Coder attempts"):
            self.implementation([1, 1, 1])
        self.assertEqual(self.roles.count("coder"), 3)
        self.assertNotIn("reviewer", self.roles)

    def test_reviewer_rerun_failure_routes_back_to_coder(self):
        self.assertEqual(self.implementation([0, 1, 0], rerun=True), "commit")
        self.assertEqual(self.roles[-4:], ["coder", "reviewer", "coder", "reviewer"])
        self.assertEqual(self.feedback[1]["exitCode"], 1)

    def test_resume_final_review_skips_test_coder_and_gate(self):
        state = {"stage": "reviewer", "head": "verified", "testCommit": "tested",
                 "testAttempts": 1, "coderAttempts": 3, "report": "coder finished",
                 "gate": {"exitCode": 0, "log": "passed"}}
        project = {"owners": {"game": {"tests": ["tests"], "implementation": ["index.html"]}}}

        def review(role, context, tools):
            self.assertEqual(role, "reviewer")
            self.assertEqual(context["verificationGate"], state["gate"])
            tools["submit_verdict"][1](decision="approve", findings="OK")

        self.agent.run.side_effect = review
        saved = []
        self.assertEqual(implementation(self.agent, self.workspace, "base", project, {"owner": "game"},
                                        resume=state, save_checkpoint=saved.append), "verified")
        self.agent.run.assert_called_once()
        self.workspace.git.assert_called_once_with("reset", "--hard", "verified")
        self.workspace.verify.assert_not_called()
        self.assertEqual(saved[-1]["stage"], "complete")
        self.assertEqual(saved[-1]["coderAttempts"], 3)
