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
