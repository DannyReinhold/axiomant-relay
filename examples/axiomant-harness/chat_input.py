"""Interactive prompt editing with a line-oriented fallback."""

import sys

try:
    from prompt_toolkit import PromptSession
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.input.ansi_escape_sequences import ANSI_SEQUENCES
    from prompt_toolkit.keys import Keys
except ImportError:
    PromptSession = None


def prompt_bindings():
    ANSI_SEQUENCES.setdefault("\x1b[13;2u", Keys.ControlM)
    bindings = KeyBindings()

    @bindings.add("escape", "enter")
    @bindings.add("f2")
    def submit(event):
        event.current_buffer.validate_and_handle()

    return bindings


class ChatInput:
    def __init__(self):
        self.editor = None
        if PromptSession is not None and sys.stdin.isatty() and sys.stdout.isatty():
            self.editor = PromptSession(multiline=True, key_bindings=prompt_bindings(),
                                        prompt_continuation="...  ")

    def read(self):
        if self.editor is not None:
            return self.editor.prompt("You> ", bottom_toolbar="Enter: newline  |  Esc, then Enter or F2: send").strip()
        line = input("You> ").strip()
        if line != "/compose":
            return line
        print("Enter adds lines. Type /send to submit or /cancel to discard.")
        lines = []
        while True:
            line = input("...  ")
            if line == "/send":
                return "\n".join(lines).strip()
            if line == "/cancel":
                return ""
            lines.append(line)
