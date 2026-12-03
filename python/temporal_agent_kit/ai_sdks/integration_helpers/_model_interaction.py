"""Model-interaction events, and retry behaviour, for model calls made inside an activity.

A model call that fails inside an activity is retried by Temporal: each attempt runs the
activity from scratch and repeats the whole request. Without help, a consumer of the
event stream sees every attempt as an unrelated model interaction that "ended", with no
sign that it failed, why, or that another attempt is coming. The helpers here fill that in:

* :func:`model_interaction_started` stamps the interaction with its ``retry_key`` and
  ``attempt``, so a consumer can tell that interactions are attempts of one call and that
  a later attempt supersedes what an earlier one streamed.
* :func:`model_interaction_ended` records how the call ended (``outcome``, ``error``,
  ``will_retry``) and whether the provider had started responding (``response_started``),
  which tells a cost view whether the failed attempt can have cost anything.
* :class:`ModelCallAttempt` is for integrations that run the provider call themselves
  (rather than inside a framework's own activity). It ends the attempt shortly before its
  start-to-close timeout, so the attempt fails cleanly on its own instead of being timed out
  by the server while it keeps streaming (Temporal starts the next attempt at once, and the
  worker cancels the old one only seconds later, so two attempts overlap and both bill).
  And it slows down, then stops, retrying failures that happened after the provider had
  started responding: those are the attempts that cost money, whereas a call that could
  not connect costs nothing and keeps the retry policy's normal backoff.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

from temporalio import activity
from temporalio.exceptions import ApplicationError

from temporal_agent_kit.agent_protocol import (
    ModelInteractionEnded,
    ModelInteractionStarted,
    TokenUsage,
)

MODEL_CALL_TIMEOUT_ERROR_TYPE = "ModelCallTimeout"
"""``ApplicationError.type`` for a model call that :class:`ModelCallAttempt` ended because the
attempt was about to reach its start-to-close timeout. Retryable."""

COSTLY_RETRIES_EXHAUSTED_ERROR_TYPE = "ModelCallCostlyRetriesExhausted"
"""``ApplicationError.type`` for a model call that failed after the provider had started
responding more times than :attr:`ModelCallRetryPolicy.costly_attempt_limit` allows.
Non-retryable."""

_MAX_ERROR_CHARS = 500
_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?i)\b(key|api[_-]?key|token|access_token|secret)=([^&\s\"']+)"),
        r"\1=[redacted]",
    ),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer [redacted]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"), "[redacted]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), "[redacted]"),
)
# Heartbeat-details key carrying the running count of costly failures across attempts.
# Temporal hands an attempt the details of the last heartbeat of the attempt before it.
_COSTLY_FAILURES = "costly_failures"


def describe_error(error: BaseException) -> str:
    """The exception's type and message, shortened, with credential-like values redacted.

    Safe to put on the event stream: provider SDK errors can echo request URLs or headers.
    """
    if isinstance(error, ApplicationError) and error.type:
        name, message = error.type, error.message
    else:
        name, message = type(error).__name__, str(error)
    text = f"{name}: {message}" if message else name
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    if len(text) > _MAX_ERROR_CHARS:
        text = text[: _MAX_ERROR_CHARS - 1] + "…"
    return text


def _activity_info() -> activity.Info | None:
    return activity.info() if activity.in_activity() else None


def model_interaction_started(
    model_interaction_id: str, model: str | None
) -> ModelInteractionStarted:
    """A ``model_interaction_started`` stamped with the activity attempt making the call.

    Outside an activity, ``retry_key`` and ``attempt`` are left None.
    """
    info = _activity_info()
    if info is None:
        return ModelInteractionStarted(
            model_interaction_id=model_interaction_id, model=model
        )
    run = info.workflow_run_id
    return ModelInteractionStarted(
        model_interaction_id=model_interaction_id,
        model=model,
        retry_key=f"{run}/{info.activity_id}" if run else info.activity_id,
        attempt=info.attempt,
    )


def model_interaction_ended(
    model_interaction_id: str,
    model: str | None,
    usage: TokenUsage | None,
    *,
    error: BaseException | None,
    response_started: bool | None,
) -> ModelInteractionEnded:
    """A ``model_interaction_ended`` saying how the call ended.

    ``error`` is the exception the call is ending with (None on success), as the activity
    will raise it — after any translation into an ``ApplicationError`` — since that decides
    whether Temporal retries.
    """
    if error is None:
        return ModelInteractionEnded(
            model_interaction_id=model_interaction_id,
            model=model,
            usage=usage,
            outcome="ok",
            response_started=response_started,
        )
    outcome: Literal["error", "timeout", "cancelled"]
    if isinstance(error, asyncio.CancelledError):
        outcome = "cancelled"
    elif _is_timeout(error):
        outcome = "timeout"
    else:
        outcome = "error"
    return ModelInteractionEnded(
        model_interaction_id=model_interaction_id,
        model=model,
        usage=usage,
        outcome=outcome,
        error=None if outcome == "cancelled" else describe_error(error),
        will_retry=None if outcome == "cancelled" else _will_retry(error),
        response_started=response_started,
    )


def _is_timeout(error: BaseException) -> bool:
    if isinstance(error, ApplicationError):
        return error.type == MODEL_CALL_TIMEOUT_ERROR_TYPE
    return isinstance(error, TimeoutError)


def _will_retry(error: BaseException) -> bool | None:
    """Whether Temporal will run another attempt after the activity raises ``error``.

    None outside an activity. A schedule-to-close timeout can still end retries early.
    """
    info = _activity_info()
    if info is None:
        return None
    if isinstance(error, ApplicationError) and error.non_retryable:
        return False
    policy = info.retry_policy
    if policy is None:
        return True
    error_type = (
        error.type
        if isinstance(error, ApplicationError) and error.type
        else type(error).__name__
    )
    if error_type in (policy.non_retryable_error_types or ()):
        return False
    return not (policy.maximum_attempts and info.attempt >= policy.maximum_attempts)


@dataclass(frozen=True)
class ModelCallRetryPolicy:
    """How :class:`ModelCallAttempt` treats failures after the provider started responding.

    Those attempts may each have been billed for the input and whatever was generated, so
    retrying them is slowed down and capped; failures before any response cost nothing
    and are left to the activity's own retry policy.
    """

    costly_attempt_limit: int = 3
    """How many attempts may fail after the provider started responding. The attempt that
    reaches the limit fails the activity non-retryably."""
    costly_retry_delay: timedelta = timedelta(seconds=30)
    """The wait before retrying the first costly failure; it doubles for each one after."""
    costly_retry_max_delay: timedelta = timedelta(minutes=5)
    """The longest wait before retrying a costly failure."""


class ModelCallAttempt:
    """One attempt of a model call made directly inside an activity.

    Use :meth:`guard` around the provider call, translated errors included, and call
    :meth:`mark_response_started` when the first response data arrives. After the guard
    exits, :attr:`error` is the exception the activity raises (None on success): pass it,
    with :attr:`response_started`, to :func:`model_interaction_ended`.
    """

    def __init__(self, policy: ModelCallRetryPolicy | None = None) -> None:
        self.policy = policy or ModelCallRetryPolicy()
        self.response_started = False
        self.error: BaseException | None = None
        self._time_limit: float | None = None
        self._timeout: asyncio.Timeout | None = None

    def mark_response_started(self) -> None:
        self.response_started = True

    @asynccontextmanager
    async def guard(self) -> AsyncIterator[ModelCallAttempt]:
        self._time_limit = _time_limit_seconds(_activity_info())
        try:
            async with asyncio.timeout(self._time_limit) as timeout:
                self._timeout = timeout
                yield self
        except BaseException as exc:
            failure = self._failure(exc)
            self.error = failure
            if failure is exc:
                raise
            raise failure from exc

    def _failure(self, exc: BaseException) -> BaseException:
        """The exception to end the attempt with, in place of ``exc``."""
        if isinstance(exc, asyncio.CancelledError):
            return exc
        error: BaseException = exc
        if self._timeout is not None and self._timeout.expired():
            error = ApplicationError(
                f"The model call did not finish within {self._time_limit:.0f}s, "
                "the attempt's start-to-close timeout less a margin",
                type=MODEL_CALL_TIMEOUT_ERROR_TYPE,
            )
        if isinstance(error, ApplicationError) and error.non_retryable:
            return error
        info = _activity_info()
        if not self.response_started or info is None:
            return error
        costly = _prior_costly_failures(info) + 1
        # Carried to the next attempt in its activity.info().heartbeat_details.
        activity.heartbeat({_COSTLY_FAILURES: costly})
        description = describe_error(error)
        error_type = (
            error.type
            if isinstance(error, ApplicationError) and error.type
            else type(error).__name__
        )
        if costly >= self.policy.costly_attempt_limit:
            return ApplicationError(
                f"{description} (not retrying: {costly} attempts failed after the model "
                "had started responding, and each may have been billed)",
                type=COSTLY_RETRIES_EXHAUSTED_ERROR_TYPE,
                non_retryable=True,
            )
        delay = min(
            self.policy.costly_retry_delay * 2 ** (costly - 1),
            self.policy.costly_retry_max_delay,
        )
        # Same type and message as the original, so only the retry timing changes.
        message = error.message if isinstance(error, ApplicationError) else str(error)
        return ApplicationError(message, type=error_type, next_retry_delay=delay)


def _time_limit_seconds(info: activity.Info | None) -> float | None:
    """The attempt's start-to-close timeout less a margin, or None without one.

    The margin leaves time to publish the ended event and report the failure before the
    server times the attempt out.
    """
    if info is None or info.start_to_close_timeout is None:
        return None
    total = info.start_to_close_timeout.total_seconds()
    margin = min(max(total * 0.05, 1.0), 10.0, total / 2)
    return total - margin


def _prior_costly_failures(info: activity.Info) -> int:
    details: Any = info.heartbeat_details
    if details and isinstance(details[0], dict):
        count = details[0].get(_COSTLY_FAILURES)
        if isinstance(count, int):
            return count
    return 0
