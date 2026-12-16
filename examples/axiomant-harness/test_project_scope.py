import json
from pathlib import Path
import unittest

from harness import PROMPTS, plan


class PlanningScopeTest(unittest.TestCase):
    def test_open_planner_uses_chat_and_can_save_a_generic_owner(self):
        class Planner:
            def run(agent, role, context, tools):
                self.assertEqual(role, "planner")
                self.assertIsNone(context["project"])
                self.assertEqual(context["conversation"], conversation)
                return tools["draft_ticket"][1](ticket_json=json.dumps(ticket))

        conversation = [{"role": "operator", "text": "Plan a maze game in one HTML file"}]
        ticket = {"id": "movement", "owner": "game", "title": "Playable movement",
                  "specification": "Create a navigable maze", "acceptance": [{"id": "A1", "then": "Arrow keys move the player",
                                  "verification": {"gate": "browser", "evidence": "Press an arrow and observe movement"}}]}
        drafts = {}
        result = plan(Planner(), None, None, None, conversation, drafts)
        self.assertEqual(result["draft"], "movement")
        self.assertEqual(drafts, {"movement": ticket})
        self.assertNotIn("Vernac", PROMPTS["implementation"]["bootstrap"])

    def test_explicit_example_keeps_its_ownership_rules(self):
        class Planner:
            def run(agent, role, context, tools):
                self.assertIn("lending desk", context["project"]["brief"])
                return tools["draft_ticket"][1](ticket_json='{"id":"movement","owner":"game"}')

        project = json.loads(Path(__file__).with_name("project.json").read_text(encoding="utf-8"))
        with self.assertRaisesRegex(ValueError, "declared"):
            plan(Planner(), None, None, project, [], {})
