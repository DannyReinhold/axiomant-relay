from base64 import b64decode
from io import BytesIO
import unittest
from unittest.mock import patch

from chat_input import ChatInput, PromptSession, clipboard_image, prompt_bindings
from context_budget import ContextBudget, redact_images
from harness import Agent
from model_stream import Progress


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

    def test_status_uses_current_planner_model_and_active_role_model(self):
        agent = Agent("startup-model", None, plain=True)
        agent.model_profiles = {"planner": {"model": "qwen/planner"}, "test": {"model": "qwen/test"}}
        chat = ChatInput(model_name=lambda: agent.model_for("planner"))
        self.assertIn("Model: startup-model", chat.toolbar())
        agent.default_profile = "planner"
        agent.role_profiles["test-engineer"] = "test"
        self.assertIn("Model: qwen/planner", chat.toolbar())
        progress = Progress("test-engineer #1", 10, True, lambda _: None,
                            model=agent.model_for("test-engineer"))
        self.assertIn("test-engineer #1 | qwen/test |", progress.footer(progress.started))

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

    @unittest.skipIf(PromptSession is None, "optional prompt-toolkit is not installed")
    def test_chat_and_confirmation_share_terminal_input(self):
        from execution_plan import confirm_execution
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        for reply, confirmed in (("\r", True), ("y\r", True), ("n\r", False)):
            with self.subTest(reply=reply), create_pipe_input() as pipe:
                chat = ChatInput()
                chat.editor = PromptSession(input=pipe, output=DummyOutput(), multiline=True,
                                            key_bindings=prompt_bindings())
                pipe.send_text("/approve T1\r")
                self.assertEqual(chat.read(), "/approve T1")
                pipe.send_text(reply)
                self.assertEqual(confirm_execution("T1", read_line=chat.read_confirmation), confirmed)
                pipe.send_text("/tickets\r")
                self.assertEqual(chat.read(), "/tickets")
