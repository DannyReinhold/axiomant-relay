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
    def test_terminal_enter_submits_and_shift_enter_sequences_insert_newlines(self):
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        for newline in (b"\x1b[13;2u", b"\x1b[27;2;13~", b"\n"):
            with self.subTest(newline=newline), create_pipe_input() as pipe:
                session = PromptSession(multiline=True, key_bindings=prompt_bindings(),
                                        input=pipe, output=DummyOutput())
                pipe.send_bytes(b"first" + newline + b"second\r")
                self.assertEqual(session.prompt(), "first\nsecond")
