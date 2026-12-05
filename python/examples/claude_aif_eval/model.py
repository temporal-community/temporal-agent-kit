"""Forward only pinned-model Anthropic requests while credentials stay on the host."""

import asyncio
import os
import subprocess
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout, web
from examples.claude_aif_eval.workflow import CLAUDE_MODEL, MODEL

_MODEL_PATHS = ("/v1/messages", "/v1/messages/count_tokens")
_GATEWAY_HELPER = "/usr/local/bin/agentgateway-token"


@dataclass(frozen=True)
class ModelEndpoint:
    base_url: str
    token: str | None = field(repr=False)
    api_key: str | None = field(repr=False)
    use_coder_helper: bool

    @classmethod
    def load(cls) -> "ModelEndpoint":
        base = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
        token = os.environ.get("ANTHROPIC_AUTH_TOKEN")
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        helper = os.environ.get("AIF_CODER_GATEWAY") == "1"
        if sum(map(bool, (token, api_key, helper))) != 1:
            raise ValueError("Choose one approved Anthropic credential or AIF_CODER_GATEWAY=1.")
        url = urlsplit(base)
        if url.scheme != "https" or not url.hostname or url.username or url.query or url.fragment:
            raise ValueError("The approved Anthropic model endpoint must use HTTPS.")
        # The Coder helper issues a token for this audience only.
        if helper and (
            url.hostname != "agentgateway.tmprl-internal.com" or url.port not in (None, 443)
        ):
            raise ValueError(
                "Set ANTHROPIC_BASE_URL to the Coder Anthropic gateway for AIF_CODER_GATEWAY."
            )
        return cls(base.rstrip("/"), token, api_key, helper)

    async def headers(self) -> dict[str, str]:
        token = self.token
        if self.use_coder_helper:
            try:
                token = await asyncio.to_thread(
                    subprocess.check_output,
                    [_GATEWAY_HELPER],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=15,
                )
            except (OSError, subprocess.SubprocessError):
                raise RuntimeError("Coder could not mint a model gateway token.") from None
        if token:
            return {"Authorization": f"Bearer {token.strip()}"}
        assert self.api_key
        return {"x-api-key": self.api_key}

    async def probe(self) -> None:
        auth = await self.headers()
        try:
            async with (
                ClientSession(timeout=ClientTimeout(total=20)) as session,
                session.post(
                    self.base_url + "/v1/messages",
                    headers={**auth, "anthropic-version": "2023-06-01"},
                    json={
                        "model": CLAUDE_MODEL,
                        "max_tokens": 1,
                        "messages": [{"role": "user", "content": "Say OK."}],
                    },
                    allow_redirects=False,
                ) as response,
            ):
                if response.status != 200:
                    raise RuntimeError(f"Exact model probe returned HTTP {response.status}.")
                if (await response.json()).get("model") not in (
                    CLAUDE_MODEL,
                    MODEL,
                ):
                    raise RuntimeError("The approved endpoint did not report the pinned model.")
        except (TimeoutError, ClientError) as exc:
            raise RuntimeError(f"Could not reach the approved Anthropic endpoint: {exc}") from None

    async def relay(self, bridge_ip: str, trial_ip: str) -> tuple[web.AppRunner, str]:
        async def forward(request: web.Request) -> web.StreamResponse:
            if request.remote != trial_ip:
                raise web.HTTPForbidden()
            payload = await request.json()
            if not isinstance(payload, dict) or payload.get("model") != CLAUDE_MODEL:
                raise web.HTTPBadRequest(text="This trial is pinned to one model.")
            headers = {
                key: value
                for key, value in request.headers.items()
                if key.lower() in {"anthropic-version", "anthropic-beta"}
            }
            async with (
                ClientSession(
                    timeout=ClientTimeout(total=None, sock_connect=20, sock_read=120)
                ) as session,
                session.post(
                    self.base_url + request.path,
                    json=payload,
                    headers={**headers, **await self.headers()},
                    allow_redirects=False,
                ) as upstream,
            ):
                response = web.StreamResponse(
                    status=upstream.status,
                    headers={
                        "Content-Type": upstream.headers.get("Content-Type", "application/json")
                    },
                )
                await response.prepare(request)
                async for chunk in upstream.content.iter_any():
                    await response.write(chunk)
                return response

        app = web.Application(client_max_size=64 * 1024 * 1024)
        for path in _MODEL_PATHS:
            app.router.add_post(path, forward)
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
        await runner.setup()
        try:
            await web.TCPSite(runner, bridge_ip, 0).start()
        except BaseException:
            await runner.cleanup()
            raise
        _, port = runner.addresses[0]
        return runner, f"http://{bridge_ip}:{port}"
