import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from execution_plan import confirm_execution, validated_execution_plan
import harness


PLAN = {"implementation": ["index.html"], "tests": ["tests/game.test.js"],
        "image": "node:22-bookworm-slim", "verificationCommand": ["node", "--test", "tests/game.test.js"]}
TICKET = {"id": "PACMAN-001", "owner": "pacman-game", "title": "Playable maze"}


class ExecutionApprovalTest(unittest.TestCase):
    def test_plan_rejects_broad_or_unsafe_paths_and_option_like_images(self):
        for overrides in ({"implementation": ["."]}, {"tests": ["INDEX.HTML"]},
                          {"implementation": [".Git/config"]}, {"tests": []},
                          {"image": "--privileged"}, {"verificationCommand": "node --test"}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                validated_execution_plan(PLAN | overrides, TICKET)

    def test_interrupted_confirmation_does_not_accept_default(self):
        for interruption in (EOFError, KeyboardInterrupt):
            with self.subTest(interruption=interruption), patch("builtins.input", side_effect=interruption):
                self.assertFalse(confirm_execution("PACMAN-001"))

    def test_invalid_confirmation_is_asked_again(self):
        with patch("builtins.input", side_effect=["maybe", "YeS"]) as prompt, contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(confirm_execution("PACMAN-001"))
        self.assertEqual(prompt.call_count, 2)

    def test_open_session_requires_confirmation_before_implementation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = Path(temp_dir) / "repo"
            repo.mkdir()
            harness.command(["git", "-C", str(repo), "init"])
            harness.command(["git", "-C", str(repo), "-c", "user.name=Test", "-c",
                             "user.email=test@example.com", "commit", "--allow-empty", "-m", "Start"])
            base = harness.command(["git", "-C", str(repo), "rev-parse", "HEAD"]).strip()
            out = Path(temp_dir) / "session"
            out.mkdir()
            state = out / "state.json"
            state.write_text(json.dumps({"drafts": {TICKET["id"]: TICKET}}), encoding="utf-8")
            cmdline = ["harness.py", "--repository", str(repo), "--base", base,
                       "--model", "fixture", "--out", str(out), "--plain"]

            def implement(agent, workspace, initial, project, ticket):
                self.assertEqual(workspace.image, PLAN["image"])
                self.assertEqual(workspace.verification, PLAN["verificationCommand"])
                self.assertEqual(project["owners"][TICKET["owner"]]["implementation"], ["index.html"])
                self.assertEqual(json.loads(state.read_text())["executionPlans"][TICKET["id"]]["base"], base)
                return initial

            with patch.dict(os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}), patch(
                "sys.argv", cmdline
            ), patch("harness.propose_execution", return_value=PLAN), patch(
                "harness.implementation", side_effect=implement
            ) as implementation, patch("builtins.input", side_effect=[
                "/approve PACMAN-001", "n", "/approve PACMAN-001", "", "/quit",
            ]), contextlib.redirect_stdout(io.StringIO()) as output:
                harness.main()

            implementation.assert_called_once()
            self.assertIn("Execution cancelled", output.getvalue())
            self.assertEqual(json.loads(state.read_text())["approved"], [TICKET["id"]])
