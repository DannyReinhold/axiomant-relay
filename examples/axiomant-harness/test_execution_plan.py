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

    def test_open_session_survives_aborts_and_can_retry(self):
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

            attempts = []

            def implement(agent, workspace, initial, project, ticket, *, resume, save_checkpoint):
                self.assertEqual(workspace.git("status", "--porcelain"), "")
                attempts.append(ticket["id"])
                if len(attempts) == 1:
                    (workspace.path / "index.html").write_text("verified", encoding="utf-8")
                    workspace.git("add", "index.html")
                    workspace.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "Verified")
                    save_checkpoint({"stage": "reviewer", "head": workspace.git("rev-parse", "HEAD").strip()})
                    raise KeyboardInterrupt
                self.assertEqual(resume["stage"], "reviewer")
                self.assertEqual(workspace.git("show", f"{resume['head']}:index.html"), "verified")
                self.assertEqual(workspace.image, PLAN["image"])
                self.assertEqual(workspace.verification, PLAN["verificationCommand"])
                self.assertEqual(project["owners"][TICKET["owner"]]["implementation"], ["index.html"])
                self.assertEqual(json.loads(state.read_text())["executionPlans"][TICKET["id"]]["base"], base)
                return resume["head"]

            def plan(agent, workspace, base, project, history, drafts, memory, *, escalations, execution_status, ask_operator, team=False, **planning_options):
                saved = json.loads(state.read_text())
                if saved.get("failedTurn") is None:
                    drafts["NEW"] = {"id": "NEW", "owner": "pacman-game"}
                    raise KeyboardInterrupt
                self.assertEqual(saved["failedTurn"], "try planning")
                self.assertIn("NEW", saved["drafts"])
                self.assertEqual(history[-1]["text"], "try planning")
                return "planned"

            with patch.dict(os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}), patch(
                "sys.argv", cmdline
            ), patch("harness.plan", side_effect=plan) as planner, patch("harness.propose_execution", return_value=PLAN), patch(
                "harness.implementation", side_effect=implement
            ) as implementation, patch("builtins.input", side_effect=[
                "try planning", "/retry", "/approve PACMAN-001", "n",
                "/approve PACMAN-001", "", "/quit", "/approve PACMAN-001", "", "/quit",
            ]), contextlib.redirect_stdout(io.StringIO()) as output:
                harness.main()
                self.assertEqual(json.loads(state.read_text())["workflowCheckpoints"][TICKET["id"]]["workflow"]["stage"],
                                 "reviewer")
                harness.main()

            self.assertEqual(planner.call_count, 2)
            self.assertEqual(implementation.call_count, 2)
            self.assertIn("Execution cancelled", output.getvalue())
            self.assertIn("Ticket PACMAN-001 · INTERRUPTED", output.getvalue())
            self.assertIn("Ticket PACMAN-001 · IMPLEMENTED", output.getvalue())
            self.assertIn("Planning interrupted", output.getvalue())
            self.assertEqual(json.loads(state.read_text())["approved"], [TICKET["id"]])
            self.assertEqual(json.loads(state.read_text())["workflowCheckpoints"], {})

    def test_apply_copies_checkpoint_and_later_result_to_project_without_switching_head(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = Path(temp_dir) / "repo"
            repo.mkdir()
            harness.current_repository(repo)
            project = harness.Workspace(repo, None, [])
            branch = project.git("symbolic-ref", "HEAD")
            base = harness.default_base(repo)
            out = Path(temp_dir) / "session"
            out.mkdir()
            key = TICKET["id"]
            (out / "state.json").write_text(json.dumps({"drafts": {key: TICKET}}), encoding="utf-8")
            cmdline = ["harness.py", "--repository", str(repo), "--model", "fixture", "--out", str(out), "--plain"]

            def implement(agent, workspace, initial, project_config, ticket, *, resume, save_checkpoint):
                file = workspace.path / "index.html"
                file.write_bytes(b"finished\n" if resume else b"draft\n")
                workspace.git("add", "index.html")
                workspace.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "Snapshot")
                commit = workspace.git("rev-parse", "HEAD").strip()
                if not resume:
                    save_checkpoint({"stage": "coder", "head": commit})
                    raise KeyboardInterrupt
                return commit

            with patch.dict(os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}), patch(
                "sys.argv", cmdline
            ), patch("harness.propose_execution", return_value=PLAN), patch(
                "harness.implementation", side_effect=implement
            ), patch("builtins.input", side_effect=[
                f"/approve {key}", "", "/apply", "/quit",
                f"/approve {key}", "", f"/apply {key}", f"/apply {key}", "/quit",
            ]), contextlib.redirect_stdout(io.StringIO()) as output:
                harness.main()
                self.assertEqual((repo / "index.html").read_bytes(), b"draft\n")
                harness.main()
            self.assertEqual((repo / "index.html").read_bytes(), b"finished\n")
            self.assertEqual(harness.default_base(repo), base)
            self.assertEqual(project.git("symbolic-ref", "HEAD"), branch)
            self.assertEqual(project.git("ls-files"), "")
            self.assertIn("NO CHANGES TO APPLY", output.getvalue())

    def test_planner_reads_checkpoint_and_failure_after_restart(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = Path(temp_dir) / "repo"
            repo.mkdir()
            base = harness.default_base(harness.current_repository(repo))
            out = Path(temp_dir) / "session"
            out.mkdir()
            state = out / "state.json"
            key = TICKET["id"]
            state.write_text(json.dumps({"drafts": {key: TICKET}}), encoding="utf-8")
            cmdline = ["harness.py", "--repository", str(repo), "--base", base,
                       "--model", "fixture", "--out", str(out), "--plain"]

            def implement(agent, workspace, initial, project, ticket, *, resume, save_checkpoint):
                save_checkpoint({"stage": "coder", "head": initial,
                                 "feedback": {"exitCode": 1, "log": "canvas recorder disconnected"}})
                raise ValueError("coder produced no changes")

            def model(agent, role, context, tools, **options):
                self.assertEqual(role, "planner")
                self.assertEqual(context["drafts"][key]["status"], "resume available")
                self.assertEqual(context["drafts"][key]["lastOutcome"], "failed")
                status = tools["read_ticket_execution"][1](ticket_id=key)
                self.assertEqual(status["nextStage"], "coder")
                self.assertEqual(status["checkpoint"], base)
                self.assertEqual(status["lastError"], "coder produced no changes")
                self.assertEqual(status["feedback"]["log"], "canvas recorder disconnected")
                self.assertEqual(context["escalatedTickets"], [])
                return "Resume at coder."

            with patch.dict(os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}), patch(
                "sys.argv", cmdline
            ), patch("harness.propose_execution", return_value=PLAN), patch(
                "harness.implementation", side_effect=implement
            ), patch.object(harness.Agent, "run", autospec=True, side_effect=model) as request, patch(
                "builtins.input", side_effect=[f"/approve {key}", "", "/quit", f"Is {key} blocked?", "/quit"],
            ), contextlib.redirect_stdout(io.StringIO()):
                harness.main()
                harness.main()
            request.assert_called_once()

    def test_project_switch_uses_each_repositories_session_and_working_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            first = (Path(temp_dir) / "first").resolve()
            second = (Path(temp_dir) / "second project").resolve()
            first.mkdir()
            second.mkdir()
            before = Path.cwd()
            first_ticket = {"id": "FIRST", "owner": "game", "title": "First project ticket"}

            def initialise():
                harness.current_repository(first)
                session = first / ".git" / "axiomant-harness"
                session.mkdir()
                (session / "state.json").write_text(json.dumps({"drafts": {"FIRST": first_ticket}}),
                                                    encoding="utf-8")

            initialise()

            def planner(agent, workspace, base, project, history, drafts, memory, **options):
                self.assertEqual(Path.cwd(), second)
                self.assertEqual(drafts, {})
                drafts["SECOND"] = {"id": "SECOND", "owner": "game", "title": "Second project ticket"}
                return "Drafted."

            cmdline = ["harness.py", "--repository", str(first), "--model", "fixture", "--plain"]
            with patch.dict(os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}), patch(
                "sys.argv", cmdline
            ), patch("harness.plan", side_effect=planner), patch("harness.implementation") as impl, patch(
                "builtins.input", side_effect=[
                    '/project "../second project"', "/approve FIRST", "Plan second", "/project ../first",
                    "/approve SECOND", "/show FIRST", '/project "../second project"', "/show SECOND", "/quit",
                ],
            ), contextlib.redirect_stdout(io.StringIO()) as output:
                harness.main()

            impl.assert_not_called()
            self.assertEqual(Path.cwd(), before)
            self.assertEqual(output.getvalue().count("Ticket not found"), 2)
            self.assertIn("First project ticket", output.getvalue())
            self.assertIn("Second project ticket", output.getvalue())

    def test_resume_uses_checkpoint_scope_after_cached_proposal_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory).resolve()
            harness.current_repository(repo)
            out = repo / ".git" / "axiomant-harness"
            out.mkdir()
            state = out / "state.json"
            key = TICKET["id"]
            state.write_text(json.dumps({"drafts": {key: TICKET}}), encoding="utf-8")
            cmdline = ["harness.py", "--repository", str(repo), "--model", "fixture", "--plain"]
            filename = "src/engine/index.js"

            def implement(agent, workspace, initial, project, ticket, *, resume, save_checkpoint):
                if resume is None:
                    save_checkpoint({"stage": "coder", "head": initial, "approvedImplementationFiles": [filename]})
                    raise ValueError("first run interrupted")
                self.assertEqual(project["owners"][ticket["owner"]]["implementation"], PLAN["implementation"])
                self.assertEqual(resume["approvedImplementationFiles"], [filename])
                return initial

            with patch("sys.argv", cmdline), patch("harness.propose_execution", return_value=PLAN), patch(
                "harness.implementation", side_effect=implement
            ) as worker, patch("builtins.input", side_effect=[
                f"/approve {key}", "", "/quit", f"/approve {key}", "/quit",
            ]), contextlib.redirect_stdout(io.StringIO()):
                harness.main()
                saved = json.loads(state.read_text())
                saved["executionPlans"][key]["settings"]["implementation"].append(filename)
                state.write_text(json.dumps(saved), encoding="utf-8")
                harness.main()
            self.assertEqual(worker.call_count, 2)
            self.assertIn(key, json.loads(state.read_text())["approved"])

    def test_resume_recovers_checkpoint_commit_after_reference_is_deleted(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory).resolve()
            harness.current_repository(repo)
            out = repo / ".git" / "axiomant-harness"
            out.mkdir()
            state = out / "state.json"
            key = TICKET["id"]
            state.write_text(json.dumps({"drafts": {key: TICKET}}), encoding="utf-8")
            cmdline = ["harness.py", "--repository", str(repo), "--model", "fixture", "--plain"]

            def implement(agent, workspace, initial, project, ticket, *, resume, save_checkpoint):
                if resume is None:
                    (workspace.path / "index.html").write_text("saved coder output", encoding="utf-8")
                    workspace.git("add", "index.html")
                    workspace.git("-c", "user.name=Test", "-c", "user.email=test@example.com",
                                  "commit", "-m", "Checkpoint")
                    head = workspace.git("rev-parse", "HEAD").strip()
                    save_checkpoint({"stage": "coder", "head": head})
                    raise ValueError("first run interrupted")
                self.assertEqual(workspace.git("show", resume["head"] + ":index.html"), "saved coder output")
                self.assertNotEqual(resume["head"], initial)
                return resume["head"]

            with patch("sys.argv", cmdline), patch("harness.propose_execution", return_value=PLAN), patch(
                "harness.implementation", side_effect=implement
            ) as worker, patch("builtins.input", side_effect=[
                f"/approve {key}", "", "/quit", f"/approve {key}", "/quit",
            ]), contextlib.redirect_stdout(io.StringIO()):
                harness.main()
                ref = json.loads(state.read_text())["workflowCheckpoints"][key]["ref"]
                harness.command(["git", "-C", str(repo), "update-ref", "-d", ref])
                harness.main()
            self.assertEqual(worker.call_count, 2)
            self.assertIn(key, json.loads(state.read_text())["approved"])

    def test_restart_replaces_unavailable_checkpoint_and_keeps_ticket_grants(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory).resolve()
            harness.current_repository(repo)
            out = repo / ".git" / "axiomant-harness"
            out.mkdir()
            state = out / "state.json"
            key = TICKET["id"]
            filename = "src/engine/index.js"
            state.write_text(json.dumps({"drafts": {key: TICKET}}), encoding="utf-8")
            cmdline = ["harness.py", "--repository", str(repo), "--model", "fixture", "--plain"]
            attempts = []

            def implement(agent, workspace, initial, project, ticket, *, resume, save_checkpoint):
                attempts.append(initial)
                self.assertIsNone(resume)
                if len(attempts) == 1:
                    save_checkpoint({"stage": "coder", "head": initial, "approvedImplementationFiles": [filename]})
                    raise ValueError("first run interrupted")
                self.assertEqual(workspace.project_files, [filename])
                return initial

            with patch("sys.argv", cmdline), patch("harness.propose_execution", return_value=PLAN), patch(
                "harness.implementation", side_effect=implement
            ), patch("builtins.input", side_effect=[
                f"/approve {key}", "", "/quit",
                f"/approve {key}", f"/restart {key}", "n", f"/restart {key}", "y", "", "/quit",
            ]), contextlib.redirect_stdout(io.StringIO()) as output:
                harness.main()
                saved = json.loads(state.read_text())
                saved["workflowCheckpoints"][key]["workflow"]["head"] = "9" * 40
                state.write_text(json.dumps(saved), encoding="utf-8")
                harness.main()
            self.assertIn("is unavailable locally", output.getvalue())
            self.assertEqual(attempts, [attempts[0]] * 2)
            result = json.loads(state.read_text())
            self.assertIn(key, result["approved"])
            self.assertNotIn(key, result["workflowCheckpoints"])

    def test_operator_can_preapprove_one_file_for_an_unstarted_ticket(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory).resolve()
            harness.current_repository(repo)
            out = repo / ".git" / "axiomant-harness"
            out.mkdir()
            key = TICKET["id"]
            filename = "src/engine/index.js"
            (out / "state.json").write_text(json.dumps({"drafts": {key: TICKET}}), encoding="utf-8")
            cmdline = ["harness.py", "--repository", str(repo), "--model", "fixture", "--plain"]
            with patch("sys.argv", cmdline), patch("harness.propose_execution", return_value=PLAN), patch(
                "harness.implementation", side_effect=ValueError("test run stopped")
            ) as implement, patch("builtins.input", side_effect=[
                f"/allow-path {key} {filename}", "", "/quit", f"/approve {key}", "", "/quit",
            ]), contextlib.redirect_stdout(io.StringIO()):
                harness.main()
                implement.assert_not_called()
                harness.main()
            self.assertEqual(implement.call_args.args[1].project_files, [filename])
            permissions = json.loads((out / "settings.json").read_text())["permissions"]
            self.assertEqual(permissions["ticketFiles"], {key: [filename]})
            self.assertNotIn("files", permissions)

    def test_operator_can_approve_one_extra_file_and_resume_the_paused_checkpoint(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = Path(temp_dir) / "repo"
            repo.mkdir()
            base = harness.default_base(harness.current_repository(repo))
            out = Path(temp_dir) / "session"
            out.mkdir()
            state = out / "state.json"
            key = TICKET["id"]
            filename = ".github/workflows/ci.yml"
            state.write_text(json.dumps({"drafts": {key: TICKET}}), encoding="utf-8")
            cmdline = ["harness.py", "--repository", str(repo), "--model", "fixture", "--out", str(out), "--plain"]
            attempts = []

            def implement(agent, workspace, initial, project, ticket, *, resume, save_checkpoint):
                attempts.append(resume)
                if len(attempts) == 1:
                    (workspace.path / "index.html").write_text("scaffold", encoding="utf-8")
                    workspace.git("add", "index.html")
                    workspace.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "Scaffold")
                    head = workspace.git("rev-parse", "HEAD").strip()
                    save_checkpoint({"stage": "operator-decision", "head": head, "plannerRecoveryUsed": True,
                                     "operatorDecision": {"question": "CI file denied",
                                                          "options": [f"Grant write access to {filename} and resume"],
                                                          "writePath": filename},
                                     "escalation": {"source": "reviewer", "findings": "CI file denied"}})
                    raise harness.PlannerEscalation("CI file denied")
                self.assertEqual(resume["stage"], "coder")
                self.assertEqual(resume["approvedImplementationFiles"], [filename])
                self.assertEqual(workspace.git("show", resume["head"] + ":index.html"), "scaffold")
                grant = harness.ExactWritePath(filename)
                self.assertTrue(harness.matches(filename, [grant]))
                self.assertFalse(harness.matches(filename + "/other", [grant]))
                return resume["head"]

            with patch.dict(os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}), patch(
                "sys.argv", cmdline
            ), patch("harness.propose_execution", return_value=PLAN) as propose, patch(
                "harness.implementation", side_effect=implement
            ), patch("builtins.input", side_effect=[
                f"/approve {key}", "", f"/allow-path {key} {filename}", "n", "/quit",
                "1", "/quit",
            ]), contextlib.redirect_stdout(io.StringIO()):
                harness.main()
                self.assertEqual(len(attempts), 1)
                self.assertNotIn("approvedImplementationFiles",
                                 json.loads(state.read_text())["workflowCheckpoints"][key]["workflow"])
                harness.main()
            self.assertEqual(len(attempts), 2)
            propose.assert_called_once()

    def test_planner_decision_restores_menu_and_accepts_numbers_and_free_text(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = Path(temp_dir).resolve()
            harness.current_repository(repo)
            out = repo / ".git" / "axiomant-harness"
            cmdline = ["harness.py", "--repository", str(repo), "--model", "fixture", "--plain"]
            answers = []

            def planner(agent, role, context, tools, **options):
                self.assertEqual(options["stop_after"], "ask_operator")
                message = context["conversation"][-1]["text"]
                if message.startswith("Reply to the pending decision: "):
                    answers.append(json.loads(message.split(": ", 1)[1]))
                if len(answers) < 2:
                    tools["ask_operator"][1](question="Which mode?", options_json='["Local play", "Computer opponent"]')
                return ""

            with patch.dict(os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}), patch(
                "sys.argv", cmdline
            ), patch.object(harness.Agent, "run", autospec=True, side_effect=planner), patch(
                "builtins.input", side_effect=["Plan the game", "/quit", "What about both?", "2", "/quit"],
            ), contextlib.redirect_stdout(io.StringIO()) as output:
                harness.main()
                self.assertIsNotNone(json.loads((out / "state.json").read_text())["planningDecision"])
                harness.main()
            self.assertEqual(answers[0]["answer"], "What about both?")
            self.assertNotIn("selectedOption", answers[0])
            self.assertEqual(answers[1]["selectedOption"], 2)
            self.assertEqual(answers[1]["answer"], "Computer opponent")
            self.assertIn("Free text", output.getvalue())

    def test_recovery_decision_resumes_same_checkpoint_without_changing_permissions(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = Path(temp_dir).resolve()
            harness.current_repository(repo)
            out = repo / ".git" / "axiomant-harness"
            out.mkdir()
            key = TICKET["id"]
            (out / "state.json").write_text(json.dumps({"drafts": {key: TICKET}}), encoding="utf-8")
            cmdline = ["harness.py", "--repository", str(repo), "--model", "fixture", "--plain"]
            menu = {"question": "Which approach?", "options": ["Retain the scope", "Change the specification"]}
            attempts = []

            def implement(agent, workspace, initial, project, ticket, *, resume, save_checkpoint):
                attempts.append(resume)
                if len(attempts) == 1:
                    save_checkpoint({"stage": "operator-decision", "head": initial,
                                     "operatorDecision": menu, "escalation": {"source": "reviewer", "findings": "Choose"}})
                    raise harness.PlannerEscalation(menu["question"])
                self.assertEqual(resume["stage"], "planner-recovery")
                self.assertEqual(resume["head"], initial)
                self.assertEqual(resume["operatorResponse"]["answer"], "Can we do both?")
                self.assertEqual(project["owners"][ticket["owner"]]["implementation"], PLAN["implementation"])
                self.assertNotIn("approvedImplementationFiles", resume)
                return initial

            with patch.dict(os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}), patch(
                "sys.argv", cmdline
            ), patch("harness.propose_execution", return_value=PLAN) as propose, patch(
                "harness.implementation", side_effect=implement
            ), patch("builtins.input", side_effect=[f"/approve {key}", "", "/quit", "Can we do both?", "/quit"],
            ), contextlib.redirect_stdout(io.StringIO()):
                harness.main()
                harness.main()
            self.assertEqual(len(attempts), 2)
            propose.assert_called_once()

    def test_project_permissions_are_persistent_and_revocable(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory).resolve()
            harness.current_repository(repo)
            settings = repo / ".git" / "axiomant-harness" / "settings.json"
            with patch("sys.argv", ["harness.py", "--repository", str(repo), "--model", "local", "--plain"]), patch(
                "builtins.input", side_effect=[
                    "/permissions npm-download allow", "/permissions file add package.json", "/quit",
                    "/permissions", "/permissions npm-download ask", "/permissions file remove package.json", "/quit",
                ],
            ), contextlib.redirect_stdout(io.StringIO()) as output:
                harness.main()
                self.assertEqual(json.loads(settings.read_text())["permissions"],
                                 {"npm-download": "allow", "files": ["package.json"]})
                harness.main()
                self.assertIn("Exact files: package.json", output.getvalue())
                self.assertEqual(json.loads(settings.read_text())["permissions"],
                                 {"npm-download": "ask", "files": []})

    def test_project_settings_and_role_models_survive_restart(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = Path(temp_dir).resolve()
            harness.current_repository(repo)
            cmdline = ["harness.py", "--repository", str(repo), "--model", "local-qwen4", "--plain"]
            captures = []

            def planner(agent, role, context, tools, **options):
                captures.append((agent.model, agent.thinking_level, agent.model_profile("planner"),
                                 agent.model_profile("coder"), agent.model_profile("planner-compaction")))
                return "Planned."

            with patch.dict(os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:8080/v1/chat/completions",
                                         "TEST_PROVIDER_KEY": "test-key-not-for-storage"}), patch(
                "sys.argv", cmdline
            ), patch.object(harness.Agent, "run", autospec=True, side_effect=planner), patch(
                "builtins.input", side_effect=[
                    "/model add remote review-model https://example.com/v1/chat/completions TEST_PROVIDER_KEY",
                    "/role planner remote", "/settings set thinking medium", "/quit",
                    "Help me plan", "/quit",
                ],
            ), contextlib.redirect_stdout(io.StringIO()) as output:
                harness.main()
                harness.main()
            self.assertEqual(captures, [("local-qwen4", "medium", "remote", None, "remote")])
            self.assertIn("Get started", output.getvalue())
            self.assertIn("/model", output.getvalue())
            saved = (repo / ".git" / "axiomant-harness" / "settings.json").read_text(encoding="utf-8")
            self.assertIn("TEST_PROVIDER_KEY", saved)
            self.assertNotIn("test-key-not-for-storage", saved)

    def test_verifier_recovery_validates_scope_before_accepting_proposal(self):
        def run(role, context, tools, *, stop_after):
            submit = tools["propose_execution"][1]
            with self.assertRaisesRegex(ValueError, "Keep approved implementation paths"):
                submit(json.dumps({**PLAN, "implementation": ["index.html", "package.json"]}))
            with self.assertRaisesRegex(ValueError, "Keep approved tests paths"):
                submit(json.dumps({**PLAN, "tests": ["tests/replacement.js"]}))
            submit(json.dumps({**PLAN, "image": "vitest-offline:1"}))

        with patch("harness.read_tools", return_value={}), patch.object(harness.Agent, "run", side_effect=run):
            proposal = harness.propose_execution(harness.Agent.__new__(harness.Agent), None, "base", TICKET,
                                                 None, PLAN, "Vitest missing", locked_scope=PLAN)
        self.assertEqual(proposal, {**PLAN, "image": "vitest-offline:1"})

    def test_verifier_replacement_keeps_test_checkpoint_and_write_paths(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = Path(temp_dir).resolve()
            harness.current_repository(repo)
            out = repo / ".git" / "axiomant-harness"
            out.mkdir()
            key = TICKET["id"]
            (out / "state.json").write_text(json.dumps({"drafts": {key: TICKET}}), encoding="utf-8")
            cmdline = ["harness.py", "--repository", str(repo), "--model", "fixture", "--plain"]
            attempts = []

            def implement(agent, workspace, initial, project, ticket, *, resume, save_checkpoint):
                attempts.append(resume)
                if len(attempts) == 1:
                    (workspace.path / "index.html").write_text("tests checkpoint fixture", encoding="utf-8")
                    workspace.git("add", "index.html")
                    workspace.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "Saved")
                    head = workspace.git("rev-parse", "HEAD").strip()
                    save_checkpoint({"stage": "verification-blocked", "head": head, "recoveryStage": "test-gate",
                                     "escalation": {"source": "verification-environment", "findings": "Vitest missing"}})
                    raise harness.PlannerEscalation("Vitest missing")
                if len(attempts) == 2:
                    self.assertEqual(workspace.image, PLAN["image"])
                    self.assertEqual(resume["approvedImplementationFiles"], ["package.json"])
                    raise harness.PlannerEscalation("Still missing Vitest")
                self.assertEqual(workspace.image, "vitest-offline:1")
                self.assertEqual(resume["recoveryStage"], "test-gate")
                self.assertEqual(resume["approvedImplementationFiles"], ["package.json"])
                self.assertEqual(workspace.verification, PLAN["verificationCommand"])
                self.assertEqual(workspace.git("show", resume["head"] + ":index.html"), "tests checkpoint fixture")
                return resume["head"]

            with patch.dict(os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}), patch(
                "sys.argv", cmdline
            ), patch("harness.propose_execution", side_effect=[
                PLAN, harness.PlannerEscalation("Offline image is missing Vitest"),
            ]) as propose, patch(
                "harness.implementation", side_effect=implement
            ), patch("builtins.input", side_effect=[
                f"/approve {key}", "", "/quit",
                f"/approve {key}", f"/allow-path {key} package.json", "", "/quit",
                f"/approve {key}", "", "/quit",
            ]), contextlib.redirect_stdout(io.StringIO()) as output:
                harness.main()
                harness.main()
                with patch("sys.argv", [*cmdline, "--image", "vitest-offline:1"]):
                    harness.main()
            self.assertEqual(propose.call_count, 2)
            self.assertIn("Path approved", output.getvalue())
            self.assertIn("VERIFICATION BLOCKED", output.getvalue())
            self.assertNotIn("FAILED", output.getvalue())
            self.assertEqual(len(attempts), 3)
            self.assertIn("Vitest missing", propose.call_args.args)


