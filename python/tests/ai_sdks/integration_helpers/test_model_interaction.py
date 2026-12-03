# ABOUTME: Unit-tests the model-interaction helpers: how a failed model call is described on
# model_interaction_ended (outcome, redacted error, will_retry, response_started), the
# retry_key/attempt stamped on model_interaction_started, and ModelCallAttempt's retry rules —
# failures before any response pass through untouched, failures after it are retried later and
# a limited number of times (counted across attempts in heartbeat details), and an attempt ends
# itself before its start-to-close timeout. No Temporal server, no provider keys.
#
# Run with: uv run pytest tests/ai_sdks/integration_helpers/test_model_interaction.py -v

from __future__ import annotations

import asyncio
import dataclasses
from datetime import timedelta
from typing import Any

import pytest
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from temporal_agent_kit.agent_protocol import ModelInteractionStarted, TokenUsage
from temporal_agent_kit.ai_sdks.integration_helpers import (
    COSTLY_RETRIES_EXHAUSTED_ERROR_TYPE,
    MODEL_CALL_TIMEOUT_ERROR_TYPE,
    ModelCallAttempt,
    ModelCallRetryPolicy,
    describe_error,
    model_interaction_ended,
    model_interaction_started,
)


def _env(**info: Any) -> ActivityEnvironment:
    """An ActivityEnvironment whose activity info has ``info`` replaced, recording heartbeats."""
    env = ActivityEnvironment()
    env.info = dataclasses.replace(env.info, **info)
    heartbeats: list[Any] = []
    env.on_heartbeat = lambda *details: heartbeats.append(details)
    env.heartbeats = heartbeats  # type: ignore[attr-defined]
    return env


# -- describe_error -----------------------------------------------------------------------------


def test_describe_error_names_the_type_and_message():
    assert describe_error(RuntimeError("provider down")) == "RuntimeError: provider down"
    assert describe_error(RuntimeError()) == "RuntimeError"


def test_describe_error_uses_an_application_errors_type():
    error = ApplicationError("Gemini API returned 400: bad", type="ClientError")
    assert describe_error(error) == "ClientError: Gemini API returned 400: bad"


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("GET https://x/v1?key=AIzaSyABCDEFGHIJKLMNOPQRSTUV&alt=sse", "key=[redacted]&alt=sse"),
        ("headers: Authorization: Bearer abc.def-123", "Bearer [redacted]"),
        ("bad key AIzaSyABCDEFGHIJKLMNOPQRSTUVWX", "bad key [redacted]"),
        ("bad key sk-proj-abcdefghijklmnopqrst", "bad key [redacted]"),
    ],
)
def test_describe_error_redacts_credential_like_values(message: str, expected: str):
    described = describe_error(RuntimeError(message))
    assert expected in described
    assert "AIza" not in described and "abc.def" not in described and "sk-proj" not in described


def test_describe_error_is_shortened():
    described = describe_error(RuntimeError("x" * 2000))
    assert len(described) == 500
    assert described.endswith("…")


# -- model_interaction_started ------------------------------------------------------------------


def test_started_outside_an_activity_has_no_attempt():
    assert model_interaction_started("mi", "m") == ModelInteractionStarted(
        model_interaction_id="mi", model="m"
    )


async def test_started_inside_an_activity_names_the_attempt():
    env = _env(workflow_run_id="run-1", activity_id="7", attempt=3)
    started = await env.run(lambda: asyncio.sleep(0, model_interaction_started("mi", "m")))
    assert started.retry_key == "run-1/7"
    assert started.attempt == 3


# -- model_interaction_ended --------------------------------------------------------------------


def test_ended_ok():
    usage = TokenUsage(input_tokens=1, output_tokens=2)
    ended = model_interaction_ended("mi", "m", usage, error=None, response_started=True)
    assert (ended.outcome, ended.error, ended.will_retry, ended.response_started) == (
        "ok",
        None,
        None,
        True,
    )
    assert ended.usage == usage


def test_ended_cancelled_carries_no_error():
    ended = model_interaction_ended(
        "mi", "m", None, error=asyncio.CancelledError(), response_started=True
    )
    assert (ended.outcome, ended.error, ended.will_retry) == ("cancelled", None, None)


def test_ended_timeout():
    error = ApplicationError("did not finish", type=MODEL_CALL_TIMEOUT_ERROR_TYPE)
    ended = model_interaction_ended("mi", "m", None, error=error, response_started=False)
    assert ended.outcome == "timeout"
    assert ended.error == f"{MODEL_CALL_TIMEOUT_ERROR_TYPE}: did not finish"


def test_ended_outside_an_activity_cannot_tell_whether_it_retries():
    ended = model_interaction_ended(
        "mi", "m", None, error=RuntimeError("down"), response_started=False
    )
    assert (ended.outcome, ended.error, ended.will_retry, ended.response_started) == (
        "error",
        "RuntimeError: down",
        None,
        False,
    )


