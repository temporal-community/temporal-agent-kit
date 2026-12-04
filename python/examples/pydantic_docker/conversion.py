"""The Pydantic AI agent and its Docker filesystem capability."""

from __future__ import annotations

from pydantic_ai import Agent
from pydantic_ai.models import Model
from pydantic_ai_harness.docker_container import DockerContainer
from pydantic_ai_harness.file_system import FileSystem
from temporal_agent_kit.ai_sdks.pydantic_ai import (
    KitDeps,
    TemporalAgentKitDurability,
    kit_model,
)


def conversion_agent(model: str | Model = "openai:gpt-6-sol") -> Agent[KitDeps, str]:
    return Agent(
        model if isinstance(model, str) else kit_model(model),
        name="csv-to-json",
        deps_type=KitDeps,
        capabilities=[
            DockerContainer(),
            FileSystem(
                root_dir="/workspace",
                read_only_patterns=["sales.csv"],
                tools=["read_file", "write_file"],
            ),
            TemporalAgentKitDurability(),
        ],
    )


CSV_AGENT = conversion_agent()
