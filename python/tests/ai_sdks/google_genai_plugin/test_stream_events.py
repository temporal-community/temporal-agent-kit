# ABOUTME: Tests the turn events the Gemini plugin's streaming activities publish: the
# Interactions API's built-in tool lifecycle, and the content of a generateContent stream and its
# usage. The client is a real genai.Client pointed at a local HTTP server
# (no network), and the activity-side publisher is replaced by a recorder.
#
# Run with: uv run --frozen python -m pytest tests/ai_sdks/google_genai_plugin/test_stream_events.py -v

from __future__ import annotations

import json
import threading
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from google.genai import Client as GeminiClient
from google.genai._interactions.types import StepStart, StepStop
from google.genai.types import HttpOptions
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from temporal_agent_kit.agent_protocol import (
    AgentEvent,
    ModelInteraction as ModelInteractionRef,
    ModelInteractionEnded,
    ModelInteractionStarted,
    ReplyDelta,
    TokenUsage,
    ToolEndEvent,
    ToolRequested,
    ToolStartEvent,
)
from temporal_agent_kit.publishers import ModelInteractionPublisher
from temporal_agent_kit.ai_sdks.google_genai_plugin._gemini_activity import GeminiApiCaller
from temporal_agent_kit.ai_sdks.google_genai_plugin._interactions_activity import (
    _ModelCall as _InteractionCall,
)
from temporal_agent_kit.ai_sdks.google_genai_plugin._models import _GeminiApiRequest
from temporal_agent_kit.ai_sdks.google_genai_plugin._temporal_interactions import (
    _deserialize_event,
)
from temporalio.contrib.workflow_streams import WorkflowStreamClient
from temporal_agent_kit.scopes import ModelInteractionScope
from temporal_agent_kit.stream_context import TurnStreamContext


_MODEL = ModelInteractionRef(model_interaction_id="mi-1")
_CONTEXT = TurnStreamContext(
    turn_id="t", turn_number=1, agent_id="a", scope=ModelInteractionScope(current=_MODEL)
)


class _Recorder:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def publish(self, event: AgentEvent) -> None:
        self.events.append(event.event)


@pytest.fixture
async def publisher(recorder: _Recorder) -> AsyncIterator[ModelInteractionPublisher]:
    async with ModelInteractionPublisher(_CONTEXT) as pub:
        recorder.events.clear()
        yield pub


@pytest.fixture
def interaction_call(publisher: ModelInteractionPublisher) -> _InteractionCall:
    return _InteractionCall(publisher)


def test_built_in_tool_call_publishes_requested_start_and_end(interaction_call, recorder):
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
        interaction_call.add_event(event)

    assert recorder.events == [
        ToolRequested(
            tool_id="call-1",
            tool_name="file_search",
            tool_input={},
            parent=_MODEL,
        ),
        ToolStartEvent(tool_id="call-1", tool_name="file_search", tool_input={}, parent=_MODEL),
        ToolEndEvent(tool_id="call-1", tool_name="file_search", tool_output=None),
    ]


def test_code_execution_publishes_its_code_and_result(interaction_call, recorder):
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
        interaction_call.add_event(event)

    code = {"code": "print(1)\n", "language": "python"}
    assert recorder.events == [
        ToolRequested(
            tool_id="call-1",
            tool_name="code_execution",
            tool_input=code,
            parent=_MODEL,
        ),
        ToolStartEvent(tool_id="call-1", tool_name="code_execution", tool_input=code, parent=_MODEL),
        ToolEndEvent(
            tool_id="call-1",
            tool_name="code_execution",
            tool_output={"result": "1\n", "is_error": False},
        ),
    ]


_CODE = {"code": "1+1", "language": "PYTHON"}
_RESULT = {"outcome": "OUTCOME_OK", "output": "2"}
_CHUNKS = [
    {"candidates": [{"content": {"role": "model", "parts": [{"text": "Hel"}]}}]},
    {"candidates": [{"content": {"parts": [{"executableCode": _CODE}]}}]},
    {"candidates": [{"content": {"parts": [{"codeExecutionResult": _RESULT}]}}]},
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

    class _Client:
        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

        def topic(self, *_: Any, **__: Any) -> _Recorder:
            return recorder

    monkeypatch.setattr(WorkflowStreamClient, "from_within_activity", staticmethod(lambda **_: _Client()))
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
            stream_context=_CONTEXT,
        ),
    )


async def test_generate_content_stream_is_bracketed_as_a_model_interaction(
    server: ThreadingHTTPServer, recorder: _Recorder
):
    await _run_streamed(server, "models/gemini-x:streamGenerateContent?alt=sse")

    assert recorder.events == [
        ModelInteractionStarted(model_interaction_id="mi-1", model="gemini-x"),
        ReplyDelta(model_interaction_id="mi-1", text="Hel"),
        ReplyDelta(model_interaction_id="mi-1", text="lo"),
        ModelInteractionEnded(
            model_interaction_id="mi-1",
            model="gemini-x",
            usage=TokenUsage(input_tokens=5, output_tokens=2, thought_tokens=3, total_tokens=10),
        ),
    ]


async def test_failed_generate_content_stream_propagates_without_an_end(
    server: ThreadingHTTPServer, recorder: _Recorder
):
    server.fail = True  # type: ignore[attr-defined]

    with pytest.raises(ApplicationError):
        await _run_streamed(server, "models/gemini-x:streamGenerateContent?alt=sse")

    assert recorder.events == [ModelInteractionStarted(model_interaction_id="mi-1", model="gemini-x")]
