import unittest
from unittest.mock import patch

from chat_input import ChatInput, PromptSession, prompt_bindings


class ChatInputTest(unittest.TestCase):
    def test_plain_compose_only_submits_on_send(self):
        with patch("chat_input.PromptSession", None), patch(
            "builtins.input", side_effect=["/compose", "first", "  second", "/send"]
        ):
            self.assertEqual(ChatInput().read(), "first\n  second")

    @unittest.skipIf(PromptSession is None, "optional prompt-toolkit is not installed")
    def test_terminal_newlines_and_explicit_submit(self):
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        for newline in (b"\r", b"\x1b[13;2u"):
            for send in (b"\x1bOQ", b"\x1b\r"):
                with self.subTest(newline=newline, send=send), create_pipe_input() as pipe:
                    session = PromptSession(multiline=True, key_bindings=prompt_bindings(),
                                            input=pipe, output=DummyOutput())
                    pipe.send_bytes(b"first" + newline + b"second" + send)
                    self.assertEqual(session.prompt(), "first\nsecond")
