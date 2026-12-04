# ABOUTME: Tests the turn events the Gemini plugin's streaming activities publish: the
# Interactions API's built-in tool lifecycle, and the model interaction bracket around a
# generateContent stream. The client is a real genai.Client pointed at a local HTTP server
# (no network), and the activity-side publisher is replaced by a recorder.
#
# Run with: uv run --frozen python -m pytest tests/ai_sdks/google_genai_plugin/test_stream_events.py -v

from __future__ import annotations

import json
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from google.genai import Client as GeminiClient
from google.genai._interactions.types import StepStart, StepStop
from google.genai.types import HttpOptions
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from temporal_agent_kit.agent_protocol import (
    ModelInteractionEnded,
    ModelInteractionStarted,
    ReplyDelta,
    TokenUsage,
    ToolEndEvent,
    ToolRequested,
    ToolStartEvent,
)
from temporal_agent_kit.agent_workflow import AgentWorkflowRunner
from temporal_agent_kit.ai_sdks.google_genai_plugin._gemini_activity import (
    GeminiApiCaller,
)
from temporal_agent_kit.ai_sdks.google_genai_plugin._interactions_activity import (
    _StreamEventPublisher,
)
from temporal_agent_kit.ai_sdks.google_genai_plugin._models import _GeminiApiRequest
from temporal_agent_kit.ai_sdks.google_genai_plugin._temporal_interactions import (
    _deserialize_event,
)
from temporal_agent_kit.stream_context import TurnStreamContext


class _Recorder:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def publish(self, event: Any) -> None:
        self.events.append(event)


def test_built_in_tool_call_publishes_requested_start_and_end():
    recorder = _Recorder()
    publisher = _StreamEventPublisher(recorder, "mi-1")  # type: ignore[arg-type]

    for event in [
        StepStart.model_validate(
            {
                "event_type": "step.start",
                "index": 0,
                "step": {"type": "file_search_call", "id": "call-1"},
            }
        ),
        StepStop.model_validate({"event_type": "step.stop", "index": 0}),
        StepStart.model_validate(
            {
                "event_type": "step.start",
                "index": 1,
                "step": {"type": "file_search_result", "call_id": "call-1"},
            }
        ),
        StepStop.model_validate({"event_type": "step.stop", "index": 1}),
    ]:
        publisher.handle(event)

    assert recorder.events == [
        ToolRequested(
            model_interaction_id="mi-1",
            tool_id="call-1",
            tool_name="file_search",
            tool_input={},
        ),
        ToolStartEvent(tool_id="call-1", tool_name="file_search", tool_input={}),
        ToolEndEvent(tool_id="call-1", tool_name="file_search"),
    ]


def test_code_execution_publishes_its_code_and_result():
    recorder = _Recorder()
    publisher = _StreamEventPublisher(recorder, "mi-1")  # type: ignore[arg-type]

    for event in [
        _deserialize_event(
            {
                "event_type": "step.start",
                "index": 0,
                "step": {"type": "code_execution_call", "id": "call-1", "signature": ""},
            }
        ),
        _deserialize_event(
            {
                "event_type": "step.delta",
                "index": 0,
                "delta": {
                    "type": "code_execution_call",
                    "arguments": {"code": "print(1)\n", "language": "python"},
                },
            }
        ),
        _deserialize_event({"event_type": "step.stop", "index": 0}),
        _deserialize_event(
            {
                "event_type": "step.start",
                "index": 1,
                "step": {"type": "code_execution_result", "call_id": "call-1", "signature": ""},
            }
        ),
        _deserialize_event(
            {
                "event_type": "step.delta",
                "index": 1,
                "delta": {"type": "code_execution_result", "result": "1\n", "is_error": False},
            }
        ),
        _deserialize_event({"event_type": "step.stop", "index": 1}),
    ]:
        publisher.handle(event)

    code = {"code": "print(1)\n", "language": "python"}
    assert recorder.events == [
        ToolRequested(
            model_interaction_id="mi-1",
            tool_id="call-1",
            tool_name="code_execution",
            tool_input=code,
        ),
        ToolStartEvent(tool_id="call-1", tool_name="code_execution", tool_input=code),
        ToolEndEvent(
            tool_id="call-1",
            tool_name="code_execution",
            tool_output={"result": "1\n", "is_error": False},
        ),
    ]


