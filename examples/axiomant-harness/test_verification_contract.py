from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from execution_plan import confirm_execution, validated_execution_plan
from harness import PlannerEscalation, Workspace, WriterProgressEscalation, VerificationEnvironmentError, implementation, propose_execution
from verification_contract import acceptance_evidence, browser_evidence, uncovered_node_tests


class VerificationContractTest(unittest.TestCase):
    def test_setup_writes_are_approved_and_require_readiness_check(self):
        plan = {"implementation": ["src", "tools"], "tests": ["tests"], "image": "node:22",
                "verificationCommand": ["node", "--test", "tests"], "setupPaths": ["tools/ready.js"]}
        with self.assertRaisesRegex(ValueError, "require a classic ticket and a setup check"):
            validated_execution_plan(plan, {})
        plan["verificationChecks"] = {"setup": ["node", "tools/ready.js"]}
        self.assertEqual(validated_execution_plan(plan, {}), plan)
        with self.assertRaisesRegex(ValueError, "approved implementation write access"):
            validated_execution_plan({**plan, "setupPaths": ["tests/ready.js"]}, {})

    def test_scaffold_smoke_cannot_be_approved_as_acceptance(self):
        plan = {"implementation": ["index.html"], "tests": ["tests"], "image": "node:22",
                "verificationCommand": ["node", "-e", "require('fs').statSync('index.html')"]}
        with self.assertRaisesRegex(ValueError, "test runner"):
            validated_execution_plan(plan, {})
        validated_execution_plan({**plan, "tests": []}, {"kind": "bootstrap"})
        validated_execution_plan({**plan, "tests": []}, {"kind": "direct"})
        with self.assertRaisesRegex(ValueError, "test filters"):
            validated_execution_plan({**plan, "verificationCommand": ["node", "--test", "--test-only"]}, {})

    def test_build_first_npm_shell_proposal_splits_red_and_green_checks(self):
        plan = {"implementation": ["package.json", "src"], "tests": ["tests"], "image": "node:20",
                "verificationCommand": ["sh", "-c", "npm run build && npm test"]}
        validated = validated_execution_plan(plan, {})
        self.assertEqual(validated["verificationCommand"], ["npm", "test"])
        self.assertEqual(validated["verificationChecks"], {"quality": ["npm", "run", "build"]})

    def test_browser_requirement_cannot_be_approved_with_only_unit_tests(self):
        plan = {"implementation": ["index.html"], "tests": ["tests"], "image": "node:22",
                "verificationCommand": ["node", "--test", "tests"]}
        ticket = {"acceptance": [{"id": "A1", "then": "The board renders in the browser",
                                  "verification": {"gate": "browser", "evidence": "32 visible figures"}}]}
        with self.assertRaisesRegex(ValueError, "A1 requires the browser gate"):
            validated_execution_plan(plan, ticket)
        plan.update(image="mcr.microsoft.com/playwright:v1.56.1-noble",
                    verificationChecks={"browser": ["npx", "--no-install", "playwright", "test"]})
        self.assertEqual(validated_execution_plan(plan, ticket), plan)
        ticket["acceptance"][0]["verification"]["gate"] = "acceptance"
        with self.assertRaisesRegex(ValueError, "describes browser behavior"):
            validated_execution_plan(plan, ticket)

    def test_execution_planner_keeps_the_approved_browser_regression(self):
        browser = ["npx", "--no-install", "playwright", "test", "tests/smoke.spec.ts"]
        workspace = Mock()
        agent = Mock()
        def run(role, context, tools, **kwargs):
            self.assertEqual(context["requiredBrowserRegression"], browser)
            tools["propose_execution"][1](
                '{"implementation":["src"],"tests":["tests/regression"],'
                '"image":"mcr.microsoft.com/playwright:v1.56.1-noble",'
                '"verificationCommand":["node","--test","tests/regression"]}'
            )
        agent.run.side_effect = run
        proposal = propose_execution(agent, workspace, "base", {}, None, None, inherited_browser=browser)
        self.assertEqual(proposal["verificationChecks"]["browser"], browser)
        self.assertEqual(browser_evidence("Running 2 tests using 1 worker\n  2 passed (1.0s)"), 2)
        self.assertEqual(browser_evidence("Running 1 test using 1 worker\n  1 skipped"), 0)
        self.assertEqual(browser_evidence("# tests 24\n# pass 24"), 0)

    def test_bootstrap_verify_cache_miss_saves_edits_and_retries_before_writer_resumes(self):
        class Fixture(Workspace):
            def preflight(self):
                return {"status": "passed"}

            def verify(self):
                calls.append("verify")
                self.assert_manifest()
                if not self.allow_npm_download:
                    raise VerificationEnvironmentError("npm error code ENOTCACHED: @types/react")
                return {"exitCode": 0, "log": "# tests 1\n# pass 1"}

            def assert_manifest(self):
                if not (self.path / "package.json").is_file():
                    raise AssertionError("Package manifest disappeared")

        calls = []
        checkpoints = []
        with tempfile.TemporaryDirectory() as directory:
            workspace = Fixture(Path(directory), "node:22", ["npm", "test"])
            workspace.git("init")
            workspace.git("-c", "user.name=Test", "-c", "user.email=test@example.com",
                          "commit", "--allow-empty", "-m", "Start")
            base = workspace.git("rev-parse", "HEAD").strip()
            project = {"bootstrapOwner": "app", "owners": {"app": {"implementation": ["package.json"], "tests": []}}}
            ticket = {"id": "T", "owner": "app", "kind": "bootstrap"}

            def run(role, context, tools, **options):
                calls.append(role)
                if "resumedVerification" in context:
                    self.assertEqual(context["resumedVerification"]["exitCode"], 0)
                    tools["submit_work"][1](summary="Saved work verified")
                else:
                    tools["edit_text"][1](path="package.json", old_text="",
                                          new_text='{"devDependencies":{"@types/react":"^19.0.0"}}')
                    result = tools["verify"][1]()
                    self.assertTrue(result["verificationBlocked"])
                    self.assertIn("ENOTCACHED", result["environmentError"])
            agent = Mock()
            agent.run.side_effect = run
            with self.assertRaisesRegex(PlannerEscalation, "ENOTCACHED"):
                implementation(agent, workspace, base, project, ticket, save_checkpoint=checkpoints.append)
            saved = checkpoints[-1]
            self.assertEqual(saved["stage"], "operator-decision")
            self.assertEqual(saved["recoveryStage"], "writer-verification")
            self.assertNotEqual(saved["head"], base)
            workspace.git("reset", "--hard", base)
            workspace.allow_npm_download = True
            approved = {**saved, "stage": "verification-blocked"}
            final = implementation(agent, workspace, base, project, ticket, resume=approved,
                                   save_checkpoint=checkpoints.append)
            self.assertEqual(final, saved["head"])
            self.assertEqual(checkpoints[-1]["stage"], "complete")
            self.assertEqual(calls, ["bootstrap", "verify", "verify", "bootstrap", "verify"])

    def test_execution_approval_names_the_npm_permission(self):
        grant = Mock()
        with patch("builtins.input", return_value="n") as prompt:
            self.assertFalse(confirm_execution("T", allow_npm=grant))
        prompt.assert_called_once_with("Run T and allow npm downloads for this project? [Y/n] ")
        grant.assert_not_called()
        for answer in ("y", ""):
            with patch("builtins.input", return_value=answer):
                self.assertTrue(confirm_execution("T", allow_npm=grant))
        self.assertEqual(grant.call_count, 2)

    def test_browser_setup_prepares_dependencies_before_test_owned_configuration(self):
        calls = []

        class Fixture(Workspace):
            def preflight(self):
                return {"status": "passed"}

            def provision_npm(self):
                calls.append("install")
                self_outer.assertTrue((self.path / "package.json").exists())
                self_outer.assertFalse((self.path / "tests/playwright.config.js").exists())
                return "prepared"

            def verify(self):
                self_outer.assertTrue((self.path / "tests/playwright.config.js").exists())
                red = not (self.path / "index.html").exists()
                return {"exitCode": int(red), "log": "Running 1 test using 1 worker\n"
                        "tests/smoke.spec.js:1\n" + ("  1 failed" if red else "  1 passed")}

        self_outer = self
        with tempfile.TemporaryDirectory() as directory:
            workspace = Fixture(Path(directory), "mcr.microsoft.com/playwright:v1.48.2-noble",
                                ["npx", "--no-install", "playwright", "test", "--config", "tests/playwright.config.js"],
                                {"setup": ["npm", "run", "check:setup"], "regression": ["node", "--test", "tests/rules.test.js"]})
            workspace.git("init")
            workspace.git("-c", "user.name=Test", "-c", "user.email=test@example.com",
                          "commit", "--allow-empty", "-m", "Start")
            base = workspace.git("rev-parse", "HEAD").strip()
            project = {"owners": {"app": {"implementation": ["package.json", "index.html"], "tests": ["tests"]}}}

            def run(role, context, tools, **options):
                calls.append(role)
                if role == "bootstrap":
                    self.assertNotIn("verify", tools)
                    self.assertEqual(context["allowedPaths"], ["package.json"])
                    tools["edit_text"][1](path="package.json", old_text="",
                                          new_text='{"devDependencies":{"@playwright/test":"1.48.2"}}')
                elif role == "test-engineer":
                    self.assertIn("tests/playwright.config.js", context["requiredTestConfiguration"])
                    tools["append_test"][1](path="tests/playwright.config.js", text="export default {};")
                    tools["append_test"][1](path="tests/smoke.spec.js", text="// fixture browser test")
                    tools["append_test"][1](path="tests/rules.test.js", text="// fixture unit test")
                elif role == "coder":
                    tools["edit_text"][1](path="index.html", old_text="", new_text="<main>Chess</main>")
                else:
                    tools["submit_verdict"][1](decision="approve", findings="Browser test executed.")
                    return
                tools["submit_work"][1](summary="Done")

            agent = Mock()
            agent.run.side_effect = run
            def supplemental(check):
                if check.verification == ["npm", "run", "check:setup"]:
                    self.assertFalse((check.path / "index.html").exists())
                    calls.append("setup check")
                    return {"exitCode": 0, "log": "server ready"}
                self.assertEqual(check.verification, ["node", "--test", "tests/rules.test.js"])
                calls.append("regression check")
                return {"exitCode": 0, "log": "# tests 1\n# pass 1"}

            with patch.object(Workspace, "verify", autospec=True, side_effect=supplemental):
                implementation(agent, workspace, base, project, {"id": "T", "owner": "app"})
        self.assertEqual(calls, ["bootstrap", "install", "setup check", "test-engineer", "test-reviewer",
                                 "coder", "regression check", "reviewer"])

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

    @unittest.skipUnless(shutil.which("node") and shutil.which("npm"), "Node.js and npm are required")
    def test_empty_npm_project_prepares_tooling_then_runs_real_red_and_green(self):
        self.run_ticket(["npm", "test"], expect_complete=True, prepare_npm=True)

    def run_ticket(self, command, *, expect_complete, exhaust_test=False, prepare_npm=False):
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
            paths = ["index.html", "package.json"] if prepare_npm else ["index.html"]
            project = {"owners": {"game": {"tests": ["tests"], "implementation": paths}}}
            ticket = {"id": "T", "owner": "game", "userOutcome": "Open the board"}

            def run(role, context, tools, **options):
                roles.append(role)
                if role == "bootstrap":
                    self.assertTrue(prepare_npm)
                    self.assertEqual(context["allowedPaths"], ["package.json"])
                    tools["edit_text"][1](path="package.json", old_text="",
                                          new_text='{"scripts":{"test":"node --test tests/feature.test.cjs"}}')
                    tools["submit_work"][1](summary="Set up the test command")
                elif role == "test-engineer":
                    if prepare_npm:
                        self.assertTrue((workspace.path / "package.json").is_file())
                        self.assertFalse((workspace.path / "index.html").exists())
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
                    if role == "test-reviewer":
                        self.assertEqual(context["changedTests"], ["tests/feature.test.cjs"])
                        self.assertIn("board is usable", context["testDiff"])
                        self.assertEqual(tools["list_files"][1](), "tests/feature.test.cjs")
                        with self.assertRaisesRegex(ValueError, "Test review can read"):
                            tools["read_file_lines"][1](path="index.html", start_line="1", line_count="1")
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
                expected = ["test-engineer", "planner-recovery"] if exhaust_test else ["bootstrap"] if prepare_npm else []
                self.assertEqual(roles, [*expected, "test-engineer", "test-reviewer", "coder", "reviewer"])
                self.assertEqual(checks, [1, 0])
            else:
                with self.assertRaisesRegex(PlannerEscalation, "no evidence that tests ran"):
                    implementation(agent, workspace, base, project, ticket)
                self.assertEqual(roles, ["test-engineer", "planner-recovery"])
                self.assertEqual(checks, [1])

