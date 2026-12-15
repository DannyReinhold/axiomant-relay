from io import StringIO
import unittest

from terminal import Console, Terminal


@unittest.skipIf(Console is None, "Rich is not installed")
class TicketRenderingTest(unittest.TestCase):
    def test_table_and_details_render_execution_statuses(self):
        for state in ("retry available", "resume available", "future status"):
            with self.subTest(state=state):
                output = StringIO()
                terminal = Terminal(plain=True)
                terminal.console = Console(file=output, force_terminal=True, width=120)
                terminal.ticket_table([("PAC-2", state, "game", "Ghosts", "")])
                self.assertIn(state, output.getvalue())
                output.truncate(0)
                output.seek(0)
                terminal.ticket_details("PAC-2", state, {"title": "Ghosts"})
                self.assertIn(state, output.getvalue())

    def test_ticket_prose_renders_markdown_lists_and_preserves_acceptance_fields(self):
        output = StringIO()
        terminal = Terminal(plain=True)
        terminal.console = Console(file=output, force_terminal=True, width=100, no_color=True)
        terminal.ticket_details("T1", "draft", {
            "specification": "Use a **responsive board**.\n\n- Keyboard play\n  - Visible focus\n- Mouse play",
            "requirements": ["Keep **move history**"],
            "acceptance": [{"id": "AC1", "given": "A new game", "when": "White plays", "then": "Black is next"}],
        })
        rendered = output.getvalue()
        self.assertIn("• Keyboard play", rendered)
        self.assertIn("Visible focus", rendered)
        self.assertIn("• Keep", rendered)
        self.assertNotIn("**responsive board**", rendered)
        for part in ("AC1", "Given", "A new game", "When", "White plays", "Then", "Black is next"):
            self.assertIn(part, rendered)