class DependencyApprovalTest(unittest.TestCase):
    def test_orders_open_transitive_dependencies_once(self):
        drafts = {
            "T1": {},
            "T2": {"dependsOn": ["T1"]},
            "T3": {"dependsOn": ["T1"]},
            "other": {},
            "T5": {"dependsOn": ["T2", "T3"]},
        }
        self.assertEqual(harness.dependency_order("T5", drafts, set()), ["T1", "T2", "T3", "T5"])
        self.assertEqual(harness.dependency_order("T5", drafts, {"T1", "T2"}), ["T3", "T5"])
        with self.assertRaisesRegex(ValueError, "missing ticket T4"):
            harness.dependency_order("T5", {**drafts, "T3": {"dependsOn": ["T4"]}}, set())
        with self.assertRaisesRegex(ValueError, "T5 → T2 → T1 → T5"):
            harness.dependency_order("T5", {**drafts, "T1": {"dependsOn": ["T5"]}}, set())

    def run_chain(self, *, reject=False, pause=False, checkpoint=False):
        drafts = {
            "T1": {"id": "T1", "owner": "game", "title": "Foundation"},
            "T2": {"id": "T2", "owner": "game", "title": "Logic", "dependsOn": ["T1"]},
            "T5": {"id": "T5", "owner": "game", "title": "UI", "dependsOn": ["T1", "T2"]},
            "other": {"id": "other", "owner": "game", "title": "Unrelated"},
        }
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "repo"
            repo.mkdir()
            harness.command(["git", "-C", str(repo), "init"])
            base = harness.default_base(repo)
            out = Path(directory) / "session"
            out.mkdir()
            state = out / "state.json"
            state.write_text(json.dumps({"drafts": drafts}), encoding="utf-8")
            cmdline = ["harness.py", "--repository", str(repo), "--base", base,
                       "--model", "fixture", "--out", str(out), "--plain"]
            attempts = []

            def propose(agent, workspace, initial, ticket, *args, predecessor_plans=(), **kwargs):
                earlier = {"T1": [], "T2": ["T1"], "T5": ["T1", "T2"]}
                already_implemented = json.loads(state.read_text()).get("approved", [])
                self.assertEqual([item["ticket"]["id"] for item in predecessor_plans],
                                 [key for key in earlier[ticket["id"]] if key not in already_implemented])
                return {**PLAN, "implementation": [f"{ticket['id']}.txt"]}

            def implement(agent, workspace, initial, project, ticket, **kwargs):
                key = ticket["id"]
                for dependency in ticket.get("dependsOn", []):
                    self.assertEqual(workspace.git("show", f"{initial}:{dependency}.txt").strip(), dependency)
                self.assertEqual(project["owners"][ticket["owner"]]["implementation"], [f"{key}.txt"])
                attempts.append(key)
                if pause and attempts == ["T1", "T2"]:
                    if checkpoint:
                        (workspace.path / "T2.txt").write_text("staged work\n", encoding="utf-8")
                        workspace.git("add", "T2.txt")
                        workspace.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "Partial T2")
                        kwargs["save_checkpoint"]({"stage": "coder", "head": workspace.git("rev-parse", "HEAD").strip()})
                    raise ValueError("fixture failure")
                if checkpoint and attempts == ["T1", "T2", "T2"]:
                    saved = kwargs["resume"]
                    self.assertIsNotNone(saved)
                    self.assertEqual(workspace.git("show", f"{saved['head']}:T2.txt").strip(), "staged work")
                    workspace.git("reset", "--hard", saved["head"])
                (workspace.path / f"{key}.txt").write_text(key + "\n", encoding="utf-8")
                workspace.git("add", f"{key}.txt")
                workspace.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", key)
                return workspace.git("rev-parse", "HEAD").strip()

            inputs = ["/approve T5", "n" if reject else "", "/quit"]
            if pause:
                inputs = ["/approve T5", "", "/approve T5", "", "/quit"]
            with patch.dict(os.environ, {"RELAY_MODEL_ENDPOINT": "http://127.0.0.1:1"}), patch(
                "sys.argv", cmdline
            ), patch("harness.propose_execution", side_effect=propose), patch(
                "harness.implementation", side_effect=implement
            ), patch("builtins.input", side_effect=inputs) as prompts, contextlib.redirect_stdout(io.StringIO()) as output:
                harness.main()
            saved = json.loads(state.read_text())
            self.assertEqual(prompts.call_count, len(inputs))
            self.assertNotIn("Ticket other · IMPLEMENTED", output.getvalue())
            return attempts, saved.get("approved", [])

    def test_one_confirmation_runs_dependencies_on_cumulative_snapshots(self):
        self.assertEqual(self.run_chain(), (["T1", "T2", "T5"], ["T1", "T2", "T5"]))

    def test_declining_combined_approval_runs_nothing(self):
        self.assertEqual(self.run_chain(reject=True), ([], []))

    def test_failure_stops_chain_and_retry_skips_completed_prerequisite(self):
        self.assertEqual(self.run_chain(pause=True), (["T1", "T2", "T2", "T5"], ["T1", "T2", "T5"]))


    def test_retry_reuses_saved_prerequisite_checkpoint(self):
        self.assertEqual(self.run_chain(pause=True, checkpoint=True), (["T1", "T2", "T2", "T5"], ["T1", "T2", "T5"]))

