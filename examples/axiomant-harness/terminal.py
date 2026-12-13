"""Interactive presentation, with a plain renderer for captured logs."""

import json
import re
import time

try:
    from rich.console import Console
    from rich.live import Live
    from rich.markdown import Markdown
    from rich.panel import Panel
    from rich.text import Text
except ImportError:
    Console = None


def clean(text):
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", text)


def preview(value):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
    text = clean(text).strip()
    excerpt = "\n".join(text[:480].split("\n")[:5]).rstrip()
    return excerpt + (" ..." if len(excerpt) < len(text) else "")


class Terminal:
    def __init__(self, *, plain=False):
        console = Console() if Console is not None and not plain else None
        self.console = console if console is not None and console.is_terminal and not console.is_dumb_terminal else None
        self.channel = None
        self.live = None
        self.fragments = []

    def status(self, label, message, *, style="dim"):
        if self.console is None:
            print(f"[{label}] {clean(message)}", flush=True)
        else:
            line = Text(f"{label}  ", style="bold cyan")
            line.append(clean(message), style=style)
            self.console.print(line, highlight=False)

    def tool_started(self, label, name, arguments, *, recipient=None):
        question = arguments.get("question") if isinstance(arguments, dict) else None
        if recipient is None or not isinstance(question, str):
            self.status(label, f"TOOL > {name}", style="bold yellow")
            self.show_preview(arguments)
            return
        self.status(label, f"DELEGATE > {recipient} ({name})", style="bold yellow")
        lines = "\n".join(f"  {line}" for line in clean(question).split("\n"))
        if self.console is None:
            print(lines, flush=True)
        else:
            self.console.print(Text(lines), highlight=False)

    def tool_finished(self, label, name, result, duration, failed):
        outcome = "FAILED" if failed else "OK"
        self.status(label, f"TOOL < {name} | {outcome} | {duration:.1f}s", style="bold red" if failed else "green")
        self.show_preview(result)

    def show_preview(self, value):
        excerpt = preview(value)
        if not excerpt:
            return
        text = "\n".join(f"  {line}" for line in excerpt.splitlines())
        if self.console is None:
            print(text, flush=True)
        else:
            self.console.print(Text(text, style="dim"), highlight=False)

    def delta(self, label, channel, fragment):
        title = "thinking" if channel == "reasoning_content" else "response"
        if self.channel != channel:
            self.finish()
            self.channel = channel
            if self.console is None:
                print(f"[{label}] {title}: ", end="", flush=True)
            else:
                self.live = Live(console=self.console, auto_refresh=False, transient=True,
                                 redirect_stdout=False, redirect_stderr=False)
                self.updated = 0.0
                self.title = f"{label} · {title.upper()}"
                self.live.start()

        if self.console is None:
            print(clean(fragment), end="", flush=True)
            return
        self.fragments.append(clean(fragment))
        now = time.monotonic()
        if now - self.updated >= 0.12:
            self.live.update(self.panel(), refresh=True)
            self.updated = now

    def panel(self, *, incomplete=False):
        text = "".join(self.fragments)
        thinking = self.channel == "reasoning_content"
        body = Text(text, style="dim italic") if thinking else Markdown(text, hyperlinks=False)
        return Panel(body, title=Text(self.title + (" · INTERRUPTED" if incomplete else "")),
                     title_align="left", border_style="bright_black" if thinking else "cyan")

    def finish(self, *, incomplete=False):
        if self.channel is None:
            return
        if self.live is None:
            print(flush=True)
        else:
            self.live.stop()
            self.console.print(self.panel(incomplete=incomplete))
            self.live = None
            self.fragments.clear()
        self.channel = None
