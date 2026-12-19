"""Harness events around the canonical ``temporalio-typesafe`` durable proxy.

The provider plugin owns execution, retries and native response decoding. This
adapter publishes one workflow-side span per call, including all its retries.
Install ``temporal-agent-kit[typesafe]`` and register ``TypeSafePlugin``
before ``AgentKitPlugin``. The Jev tool-approval evaluator in
:mod:`temporal_agent_kit.ai_sdks.jev` uses the same plugin.
"""

from __future__ import annotations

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

from temporalio.workflow import ActivityConfig

from temporal_agent_kit.agent_protocol import (
    ModelInteractionEnded,
    ModelInteractionStarted,
    TokenUsage,
)
from temporal_agent_kit.agent_workflow import AgentWorkflowRunner
from temporal_agent_kit.scopes import ModelInteractionScope, model_interaction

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

    @model_interaction(new_scope=True)
    async def system_one(
        self,
        state: Mapping[str, Any] | Sequence[Any] | str,
        questions: Mapping[str, Choice | Noul | Score | dict[str, Any]],
        *,
        model: str | None = None,
        activity_config: ActivityConfig | None = None,
        response_model: str | None = None,
    ) -> SystemOneResult:
        """Ask typed questions durably, as one model interaction.

        The proxy's activity is TypeSafe's own, so the interaction is published from the
        workflow: started before the call and ended once it returns. Both events name the
        requested model; the served model remains in the native response. Unreported token
        counts stay absent.
        Call inside an active harness handler, as required by runner.publish.
        ``@model_interaction(new_scope=True)`` gives this call its own scope
        so it never replaces the caller's call in progress.
        """
        requested = model or self._model
        scope = ModelInteractionScope.get()
        assert scope is not None and scope.current is not None

        # TODO: Move model interaction start and end publishing into the TypeSafe activity.
        self._runner.publish(
            ModelInteractionStarted(
                model_interaction_id=scope.current.model_interaction_id,
                model=requested,
                parent=scope.parent,
            )
        )

        result = await self._proxy.system_one(
            state,
            questions,
            model=model,
            activity_config=activity_config,
            response_model=response_model,
        )

        native_usage = result.response.usage
        self._runner.publish(
            ModelInteractionEnded(
                model_interaction_id=scope.current.model_interaction_id,
                model=requested,
                usage=None
                if native_usage is None
                else TokenUsage(
                    input_tokens=native_usage.input_tokens,
                    output_tokens=native_usage.output_tokens,
                ),
            )
        )

        return result
