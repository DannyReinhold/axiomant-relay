"""Interactive prompt editing with a line-oriented fallback."""

from base64 import b64encode
from io import BytesIO
import sys

from terminal import clean

try:
    from prompt_toolkit import PromptSession
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.input.ansi_escape_sequences import ANSI_SEQUENCES
    from prompt_toolkit.keys import Keys
except ImportError:
    PromptSession = None


def clipboard_image():
    try:
        from PIL import Image, ImageGrab
    except ImportError as error:
        raise ValueError("Install Pillow to paste screenshots (python -m pip install Pillow).") from error
    image = ImageGrab.grabclipboard()
    if not isinstance(image, Image.Image):
        raise ValueError("The clipboard does not contain an image. Copy a screenshot first.")
    image = image.convert("RGB")
    image.thumbnail((1600, 1600))
    with BytesIO() as data:
        image.save(data, format="PNG")
        return "data:image/png;base64," + b64encode(data.getvalue()).decode("ascii")


def prompt_bindings(paste_image=None):
    # CSI-u and modifyOtherKeys encode Shift+Enter separately from plain Enter.
    ANSI_SEQUENCES["\x1b[13;2u"] = Keys.ControlJ
    ANSI_SEQUENCES["\x1b[27;2;13~"] = Keys.ControlJ
    bindings = KeyBindings()

    @bindings.add("enter")
    def submit(event):
        event.current_buffer.validate_and_handle()

    @bindings.add("c-j")
    def newline(event):
        event.current_buffer.insert_text("\n")

    if paste_image is not None:
        @bindings.add("c-g")
        def attach(event):
            paste_image()

    return bindings


class ChatInput:
    def __init__(self, *, model_name=None):
        self.model_name = model_name
        self.editor = None
        self.confirmation_editor = None
        self.image = None
        self.image_status = ""
        if PromptSession is not None and sys.stdin.isatty() and sys.stdout.isatty():
            self.editor = PromptSession(multiline=True, key_bindings=prompt_bindings(self.paste_image),
                                        prompt_continuation="...  ")

    def paste_image(self):
        try:
            self.image = clipboard_image()
        except (ValueError, OSError, RuntimeError, NotImplementedError) as error:
            self.image_status = str(error) + (" Existing screenshot kept." if self.image else "")
        else:
            self.image_status = "Screenshot attached. Enter sends it."

    def clear_image(self):
        self.image = None
        self.image_status = ""

    def toolbar(self):
        model = f"Model: {clean(self.model_name())}  |  " if self.model_name else ""
        return (model + "Enter: send  |  Shift+Enter or Ctrl+J: newline  |  Ctrl+G: paste image"
                + (f"  |  {self.image_status}" if self.image_status else ""))

    def read_confirmation(self, prompt):
        if self.editor is None:
            return input(prompt)
        if self.confirmation_editor is None:
            # Reuse the terminal input backend, with separate single-line editing and history.
            self.confirmation_editor = PromptSession(input=self.editor.input, output=self.editor.output)
        return self.confirmation_editor.prompt(prompt)

    def read(self):
        if self.editor is not None:
            line = self.editor.prompt("You> ", bottom_toolbar=self.toolbar).strip()
        else:
            model = f" [{clean(self.model_name())}]" if self.model_name else ""
            line = input(f"You{model}> ").strip()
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