_CHUNKS = [
    {"candidates": [{"content": {"role": "model", "parts": [{"text": "Hel"}]}}]},
    {
        "candidates": [
            {
                "content": {"role": "model", "parts": [{"text": "lo"}]},
                "finishReason": "STOP",
            }
        ],
        "usageMetadata": {
            "promptTokenCount": 5,
            "candidatesTokenCount": 2,
            "thoughtsTokenCount": 3,
            "totalTokenCount": 10,
        },
    },
]


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        if self.server.fail:  # type: ignore[attr-defined]
            body = json.dumps(
                {"error": {"code": 400, "message": "bad", "status": "INVALID_ARGUMENT"}}
            ).encode()
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
        else:
            body = "".join(f"data: {json.dumps(c)}\r\n\r\n" for c in _CHUNKS).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def server() -> Iterator[ThreadingHTTPServer]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    httpd.fail = False  # type: ignore[attr-defined]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> _Recorder:
    recorder = _Recorder()

    @asynccontextmanager
    async def publisher_from_activity(
        context: TurnStreamContext, **_: Any
    ) -> AsyncIterator[_Recorder]:
        yield recorder

    monkeypatch.setattr(
        AgentWorkflowRunner, "publisher_from_activity", publisher_from_activity
    )
    return recorder


async def _run_streamed(server: ThreadingHTTPServer, path: str) -> None:
    host, port = server.server_address[:2]
    client = GeminiClient(
        api_key="test-key", http_options=HttpOptions(base_url=f"http://{host!s}:{port}")
    )
    activity_fn = next(
        fn
        for fn in GeminiApiCaller(client).activities()
        if fn.__name__ == "gemini_api_client_async_request_streamed"
    )
    await ActivityEnvironment().run(
        activity_fn,
        _GeminiApiRequest(
            http_method="post",
            path=path,
            request_dict={"_url": {"model": "models/gemini-x"}},
            stream_context=TurnStreamContext(turn_id="t", turn_number=1, agent_id="a"),
        ),
    )


async def test_generate_content_stream_is_bracketed_as_a_model_interaction(
    server: ThreadingHTTPServer, recorder: _Recorder
):
    await _run_streamed(server, "models/gemini-x:streamGenerateContent?alt=sse")

    interaction_id = recorder.events[0].model_interaction_id
    assert recorder.events == [
        ModelInteractionStarted(model_interaction_id=interaction_id, model="gemini-x"),
        ReplyDelta(model_interaction_id=interaction_id, text="Hel"),
        ReplyDelta(model_interaction_id=interaction_id, text="lo"),
        ModelInteractionEnded(
            model_interaction_id=interaction_id,
            model="gemini-x",
            usage=TokenUsage(
                input_tokens=5, output_tokens=2, thought_tokens=3, total_tokens=10
            ),
        ),
    ]


async def test_failed_generate_content_stream_still_ends_the_interaction(
    server: ThreadingHTTPServer, recorder: _Recorder
):
    server.fail = True  # type: ignore[attr-defined]

    with pytest.raises(ApplicationError):
        await _run_streamed(server, "models/gemini-x:streamGenerateContent?alt=sse")

    interaction_id = recorder.events[0].model_interaction_id
    assert recorder.events == [
        ModelInteractionStarted(model_interaction_id=interaction_id, model="gemini-x"),
        ModelInteractionEnded(
            model_interaction_id=interaction_id, model="gemini-x", usage=None
        ),
    ]
