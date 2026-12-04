"""Temporal activity that executes Gemini SDK API calls with real credentials.

The ``TemporalApiClient`` in the workflow dispatches calls here. This
activity holds a user-provided ``genai.Client`` and forwards structured
requests. Credentials are fetched/refreshed only within the activity —
they never appear in workflow event history.

Every activity here runs its SDK call under :func:`translate_gemini_errors`,
so a Gemini client error (4xx other than 408/429) fails it non-retryably
instead of retrying the identical request forever. Each also turns the SDK's
own retries off for its call, whatever the client is configured with, so an
activity attempt makes one request and Temporal's retry policy owns retries.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any, Callable, TypeVar, cast

import google.auth.credentials
from google.genai import Client as GeminiClient
from google.genai import types
from google.genai.types import HttpOptions, HttpRetryOptions
from google.genai.types import HttpResponse as SdkHttpResponse

from temporalio import activity

from temporal_agent_kit.agent_protocol import (
    ModelInteractionEnded,
    ModelInteractionStarted,
    ReplyDelta,
    TokenUsage,
    ToolEndEvent,
    ToolRequested,
    ToolStartEvent,
)
from temporal_agent_kit.agent_workflow import AgentWorkflowRunner, TurnEventPublisher
from temporal_agent_kit.ai_sdks.google_genai_plugin._errors import translate_gemini_errors
from temporal_agent_kit.ai_sdks.google_genai_plugin._interactions_activity import (
    make_gemini_interactions_create_streamed,
)
from temporal_agent_kit.ai_sdks.google_genai_plugin._models import (
    _GeminiApiRequest,
    _GeminiApiResponse,
    _GeminiApiStreamedResponse,
    _GeminiDownloadFileRequest,
    _GeminiRegisterFilesRequest,
    _GeminiUploadFileRequest,
    _GeminiUploadToFileSearchStoreRequest,
)


class _ModelCall:
    def __init__(
        self, req: _GeminiApiRequest, publisher: TurnEventPublisher | None
    ) -> None:
        url = cast(dict[str, str], req.request_dict["_url"])
        self.model = url["model"].rpartition("/")[2]
        self.id = str(uuid.uuid4())
        self.usage: TokenUsage | None = None
        self.publisher = publisher
        self._tool_id: str | None = None

    @classmethod
    @asynccontextmanager
    async def open(cls, req: _GeminiApiRequest) -> AsyncIterator[_ModelCall]:
        if req.stream_context is None:
            yield cls(req, None)
            return

        async with AgentWorkflowRunner.publisher_from_activity(
            req.stream_context
        ) as publisher:
            model_call = cls(req, publisher)
            publisher.publish(
                ModelInteractionStarted(
                    model_interaction_id=model_call.id, model=model_call.model
                )
            )

            try:
                yield model_call
            finally:
                publisher.publish(
                    ModelInteractionEnded(
                        model_interaction_id=model_call.id,
                        model=model_call.model,
                        usage=model_call.usage,
                    )
                )

    def add_chunk(self, body: str) -> None:
        if self.publisher is None:
            return

        response = types.GenerateContentResponse._from_response(
            response=json.loads(body), kwargs={}
        )
        self._update_usage(response.usage_metadata)

        text = ""
        for candidate in response.candidates or []:
            if candidate.content is None:
                continue

            for part in candidate.content.parts or []:
                if part.text is not None:
                    text += part.text
                elif part.executable_code is not None:
                    code = part.executable_code
                    self._tool_call(
                        code.id, "code_execution", code.model_dump(mode="json", exclude={"id"})
                    )
                elif part.code_execution_result is not None:
                    result = part.code_execution_result
                    self._tool_end(
                        result.id, "code_execution", result.model_dump(mode="json", exclude={"id"})
                    )
                elif part.tool_call is not None:
                    call = part.tool_call
                    self._tool_call(call.id, (call.tool_type or "unknown").lower(), call.args or {})
                elif part.tool_response is not None:
                    tool_response = part.tool_response
                    self._tool_end(
                        tool_response.id,
                        (tool_response.tool_type or "unknown").lower(),
                        tool_response.response,
                    )

        if not text:
            return

        self.publisher.publish(ReplyDelta(model_interaction_id=self.id, text=text))

    def _tool_call(self, tool_id: str | None, tool_name: str, tool_input: dict[str, Any]) -> None:
        assert self.publisher is not None
        self._tool_id = tool_id or str(uuid.uuid4())
        self.publisher.publish(
            ToolRequested(
                model_interaction_id=self.id,
                tool_id=self._tool_id,
                tool_name=tool_name,
                tool_input=tool_input,
            )
        )
        self.publisher.publish(
            ToolStartEvent(tool_id=self._tool_id, tool_name=tool_name, tool_input=tool_input)
        )

    def _tool_end(self, tool_id: str | None, tool_name: str, tool_output: Any) -> None:
        assert self.publisher is not None
        self.publisher.publish(
            ToolEndEvent(
                tool_id=tool_id or self._tool_id or str(uuid.uuid4()),
                tool_name=tool_name,
                tool_output=tool_output,
            )
        )

    def _update_usage(self, usage: types.GenerateContentResponseUsageMetadata | None) -> None:
        if usage is None:
            return

        self.usage = TokenUsage(
            input_tokens=usage.prompt_token_count,
            output_tokens=usage.candidates_token_count,
            thought_tokens=usage.thoughts_token_count,
            cached_tokens=usage.cached_content_token_count,
            tool_use_tokens=usage.tool_use_prompt_token_count,
            total_tokens=usage.total_token_count,
        )


def _resolve_http_options(
    overrides: Any,
) -> HttpOptions:
    """The request's ``HttpOptions``: the serializable overrides, with the SDK's retries off."""
    options = (
        HttpOptions()
        if overrides is None
        else HttpOptions.model_validate(overrides.model_dump(exclude_none=True))
    )
    options.retry_options = _no_sdk_retries()
    return options


def _no_sdk_retries() -> HttpRetryOptions:
    """Per-request retry options that make the SDK try once (a per-request setting wins
    over the client's own ``retry_options``)."""
    return HttpRetryOptions(attempts=1)


_Config = TypeVar(
    "_Config",
    types.UploadFileConfig,
    types.DownloadFileConfig,
    types.RegisterFilesConfig,
    types.UploadToFileSearchStoreConfig,
)


def _without_sdk_retries(config: _Config | None, config_type: type[_Config]) -> _Config:
    """A copy of ``config`` whose ``http_options`` turn the SDK's retries off."""
    resolved = config_type() if config is None else config.model_copy()
    http_options = (
        HttpOptions() if resolved.http_options is None else resolved.http_options.model_copy()
    )
    http_options.retry_options = _no_sdk_retries()
    resolved.http_options = http_options
    return resolved


class GeminiApiCaller:
    """Wraps a ``genai.Client`` and exposes Temporal activities for SDK calls.

    The caller owns a reference to the user-provided ``genai.Client``.
    All credential management, HTTP client configuration, etc. is the
    responsibility of whoever constructs the client.
    """

    def __init__(
        self,
        client: GeminiClient,
        credentials: google.auth.credentials.Credentials | None = None,
    ) -> None:
        """Initialize with a genai.Client and optional extra credentials."""
        self._client = client
        self._credentials = credentials

    def activities(self) -> Sequence[Callable]:
        """Return activities that route SDK calls through this client."""

        @activity.defn
        async def gemini_api_client_async_request(
            req: _GeminiApiRequest,
        ) -> _GeminiApiResponse:
            """Execute a Gemini SDK API call with real credentials."""
            with translate_gemini_errors():
                response: SdkHttpResponse = (
                    await self._client.aio._api_client.async_request(
                        http_method=req.http_method,
                        path=req.path,
                        request_dict=req.request_dict,
                        http_options=_resolve_http_options(
                            req.http_options_overrides
                        ),
                    )
                )
            return _GeminiApiResponse(
                headers=response.headers or {},
                body=response.body or "",
            )

        @activity.defn
        async def gemini_api_client_async_request_streamed(
            req: _GeminiApiRequest,
        ) -> _GeminiApiStreamedResponse:
            """Execute a streamed Gemini SDK API call, collecting all chunks.

            When ``req.stream_context`` is set, the call is published as one
            model interaction on the parent workflow's :class:`WorkflowStream`:
            ``model_interaction_started`` before the request, a ``reply_delta``
            for each chunk's text as soon as it arrives, and
            ``model_interaction_ended`` once the stream finishes or fails,
            carrying the model and the usage from the last chunk that reported
            ``usageMetadata``. Function-call chunks (no text parts) publish no
            delta.
            """
            chunks: list[_GeminiApiResponse] = []

            async with _ModelCall.open(req) as model_call:
                # The SDK raises a mid-stream error chunk while iterating, so
                # the translation covers the whole stream, not just opening it.
                with translate_gemini_errors():
                    stream = await self._client.aio._api_client.async_request_streamed(
                        http_method=req.http_method,
                        path=req.path,
                        request_dict=req.request_dict,
                        http_options=_resolve_http_options(
                            req.http_options_overrides
                        ),
                    )

                    async for chunk in stream:
                        body = chunk.body or ""
                        chunks.append(
                            _GeminiApiResponse(headers=chunk.headers or {}, body=body)
                        )
                        model_call.add_chunk(body)

            return _GeminiApiStreamedResponse(chunks=chunks)

        @activity.defn
        async def gemini_files_upload(
            req: _GeminiUploadFileRequest,
        ) -> types.File:
            """Upload a file using the real genai.Client on the worker."""
            if req.file_bytes is not None:
                import io

                file_arg: Any = io.BytesIO(req.file_bytes)
            else:
                file_arg = req.file_path

            with translate_gemini_errors():
                return await self._client.aio.files.upload(
                    file=file_arg,
                    config=_without_sdk_retries(req.config, types.UploadFileConfig),
                )

        @activity.defn
        async def gemini_files_download(
            req: _GeminiDownloadFileRequest,
        ) -> bytes:
            """Download a file using the real genai.Client on the worker."""
            with translate_gemini_errors():
                return await self._client.aio.files.download(
                    file=req.file,
                    config=_without_sdk_retries(req.config, types.DownloadFileConfig),
                )

        @activity.defn
        async def gemini_files_register(
            req: _GeminiRegisterFilesRequest,
        ) -> types.RegisterFilesResponse:
            """Register GCS files using the real genai.Client on the worker.

            Uses ``credentials`` if provided at plugin init,
            otherwise falls back to the client's own credentials.
            Token refresh happens here on the worker side, so no auth
            material enters the workflow event history.
            """
            auth = self._credentials or self._client._api_client._credentials
            if auth is None:
                raise ValueError(
                    "No credentials available for register_files(). "
                    "Pass extra_credentials to GoogleGenAIPlugin or initialize "
                    "the genai.Client with credentials."
                )
            with translate_gemini_errors():
                return await self._client.aio.files.register_files(
                    auth=auth,
                    uris=req.uris,
                    config=_without_sdk_retries(req.config, types.RegisterFilesConfig),
                )

        @activity.defn
        async def gemini_file_search_stores_upload(
            req: _GeminiUploadToFileSearchStoreRequest,
        ) -> types.UploadToFileSearchStoreOperation:
            """Upload a file to a file search store on the worker."""
            if req.file_bytes is not None:
                import io

                file_arg: Any = io.BytesIO(req.file_bytes)
            else:
                file_arg = req.file_path

            with translate_gemini_errors():
                return await self._client.aio.file_search_stores.upload_to_file_search_store(
                    file_search_store_name=req.file_search_store_name,
                    file=file_arg,
                    config=_without_sdk_retries(
                        req.config, types.UploadToFileSearchStoreConfig
                    ),
                )

        return [
            gemini_api_client_async_request,
            gemini_api_client_async_request_streamed,
            gemini_files_upload,
            gemini_files_download,
            gemini_files_register,
            gemini_file_search_stores_upload,
            make_gemini_interactions_create_streamed(self._client),
        ]
