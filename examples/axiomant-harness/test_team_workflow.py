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
                tools["submit_domain_concept"][1](**DOMAIN)
            elif role == "domain-reviewer":
                tools["submit_domain_review"][1](issues=[])
            elif role == "technical-expert":
                self.assertNotIn("conversation", context)
                tools["submit_technical_concept"][1](**CONCEPT)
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
        self.assertEqual(calls, ["planner", "domain-expert", "domain-reviewer", "technical-expert", "devops", "test-engineer",
                                 "test-reviewer", "coder", "coder", "coder", "reviewer"])

    def test_repeated_trace_error_restarts_focused_and_checkpoint_survives_restart(self):
        domain = json.loads(json.dumps(DOMAIN))
        domain["tickets"].append({**domain["tickets"][0], "id": "T2", "dependsOn": ["T1"]})
        invalid = json.loads(json.dumps(CONCEPT))
        invalid["steps"][0]["id"] = "s1"
        invalid["steps"][0]["criteria"] = ["package.json exists and parses", "node --version exits 0"]
        experts = []
        failed_calls = 0

        def reply(name, **arguments):
            return {"tool_calls": [{"id": name, "function": {"name": name, "arguments": json.dumps(arguments)}}]}

        def request(agent, role, turn, body):
            nonlocal failed_calls
            context = json.loads(body["messages"][1]["content"])
            if role == "planner":
                if turn == 1:
                    return reply("plan_team", brief="Build a board with starting pieces.")
                return {"content": "Planning paused. Use /resume-plan."}
            experts.append((role, context.get("assignment")))
            if role == "domain-expert":
                return reply("submit_domain_concept", **domain)
            if role == "domain-reviewer":
                return reply("submit_domain_review", issues=[])
            tool = next(x["function"] for x in body["tools"] if x["function"]["name"] == "submit_technical_concept")
            step_fields = tool["parameters"]["properties"]["steps"]["items"]["properties"]
            self.assertNotIn("criteria", step_fields)
            self.assertEqual(step_fields["covers"]["items"]["enum"], ["AC1"])
            if context["assignment"] == "T1":
                return reply("submit_technical_concept", **CONCEPT)
            failed_calls += 1
            if failed_calls <= 2:
                return reply("submit_technical_concept", **invalid)
            self.assertIn("s1.criteria", context["repair"]["error"])
            self.assertEqual(context["repair"]["proposal"], invalid)
            if failed_calls == 3:
                self.assertIn("Correct the rejected field", context["repair"]["instruction"])
                raise harness.ModelError("Fixture restart")
            return reply("submit_technical_concept", **CONCEPT)

        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory).resolve()
            harness.current_repository(repo)
            args = ["harness.py", "--repository", str(repo), "--model", "fixture", "--plain"]
            state_file = repo / ".git/axiomant-harness/state.json"
            with patch("sys.argv", args), patch.object(harness.Agent, "request", autospec=True, side_effect=request), \
                    patch("builtins.input", side_effect=["Plan the board", "/quit", "/resume-plan", "/quit"]), \
                    contextlib.redirect_stdout(io.StringIO()):
                harness.main()
                paused = json.loads(state_file.read_text())
                self.assertEqual(paused["drafts"], {})
                checkpoint = paused["teamPlanningCheckpoint"]
                self.assertEqual(checkpoint["brief"], "Build a board with starting pieces.")
                self.assertIn("team", checkpoint["tickets"]["T1"])
                self.assertNotIn("team", checkpoint["tickets"]["T2"])
                harness.main()
            completed = json.loads(state_file.read_text())
            self.assertEqual(list(completed["drafts"]), ["T1", "T2"])
            self.assertEqual(completed["teamPlanningCheckpoint"], {})
        self.assertEqual(experts, [("domain-expert", None), ("domain-reviewer", None), ("technical-expert", "T1"),
                                   *[("technical-expert", "T2")] * 4])

    def test_infers_only_unique_green_consuming_test_gate(self):
        concept = json.loads(json.dumps(CONCEPT))
        test, gate, review = (concept["steps"][n] for n in (1, 4, 5))
        test["covers"] = ["AC1"]
        review.pop("covers")
        result = validate_technical(concept, criteria={"AC1"})
        self.assertEqual(result["steps"][4]["inferredCoverage"], ["AC1"])
        for alternative in ("red", "no suite input", "ambiguous"):
            broken = json.loads(json.dumps(concept))
            gate = broken["steps"][4]
            if alternative == "red":
                gate["expected"] = "red"
            elif alternative == "no suite input":
                gate["inputs"].remove("suite")
                gate["requiresFiles"].remove("tests/board.test.cjs")
            else:
                broken["steps"].insert(5, {**gate, "id": "second-check",
                                            "outputs": [output("second-result", "Separate evidence")]})
            with self.subTest(alternative=alternative), self.assertRaisesRegex(ValueError, "Missing acceptance evidence"):
                validate_technical(broken, criteria={"AC1"})

    def test_reworded_brief_keeps_saved_planning_and_recovers_rejected_proposal(self):
        concept = json.loads(json.dumps(CONCEPT))
        concept["steps"][1]["covers"] = ["AC1"]
        concept["steps"][5].pop("covers")
        ticket = {"id": "T1", "title": "Board", "dependsOn": [], "acceptance": [{"id": "AC1"}]}
        checkpoint = {"brief": "Original confirmed brief", "base": "same",
                      "tickets": {"T1": ticket}, "domainReviewed": True,
                      "rejection": {"role": "technical-expert", "assignment": "T1", "proposal": concept}}
        from unittest.mock import Mock
        workspace, agent = Mock(), Mock()
        workspace.git.return_value = ""
        drafts = {}
        harness.team_plan(agent, workspace, "same", None, drafts, "Reworded by the Planner",
                          checkpoint=checkpoint)
        agent.run.assert_not_called()
        self.assertEqual(drafts["T1"]["team"]["steps"][4]["covers"], ["AC1"])
        self.assertEqual(checkpoint, {})

    def test_domain_review_repairs_turn_order_before_technical_planning(self):
        ticket = {"id": "T1", "title": "En passant", "specification": "Standard chess",
                  "userOutcome": "Play a legal capture", "domainKnowledge": "Standard chess rules",
                  "dependsOn": [], "acceptance": [{"id": "AC1", "given": "An en passant target",
                    "when": "White captures en passant", "then": "White is to move"}],
                  "team": {"obsolete": True}}
        checkpoint = {"brief": "Implement standard chess", "base": "same", "tickets": {"T1": ticket}}
        snapshots = []
        roles = []
        from unittest.mock import Mock
        workspace, agent = Mock(), Mock()
        workspace.git.return_value = ""

        def run(role, context, tools, **kwargs):
            roles.append(role)
            if role == "domain-reviewer":
                criterion = context["domainTickets"]["T1"]["acceptance"][0]
                issues = ([{"ticket": "T1", "criterion": "AC1", "finding": "A White move passes play to Black."}]
                          if criterion["then"] == "White is to move" else [])
                tools["submit_domain_review"][1](issues=issues)
            elif role == "domain-expert":
                tools["submit_domain_corrections"][1](corrections=[{"ticket": "T1", "criterion": "AC1",
                    "given": "An en passant target", "when": "White captures en passant", "then": "Black is to move"}])
            else:
                self.assertEqual(role, "technical-expert")
                self.assertEqual(context["domainAssignment"]["acceptance"][0]["then"], "Black is to move")
                self.assertEqual(context["coverageExample"]["covers"], ["AC1"])
                self.assertNotIn("team", checkpoint["tickets"]["T1"])
                tools["submit_technical_concept"][1](**CONCEPT)

        agent.run.side_effect = run
        drafts = {}
        harness.team_plan(agent, workspace, "same", None, drafts, "Implement standard chess", checkpoint=checkpoint,
                          save=lambda: snapshots.append(json.loads(json.dumps(checkpoint))))
        self.assertEqual(roles, ["domain-reviewer", "domain-expert", "domain-reviewer", "technical-expert"])
        self.assertTrue(any(snapshot.get("domainFindings") for snapshot in snapshots))
        self.assertEqual(drafts["T1"]["acceptance"][0]["then"], "Black is to move")

    def test_domain_review_repairs_upstream_contract_and_checks_it_again(self):
        from unittest.mock import Mock
        original = {"id": "T1", "title": "Game API", "specification": "Create a game.",
                    "userOutcome": "Start a game", "domainKnowledge": "White opens.", "dependsOn": [],
                    "acceptance": [{"id": "AC1", "given": "Empty state", "when": "Created", "then": "Game exists"}],
                    "team": {"old": True}}
        downstream = {"id": "T2", "title": "Play as Black", "specification": "Support playing as Black.",
                      "userOutcome": "Play as Black", "domainKnowledge": "AI opens as White.", "dependsOn": ["T1"],
                      "acceptance": [{"id": "AC1", "given": "Human is Black", "when": "Created",
                                      "then": "The AI has played White's first move"}], "team": {"old": True}}
        checkpoint = {"brief": "Play as either color", "base": "same",
                      "tickets": {"T1": original, "T2": downstream}}
        workspace, agent = Mock(), Mock()
        workspace.git.return_value = ""
        roles = []

        def run(role, context, tools, **kwargs):
            roles.append(role)
            if role == "domain-reviewer":
                provider = context["domainTickets"]["T1"]
                issues = [] if "AI opens" in provider["specification"] else [
                    {"ticket": "T2", "criterion": "AC1", "finding": "T1 has no engine-opening contract."}]
                tools["submit_domain_review"][1](issues=issues)
            elif role == "domain-expert":
                submit = tools["submit_domain_corrections"][1]
                with self.assertRaisesRegex(ValueError, "cycle"):
                    submit(ticketUpdates=[{"ticket": "T1", "dependsOn": ["T2"]}])
                self.assertEqual(checkpoint["tickets"]["T1"]["dependsOn"], [])
                submit(ticketUpdates=[{"ticket": "T1", "specification": "Create a game. AI opens if human is Black.",
                                       "newAcceptance": [{"given": "Human is Black", "when": "Created",
                                                          "then": "Creation includes the AI opening move"}]}])
            else:
                self.assertTrue(checkpoint["domainReviewed"])
                self.assertNotIn("team", checkpoint["tickets"][context["assignment"]])
                concept = json.loads(json.dumps(CONCEPT))
                if context["assignment"] == "T1":
                    concept["steps"][-1]["covers"].append("AC2")
                tools["submit_technical_concept"][1](**concept)

        agent.run.side_effect = run
        drafts = {}
        harness.team_plan(agent, workspace, "same", None, drafts, "Play as either color", checkpoint=checkpoint)
        self.assertEqual(roles, ["domain-reviewer", "domain-expert", "domain-reviewer",
                                 "technical-expert", "technical-expert"])
        self.assertEqual(drafts["T1"]["acceptance"][-1]["id"], "AC2")
        self.assertEqual(drafts["T2"]["acceptance"], downstream["acceptance"])

    def test_module_artifacts_cover_child_files_only_after_handoff(self):
        concept = json.loads(json.dumps(CONCEPT))
        artifact = concept["steps"][3]["outputs"][0]
        artifact.update(path="src/chess", pathKind="directory")
        gate = concept["steps"][4]
        gate["requiresFiles"][-1] = "src/chess/piece.js"
        expected = validate_technical(concept, criteria={"AC1"})
        self.assertEqual(expected["steps"][3]["outputs"][0]["pathKind"], "directory")
        artifact.pop("pathKind")
        migrated = validate_technical(concept, criteria={"AC1"})
        self.assertEqual(migrated["steps"][3]["outputs"][0]["pathKind"], "directory")
        artifact["pathKind"] = "file"
        with self.assertRaisesRegex(ValueError, "needs src/chess/piece.js"):
            validate_technical(concept, criteria={"AC1"})
        artifact["pathKind"] = "directory"
        gate["requiresFiles"][-1] = "src/chess-other/piece.js"
        with self.assertRaisesRegex(ValueError, "needs src/chess-other/piece.js"):
            validate_technical(concept, criteria={"AC1"})
        gate["requiresFiles"][-1] = "src/chess/piece.js"
        gate["inputs"].remove("board")
        gate.pop("onFailure")
        with self.assertRaisesRegex(ValueError, "needs src/chess/piece.js"):
            validate_technical(concept, criteria={"AC1"})

    def test_runtime_distinguishes_tracked_module_from_exact_file(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = harness.current_repository(Path(directory).resolve())
            workspace = harness.Workspace(repo, None, [])
            (repo / "src/chess").mkdir(parents=True)
            (repo / "src/chess/piece.js").write_text("export {};\n")
            self.assertFalse(harness.tracked_artifact(workspace, "src/chess", path_kind="directory"))
            workspace.git("add", "src/chess/piece.js")
            self.assertTrue(harness.tracked_artifact(workspace, "src/chess", path_kind="directory"))
            self.assertFalse(harness.tracked_artifact(workspace, "src/chess"))
            self.assertFalse(harness.tracked_artifact(workspace, "src/chess/board.js"))
            self.assertTrue(harness.tracked_artifact(workspace, "src/chess/piece.js"))

    def test_explicit_review_author_connects_its_single_artifact(self):
        concept = json.loads(json.dumps(CONCEPT))
        concept["steps"][-1]["inputs"] = ["gateEvidence"]
        plan = validate_technical(concept, criteria={"AC1"})
        self.assertEqual(plan["steps"][-1]["inputs"], ["gateEvidence", "board"])
        concept["steps"][3]["outputs"].append(output("second", "A different result"))
        with self.assertRaisesRegex(ValueError, "Available artifacts: board, second"):
            validate_technical(concept, criteria={"AC1"})

    def test_repairs_saved_coverage_without_regenerating_technical_draft(self):
        from unittest.mock import Mock
        concept = json.loads(json.dumps(CONCEPT))
        concept["steps"][-1].pop("covers")
        domain = {"id": "T1", "title": "Moves", "dependsOn": [], "acceptance": [{"id": "AC1"}]}
        checkpoint = {"brief": "Moves", "base": "same", "domainReviewed": True, "tickets": {"T1": domain},
                      "rejection": {"role": "technical-expert", "assignment": "T1", "proposal": concept}}
        workspace, agent = Mock(), Mock()
        workspace.git.return_value = ""

        def run(role, context, tools, **kwargs):
            self.assertEqual(role, "technical-expert")
            self.assertEqual(set(tools), {"submit_coverage_mapping", "report_coverage_gap"})
            self.assertEqual(context["missingCriteria"], [{"id": "AC1"}])
            submit = tools["submit_coverage_mapping"][1]
            with self.assertRaisesRegex(ValueError, "Choose distinct evidence steps"):
                submit(assignments=[{"step": "code", "covers": ["AC1"], "reason": "Not evidence"}])
            self.assertNotIn("team", domain)
            submit(assignments=[{"step": "gate", "covers": ["AC1"], "reason": "Runs the board tests."}])

        agent.run.side_effect = run
        drafts = {}
        harness.team_plan(agent, workspace, "same", None, drafts, "Moves", checkpoint=checkpoint)
        self.assertEqual(agent.run.call_count, 1)
        plan = drafts["T1"]["team"]
        self.assertEqual(plan["steps"][4]["covers"], ["AC1"])
        self.assertEqual(plan["steps"][4]["coverageReason"], "Runs the board tests.")
        self.assertEqual(plan["steps"][4]["command"], concept["steps"][4]["command"])
