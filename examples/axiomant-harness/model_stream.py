"""Chat Completions streaming and terminal progress for the local harness."""

import json
import re
import threading
import time


class ModelError(RuntimeError):
    """The provider did not return a usable model turn."""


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


def read_stream(response, progress):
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
        if finish in ("length", "content_filter"):
            raise ModelError(f"Provider stopped the model turn: {finish}")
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
    def __init__(self, label, interval, show_reasoning, on_first):
        self.label = label
        self.interval = interval
        self.show_reasoning = show_reasoning
        self.on_first = on_first
        self.started = self.last_activity = time.monotonic()
        self.phase = "waiting for response headers"
        self.channel = None
        self.first = False
        self.lock = threading.Lock()
        self.stop = threading.Event()

    def __enter__(self):
        print(f"[{self.label}] request sent", flush=True)
        self.thread = threading.Thread(target=self.heartbeat, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join()
        self.end_line()

    def end_line(self):
        if self.channel is not None:
            print(flush=True)
            self.channel = None

    def activity(self, phase, *, output=False):
        with self.lock:
            self.phase = phase
            self.last_activity = time.monotonic()
            if output:
                self.record_first()

    def record_first(self):
        if not self.first:
            self.first = True
            self.on_first(round(self.last_activity - self.started, 3))

    def delta(self, channel, fragment):
        with self.lock:
            self.last_activity = time.monotonic()
            self.phase = "receiving model output"
            self.record_first()
            if channel == "reasoning_content" and not self.show_reasoning:
                return
            if self.channel != channel:
                self.end_line()
                title = "thinking" if channel == "reasoning_content" else "response"
                print(f"[{self.label}] {title}: ", end="", flush=True)
                self.channel = channel
            # Model output is data. Keep terminal escape and cursor controls inert.
            clean = re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", fragment)
            print(clean, end="", flush=True)

    def heartbeat(self):
        while not self.stop.wait(self.interval):
            with self.lock:
                now = time.monotonic()
                if now - self.last_activity >= self.interval:
                    self.end_line()
                    print(f"[{self.label}] {self.phase} ({now - self.started:.0f}s)", flush=True)
