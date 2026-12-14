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
