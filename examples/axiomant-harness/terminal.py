"""Interactive presentation, with a plain renderer for captured logs."""

import json
import re
from itertools import chain
import time

try:
    from rich.console import Console, Group
    from rich.live import Live
    from rich.markdown import Markdown
    from rich.panel import Panel
    from rich.segment import Segments
    from rich.syntax import Syntax
    from rich.table import Table
    from rich.text import Text
except ImportError:
    Console = None


WELCOME_ART = r""" /\  \  / ====  __  |  |  /\  |  | ====    __   ___ |     /\  \  /
/  \  \/   ||  /  \ |\/| /  \ |\ |  ||    |  \ |    |    /  \  \/
|--|  /\   ||  |  | |  | |--| | \|  ||    |__/ |--  |    |--|  ||
|  | /  \  ||  |  | |  | |  | |  |  ||    | \  |    |    |  |  ||
|  |      ==== \__/ |  | |  | |  |  ||    |  \ |___ |___ |  |  ||"""


TICKET_STATUS_STYLES = {
    "draft": "cyan",
    "blocked": "yellow",
    "implemented": "green",
    "escalated": "magenta",
    "retry available": "yellow",
    "resume available": "cyan",
}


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
        self.footer = ""
        self.updated = 0.0

    def welcome(self):
        title = "Welcome to Axiomant Relay"
        credit = "By Danny Reinhold  /  Built with AI assistance"
        if self.console is None:
            print(f"{WELCOME_ART}\n\n{title}\n{credit}\n", flush=True)
            return
        blocks = [Text(title, style="bold"), Text(credit, style="dim")]
        if self.console.width >= max(map(len, WELCOME_ART.splitlines())) + 4:
            logo = Text()
            relay_column = 42
            for row, line in enumerate(WELCOME_ART.splitlines()):
                left, right = line[:relay_column], line[relay_column:]
                if row:
                    logo.append("\n")
                logo.append(left, style="bold bright_cyan")
                logo.append(right, style="bold bright_blue")
            blocks[:0] = [logo, Text()]
        self.console.print(Panel(Group(*blocks), border_style="cyan", padding=(1, 1),
                                 expand=False))

    def status(self, label, message, *, style="dim"):
        if self.console is None:
            print(f"[{label}] {clean(message)}", flush=True)
        else:
            line = Text(f"{label}  ", style="bold cyan")
            line.append(clean(message), style=style)
            self.console.print(line, highlight=False)

    def result(self, label, outcome, details="", *, accent="cyan", markdown=False):
        title = clean(f"{label} · {outcome}")
        body = clean(details).strip()
        if self.console is None:
            print(f"[{title}]", flush=True)
            if body:
                print(body, flush=True)
            return
        content = Markdown(body) if markdown else Text(body)
        self.console.print(Panel(content, title=Text(title, style=f"bold {accent}"),
                                 title_align="left", border_style=accent, padding=(0, 1)))

    def sections(self, title, sections, *, accent="cyan"):
        if self.console is None:
            print(clean(title))
            for heading, rows in sections:
                print(f"  {heading}")
                for label, value in rows:
                    lines = clean(str(value)).split("\n")
                    print(f"    {clean(label)}: {lines[0]}")
                    for line in lines[1:]:
                        print(f"      {line}")
            return

        blocks = []
        for heading, rows in sections:
            if blocks:
                blocks.append(Text())
            blocks.append(Text(heading, style=f"bold {accent}"))
            grid = Table.grid(padding=(0, 2))
            grid.add_column(style="dim", no_wrap=True)
            grid.add_column(overflow="fold")
            for label, value in rows:
                grid.add_row(Text(f"  {clean(label)}"), Text(clean(str(value))))
            blocks.append(grid)
        self.console.print(Panel(Group(*blocks), title=Text(clean(title), style="bold"),
                                 title_align="left", border_style=accent, padding=(0, 1)))

    def ticket_table(self, rows):
        if self.console is None:
            for key, state, owner, title, waiting in rows:
                self.status(clean(key), f"{state} | {owner} | {title}" +
                            (f" | waiting for {waiting}" if waiting else ""))
            return
        table = Table(title="Tickets", title_justify="left", box=None, pad_edge=False,
                      header_style="bold cyan", row_styles=["none", "on grey11"])
        table.add_column("Ticket", style="bold", overflow="fold")
        table.add_column("Status", no_wrap=True)
        table.add_column("Owner", style="dim", overflow="fold")
        table.add_column("Title / dependencies", ratio=1, overflow="fold")
        for key, state, owner, title, waiting in rows:
            style = TICKET_STATUS_STYLES.get(state, "white")
            description = Text(clean(title))
            if waiting:
                description.append(f"\nWaiting for {clean(waiting)}", style="dim")
            table.add_row(Text(clean(key)), Text(state, style=style), Text(clean(owner)), description)
        self.console.print(table)

    def ticket_details(self, key, state, ticket):
        title = f"{key} · {state}"
        if self.console is None:
            print(f"{clean(key)} | {state}")
            self.json_document(title, ticket)
            return
        labels = {"title": "Title", "owner": "Owner", "dependsOn": "Depends on",
                  "specification": "Specification", "acceptance": "Acceptance", "outOfScope": "Out of scope"}
        accent = TICKET_STATUS_STYLES.get(state, "white")
        metadata = Table.grid(padding=(0, 2))
        metadata.add_column(style="dim")
        metadata.add_column()
        for field in ("title", "owner", "dependsOn"):
            if field in ticket:
                value = ticket[field]
                if isinstance(value, list):
                    value = ", ".join(map(str, value)) or "None"
                metadata.add_row(labels[field], Text(clean(str(value))))
        blocks = [metadata]
        prose_fields = [field for field in labels if field not in ("title", "owner", "dependsOn")]
        prose_fields.extend(field for field in ticket if field not in labels and field != "id")
        for field in prose_fields:
            if field not in ticket:
                continue
            value = ticket[field]
            if isinstance(value, list):
                items = []
                for item in value:
                    if isinstance(item, dict):
                        item = "\n\n".join(f"**{part.capitalize()}** {text}" for part, text in item.items())
                    items.append("- " + str(item).replace("\n", "\n  "))
                content = Markdown(clean("\n".join(items) or "None"))
            elif isinstance(value, str):
                content = Markdown(clean(value))
            else:
                content = Text(clean(json.dumps(value, ensure_ascii=False, indent=2)))
            blocks.extend([Text(), Text(clean(labels.get(field, field)), style=f"bold {accent}"), content])
        self.console.print(Panel(Group(*blocks), title=Text(clean(title), style="bold"),
                                 title_align="left", border_style=accent, padding=(0, 1)))

    def json_document(self, title, value):
        document = json.dumps(value, indent=2, ensure_ascii=False)
        if self.console is None:
            print(document)
        else:
            # JSON escapes C0 controls. Also remove terminal-specific C1 controls.
            self.console.print(Panel(Syntax(clean(document), "json", theme="ansi_dark", word_wrap=True),
                                     title=Text(clean(title), style="bold"), title_align="left",
                                     border_style="cyan"))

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

    def begin(self, footer):
        if self.console is None:
            return
        self.live = Live(console=self.console, auto_refresh=False, transient=True,
                         redirect_stdout=False, redirect_stderr=False)
        self.live.start()
        self.refresh(footer, force=True)

    def refresh(self, footer, *, force=False):
        if self.live is None:
            return
        self.footer = footer
        now = time.monotonic()
        if not force and now - self.updated < 0.12:
            return
        status = Text(footer, style="bold cyan on grey11", no_wrap=True, overflow="ellipsis")
        if self.channel is None:
            view = status
        else:
            # Keep the last part of long answers in view and reserve the last row for status.
            lines = self.console.render_lines(self.panel(), new_lines=True)
            visible = max(0, self.console.height - 2)
            view = Group(Segments(chain.from_iterable(lines[-visible:])), status) if visible else status
        self.live.update(view, refresh=True)
        self.updated = now

    def delta(self, label, channel, fragment):
        title = "thinking" if channel == "reasoning_content" else "response"
        if self.channel != channel:
            self.finish_channel()
            self.channel = channel
            if self.live is None:
                print(f"[{label}] {title}: ", end="", flush=True)
            else:
                self.title = f"{label} · {title.upper()}"

        if self.live is None:
            print(clean(fragment), end="", flush=True)
        else:
            self.fragments.append(clean(fragment))

    def panel(self, *, incomplete=False):
        text = "".join(self.fragments)
        thinking = self.channel == "reasoning_content"
        body = Text(text, style="dim italic") if thinking else Markdown(text, hyperlinks=False)
        return Panel(body, title=Text(self.title + (" · INTERRUPTED" if incomplete else "")),
                     title_align="left", border_style="bright_black" if thinking else "cyan")

    def finish_channel(self, *, incomplete=False):
        if self.channel is None:
            return
        if self.live is None:
            print(flush=True)
        else:
            self.console.print(self.panel(incomplete=incomplete))
            self.fragments.clear()
        self.channel = None

    def finish(self, *, incomplete=False):
        self.finish_channel(incomplete=incomplete)
        if self.live is not None:
            self.live.stop()
            self.live = None
