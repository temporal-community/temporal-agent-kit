"""Serializable experiment input shared by workflows and API callers."""

from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator


class AgentVariant(BaseModel):
    """An agent's complete initialization data for one variant."""

    id: str = Field(min_length=1)
    start_data: dict[str, JsonValue] | None = None


class ExperimentTask(BaseModel):
    """One input to a named agent handler."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    handler: str = Field(min_length=1)
    payload: dict[str, JsonValue]
    eval_suite: str | None = Field(default=None, min_length=1)
    eval_params: dict[str, JsonValue] | None = None


class AgentExperimentInput(BaseModel):
    """Run every task, variant, and repetition using one agent and a suite per trial."""

    model_config = ConfigDict(extra="forbid")

    agent: str = Field(min_length=1)
    agent_task_queue: str = Field(min_length=1)
    default_eval_suite: str | None = Field(default=None, min_length=1)
    tasks: list[ExperimentTask] = Field(min_length=1)
    variants: list[AgentVariant] = Field(min_length=1)
    repetitions: int = Field(default=1, ge=1)
    max_concurrency: int = Field(default=4, ge=1)
    trial_timeout_seconds: int = Field(default=300, ge=1)
    stream_model_deltas: bool = Field(
        default=False,
        description="Whether trial agents stream model text deltas. Off by default: nobody "
        "watches a trial live, and the built-in evaluator helpers read the reply from "
        "message_handler_end. Turn it on for an evaluator that reads ReplyDelta events.",
    )

    @model_validator(mode="after")
    def validate_matrix(self) -> Self:
        if len({task.id for task in self.tasks}) != len(self.tasks):
            raise ValueError("experiment task IDs must be unique")
        if len({variant.id for variant in self.variants}) != len(self.variants):
            raise ValueError("experiment variant IDs must be unique")
        if self.default_eval_suite is None:
            missing = [task.id for task in self.tasks if task.eval_suite is None]
            if missing:
                raise ValueError(f"tasks missing an eval suite: {', '.join(missing)}")
        return self
