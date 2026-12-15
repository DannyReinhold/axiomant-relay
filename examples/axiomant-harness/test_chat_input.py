from base64 import b64decode
from io import BytesIO
import unittest
from unittest.mock import patch

from chat_input import ChatInput, PromptSession, clipboard_image, prompt_bindings
from context_budget import ContextBudget, redact_images
from harness import Agent


class ChatInputTest(unittest.TestCase):
    def test_plain_compose_only_submits_on_send(self):
        with patch("chat_input.PromptSession", None), patch(
            "builtins.input", side_effect=["/compose", "first", "  second", "/send"]
        ):
            self.assertEqual(ChatInput().read(), "first\n  second")

    def test_clipboard_screenshot_is_encoded_as_a_multimodal_attachment(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow is not installed")
        with patch("PIL.ImageGrab.grabclipboard", return_value=Image.new("RGB", (2000, 1000))):
            url = clipboard_image()
        prefix, encoded = url.split(",", 1)
        self.assertEqual(prefix, "data:image/png;base64")
        with Image.open(BytesIO(b64decode(encoded))) as image:
            self.assertEqual(image.size, (1600, 800))
        messages = Agent.messages("planner", {"clipboardImage": url, "conversation": []})
        self.assertEqual(messages[1]["content"][1]["image_url"]["url"], url)
        redacted, count = redact_images(messages)
        self.assertEqual(count, 1)
        self.assertNotIn(encoded, str(redacted))
        budget = ContextBudget(16000, 4000)
        self.assertLess(budget.estimate(messages), budget.input_limit)

    def test_paste_keeps_existing_screenshot_if_clipboard_has_no_image(self):
        chat = ChatInput()
        with patch("chat_input.clipboard_image", side_effect=["data:image/png;base64,a", ValueError("No image")]):
            chat.paste_image()
            chat.paste_image()
        self.assertEqual(chat.image, "data:image/png;base64,a")
        self.assertIn("Existing screenshot kept", chat.image_status)
        chat.clear_image()
        self.assertIsNone(chat.image)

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
