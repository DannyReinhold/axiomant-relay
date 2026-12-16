from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

from execution_plan import validated_execution_plan
from harness import PlannerEscalation, Workspace, WriterProgressEscalation, implementation
from verification_contract import acceptance_evidence, uncovered_node_tests


class VerificationContractTest(unittest.TestCase):
    def test_scaffold_smoke_cannot_be_approved_as_acceptance(self):
        plan = {"implementation": ["index.html"], "tests": ["tests"], "image": "node:22",
                "verificationCommand": ["node", "-e", "require('fs').statSync('index.html')"]}
        with self.assertRaisesRegex(ValueError, "test runner"):
            validated_execution_plan(plan, {})
        validated_execution_plan({**plan, "tests": []}, {"kind": "bootstrap"})
        validated_execution_plan({**plan, "tests": []}, {"kind": "direct"})
        with self.assertRaisesRegex(ValueError, "test filters"):
            validated_execution_plan({**plan, "verificationCommand": ["node", "--test", "--test-only"]}, {})

    def test_execution_evidence_uses_actual_test_counts(self):
        self.assertEqual(acceptance_evidence("Error: missing index.html"), 0)
        self.assertEqual(acceptance_evidence("# tests 2\n# skipped 1\n# todo 1\n"), 0)
        self.assertEqual(acceptance_evidence("    Tests  1 failed | 4 passed (5)\n"), 5)
        self.assertEqual(uncovered_node_tests(
            ["node", "--test", "tests/old.test.js"], ["tests/new.test.js"]), ["tests/new.test.js"])
        self.assertEqual(uncovered_node_tests(
            ["node", "--test", "tests"], ["tests/new.test.js"]), [])

    @unittest.skipUnless(shutil.which("node"), "Node.js is unavailable")
    def test_red_gate_runs_new_tests_and_green_gate_reruns_them(self):
        self.run_ticket(["node", "--test", "tests/feature.test.cjs"], expect_complete=True)

    @unittest.skipUnless(shutil.which("node"), "Node.js is unavailable")
    def test_smoke_red_in_saved_workflow_goes_to_recovery(self):
        self.run_ticket(["node", "-e", "require('fs').statSync('index.html')"], expect_complete=False)

    @unittest.skipUnless(shutil.which("node"), "Node.js is unavailable")
    def test_test_budget_recovery_resumes_staged_tests_without_duplicate_changes(self):
        self.run_ticket(["node", "--test", "tests/feature.test.cjs"], expect_complete=True, exhaust_test=True)

    def run_ticket(self, command, *, expect_complete, exhaust_test=False):
        roles = []
        checks = []

        class NodeFixture(Workspace):
            def preflight(self):
                return {"status": "passed"}

            def verify(self):
                completed = subprocess.run(self.verification, cwd=self.path,
                                           capture_output=True, text=True, timeout=10)
                checks.append(completed.returncode)
                return {"exitCode": completed.returncode, "log": completed.stdout + completed.stderr}

        with tempfile.TemporaryDirectory() as directory:
            workspace = NodeFixture(Path(directory), "fixture", command)
            workspace.git("init")
            workspace.git("-c", "user.name=Test", "-c", "user.email=test@example.com",
                          "commit", "--allow-empty", "-m", "Start")
            base = workspace.git("rev-parse", "HEAD").strip()
            project = {"owners": {"game": {"tests": ["tests"], "implementation": ["index.html"]}}}
            ticket = {"id": "T", "owner": "game", "userOutcome": "Open the board"}

            def run(role, context, tools, **options):
                roles.append(role)
                if role == "test-engineer":
                    if roles.count(role) == 2:
                        self.assertIn("saved from this unfinished attempt", context["resumeGuidance"])
                        self.assertTrue((workspace.path / "tests/feature.test.cjs").exists())
                        tools["submit_work"][1](summary="Saved board assertion")
                        return
                    tools["append_test"][1](path="tests/feature.test.cjs", text=(
                        "require('node:test')('board is usable', () => {\n"
                        "  require('node:assert').match(require('fs').readFileSync('index.html', 'utf8'), /board/);\n"
                        "});\n"
                    ))
                    if exhaust_test:
                        raise WriterProgressEscalation("fixture budget reached after a successful test edit")
                    tools["submit_work"][1](summary="Board assertion")
                elif role == "coder":
                    tools["edit_text"][1](path="index.html", old_text="", new_text="<main>board</main>")
                    tools["submit_work"][1](summary="Board implemented")
                elif role.endswith("reviewer"):
                    self.assertEqual(context["verificationGate"]["testsExecuted"], 1)
                    tools["submit_verdict"][1](decision="approve", findings="Board assertion exercised.")
                elif role == "planner-recovery":
                    if exhaust_test:
                        self.assertIn("test-engineer", context["availableRoles"])
                        tools["submit_recovery"][1](decision="test-engineer", guidance="Read and submit the saved test.")
                        return
                    self.assertTrue(context["verificationGate"]["missingAcceptanceEvidence"])
                    tools["submit_recovery"][1](decision="operator", guidance="Approve a test runner.")

            agent = Mock()
            agent.run.side_effect = run
            if expect_complete:
                implementation(agent, workspace, base, project, ticket)
                expected = ["test-engineer", "planner-recovery"] if exhaust_test else []
                self.assertEqual(roles, [*expected, "test-engineer", "test-reviewer", "coder", "reviewer"])
                self.assertEqual(checks, [1, 0])
            else:
                with self.assertRaisesRegex(PlannerEscalation, "did not select changed test suites"):
                    implementation(agent, workspace, base, project, ticket)
                self.assertEqual(roles, ["test-engineer", "planner-recovery"])
                self.assertEqual(checks, [1])