@pytest.mark.parametrize(
    ("error", "info", "will_retry"),
    [
        (RuntimeError("down"), {}, True),
        (RuntimeError("down"), {"retry_policy": RetryPolicy()}, True),
        (
            RuntimeError("down"),
            {"retry_policy": RetryPolicy(maximum_attempts=3), "attempt": 2},
            True,
        ),
        (
            RuntimeError("down"),
            {"retry_policy": RetryPolicy(maximum_attempts=3), "attempt": 3},
            False,
        ),
        (ApplicationError("bad", type="ClientError", non_retryable=True), {}, False),
        (
            RuntimeError("down"),
            {"retry_policy": RetryPolicy(non_retryable_error_types=["RuntimeError"])},
            False,
        ),
    ],
)
async def test_ended_says_whether_temporal_will_retry(
    error: BaseException, info: dict[str, Any], will_retry: bool
):
    env = _env(**info)
    ended = await env.run(
        lambda: asyncio.sleep(
            0, model_interaction_ended("mi", "m", None, error=error, response_started=True)
        )
    )
    assert ended.will_retry is will_retry


# -- ModelCallAttempt ---------------------------------------------------------------------------


async def _fail(attempt: ModelCallAttempt, error: BaseException, *, responded: bool) -> None:
    async with attempt.guard():
        if responded:
            attempt.mark_response_started()
        raise error


async def test_success_leaves_no_error():
    attempt = ModelCallAttempt()

    async def call() -> None:
        async with attempt.guard():
            attempt.mark_response_started()

    await _env().run(call)
    assert attempt.error is None
    assert attempt.response_started


async def test_a_failure_before_any_response_passes_through_untouched():
    """It cost nothing, so the retry policy's own backoff applies."""
    env = _env()
    attempt = ModelCallAttempt()
    original = RuntimeError("could not connect")

    with pytest.raises(RuntimeError) as caught:
        await env.run(_fail, attempt, original, responded=False)

    assert caught.value is original
    assert attempt.error is original
    assert env.heartbeats == []  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("prior", "delay"),
    [
        ([], timedelta(seconds=30)),
        ([{"costly_failures": 1}], timedelta(seconds=60)),
    ],
)
async def test_a_failure_after_the_response_started_is_retried_later(
    prior: list[Any], delay: timedelta
):
    env = _env(heartbeat_details=prior)
    attempt = ModelCallAttempt()
    original = RuntimeError("stream broke")

    with pytest.raises(ApplicationError) as caught:
        await env.run(_fail, attempt, original, responded=True)

    error = caught.value
    assert (error.type, error.message, error.non_retryable) == (
        "RuntimeError",
        "stream broke",
        False,
    )
    assert error.next_retry_delay == delay
    assert error.__cause__ is original
    assert attempt.error is error
    count = (prior[0]["costly_failures"] if prior else 0) + 1
    assert env.heartbeats == [({"costly_failures": count},)]  # type: ignore[attr-defined]


async def test_the_costly_retry_delay_is_capped():
    env = _env(heartbeat_details=[{"costly_failures": 10}])
    policy = ModelCallRetryPolicy(costly_attempt_limit=100)
    with pytest.raises(ApplicationError) as caught:
        await env.run(_fail, ModelCallAttempt(policy), RuntimeError("broke"), responded=True)
    assert caught.value.next_retry_delay == policy.costly_retry_max_delay


async def test_costly_failures_stop_being_retried_at_the_limit():
    env = _env(heartbeat_details=[{"costly_failures": 2}])
    attempt = ModelCallAttempt()

    with pytest.raises(ApplicationError) as caught:
        await env.run(_fail, attempt, RuntimeError("stream broke"), responded=True)

    error = caught.value
    assert error.type == COSTLY_RETRIES_EXHAUSTED_ERROR_TYPE
    assert error.non_retryable
    assert "RuntimeError: stream broke" in error.message
    assert "3 attempts failed after the model had started responding" in error.message


async def test_a_non_retryable_error_passes_through_even_after_the_response_started():
    env = _env()
    attempt = ModelCallAttempt()
    original = ApplicationError("bad", type="ClientError", non_retryable=True)

    with pytest.raises(ApplicationError) as caught:
        await env.run(_fail, attempt, original, responded=True)

    assert caught.value is original
    assert env.heartbeats == []  # type: ignore[attr-defined]


async def test_the_attempt_ends_itself_before_its_start_to_close_timeout():
    """With a 2s start-to-close timeout the call gets 1s (a margin of at most half)."""
    env = _env(start_to_close_timeout=timedelta(seconds=2))
    attempt = ModelCallAttempt()

    async def hang() -> None:
        async with attempt.guard():
            await asyncio.sleep(30)

    loop = asyncio.get_running_loop()
    began = loop.time()
    with pytest.raises(ApplicationError) as caught:
        await env.run(hang)
    elapsed = loop.time() - began

    assert caught.value.type == MODEL_CALL_TIMEOUT_ERROR_TYPE
    assert not caught.value.non_retryable
    assert 0.9 < elapsed < 1.9
    ended = model_interaction_ended(
        "mi", "m", None, error=attempt.error, response_started=attempt.response_started
    )
    assert ended.outcome == "timeout"


async def test_cancellation_passes_through():
    env = _env(start_to_close_timeout=timedelta(seconds=30))
    attempt = ModelCallAttempt()

    async def hang() -> None:
        async with attempt.guard():
            attempt.mark_response_started()
            await asyncio.sleep(30)

    task = asyncio.create_task(env.run(hang))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert isinstance(attempt.error, asyncio.CancelledError)
    assert env.heartbeats == []  # type: ignore[attr-defined]
