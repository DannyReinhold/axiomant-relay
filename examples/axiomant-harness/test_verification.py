import json
import subprocess
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from harness import Agent, CoderProgressEscalation, ModelError, PlannerEscalation, VerificationEnvironmentError, Workspace, gate_context, implementation, legacy_recovery_stage


class VerificationTest(unittest.TestCase):
    def setUp(self):
        self.workspace = Workspace(Path("workspace"), "node:22-bookworm-slim", ["node", "--test", "tests/game.test.js"])

    def test_tap_gate_summary_keeps_assertion_evidence_and_full_log(self):
        log = ("not ok 2 - moves\n  ---\n  location: 'test.js:4'\n  error: 'movement missing'\n"
               "  expected: 4\n  actual: 0\n  stack: " + "x" * 2000 + "\n  ...\nok 3 - renders\n")
        tools = {}
        result = gate_context({"exitCode": 1, "log": log}, tools)
        self.assertEqual(result["failures"], [{"test": "not ok 2 - moves", "location": "'test.js:4'",
                                             "error": "'movement missing'", "expected": "4", "actual": "0"}])
        self.assertEqual(tools["read_gate_log"][1](), log)
        self.assertNotIn("stack", result["log"])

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

    def test_ticket_metrics_are_correlated_and_persist_even_on_pause(self):
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "trace.jsonl"
            agent = Agent("local", trace, plain=True)
            with self.assertRaises(PlannerEscalation):
                with agent.measure_ticket("T2", "classic", None, lambda: "operator-decision"):
                    agent.event("coder", "model.responded", {"elapsedSeconds": 5, "usage": {"prompt_tokens": 400}})
                    agent.event("verification", "build.completed", {"stage": "coder", "elapsedSeconds": 1})
                    raise PlannerEscalation("Needs permission")
            record = json.loads(trace.with_name("ticket-metrics.jsonl").read_text())
            self.assertEqual(record["outcome"], "paused")
            self.assertEqual(record["measurements"]["model"]["coder"]["usage"], {"prompt_tokens": 400})
            self.assertEqual(record["measurements"]["gates"]["coder"]["seconds"], 1)
            events = [json.loads(line) for line in trace.read_text().splitlines()]
            self.assertTrue(all(event["value"]["attemptId"] == record["attemptId"] for event in events))
            self.assertEqual(dict(agent.ticket_timing("T2"))["Measured attempts"], 1)

    def test_native_loader_failure_is_not_a_red_test(self):
        error = "ERR_DLOPEN_FAILED: rollup.node: failed to map segment from shared object"
        with patch("harness.subprocess.run", return_value=subprocess.CompletedProcess(
            [], 1, stdout="", stderr=error
        )) as run:
            with self.assertRaisesRegex(VerificationEnvironmentError, "Native dependency loading failed"):
                self.workspace.verify()
        args = run.call_args.args[0]
        self.assertIn("/tmp:rw,exec,nosuid,nodev", args)
        self.assertEqual(args[args.index("--network") + 1], "none")
        self.assertIn("--read-only", args)

    def test_npx_registry_failure_is_an_offline_setup_error(self):
        result = subprocess.CompletedProcess([], 1, stdout="",
                                             stderr="npm error code EAI_AGAIN\nnpm error getaddrinfo registry.npmjs.org")
        with patch("harness.subprocess.run", return_value=result):
            with self.assertRaisesRegex(VerificationEnvironmentError, "Offline verification dependencies"):
                self.workspace.verify()

    def test_vitest_permission_error_retries_the_same_tests_through_node(self):
        workspace = Workspace(Path("workspace"), "node:20",
                              ["npx", "--no-install", "vitest", "run", "tests/engine.test.ts"])
        denied = subprocess.CompletedProcess([], 126, stdout="", stderr="sh: 1: vitest: Permission denied\n")
        red = subprocess.CompletedProcess([], 1, stdout="assertion failed", stderr="")
        with patch.object(workspace, "provision_npm", return_value="sha256:prepared"), patch(
            "harness.subprocess.run", side_effect=[denied, red]
        ) as run:
            result = workspace.verify()
        self.assertEqual(result["exitCode"], 1)
        self.assertIn("assertion failed", result["log"])
        first, retry = [call.args[0] for call in run.call_args_list]
        self.assertEqual(first[-5:], workspace.verification)
        self.assertEqual(retry[-4:], ["node", "./node_modules/vitest/vitest.mjs", "run", "tests/engine.test.ts"])
        for args in (first, retry):
            self.assertEqual(args[args.index("--network") + 1], "none")
            self.assertIn("sha256:prepared", args)
            self.assertIn("rm -rf ./node_modules", args[args.index("-ec") + 1])

    def test_unrelated_permission_error_does_not_change_the_approved_command(self):
        workspace = Workspace(Path("workspace"), "node:20", ["npx", "vitest", "run"])
        denied = subprocess.CompletedProcess([], 126, stdout="", stderr="sh: 1: unrelated: Permission denied\n")
        with patch.object(workspace, "provision_npm", return_value=None), patch(
            "harness.subprocess.run", return_value=denied
        ) as run:
            with self.assertRaisesRegex(VerificationEnvironmentError, "unrelated: Permission denied"):
                workspace.verify()
        run.assert_called_once()

    def test_npm_manifest_is_prepared_separately_and_tests_run_offline(self):
        for locked in (False, True):
            with self.subTest(locked=locked), tempfile.TemporaryDirectory() as directory:
                project = Path(directory)
                (project / "package.json").write_text('{"devDependencies":{"vitest":"2.0.5"}}', encoding="utf-8")
                if locked:
                    (project / "package-lock.json").write_text("{}", encoding="utf-8")
                (project / ".npmrc").write_text("project configuration", encoding="utf-8")
                workspace = Workspace(project, "node:20", ["npx", "vitest", "run", "tests/engine.test.ts"])

                def docker(args, **options):
                    if args[1:3] == ["image", "inspect"]:
                        return subprocess.CompletedProcess(args, 1)
                    if args[1] == "build":
                        context = Path(args[-1])
                        expected = {"package.json", "Dockerfile"}
                        if locked:
                            expected.add("package-lock.json")
                        self.assertEqual({path.name for path in context.iterdir()}, expected)
                        dockerfile = (context / "Dockerfile").read_text(encoding="utf-8")
                        installer = "ci" if locked else "install"
                        self.assertIn("from=npm_cache", dockerfile)
                        self.assertIn(f"npm {installer} --offline", dockerfile)
                        self.assertIn("--ignore-scripts", dockerfile)
                        self.assertEqual(args[args.index("--network") + 1], "none")
                        self.assertEqual(args[args.index("--build-context") + 1], f"npm_cache={project}")
                        Path(args[args.index("--iidfile") + 1]).write_text("sha256:prepared", encoding="utf-8")
                        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
                    self.assertIn("sha256:prepared", args)
                    self.assertEqual(args[args.index("--network") + 1], "none")
                    script = args[args.index("-ec") + 1]
                    self.assertIn("npm_config_offline=true", script)
                    self.assertIn("/relay-dependencies/node_modules", script)
                    self.assertEqual(args[-4:], workspace.verification)
                    return subprocess.CompletedProcess(args, 1, stdout="assertion failed", stderr="")

                with patch("harness.npm_cache_directory", return_value=project), patch(
                    "harness.subprocess.run", side_effect=docker
                ) as run:
                    self.assertEqual(workspace.verify(), {"exitCode": 1, "log": "assertion failed"})
                    self.assertEqual(run.call_count, 3)

    def test_approved_npm_download_is_consumed_and_result_is_reused_offline(self):
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            (project / "package.json").write_text('{"devDependencies":{"vitest":"2.0.5"}}', encoding="utf-8")
            workspace = Workspace(project, "node:20", ["npx", "vitest", "run"])
            prepared = None

            def docker(args, **options):
                nonlocal prepared
                if args[1:3] == ["image", "inspect"]:
                    return subprocess.CompletedProcess(args, int(args[-1] != prepared))
                if args[1] == "build":
                    self.assertEqual(args[args.index("--network") + 1], "default")
                    self.assertNotIn("--build-context", args)
                    recipe = (Path(args[-1]) / "Dockerfile").read_text(encoding="utf-8")
                    self.assertIn("--registry=https://registry.npmjs.org", recipe)
                    self.assertIn("--ignore-scripts", recipe)
                    prepared = args[args.index("--tag") + 1]
                    Path(args[args.index("--iidfile") + 1]).write_text(prepared, encoding="utf-8")
                else:
                    self.assertEqual(args[args.index("--network") + 1], "none")
                    self.assertIn("npm_config_offline=true", args[args.index("-ec") + 1])
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

            with patch("harness.npm_cache_directory", return_value=None), patch(
                "harness.subprocess.run", side_effect=docker
            ) as run:
                self.assertIsNone(workspace.provision_npm())
                self.assertEqual(run.call_count, 1)
                workspace.allow_npm_download = True
                self.assertEqual(workspace.verify()["exitCode"], 0)
                self.assertFalse(workspace.allow_npm_download)
                (project / "package.json").write_text(
                    '{"scripts":{"test":"vitest run"},"devDependencies":{"vitest":"2.0.5"}}', encoding="utf-8")
                self.assertEqual(workspace.verify()["exitCode"], 0)
                self.assertEqual(sum(call.args[0][1] == "build" for call in run.call_args_list), 1)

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

    def implementation(self, codes, *, test_verdict="approve", coder_verdict="approve", save_checkpoint=None):
        self.workspace.verify.side_effect = [{"exitCode": code, "log": f"log {code}"} for code in codes]

        def run(role, context, tools, *, stop_after=None, on_call_limit=None):
            self.roles.append(role)
            if role in ("test-reviewer", "reviewer"):
                expected_tools = {"list_files", "read_file", "read_file_lines", "read_diff", "submit_verdict"}
                expected_stop = "submit_verdict"
                if role == "reviewer":
                    expected_tools.add("submit_mixed_verdict")
                    expected_stop = ("submit_verdict", "submit_mixed_verdict")
                self.assertEqual(set(tools), expected_tools)
                self.assertEqual(stop_after, expected_stop)
                code = context["verificationGate"]["exitCode"]
                if role == "reviewer":
                    self.assertEqual(code, 0)
                    decision = coder_verdict
                else:
                    self.assertNotEqual(code, 0)
                    decision = test_verdict
                tools["submit_verdict"][1](decision=decision, findings="Ticket requirement checked")
            if role == "planner-recovery" and "escalate" in (test_verdict, coder_verdict):
                tools["ask_operator"][1]("Ticket requirement checked. Which scope?", ["Keep scope", "Revise scope"])
            if role in ("coder", "test-engineer"):
                self.feedback.append(context["feedback"])
            return "finished"

        self.agent.run.side_effect = run
        return implementation(self.agent, self.workspace, "base",
                              {"owners": {"game": {"tests": ["tests"], "implementation": ["index.html"]}}},
                              {"id": "TICKET-1", "owner": "game"}, save_checkpoint=save_checkpoint)

    def test_test_engineer_can_submit_setup_blocker_without_changes(self):
        head = "existing-tests"
        self.workspace.changes.return_value = [""]
        self.workspace.verify.side_effect = VerificationEnvironmentError("Vitest is missing offline")
        initial = {"stage": "test-engineer", "head": head, "testAttempts": 1, "coderAttempts": 0,
                   "feedback": "Investigate the failed test command."}
        saved = []

        def run(role, context, tools, **options):
            if role == "test-engineer":
                self.assertIn("submit_verification_blocker", options["stop_after"])
                tools["submit_verification_blocker"][1](evidence="npx vitest cannot download offline")
            else:
                self.assertEqual(role, "planner-recovery")
                self.assertEqual(context["commit"], head)
                self.assertEqual(context["availableRoles"], [])
                self.assertIn("Vitest is missing offline", context["verificationGate"]["environmentError"])
                tools["submit_recovery"][1](decision="operator", guidance="Verifier correction is settled.")

        self.agent.run.side_effect = run
        with self.assertRaisesRegex(PlannerEscalation, "Vitest is missing offline"):
            implementation(self.agent, self.workspace, "base",
                           {"owners": {"game": {"tests": ["tests"], "implementation": ["index.html"]}}},
                           {"id": "TICKET-1", "owner": "game"}, resume=initial, save_checkpoint=saved.append)
        self.assertEqual(saved[-1]["stage"], "verification-blocked")
        self.assertEqual(saved[-1]["recoveryStage"], "test-gate")
        self.assertNotIn("operatorQuestion", saved[-1]["escalation"])
        self.assertEqual(saved[-1]["head"], head)
        self.assertEqual([call.args[0] for call in self.agent.run.call_args_list], ["test-engineer", "planner-recovery"])

    def test_coder_progress_escalation_preserves_snapshot_and_runs_recovery(self):
        checkpoint = {"stage": "coder", "head": "saved-tests", "testCommit": "saved-tests",
                      "feedback": "", "coderAttempts": 0}
        self.workspace.git.return_value = "coder-snapshot"
        self.workspace.git.side_effect = None
        self.workspace.verify.return_value = {"exitCode": 1, "log": "Assertion failed"}
        saved = []

        def run(role, context, tools, **kwargs):
            if role == "coder":
                raise CoderProgressEscalation("Coder used all calls.")
            self.assertEqual(role, "planner-recovery")
            self.assertEqual(context["commit"], "coder-snapshot")
            self.assertEqual(context["verificationGate"]["log"], "Assertion failed")
            tools["submit_recovery"][1](decision="operator", guidance="Review Coder progress.")

        self.agent.run.side_effect = run
        with self.assertRaisesRegex(PlannerEscalation, "Automatic repair attempts are exhausted"):
            implementation(self.agent, self.workspace, "base",
                           {"owners": {"game": {"tests": ["tests"], "implementation": ["src"]}}},
                           {"id": "T2", "owner": "game"}, resume=checkpoint, save_checkpoint=saved.append)
        self.assertEqual(saved[0]["stage"], "coder-progress-gate")
        self.assertEqual(saved[0]["head"], "coder-snapshot")
        self.assertEqual(self.workspace.verify.call_count, 3)

    def test_legacy_progress_escalation_can_verify_the_saved_coder_snapshot(self):
        checkpoint = {
            "stage": "planner-escalation", "plannerRecoveryUsed": True,
            "head": "saved-code", "testCommit": "saved-tests",
            "escalation": {"source": "progress-reviewer", "findings": "Coder used all calls."},
        }
        self.assertEqual(legacy_recovery_stage(checkpoint), "coder-progress-gate")
        checkpoint["progressGateChecked"] = True
        self.assertIsNone(legacy_recovery_stage(checkpoint))

    def test_saved_operator_option_reopens_recovery_and_dispatches_test_engineer(self):
        checkpoint = {
            "stage": "planner-escalation", "head": "saved-tests", "testCommit": "base",
            "testAttempts": 3, "plannerRecoveryUsed": True, "recoveryStage": "test-engineer",
            "escalation": {"source": "test-reviewer", "findings": "Toggle contract unclear",
                           "verificationGate": {"exitCode": 1, "log": "Assertion failed"}},
            "plannerRecoveryDecision": {"decision": "operator", "guidance": "Rewrite the toggle test"},
            "operatorResponse": {"selectedOption": 1, "answer": "Test the toggle contract only"},
        }

        def run(role, context, tools, **kwargs):
            if role == "planner-recovery":
                self.assertEqual(context["availableRoles"], ["test-engineer"])
                submit = tools["submit_recovery"][1]
                with self.assertRaisesRegex(ValueError, "already selected"):
                    submit(decision="operator", guidance="Rewrite the toggle test")
                submit(decision="test-engineer", guidance="Rewrite the toggle test")
            else:
                self.assertEqual(role, "test-engineer")
                self.assertEqual(context["feedback"]["operatorDecision"], "Test the toggle contract only")
                raise RuntimeError("Test Engineer dispatched")

        self.agent.run.side_effect = run
        with self.assertRaisesRegex(RuntimeError, "Test Engineer dispatched"):
            implementation(self.agent, self.workspace, "base",
                           {"owners": {"game": {"tests": ["tests"], "implementation": ["src"]}}},
                           {"id": "T4", "owner": "game"}, resume=checkpoint)

    def test_legacy_manifest_escalation_reopens_review_without_dependency_keyword(self):
        checkpoint = {
            "stage": "planner-escalation",
            "plannerRecoveryUsed": True,
            "redGate": {"exitCode": 1, "log": "GameEngine is not a constructor"},
            "escalation": {
                "source": "test-reviewer",
                "findings": "package.json does not list chess.js and the verification image has network disabled.",
            },
        }
        self.assertEqual(legacy_recovery_stage(checkpoint), "test-reviewer")
        checkpoint["dependencyReviewRetried"] = True
        self.assertIsNone(legacy_recovery_stage(checkpoint))

    def test_legacy_native_loader_escalation_rechecks_existing_tests(self):
        result = {"exitCode": 1, "log": "ERR_DLOPEN_FAILED: failed to map segment from shared object"}
        checkpoint = {"head": "saved-tests", "stage": "planner-escalation", "plannerRecoveryUsed": True,
                      "testAttempts": 1, "report": "Tests ready", "redGate": result,
                      "escalation": {"source": "test-reviewer", "verificationGate": result, "findings": "Startup failed"}}
        self.workspace.verify.return_value = {"exitCode": 1, "log": "GameEngine missing"}
        self.agent.run.side_effect = RuntimeError("inspect review")
        with self.assertRaisesRegex(RuntimeError, "inspect review"):
            implementation(self.agent, self.workspace, "base",
                           {"owners": {"game": {"tests": ["tests"], "implementation": ["src"]}}},
                           {"id": "T2", "owner": "game"}, resume=checkpoint)
        self.workspace.verify.assert_called_once()
        role, context, _ = self.agent.run.call_args.args
        self.assertEqual(role, "test-reviewer")
        self.assertEqual(context["verificationGate"]["log"], "GameEngine missing")

    def test_npm_environment_blocker_offers_an_executable_operator_decision(self):
        with tempfile.TemporaryDirectory() as directory:
            self.workspace.path = Path(directory)
            (self.workspace.path / "package.json").write_text("{}", encoding="utf-8")
            self.workspace.verification_settings.return_value["command"] = ["npx", "vitest", "run"]
            self.workspace.verify.side_effect = VerificationEnvironmentError("npm error code ENOTCACHED")
            saved = []

            with self.assertRaisesRegex(PlannerEscalation, "registry.npmjs.org"):
                implementation(
                    self.agent, self.workspace, "base",
                    {"owners": {"game": {"tests": ["tests"], "implementation": ["index.html"]}}},
                    {"id": "TICKET-1", "owner": "game"},
                    resume={"stage": "test-gate", "head": "existing-tests", "testAttempts": 1,
                            "operatorResponse": {"answer": "The old verifier decision is settled."}},
                    save_checkpoint=saved.append,
                )
            decision = saved[-1]["operatorDecision"]
            self.assertEqual(saved[-1]["stage"], "operator-decision")
            self.assertEqual(decision["action"], "prepare_npm_dependencies")
            self.assertEqual(decision["options"][1], "Keep verification paused")
            self.agent.run.assert_not_called()

    def test_unchanged_coder_handoff_keeps_commit_and_routes_to_review(self):
        for red in (False, True):
            with self.subTest(red=red):
                self.agent.reset_mock()
                self.workspace.reset_mock()
                head = "existing-code"
                findings = "Check out-of-bounds movement"
                evidence = "The existing boundary check rejects movement outside the board."
                gate = {"exitCode": int(red), "log": "fixture assertion" if red else "passed"}
                self.workspace.changes.return_value = [""]
                self.workspace.verify.return_value = gate
                feedback = {"source": "verificationGate", **gate} if red else findings
                resume = {"stage": "coder", "head": head, "testCommit": "tests",
                          "report": "previous handoff", "testAttempts": 1, "coderAttempts": 1,
                          "feedback": feedback}

                def run(role, context, tools, **options):
                    if role == "coder":
                        tools["submit_work"][1](summary=evidence)
                    elif role == "planner-recovery":
                        tools["ask_operator"][1]("need requirement decision", ["Keep the original contract"])
                    else:
                        self.assertEqual(role, "reviewer")
                        self.assertEqual(context["reviewCommit"], head)
                        self.assertIn(evidence, context["preceding"])
                        if red:
                            self.assertEqual(context["reviewMode"], "test-objection")
                            tools["submit_verdict"][1](decision="escalate", findings="need requirement decision")
                        else:
                            self.assertEqual(context["reviewCodeFindings"], findings)
                            tools["submit_verdict"][1](decision="approve", findings="verified existing guard")

                self.agent.run.side_effect = run
                args = (self.agent, self.workspace, "base",
                        {"owners": {"game": {"tests": ["tests"], "implementation": ["index.html"]}}},
                        {"id": "TICKET-1", "owner": "game"})
                if red:
                    with self.assertRaisesRegex(PlannerEscalation, "need requirement decision"):
                        implementation(*args, resume=resume)
                    self.workspace.verify.assert_not_called()
                else:
                    self.assertEqual(implementation(*args, resume=resume), head)
                    self.workspace.verify.assert_called_once()
                self.assertEqual([call.args[0] for call in self.agent.run.call_args_list],
                                 ["coder", "reviewer", "planner-recovery"] if red else ["coder", "reviewer"])
                self.workspace.git.assert_called_once_with("reset", "--hard", head)

    def test_interrupted_test_work_is_saved_and_can_be_submitted_on_resume(self):
        saved = []
        self.workspace.changes.return_value = ["tests/pac.test.js"]
        self.workspace.git.side_effect = lambda *args: "test-snapshot" if "commit-tree" in args else "tree"
        state = {"stage": "test-engineer", "head": "base", "testAttempts": 0, "coderAttempts": 0, "feedback": ""}
        args = (self.agent, self.workspace, "base",
                {"owners": {"game": {"tests": ["tests"], "implementation": ["index.html"]}}},
                {"id": "TICKET-1", "owner": "game"})

        def interrupted(role, context, tools, *, on_call_limit=None, **options):
            if role == "progress-reviewer":
                tools["submit_progress_verdict"][1](decision="continue", findings="Staged work is progressing.")
                return
            self.assertIsNone(on_call_limit([], 6))
            raise ModelError("test-engineer used all 30 model calls")

        self.agent.run.side_effect = interrupted
        with self.assertRaises(ModelError):
            implementation(*args, resume=state, save_checkpoint=saved.append)
        snapshot = saved[-1]
        self.assertEqual(snapshot["head"], "test-snapshot")
        self.assertEqual(snapshot["testWorkBase"], "base")
        self.assertEqual(snapshot["testAttempts"], 0)
        self.workspace.verify.assert_not_called()

        self.workspace.changes.return_value = [""]
        self.workspace.verify.return_value = {"exitCode": 1, "log": "feature absent"}

        def submit(role, context, tools, **options):
            if role == "test-engineer":
                self.assertIn("saved from this unfinished attempt", context["resumeGuidance"])
                tools["submit_work"][1](summary="Existing staged tests are ready.")
            elif role == "planner-recovery":
                tools["ask_operator"][1]("need requirement decision", ["Keep the original contract"])
            else:
                self.assertEqual(role, "test-reviewer")
                self.assertEqual(context["reviewCommit"], "test-snapshot")
                tools["submit_verdict"][1](decision="escalate", findings="need requirement decision")

        self.agent.run.side_effect = submit
        with self.assertRaises(PlannerEscalation):
            implementation(*args, resume=snapshot, save_checkpoint=saved.append)
        self.workspace.verify.assert_called_once()

    def test_mixed_review_repairs_tests_then_code_even_with_green_gate(self):
        project = {"owners": {"game": {"tests": ["tests"], "implementation": ["index.html"]}}}
        ticket = {"id": "TICKET-1", "owner": "game"}
        green = {"exitCode": 0, "log": "passed"}
        resume = {"stage": "reviewer", "head": "implementation", "testCommit": "tests",
                  "report": "implementation handoff", "testAttempts": 1, "coderAttempts": 1, "gate": green}
        commits = iter(["repaired-tests", "repaired-code"])
        self.workspace.git.side_effect = lambda *args: next(commits) if args == ("rev-parse", "HEAD") else ""
        self.workspace.verify.return_value = green
        test_findings = "AC4: use integer direction vectors"
        code_findings = "AC4: remove the invalid guard and wraparound"
        snapshots = []

        def run(role, context, tools, *, stop_after=None, on_call_limit=None):
            self.roles.append(role)
            if role == "reviewer" and len(self.roles) == 1:
                self.assertIn("submit_mixed_verdict", stop_after)
                tools["submit_mixed_verdict"][1](test_findings=test_findings, code_findings=code_findings)
            elif role == "test-engineer":
                self.assertEqual(context["feedback"]["findings"], test_findings)
                self.assertNotIn("reviewCodeFindings", context)
            elif role == "test-reviewer":
                self.assertEqual(context["reviewMode"], "test-repair")
                tools["submit_verdict"][1](decision="approve", findings="Test now drives into a wall")
            elif role == "coder":
                self.assertEqual(context["feedback"]["exitCode"], 0)
                self.assertEqual(context["reviewCodeFindings"], code_findings)
            else:
                self.assertEqual(context["reviewCodeFindings"], code_findings)
                tools["submit_verdict"][1](decision="approve", findings="Both findings resolved")
            return "handoff"

        def checkpoint(state):
            snapshots.append(state)
            if state["stage"] == "coder":
                raise KeyboardInterrupt

        self.agent.run.side_effect = run
        with self.assertRaises(KeyboardInterrupt):
            implementation(self.agent, self.workspace, "base", project, ticket,
                           resume=resume, save_checkpoint=checkpoint)
        self.assertEqual(self.roles, ["reviewer", "test-engineer", "test-reviewer"])
        resumed = snapshots[-1]
        self.assertEqual(resumed["head"], "repaired-tests")
        self.assertTrue(resumed["codeRepairRequired"])
        self.assertEqual(implementation(self.agent, self.workspace, "base", project, ticket,
                                        resume=resumed, save_checkpoint=snapshots.append), "repaired-code")
        self.assertEqual(self.roles, ["reviewer", "test-engineer", "test-reviewer", "coder", "reviewer"])
        self.assertEqual(self.workspace.verify.call_count, 2)
        self.assertEqual(snapshots[-1]["stage"], "complete")

    def test_direct_workflow_repairs_failed_gate_with_coder_only(self):
        self.workspace.verify.side_effect = [
            {"exitCode": 1, "log": "artifact missing"},
            {"exitCode": 0, "log": "smoke check passed"},
        ]
        self.agent.run.return_value = "implemented"
        project = {"owners": {"game": {"tests": ["tests"], "implementation": ["index.html"]}}}
        saved = []
        self.assertEqual(implementation(self.agent, self.workspace, "base", project,
                                        {"id": "TICKET-1", "owner": "game"}, workflow="direct",
                                        save_checkpoint=saved.append), "commit")
        calls = self.agent.run.call_args_list
        self.assertEqual([call.args[0] for call in calls], ["coder", "coder"])
        self.assertIn("on_call_limit", calls[0].kwargs)
        self.assertEqual(calls[1].args[1]["feedback"]["log"], "artifact missing")
        self.assertEqual(saved[-1]["stage"], "complete")
        gate_events = [call.args[2] for call in self.agent.event.call_args_list
                       if call.args[1] == "build.completed"]
        self.assertEqual([event["passed"] for event in gate_events], [False, True])
        self.assertEqual(gate_events[-1]["workflow"], "direct")
        self.assertGreaterEqual(gate_events[-1]["activeSeconds"], 0)

    def test_no_diff_test_objection_preserves_the_implementation_for_test_repair(self):
        for decision in ("tests", "changes", "escalate"):
            with self.subTest(decision=decision):
                self.agent.reset_mock()
                self.workspace.reset_mock()
                self.workspace.verify.side_effect = [{"exitCode": 0, "log": "repaired fixture"}]
                base, code = "original", "existing-implementation"
                self.workspace.changes.side_effect = [[""], ["test.js"], ["test.js"], ["test.js"]]
                self.workspace.git.side_effect = lambda *args: "test-fix" if args == ("rev-parse", "HEAD") else ""
                resume = {"stage": "coder", "head": code, "testCommit": "approved-tests",
                          "report": "implementation handoff", "testAttempts": 1, "coderAttempts": 1,
                          "feedback": {"source": "verificationGate", "exitCode": 1, "log": "recorder unreachable"}}
                snapshots = []

                def run(role, context, tools, *, stop_after=None, on_call_limit=None):
                    mode = context.get("reviewMode")
                    if mode == "test-objection":
                        self.assertEqual(context["preceding"], "document lookup never returns the canvas stub")
                        self.assertNotIn("edit_text", tools)
                        tools["submit_verdict"][1](decision=decision, findings="reviewed fixture binding")
                    elif role == "coder":
                        if context["feedback"].get("reviewFindings"):
                            raise RuntimeError("Coder received reviewer findings")
                        self.assertIn("submit_test_objection", stop_after)
                        tools["submit_test_objection"][1](evidence="document lookup never returns the canvas stub")
                    elif role == "planner-recovery":
                        tools["ask_operator"][1]("Clarify the canvas stub contract", ["Keep the recorder"])
                    elif role == "test-engineer":
                        self.assertEqual(context["allowedPaths"], ["test.js"])
                        self.assertEqual(context["feedback"]["findings"], "reviewed fixture binding")
                    else:
                        self.assertEqual(context["verificationGate"]["exitCode"], 0)
                        tools["submit_verdict"][1](decision="approve", findings="checked corrected tests")
                    return "handoff"

                self.agent.run.side_effect = run
                args = (self.agent, self.workspace, base,
                        {"owners": {"game": {"tests": ["test.js"], "implementation": ["index.html"]}}},
                        {"id": "TICKET-1", "owner": "game"})
                if decision == "tests":
                    self.assertEqual(implementation(*args, resume=resume, save_checkpoint=snapshots.append), "test-fix")
                    self.workspace.gate.assert_any_call(code, ["test.js"], ["index.html"])
                    self.assertEqual(snapshots[-1]["stage"], "complete")
                elif decision == "changes":
                    with self.assertRaisesRegex(RuntimeError, "Coder received"):
                        implementation(*args, resume=resume, save_checkpoint=snapshots.append)
                else:
                    with self.assertRaisesRegex(PlannerEscalation, "recorder|canvas stub"):
                        implementation(*args, resume=resume, save_checkpoint=snapshots.append)
                    self.assertIn("reviewed fixture binding", snapshots[-1]["escalation"]["findings"])
                self.assertEqual(snapshots[0]["head"], code)
                self.assertEqual(snapshots[0]["stage"], "test-objection")

    def test_coder_and_final_reviewer_receive_approved_test_handoff(self):
        self.implementation([1, 0])
        calls = {call.args[0]: call for call in self.agent.run.call_args_list}
        coder = calls["coder"].args[1]
        reviewer = calls["reviewer"].args[1]
        self.assertEqual(coder["approvedTests"], {"commit": "commit", "findings": "Ticket requirement checked",
                                                  "report": "finished"})
        self.assertEqual(reviewer["approvedTests"], coder["approvedTests"])
        self.assertEqual(reviewer["diffBase"], coder["approvedTests"]["commit"])
        self.assertEqual(calls["coder"].kwargs["stop_after"], "submit_work")

    def test_red_coder_gate_returns_log_to_coder_before_reviewer_runs(self):
        self.assertEqual(self.implementation([1, 1, 0]), "commit")
        self.assertEqual(self.roles, ["test-engineer", "test-reviewer", "coder", "coder", "reviewer"])
        self.assertEqual(self.feedback[2], {"source": "verificationGate", "exitCode": 1, "log": "log 1"})
        self.assertEqual(self.workspace.verify.call_count, 3)

    def test_routine_test_repair_dispatches_without_operator_and_stops_at_bound(self):
        calls = []
        saved = []
        gate = {"exitCode": 1, "log": "missing ghosts seam"}
        resume = {"stage": "planner-escalation", "head": "saved-tests", "testAttempts": 3,
                  "coderAttempts": 0, "feedback": "",
                  "escalation": {"source": "test-reviewer", "verificationGate": gate,
                                 "findings": "Test repair budget exhausted. Use the fixed corner target."}}
        self.workspace.verify.return_value = gate

        def run(role, context, tools, **options):
            calls.append(role)
            if role == "planner-recovery":
                self.assertEqual(context["availableRoles"], ["test-engineer"])
                self.assertNotIn("ask_operator", tools)
                tools["submit_recovery"][1](decision="operator", guidance="Retry the test repair.")
            elif role == "test-engineer":
                self.assertIn("smallest remaining repair", context["feedback"]["plannerGuidance"])
            elif role == "test-reviewer":
                tools["submit_verdict"][1](decision="changes", findings="Still testing the wrong target.")
            return "handoff"

        self.agent.run.side_effect = run
        with self.assertRaisesRegex(PlannerEscalation, "Automatic repair attempts are exhausted"):
            implementation(self.agent, self.workspace, "base",
                           {"owners": {"game": {"tests": ["tests"], "implementation": ["index.html"]}}},
                           {"id": "TICKET-1", "owner": "game"}, resume=resume, save_checkpoint=saved.append)
        self.assertEqual(calls, ["planner-recovery", "test-engineer", "test-reviewer"] * 2)
        self.assertEqual(saved[-1]["stage"], "planner-escalation")
        self.assertEqual(saved[-1]["technicalRecoveries"], 2)

    def test_review_escalation_is_triaged_with_current_write_scope(self):
        head = "scaffold-with-green-gate"
        resume = {"stage": "reviewer", "head": head, "testCommit": "tests",
                  "report": "Scaffold checked", "testAttempts": 1, "coderAttempts": 1,
                  "gate": {"exitCode": 0, "log": "unit tests passed"}}
        saved = []

        def run(role, context, tools, **options):
            if role == "reviewer":
                tools["submit_verdict"][1](decision="escalate", findings="CI workflow path denied")
            else:
                self.assertEqual(role, "planner-recovery")
                self.assertEqual(context["commit"], head)
                self.assertEqual(context["approvedPaths"]["implementation"], ["src"])
                self.assertEqual(context["availableRoles"], ["coder", "test-engineer"])
                self.assertNotIn("apply_patch", tools)
                tools["request_write_path"][1](".github/workflows/ci.yml", "Approve .github/workflows/ci.yml?")

        self.agent.run.side_effect = run
        with self.assertRaisesRegex(PlannerEscalation, "Approve .github/workflows/ci.yml"):
            implementation(self.agent, self.workspace, "base",
                           {"owners": {"game": {"tests": ["tests"], "implementation": ["src"]}}},
                           {"id": "TICKET-1", "owner": "game"}, resume=resume, save_checkpoint=saved.append)
        self.assertEqual(saved[0]["stage"], "planner-recovery")
        self.assertEqual(saved[-1]["head"], head)
        self.assertEqual(saved[-1]["stage"], "operator-decision")
        self.assertEqual(saved[-1]["operatorDecision"]["writePath"], ".github/workflows/ci.yml")

    def test_persistently_red_coder_gate_escalates_after_two_repairs(self):
        saved = []
        with self.assertRaisesRegex(PlannerEscalation, "still failing after three Coder attempts"):
            self.implementation([1, 1, 1, 1, 1, 1], save_checkpoint=saved.append)
        self.assertEqual(self.roles.count("coder"), 5)
        self.assertNotIn("reviewer", self.roles)
        self.assertEqual(self.roles.count("planner-recovery"), 2)
        self.assertEqual(saved[-1]["stage"], "planner-escalation")

    def test_green_test_gate_returns_to_test_engineer(self):
        self.assertEqual(self.implementation([0, 1, 0]), "commit")
        self.assertEqual(self.roles, ["test-engineer", "test-engineer", "test-reviewer", "coder", "reviewer"])
        self.assertEqual(self.feedback[1]["expected"], "red")

    def test_both_reviewers_can_escalate_without_implementation_rework(self):
        for role, codes, verdicts in (
            ("test-reviewer", [1], {"test_verdict": "escalate"}),
            ("reviewer", [1, 0], {"coder_verdict": "escalate"}),
        ):
            with self.subTest(role=role):
                saved = []
                with self.assertRaisesRegex(PlannerEscalation, "Ticket requirement checked"):
                    self.implementation(codes, save_checkpoint=saved.append, **verdicts)
                self.assertEqual(self.roles[-2:], [role, "planner-recovery"])
                self.assertEqual(saved[-1]["stage"], "operator-decision")
                self.assertEqual(saved[-1]["escalation"]["source"], role)

    def test_resume_final_review_skips_test_coder_and_gate(self):
        state = {"stage": "reviewer", "head": "verified", "testCommit": "tested",
                 "testAttempts": 1, "coderAttempts": 3, "report": "coder finished",
                 "gate": {"exitCode": 0, "log": "passed"}}
        project = {"owners": {"game": {"tests": ["tests"], "implementation": ["index.html"]}}}

        def review(role, context, tools, *, stop_after=None):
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

    def test_progress_reviewer_observes_without_executing_or_changing_code(self):
        self.workspace.verify.side_effect = [{"exitCode": 1, "log": "red"}, {"exitCode": 0, "log": "green"}]
        observed = [{"turn": 24, "toolResults": [{"tool": "apply_patch", "failed": False}]}]
        roles = []

        def run(role, context, tools, *, stop_after=None, on_call_limit=None):
            roles.append(role)
            if role == "coder":
                self.assertIsNone(on_call_limit(observed, 6))
            elif role == "progress-reviewer":
                self.assertEqual(set(tools), {"list_files", "read_file", "read_file_lines", "read_diff", "submit_progress_verdict"})
                self.assertEqual(context["recentCalls"], observed)
                self.assertEqual(stop_after, "submit_progress_verdict")
                tools["submit_progress_verdict"][1](decision="continue", findings="Recent patch applied successfully")
            elif role in ("test-reviewer", "reviewer"):
                tools["submit_verdict"][1](decision="approve", findings="OK")
            return "finished"

        self.agent.run.side_effect = run
        self.assertEqual(implementation(self.agent, self.workspace, "base",
                                        {"owners": {"game": {"tests": ["tests"], "implementation": ["index.html"]}}},
                                        {"id": "TICKET-1", "owner": "game"}), "commit")
        self.assertEqual(roles, ["test-engineer", "test-reviewer", "coder", "progress-reviewer", "reviewer"])

