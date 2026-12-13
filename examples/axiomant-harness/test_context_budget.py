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

    def test_usage_can_increase_estimate_for_later_requests(self):
        budget = ContextBudget(8192, 2048)
        messages = [{"role": "user", "content": "example " * 80}]
        before = budget.estimate(messages)
        budget.observe(messages, [], {"prompt_tokens": 550})
        self.assertGreater(budget.estimate(messages), before)
