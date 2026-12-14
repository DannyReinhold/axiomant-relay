import contextlib
import io
import json
import unittest

from model_stream import ModelError, ModelOutputLimit, Progress, RepeatedModelOutput, read_stream
from terminal import Terminal


def events(*items):
    return [line for item in items for line in
            (b"data: " + json.dumps(item).encode() + b"\r\n", b"\r\n")]


def delta(fields, finish=None):
    return {"choices": [{"delta": fields, "finish_reason": finish}]}


class StreamingTest(unittest.TestCase):
    def test_streams_reasoning_and_reassembles_tool_call(self):
        chunks = events(
            delta({"reasoning": "Looking"}),
            delta({"reasoning_content": " now"}),
            delta({"tool_calls": [{"index": 0, "id": "tool-id", "function": {
                "name": "consult_", "arguments": '{"question":'}}]}),
            delta({"tool_calls": [{"index": 0, "function": {
                "name": "ux", "arguments": '"Scope?"}'}}]}, "tool_calls"),
            {"choices": [], "usage": {"completion_tokens": 12}},
        )
        output = io.StringIO()
        first = []
        with contextlib.redirect_stdout(output), Progress("planner #1", 10, True, first.append) as progress:
            message, usage = read_stream(chunks, progress)
        self.assertIn("thinking: Looking now", output.getvalue())
        self.assertEqual(len(first), 1)
        self.assertEqual(usage, {"completion_tokens": 12})
        self.assertEqual(message["tool_calls"], [{
            "id": "tool-id", "type": "function",
            "function": {"name": "consult_ux", "arguments": '{"question":"Scope?"}'},
        }])

    def test_length_stop_does_not_return_partial_tool_call(self):
        chunks = events(delta({"tool_calls": [{"index": 0, "id": "draft", "function": {
            "name": "draft_ticket", "arguments": '{"ticket_json":'}}]}, "length"))
        with contextlib.redirect_stdout(io.StringIO()), Progress("planner #1", 10, True, lambda _: None) as progress:
            with self.assertRaises(ModelOutputLimit):
                read_stream(chunks, progress)

    def test_repeated_coder_text_stops_stream_before_later_tool_calls(self):
        block = ("Rate limit message that the model repeats without making a real HTTP request.\n\n"
                 "WebSearch is unavailable.\n")
        for channel in ("content", "reasoning_content"):
            with self.subTest(channel=channel), contextlib.redirect_stdout(io.StringIO()), Progress(
                "coder #4", 10, False, lambda _: None
            ) as progress:
                prefix = "A normal start.\n" + block * 4

                def stream():
                    yield from events(*(delta({channel: prefix[i:i + 17]}) for i in range(0, len(prefix), 17)))
                    self.fail("Repeated output must stop consumption before the next event")

                with self.assertRaises(RepeatedModelOutput):
                    read_stream(stream(), progress, stop_on_repetition=True)

    def test_incomplete_stream_never_yields_tool_calls(self):
        chunks = events(delta({"tool_calls": [{"index": 0, "id": "partial"}]}))
        with contextlib.redirect_stdout(io.StringIO()), Progress("planner #1", 10, True, lambda _: None) as progress:
            with self.assertRaisesRegex(ModelError, "closed before"):
                read_stream(chunks, progress)


    def test_delegation_prints_full_question_before_specialist_output(self):
        output = io.StringIO()
        question = "\n".join(["Consider these requirements"] * 30 + ["What roles may check out a copy?"])
        terminal = Terminal(plain=True)
        with contextlib.redirect_stdout(output):
            terminal.tool_started("planner #1", "consult_security", {"question": question}, recipient="security")
            terminal.status("security #1", "request sent")
        log = output.getvalue()
        self.assertIn("DELEGATE > security (consult_security)", log)
        self.assertEqual(log.count("Consider these requirements"), 30)
        self.assertLess(log.index("What roles may check out a copy?"), log.index("request sent"))


    def test_footer_distinguishes_estimated_context_from_provider_counts(self):
        progress = Progress("planner #1", 10, True, lambda _: None, prompt_chars=4000)
        self.assertIn("ctx ~1,000 tok", progress.footer(progress.started))
        progress.streaming = True
        progress.text_started = progress.first_at = progress.started
        progress.text_chars = 120
        self.assertIn("~15.0 text tok/s", progress.footer(progress.started + 2))
        progress.update_usage({"prompt_tokens": 820, "completion_tokens": 30})
        footer = progress.footer(progress.started + 2)
        self.assertIn("ctx 820 tok", footer)
        self.assertNotIn("ctx ~", footer)


if __name__ == "__main__":
    unittest.main()
