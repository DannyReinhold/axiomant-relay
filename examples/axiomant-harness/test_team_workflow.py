import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import harness
from team_workflow import scope_paths, validate_technical


def output(key, contract, path=None):
    return {"id": key, "contract": contract, **({"path": path} if path else {})}


DOMAIN = {"tickets": [{"id": "T1", "title": "Playable board", "specification": "Show pieces",
                       "userOutcome": "See starting pieces", "knowledge": "The board starts with pieces.",
                       "acceptance": [{"given": "new game", "when": "opened", "then": "pieces are visible"}]}]}
CONCEPT = {
    "architecture": "Browser UI serves the starting board.", "knowledge": "Source lives in src.",
    "image": "node:22",
    "steps": [
        {"id": "environment", "role": "devops", "task": "Provide the build manifest", "done": "Manifest present",
         "outputs": [output("manifest", "Pinned build tools", "package.json")]},
        {"id": "tests", "role": "test-engineer", "task": "Author the UI suite", "done": "Exercise initial state",
         "outputs": [output("suite", "Observable piece count", "tests/board.test.cjs")]},
        {"id": "test-review", "role": "test-reviewer", "task": "Review initial board coverage", "done": "Review recorded",
         "inputs": ["suite"], "reviews": "tests", "outputs": [output("testApproval", "Fixture review")]},
        {"id": "code", "role": "coder", "task": "Implement the board", "done": "Initial board renders",
         "inputs": ["testApproval"], "outputs": [output("board", "Board entry point", "src/index.html")]},
        {"id": "gate", "role": "verification", "task": "Run acceptance", "done": "Suite passes",
         "command": ["node", "--test", "tests/board.test.cjs"], "inputs": ["suite", "board"],
         "requiresFiles": ["tests/board.test.cjs", "src/index.html"], "onFailure": "code",
         "outputs": [output("gateEvidence", "Successful acceptance output")]},
        {"id": "review", "role": "reviewer", "task": "Review result", "done": "Review recorded",
         "inputs": ["board", "gateEvidence"], "reviews": "code", "covers": ["AC1"], "outputs": [output("approval", "Final review")]},
    ],
}


class TeamWorkflowTest(unittest.TestCase):
    def test_setup_cannot_consume_future_fixture_and_roles_are_fixed(self):
        for mutation in (
            lambda spec: spec["steps"][0].update(role="invented"),
            lambda spec: spec["steps"][1]["outputs"][0].update(path="src/test.js"),
            lambda spec: spec["steps"].insert(0, {"id": "setup", "role": "verification", "task": "Check setup",
                 "done": "Fixture exists", "command": ["node", "--check", "tests/board.test.cjs"],
                 "requiresFiles": ["tests/board.test.cjs"], "outputs": [output("setupReport", "Ready")]}),
        ):
            concept = json.loads(json.dumps(CONCEPT))
            mutation(concept)
            with self.assertRaises(ValueError):
                validate_technical(concept, criteria={"AC1"})
        self.assertEqual(scope_paths("coder"), ("src",))
        self.assertIn("Dockerfile", scope_paths("devops"))
        self.assertIn("README.md", scope_paths("documentation-writer"))

    def test_cli_default_plans_approves_resumes_and_publishes_knowledge(self):
        calls = []
        code_calls = 0

        def run(agent, role, context, tools, **kwargs):
            nonlocal code_calls
            calls.append(role)
            if role == "planner":
                self.assertTrue(context["teamPlanning"])
                self.assertNotIn("draft_ticket", tools)
                tools["plan_team"][1]("Build a board with starting pieces.")
            elif role == "domain-expert":
                tools["submit_domain_concept"][1](json.dumps(DOMAIN))
            elif role == "technical-expert":
                self.assertNotIn("conversation", context)
                tools["submit_technical_concept"][1](json.dumps(CONCEPT))
            else:
                self.assertNotIn("ticket", context)
                self.assertNotIn("conversation", context)
                if role == "devops":
                    tools["edit_text"][1]("package.json", "", "{}\n")
                elif role == "test-engineer":
                    with self.assertRaises(Exception) as denied:
                        tools["edit_text"][1]("src/wrong.js", "", "product")
                    self.assertIn("denied", str(denied.exception))
                    tools["edit_text"][1]("tests/board.test.cjs", "", "/* board test */\n")
                elif role == "coder":
                    code_calls += 1
                    if code_calls == 2:
                        raise KeyboardInterrupt
                    if code_calls == 3:
                        self.assertIn("No pieces", context["feedback"])
                        tools["edit_text"][1]("src/index.html", "draft", "<div>pieces</div>")
                    else:
                        tools["edit_text"][1]("src/index.html", "", "draft\n")
                        tools["edit_text"][1]("src/infrastructure/view.js", "", "export {};\n")
                elif role == "test-reviewer":
                    self.assertNotIn("edit_text", tools)
                    self.assertEqual(tools["list_files"][1](), "tests/board.test.cjs")
                if "submit_verdict" in tools:
                    tools["submit_verdict"][1]("approve", "Verified")
                else:
                    tools["submit_work"][1]("Assignment delivered")
            return "OK"

        checks = iter([{"exitCode": 1, "log": "No pieces"}, {"exitCode": 0, "log": "All tests passed"}])
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory).resolve()
            harness.current_repository(repo)
            args = ["harness.py", "--repository", str(repo), "--model", "fixture", "--plain"]
            with patch("sys.argv", args), patch.object(harness.Agent, "run", autospec=True, side_effect=run), \
                    patch.object(harness.Workspace, "verify", side_effect=lambda: next(checks)), \
                    patch.object(harness.Workspace, "preflight", return_value={"status": "passed"}), \
                    patch("builtins.input", side_effect=[
                        "Plan the new board", "/approve T1", "", "/quit",
                        "/approve T1", "/apply T1", "/quit",
                    ]), contextlib.redirect_stdout(io.StringIO()) as terminal:
                harness.main()
                harness.main()
            state = json.loads((repo / ".git/axiomant-harness/state.json").read_text())
            self.assertEqual(state["approved"], ["T1"], terminal.getvalue())
            self.assertEqual((repo / "src/index.html").read_text(), "<div>pieces</div>\n")
            self.assertIn("All tests passed", (repo / ".axiomant/knowledge/domain/T1.md").read_text())
        self.assertEqual(calls, ["planner", "domain-expert", "technical-expert", "devops", "test-engineer",
                                 "test-reviewer", "coder", "coder", "coder", "reviewer"])