class BootstrapRecoveryTest(unittest.TestCase):
    def test_saved_probe_is_rechecked_repaired_and_runs_with_dependencies(self):
        with tempfile.TemporaryDirectory() as directory:
            probe = ["bash", "probe.sh"]
            workspace = Workspace(Path(directory), "node:22", ["npm", "run", "build"],
                                  {"smoke": probe, "quality": ["npm", "test"]})
            workspace.git("init")
            (workspace.path / "probe.sh").write_bytes(b"probe\n")
            workspace.git("add", "probe.sh")
            workspace.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "Saved")
            base = workspace.git("rev-parse", "HEAD").strip()
            project = {"bootstrapOwner": "app", "owners": {"app": {"implementation": ["probe.sh"]}}}
            ticket = {"id": "T", "owner": "app", "kind": "bootstrap"}
            resume = {"stage": "planner-escalation", "head": base, "plannerRecoveryUsed": True,
                      "escalation": {"source": "bootstrap-gate", "findings": "Failed",
                                     "verificationGate": {"exitCode": 2, "log": "pipefail"}}}
            agent = Mock()
            calls = []

            def verify(check):
                calls.append(check.verification)
                self.assertTrue(check.needs_npm)
                if check.verification == probe and len(calls) == 2:
                    return {"exitCode": 1, "log": "Connection refused"}
                return {"exitCode": 0, "log": "ok"}

            def run(role, context, tools, **kwargs):
                self.assertEqual(role, "bootstrap")
                self.assertEqual(context["feedback"]["command"], probe)
                self.assertEqual(context["feedback"]["log"], "Connection refused")
                tools["edit_text"][1]("probe.sh", "probe", "start-and-probe")
                tools["submit_work"][1]("Fixed probe")

            agent.run.side_effect = run
            with patch.object(Workspace, "preflight", return_value={"status": "passed"}), \
                    patch.object(Workspace, "verify", verify):
                implementation(agent, workspace, base, project, ticket, resume=resume)
            self.assertEqual(calls, [workspace.verification, probe] * 2 + [["npm", "test"]])
            self.assertEqual(agent.run.call_count, 1)

    def test_repairs_then_scoped_fallback_with_no_infinite_resume(self):
        from harness import legacy_recovery_stage
        project = {"bootstrapOwner": "app", "owners": {"app": {"implementation": ["src"]}}}
        ticket = {"id": "T", "owner": "app", "kind": "bootstrap"}
        workspace = Mock()
        workspace.verification_settings.return_value = {"command": ["build"], "image": "fixture"}
        workspace.preflight.return_value = {"status": "passed"}
        workspace.verify.return_value = {"exitCode": 1, "log": "build failed"}
        workspace.changes.return_value = ["src/file"]
        workspace.git.return_value = "head"
        saved = []
        roles = []
        agent = Mock()

        def run(role, context, tools, **kwargs):
            roles.append(role)
            if role == "planner-recovery":
                tools["submit_recovery"][1]("operator", "Please repair this technical failure")
            else:
                tools["submit_work"][1]("Attempted fix")

        agent.run.side_effect = run
        with self.assertRaises(PlannerEscalation):
            implementation(agent, workspace, "base", project, ticket, save_checkpoint=saved.append)
        self.assertEqual(roles, ["bootstrap"] * 3 + ["planner-recovery", "bootstrap", "planner-recovery"])
        self.assertEqual(workspace.verify.call_count, 4)
        self.assertIsNone(legacy_recovery_stage(saved[-1]))

    def test_declared_environment_survives_plan_and_workspace_settings(self):
        environment = {"tools": ["bash", "node", "npm", "curl"], "npmManifest": "package.json"}
        ticket = {"kind": "bootstrap", "environment": environment}
        proposal = validated_execution_plan(
            {"implementation": ["package.json", "scripts"], "tests": [], "image": "node:22",
             "verificationCommand": ["bash", "scripts/smoke.sh"]}, ticket)
        self.assertEqual(proposal["environment"], environment)
        workspace = Workspace(Path("."), proposal["image"], proposal["verificationCommand"],
                              environment=proposal["environment"])
        self.assertTrue(workspace.needs_npm)
        self.assertEqual(workspace.verification_settings()["environment"], environment)
        with self.assertRaisesRegex(ValueError, "carry forward"):
            validated_execution_plan({**proposal, "environment": {}}, ticket)
