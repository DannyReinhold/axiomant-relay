"""Input budgeting and compaction for the reference harness."""

import json
import math

from model_stream import ModelError


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def redact_images(messages):
    """Replace image data URLs while retaining the multimodal message shape."""
    count = 0
    redacted = []
    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            redacted.append(message)
            continue
        parts = []
        for part in content:
            if part.get("type") == "image_url":
                count += 1
                parts.append({"type": "image_url", "image_url": {"url": "[image data omitted]"}})
            else:
                parts.append(part)
        redacted.append({**message, "content": parts})
    return redacted, count


class ContextBudget:
    def __init__(self, window, reserve):
        self.window = window
        self.reserve = reserve
        self.input_limit = window - reserve
        self.compact_at = int(self.input_limit * 0.8)
        self.tokens_per_byte = 1 / 3

    @staticmethod
    def size(messages, tools=()):
        return len(dump([messages, tools]).encode("utf-8"))

    def estimate(self, messages, tools=()):
        text, image_count = redact_images(messages)
        return 64 + math.ceil(self.size(text, tools) * self.tokens_per_byte) + 4096 * image_count

    def observe(self, messages, tools, usage):
        if any(isinstance(message.get("content"), list) for message in messages):
            return  # Vision usage would skew the estimate for subsequent text turns.
        if isinstance(usage, dict) and type(usage.get("prompt_tokens")) is int:
            self.tokens_per_byte = max(self.tokens_per_byte, usage["prompt_tokens"] / self.size(messages, tools))

    def tool_context(self, messages, tools):
        if self.estimate(messages, tools) <= self.input_limit:
            return messages
        base = messages[:2]
        # An exchange starts at an assistant tool request and includes all its tool replies.
        exchanges = []
        for message in messages[2:]:
            if message["role"] == "assistant":
                exchanges.append([])
            exchanges[-1].append(message)
        if not exchanges:
            raise ModelError("Required context exceeds the input budget. Shorten the request or raise --context-window.")

        recent = [item.copy() for item in exchanges[-1]]
        older = exchanges[:-1]
        notes = []

        def assembled():
            memory = [{"role": "user", "content": "Earlier tool outcomes (compacted):\n" + "\n".join(notes)}] if notes else []
            return [*base, *memory, *(item for exchange in older for item in exchange), *recent]

        notes_limit = max(120, self.input_limit // 2)
        while older and self.estimate(assembled(), tools) > self.input_limit:
            assistant, *results = older.pop(0)
            names = {call["id"]: call["function"]["name"] for call in assistant.get("tool_calls", [])}
            notes.extend(f"{names.get(result.get('tool_call_id'), 'tool')}: {result['content'][:160]}" for result in results)
            while notes and sum(map(len, notes)) > notes_limit:
                notes.pop(0)

        # Keep call IDs and the request/reply structure even when a result must be shortened.
        while self.estimate(assembled(), tools) > self.input_limit:
            replies = [item for item in recent if item["role"] == "tool" and len(item["content"]) > 160]
            if notes:
                notes.pop(0)
            elif replies:
                largest = max(replies, key=lambda item: len(item["content"]))
                length = len(largest["content"]) // 2
                largest["content"] = largest["content"][:length // 2] + (
                    "\n[Tool output compacted; full result is recorded in trace.jsonl.]\n"
                ) + largest["content"][-length // 2:]
            elif recent[0].pop("reasoning_content", None) is None:
                raise ModelError("Latest tool exchange exceeds the input budget. Raise --context-window or narrow the task.")
        return assembled()


def compact_history(history, memory, fits_planner, fits_summary, summarize):
    """Update an incremental summary while retaining the source transcript."""
    offset = memory["through"]
    summary = memory["summary"]
    if fits_planner(history[offset:], summary):
        return
    while not fits_planner(history[offset:], summary):
        # Keep the latest request and the immediately preceding exchange verbatim.
        remaining = len(history) - offset - 3
        if remaining <= 0:
            return
        count = min(remaining, 24)
        while count and not fits_summary(history[offset:offset + count], summary):
            count //= 2
        if not count:
            raise ModelError("An older message is too large to compact with this context budget.")
        summary = summarize(history[offset:offset + count], summary)
        offset += count
        memory.update(through=offset, summary=summary)
