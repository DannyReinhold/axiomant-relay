"""Chat Completions streaming and terminal progress for the local harness."""

import json
import math
import threading
import time

from terminal import Terminal, clean


class ModelError(RuntimeError):
    """The provider did not return a usable model turn."""


class ModelOutputLimit(ModelError):
    """The provider truncated a model response."""


class RepeatedModelOutput(ModelOutputLimit):
    """The harness truncated a repetitive response."""


def repeats_recent_lines(text):
    lines = [line.strip() for line in text[-8192:].split("\n")[:-1] if line.strip()]
    for size in (1, 2, 3):
        block = lines[-size:]
        if sum(map(len, block)) >= 80 and lines[-4 * size:] == block * 4:
            return True
    return False


def check_finish_reason(reason):
    if reason == "length":
        raise ModelOutputLimit("Provider returned finish_reason=length")
    if reason == "content_filter":
        raise ModelError("Provider stopped the model turn: content_filter")


def sse_events(response):
    data = []
    for line in response:
        line = line.decode("utf-8").rstrip("\r\n")
        if not line:
            if data:
                yield "\n".join(data)
                data.clear()
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))


def read_stream(response, progress, *, stop_on_repetition=False):
    message = {}
    calls = {}
    usage = None
    finished = False
    for data in sse_events(response):
        if data == "[DONE]":
            finished = True
            break
        chunk = json.loads(data)
        if chunk.get("error"):
            raise ModelError("Provider reported a stream error")
        if chunk.get("usage") is not None:
            usage = chunk["usage"]
            progress.update_usage(usage)
        choices = chunk.get("choices") or []
        if not choices:
            continue
        choice = choices[0]
        delta = choice.get("delta") or {}
        reasoning = delta.get("reasoning_content") or delta.get("reasoning")
        for key, fragment in (("reasoning_content", reasoning), ("content", delta.get("content"))):
            if fragment:
                progress.delta(key, fragment)
                message[key] = message.get(key, "") + fragment
                if stop_on_repetition and "\n" in fragment and repeats_recent_lines(message[key]):
                    raise RepeatedModelOutput("Harness stopped a repeated block of model text")
        if delta.get("tool_calls"):
            progress.activity("receiving tool calls", output=True)
        for fragment in delta.get("tool_calls") or []:
            index = fragment.get("index")
            if not isinstance(index, int) or index < 0:
                raise ModelError("Provider omitted the streamed tool call index")
            call = calls.setdefault(index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
            call["id"] += fragment.get("id") or ""
            for key, value in (fragment.get("function") or {}).items():
                if key in call["function"] and value:
                    call["function"][key] += value
        finish = choice.get("finish_reason")
        check_finish_reason(finish)
        finished = finished or finish is not None
    if not finished:
        raise ModelError("Model stream closed before the provider completed the turn")
    if any(not call["id"] or not call["function"]["name"] for call in calls.values()):
        raise ModelError("Provider returned incomplete tool call metadata")
    if calls:
        message["tool_calls"] = [calls[index] for index in sorted(calls)]
    if not message:
        raise ModelError("Provider returned an empty model turn")
    return message, usage


class Progress:
    def __init__(self, label, interval, show_reasoning, on_first, terminal=None, *,
                 prompt_chars=None, prompt_estimate=None, input_limit=None, model=None):
        self.label = label
        self.model = clean(model) if model else None
        self.interval = interval
        self.show_reasoning = show_reasoning
        self.on_first = on_first
        self.started = self.last_activity = time.monotonic()
        self.phase = "waiting for response headers"
        self.terminal = terminal if terminal is not None else Terminal(plain=True)
        self.first_at = None
        self.text_started = None
        self.text_chars = 0
        self.partial_output = {}
        self.prompt_estimate = prompt_estimate
        if prompt_estimate is None and prompt_chars is not None:
            self.prompt_estimate = math.ceil(prompt_chars / 4)
        self.input_limit = input_limit
        self.usage = None
        self.streaming = False
        self.last_notice = self.started
        self.lock = threading.Lock()
        self.stop = threading.Event()

    def __enter__(self):
        self.terminal.status(self.label, f"request sent · {self.model}" if self.model else "request sent")
        self.terminal.begin(self.footer(self.started))
        self.thread = threading.Thread(target=self.heartbeat, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, error_type, *_):
        self.stop.set()
        self.thread.join()
        self.terminal.finish(incomplete=error_type is not None)

    def activity(self, phase, *, output=False):
        with self.lock:
            self.phase = phase
            self.last_activity = time.monotonic()
            if output:
                self.record_first()
            self.terminal.refresh(self.footer(self.last_activity))

    def record_first(self):
        if self.first_at is None:
            self.first_at = self.last_activity
            self.on_first(round(self.first_at - self.started, 3))

    def update_usage(self, usage):
        with self.lock:
            self.usage = usage
            self.terminal.refresh(self.footer(time.monotonic()), force=True)

    def delta(self, channel, fragment):
        with self.lock:
            self.last_activity = time.monotonic()
            self.phase = "receiving model output"
            self.partial_output[channel] = (self.partial_output.get(channel, "") + fragment)[-800:]
            self.record_first()
            if self.streaming:
                if self.text_started is None:
                    self.text_started = self.last_activity
                self.text_chars += len(fragment)
            if channel != "reasoning_content" or self.show_reasoning:
                self.terminal.delta(self.label, channel, fragment)
            self.terminal.refresh(self.footer(self.last_activity))

    def metrics(self):
        usage = self.usage if isinstance(self.usage, dict) else {}
        metrics = {}
        if self.first_at is not None:
            metrics["firstOutputSeconds"] = round(self.first_at - self.started, 3)
        if self.prompt_estimate is not None:
            metrics["estimatedPromptTokens"] = self.prompt_estimate
        if self.input_limit is not None:
            prompt_tokens = usage.get("prompt_tokens")
            if type(prompt_tokens) is int:
                metrics["remainingInputTokens"] = max(0, self.input_limit - prompt_tokens)
            elif self.prompt_estimate is not None:
                metrics["estimatedRemainingInputTokens"] = max(0, self.input_limit - self.prompt_estimate)
        tokens = usage.get("completion_tokens")
        if self.streaming and isinstance(tokens, int) and self.first_at is not None:
            duration = time.monotonic() - self.first_at
            if duration >= 1:
                metrics["observedCompletionTokensPerSecond"] = round(tokens / duration, 1)
        return metrics

    def footer(self, now):
        columns = [self.label]
        if self.model:
            columns.append(self.model)
        columns.append(f"{now - self.started:.0f}s")
        usage = self.usage if isinstance(self.usage, dict) else {}
        if isinstance(usage.get("prompt_tokens"), int):
            columns.append(f"ctx {usage['prompt_tokens']:,} tok")
        elif self.prompt_estimate is not None:
            columns.append(f"ctx ~{self.prompt_estimate:,} tok")
        if self.input_limit is not None:
            prompt_tokens = usage.get("prompt_tokens")
            actual = type(prompt_tokens) is int
            used = prompt_tokens if actual else self.prompt_estimate
            if used is not None:
                mark = "" if actual else "~"
                columns.append(f"free {mark}{max(0, self.input_limit - used):,} tok")
        if self.first_at is not None:
            columns.append(f"first {self.first_at - self.started:.1f}s")
        if self.text_started is not None and now - self.text_started >= 1:
            columns.append(f"~{self.text_chars / (4 * (now - self.text_started)):.1f} text tok/s")
        if now - self.last_activity >= 2 or self.first_at is None:
            columns.append(self.phase)
        return " | ".join(columns)

    def status(self, message):
        with self.lock:
            self.terminal.status(self.label, message)

    def heartbeat(self):
        rich = self.terminal.console is not None
        while not self.stop.wait(0.5 if rich else self.interval):
            with self.lock:
                now = time.monotonic()
                if rich:
                    self.terminal.refresh(self.footer(now), force=True)
                if now - max(self.last_activity, self.last_notice) >= self.interval:
                    if not rich:
                        self.terminal.finish()
                        self.terminal.status(self.label, self.footer(now).partition(" | ")[2])
                    self.last_notice = now