class WrappedVerificationTest(unittest.TestCase):
    def test_offline_shell_check_receives_dependencies_and_preserves_timeout_output(self):
        workspace = Workspace(Path("workspace"), "node:22", ["bash", "scripts/smoke.sh"],
                              environment={"npmManifest": "package.json"})
        timeout = subprocess.TimeoutExpired("docker", 180, output=b"Starting preview",
                                            stderr=b"Last diagnostic")
        with patch.object(workspace, "provision_npm", return_value="sha256:prepared"), patch(
            "harness.subprocess.run", side_effect=[timeout, subprocess.CompletedProcess([], 0)]
        ) as run:
            result = workspace.verify()
        self.assertTrue(result["timedOut"])
        self.assertEqual(result["exitCode"], 124)
        self.assertIn("Starting preview", result["log"])
        self.assertIn("Last diagnostic", result["log"])
        args = run.call_args_list[0].args[0]
        self.assertEqual(args[args.index("--network") + 1], "none")
        self.assertIn("sha256:prepared", args)
        self.assertIn("npm_config_offline=true", args[args.index("-ec") + 1])
        self.assertEqual(run.call_args.args[0], ["docker", "rm", "-f", args[args.index("--name") + 1]])

    def test_failed_install_in_prepared_wrapper_is_a_repairable_script_failure(self):
        workspace = Workspace(Path("workspace"), "node:22", ["bash", "scripts/smoke.sh"],
                              environment={"npmManifest": "package.json"})
        with patch.object(workspace, "provision_npm", return_value="sha256:prepared"), patch(
            "harness.subprocess.run",
            return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="npm error code ENOTCACHED\n"),
        ):
            result = workspace.verify()
        self.assertEqual(result["exitCode"], 1)
        self.assertIn("Remove package installation", result["log"])