class BootstrapApprovalTest(unittest.TestCase):
    def test_explicit_npm_preparation_is_approved_with_the_ticket_only(self):
        for policy in (None, "ask"):
            with self.subTest(policy=policy), tempfile.TemporaryDirectory() as directory:
                repo = Path(directory).resolve()
                harness.current_repository(repo)
                out = repo / ".git" / "axiomant-harness"
                out.mkdir()
                environment = {"tools": ["bash", "npm"], "npmManifest": "package.json"}
                ticket = {**TICKET, "kind": "bootstrap", "environment": environment}
                key = ticket["id"]
                proposal = {**PLAN, "tests": [], "implementation": ["package.json", "scripts"],
                            "verificationCommand": ["bash", "scripts/smoke.sh"], "environment": environment}
                state = out / "state.json"
                state.write_text(json.dumps({"drafts": {key: ticket}}), encoding="utf-8")
                settings = out / "settings.json"
                settings.write_text(json.dumps({"permissions": {"npm-download": policy} if policy else {}}),
                                    encoding="utf-8")
                cmdline = ["harness.py", "--repository", str(repo), "--model", "fixture", "--plain"]
                with patch("sys.argv", cmdline), patch("harness.propose_execution", return_value=proposal), patch(
                    "harness.implementation", side_effect=ValueError("test run stopped")
                ) as implement, patch("builtins.input", side_effect=[
                    f"/approve {key}", "", "/quit",
                ]), contextlib.redirect_stdout(io.StringIO()):
                    harness.main()
                workspace = implement.call_args.args[1]
                self.assertTrue(workspace.needs_npm)
                self.assertEqual(workspace.project_npm_download, policy is None)
                self.assertEqual(json.loads(settings.read_text())["permissions"].get("npm-download"), policy)
