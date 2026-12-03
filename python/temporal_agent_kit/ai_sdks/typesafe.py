"""Harness events around the canonical ``temporalio-typesafe`` durable proxy.

The provider plugin owns execution, retries and native response decoding. This
adapter publishes one workflow-side span per call, including all its retries.
Install ``temporal-agent-kit[typesafe]`` and register ``TypeSafePlugin``
before ``AgentKitPlugin``. The Jev tool-approval evaluator in
:mod:`temporal_agent_kit.ai_sdks.jev` uses the same plugin.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import Any

try:
    from temporalio.typesafe.workflow import TemporalTypeSafe
    from temporalio.typesafe import SystemOneResult
    from typesafe_sdk import Choice, Noul, Score
except ModuleNotFoundError as exc:
    if exc.name not in {"temporalio.typesafe", "typesafe_sdk"}:
        raise
    raise ImportError(
        "TypeSafe support requires pip install 'temporal-agent-kit[typesafe]'"
    ) from exc

from temporalio import workflow
from temporalio.exceptions import FailureError
from temporalio.exceptions import TimeoutError as TemporalTimeoutError
from temporalio.workflow import ActivityConfig

from temporal_agent_kit.agent_protocol import (
    ModelInteractionEnded,
    ModelInteractionStarted,
    TokenUsage,
)
from temporal_agent_kit.agent_workflow import AgentWorkflowRunner
from temporal_agent_kit.ai_sdks.integration_helpers import describe_error

__all__ = ["KitTypeSafe"]


class KitTypeSafe:
    """A per-agent durable TypeSafe proxy publishing into its active turn.

    Constructor and call defaults follow ``TemporalTypeSafe``. The explicit
    runner keeps concurrent sessions isolated. Native results are returned
    unchanged, including answers, confidence, served model and request ID.
    """

    def __init__(
        self,
        *,
        runner: AgentWorkflowRunner,
        model: str | None = None,
        activity_config: ActivityConfig | None = None,
        response_model: str | None = None,
    ) -> None:
        self._runner = runner
        self._model = model
        self._proxy = TemporalTypeSafe(
            model=model,
            activity_config=activity_config,
            response_model=response_model,
        )

    async def system_one(
        self,
        state: Mapping[str, Any] | Sequence[Any] | str,
        questions: Mapping[str, Choice | Noul | Score | dict[str, Any]],
        *,
        model: str | None = None,
        activity_config: ActivityConfig | None = None,
        response_model: str | None = None,
    ) -> SystemOneResult:
        """Ask typed questions durably, closing the span on every outcome.

        The span names the requested model on both events; the served model
        remains in the native response. Unreported token counts stay absent.
        Call inside an active harness handler, as required by runner.publish.
        """
        requested_model = model or self._model
        usage = None
        error: BaseException | None = None
        model_interaction_id = str(workflow.uuid4())
        self._runner.publish(
            ModelInteractionStarted(
                model_interaction_id=model_interaction_id, model=requested_model
            )
        )
        try:
            result = await self._proxy.system_one(
                state,
                questions,
                model=model,
                activity_config=activity_config,
                response_model=response_model,
            )
            native_usage = result.response.usage
            if native_usage is not None:
                usage = TokenUsage(
                    input_tokens=native_usage.input_tokens,
                    output_tokens=native_usage.output_tokens,
                )
            return result
        except BaseException as exc:
            error = exc
            raise
        finally:
            # Published from the workflow around the whole activity call, so Temporal's
            # retries happen inside this one span; a failure seen here is final.
            self._runner.publish(
                ModelInteractionEnded(
                    model_interaction_id=model_interaction_id,
                    model=requested_model,
                    usage=usage,
                    **_ended_outcome(error),
                )
            )


def _ended_outcome(error: BaseException | None) -> dict[str, Any]:
    """``model_interaction_ended`` fields for a call that ended with ``error`` (None: success).

    Temporal has already exhausted the activity's retries when the workflow sees a
    failure, so ``will_retry`` is False. Whether the provider had started responding is
    not visible from the workflow.
    """
    if error is None:
        return {"outcome": "ok"}
    if isinstance(error, asyncio.CancelledError):
        return {"outcome": "cancelled"}
    cause: BaseException = error
    while isinstance(cause, FailureError) and cause.cause is not None:
        cause = cause.cause
    timed_out = isinstance(cause, (TimeoutError, TemporalTimeoutError))
    return {
        "outcome": "timeout" if timed_out else "error",
        "error": describe_error(cause),
        "will_retry": False,
    }
