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
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any, Callable, TypeVar, cast

import google.auth.credentials
from google.genai import Client as GeminiClient
from google.genai import types
from google.genai.types import HttpOptions, HttpRetryOptions
from google.genai.types import HttpResponse as SdkHttpResponse

from temporalio import activity

from temporal_agent_kit.agent_protocol import TokenUsage
from temporal_agent_kit.publishers import ModelInteractionPublisher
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
    def __init__(self, pub: ModelInteractionPublisher | None) -> None:
        self.pub = pub
        self.chunks: list[_GeminiApiResponse] = []

    @classmethod
    @asynccontextmanager
    async def stream(cls, req: _GeminiApiRequest) -> AsyncIterator[_ModelCall]:
        if req.stream_context is None:
            yield cls(None)
            return

        url = cast(dict[str, str], req.request_dict["_url"])
        async with ModelInteractionPublisher(
            req.stream_context, model=url["model"].rpartition("/")[2]
        ) as pub:
            yield cls(pub)

    def add_chunk(self, chunk: SdkHttpResponse) -> None:
        body = chunk.body or ""
        self.chunks.append(_GeminiApiResponse(headers=chunk.headers or {}, body=body))

        if self.pub is None:
            return

        response = types.GenerateContentResponse._from_response(
            response=json.loads(body), kwargs={}
        )

        metadata = response.usage_metadata
        if metadata is not None:
            self.pub.set_usage(
                TokenUsage(
                    input_tokens=metadata.prompt_token_count,
                    output_tokens=metadata.candidates_token_count,
                    thought_tokens=metadata.thoughts_token_count,
                    cached_tokens=metadata.cached_content_token_count,
                    tool_use_tokens=metadata.tool_use_prompt_token_count,
                    total_tokens=metadata.total_token_count,
                )
            )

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
                    reply = part.tool_response
                    self._tool_end(reply.id, (reply.tool_type or "unknown").lower(), reply.response)

        if not text:
            return

        self.pub.reply_delta(text)

    def _tool_call(self, tool_id: str | None, tool_name: str, tool_input: dict[str, Any]) -> None:
        if not tool_id:
            return

        assert self.pub is not None
        self.pub.request_tool(tool_id, tool_name, tool_input)
        self.pub.start_tool(tool_id, tool_name, tool_input)

    def _tool_end(self, tool_id: str | None, tool_name: str, tool_output: Any) -> None:
        if not tool_id:
            return

        assert self.pub is not None
        self.pub.end_tool(tool_id, tool_name, tool_output)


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

            When ``req.stream_context`` is set, the call streams into the model
            interaction the workflow started for it, on the parent workflow's
            :class:`WorkflowStream`: a ``reply_delta`` for each chunk's text as
            soon as it arrives, and the events of the built-in tools the model
            runs. Function-call chunks (no text parts) publish no delta.
            """
            async with _ModelCall.stream(req) as model_call:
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
                        model_call.add_chunk(chunk)

                return _GeminiApiStreamedResponse(chunks=model_call.chunks)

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
