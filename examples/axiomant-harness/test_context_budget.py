import unittest

from context_budget import ContextBudget, compact_history
from harness import plan


class ContextManagementTest(unittest.TestCase):
    def test_summary_is_incremental_and_keeps_source_history(self):
        history = list(range(10))
        memory = {"through": 0, "summary": ""}
        calls = []

        def summarize(older, previous):
            calls.append((older, previous))
            return "summary"

        def compact():
            compact_history(history, memory, lambda recent, _: len(recent) <= 5,
                            lambda older, _: len(older) <= 4, summarize)

        compact()
        self.assertEqual(memory["through"], 7)
        compact()
        self.assertEqual(calls, [([0, 1, 2], ""), ([3, 4, 5, 6], "summary")])
        self.assertEqual(history, list(range(10)))

    def test_tool_compaction_preserves_latest_call_pair_and_the_trace_source(self):
        budget = ContextBudget(1600, 400)
        base = [{"role": "system", "content": "rules"}, {"role": "user", "content": "task"}]

        def exchange(call_id):
            return [
                {"role": "assistant", "tool_calls": [
                    {"id": call_id, "function": {"name": "verify", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": call_id, "content": "large output " * 2000},
            ]

        messages = base + exchange("a") + exchange("b")
        selected = budget.tool_context(messages, [])
        self.assertEqual(selected[:2], base)
        self.assertEqual(selected[-2]["tool_calls"][0]["id"], "b")
        self.assertEqual(selected[-1]["tool_call_id"], "b")
        self.assertIn("compacted", selected[-1]["content"])
        self.assertGreater(len(messages[-1]["content"]), 20000)
        self.assertLessEqual(budget.estimate(selected), budget.input_limit)

    def test_specialist_gets_a_question_without_the_planner_transcript(self):
        requests = []

        class FakeAgent:
            def run(self, role, context, tools):
                requests.append((role, context))
                if role == "planner":
                    return tools["consult_ux"][1](question="How should the keyboard controls be introduced?")
                return "Show the keys before the first move."

        plan(FakeAgent(), None, None, {"brief": "An offline maze", "owners": {"game": {}}},
             [{"role": "operator", "text": "Build an offline game"}], {})
        self.assertEqual(requests[1], ("ux", {
            "question": "How should the keyboard controls be introduced?", "projectBrief": "An offline maze",
        }))

    def test_planner_can_read_escalated_review_evidence(self):
        evidence = {"source": "test-reviewer", "findings": "Two criteria conflict.",
                    "verificationGate": {"exitCode": 1, "log": "failed assertion"}}

        class FakeAgent:
            def run(agent, role, context, tools):
                self.assertEqual(context["escalatedTickets"], ["TICKET-1"])
                return tools["read_escalation"][1](ticket_id="TICKET-1")

        self.assertEqual(plan(FakeAgent(), None, None, None, [], {}, escalations={"TICKET-1": evidence}), evidence)

    def test_usage_can_increase_estimate_for_later_requests(self):
        budget = ContextBudget(8192, 2048)
        messages = [{"role": "user", "content": "example " * 80}]
        before = budget.estimate(messages)
        budget.observe(messages, [], {"prompt_tokens": 550})
        self.assertGreater(budget.estimate(messages), before)


class PlannerCompactionFallbackTest(unittest.TestCase):
    def setUp(self):
        from unittest.mock import Mock
        from harness import Agent
        self.agent = Mock()
        self.agent.messages = Agent.messages
        self.agent.budget = ContextBudget(16000, 4096)
        self.agent.thinking_level = "low"
        self.agent.run.return_value = "planned"
        self.history = [{"role": "operator" if i % 2 == 0 else "planner", "text": "past " * 480}
                        for i in range(13)]
        self.memory = {"through": 0, "summary": ""}

    def call_plan(self):
        return plan(self.agent, None, None, None, self.history, {}, self.memory)

    def test_summary_disables_thinking_and_leaves_output_limit_to_regular_request(self):
        self.agent.request.return_value = {"content": "Build an original maze game."}
        self.assertEqual(self.call_plan(), "planned")
        body = self.agent.request.call_args.args[2]
        self.assertEqual(body["reasoning_effort"], "none")
        self.assertNotIn("max_tokens", body)
        self.assertGreater(self.memory["through"], 0)
        self.assertEqual(self.agent.run.call_args.args[1]["conversation"][-3:], self.history[-3:])

    def test_provider_truncation_uses_current_context_if_it_fits(self):
        from model_stream import ModelOutputLimit
        self.agent.request.side_effect = ModelOutputLimit("truncated")
        self.assertEqual(self.call_plan(), "planned")
        self.assertEqual(self.memory, {"through": 0, "summary": ""})
        self.assertEqual(self.agent.run.call_args.args[1]["conversation"], self.history)
        self.assertTrue(self.agent.event.call_args.args[2]["continued"])

    def test_oversized_summary_is_not_saved(self):
        self.agent.request.return_value = {"content": "expanded " * 5000}
        self.assertEqual(self.call_plan(), "planned")
        self.assertEqual(self.memory, {"through": 0, "summary": ""})
        self.assertTrue(self.agent.event.call_args.args[2]["continued"])

    def test_failure_over_the_hard_budget_never_sends_planner_request(self):
        from model_stream import ModelError
        self.history.extend(self.history)
        self.agent.request.side_effect = ModelError("unavailable")
        with self.assertRaisesRegex(ModelError, "exceeds the input budget"):
            self.call_plan()
        self.agent.run.assert_not_called()
        self.assertEqual(self.memory, {"through": 0, "summary": ""})
