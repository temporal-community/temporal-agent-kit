"""Experiments are started, listed and read through the server's experiment routes.

A stand-in ``AgentExperiment`` on the suite's queue records the memo and returns a result as the
real one does, so these tests cover the routes without running agents. They use a local dev
server, since the time-skipping test server has no visibility queries, and every test gets its
own task queue, so experiments other tests leave are never in its list.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, TypeVar

import httpx
import pytest
import pytest_asyncio
from temporalio import workflow
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from temporal_agent_kit.evals import (
    EXPERIMENT_MEMO,
    AgentExperimentInput,
    AgentExperimentResult,
    ExperimentSummary,
)
from temporal_agent_kit.web import create_agent_kit_app
from temporal_agent_kit.web.experiments import AGENT_EXPERIMENT_WORKFLOW
from temporal_agent_kit.web.memory_registry_store import (
    InMemoryRegistryStore,
    in_memory_registry_store,
)
from temporal_agent_kit.web.registry import (
    AgentRegistration,
    EvalSuiteRegistration,
    registered_agent,
    registered_eval_suite,
)
from temporal_agent_kit.web.registry_store import RegistrySnapshot

T = TypeVar("T")

_AGENT_TYPE = "ExperimentRouteAgent"
_AGENT_QUEUE = "experiment-route-agents"
_SUITE_TYPE = "ExperimentRouteEvals"
# Handlers the stand-in experiment treats specially.
_FAIL = "fail"
_WAIT = "wait"


@workflow.defn(name=AGENT_EXPERIMENT_WORKFLOW)
class StandInExperiment:
    @workflow.run
    async def run(self, request: AgentExperimentInput) -> AgentExperimentResult:
        workflow.upsert_memo(
            {EXPERIMENT_MEMO: ExperimentSummary.of(request).model_dump(mode="json")}
        )
        handler = request.tasks[0].handler
        if handler == _FAIL:
            raise ApplicationError("no agent answered", type="AgentUnavailable", non_retryable=True)
        if handler == _WAIT:
            await workflow.wait_condition(lambda: False)
        info = workflow.info()
        return AgentExperimentResult(
            experiment_id=info.workflow_id, experiment_run_id=info.run_id, trials=[]
        )


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env() -> AsyncIterator[WorkflowEnvironment]:
    env = await WorkflowEnvironment.start_local(data_converter=pydantic_data_converter)
    yield env
    await env.shutdown()


@pytest_asyncio.fixture(loop_scope="module")
async def task_queue(env: WorkflowEnvironment) -> AsyncIterator[str]:
    """A suite queue of its own with the stand-in experiment running on it."""
    task_queue = f"experiments-{uuid.uuid4()}"
    async with Worker(
        env.client,
        task_queue=task_queue,
        workflows=[StandInExperiment],
        workflow_runner=UnsandboxedWorkflowRunner(),
    ):
        yield task_queue


def _http(
    env: WorkflowEnvironment,
    task_queue: str,
    *,
    agent_retired: bool = False,
    suite_retired: bool = False,
) -> httpx.AsyncClient:
    agent = registered_agent(
        AgentRegistration(
            key="route-agent",
            workflow_type=_AGENT_TYPE,
            task_queue=_AGENT_QUEUE,
            label="Route agent",
            description="The agent these experiments run.",
        )
    ).model_copy(update={"retired": agent_retired})
    suite = registered_eval_suite(
        EvalSuiteRegistration.model_validate(
            {
                "key": "route-evals",
                "workflow_type": _SUITE_TYPE,
                "task_queue": task_queue,
                "label": "Route evals",
                "description": "Scores the agent.",
                "schema": {
                    "eval_suite": _SUITE_TYPE,
                    "source": "tests:ExperimentRouteEvals",
                    "checks": ["passes"],
                    "observations": [],
                },
            }
        )
    ).model_copy(update={"retired": suite_retired})
    store = InMemoryRegistryStore(
        RegistrySnapshot(agents={agent.key: agent}, eval_suites={suite.key: suite})
    )
    app = create_agent_kit_app(registry_store=in_memory_registry_store(store))
    app.state.temporal = env.client
    app.state.registry_store = store
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _body(handler: str = "reply", **fields: Any) -> dict[str, Any]:
    return {
        "agent": "route-agent",
        "eval_suite": "route-evals",
        "tasks": [{"id": "alpha", "handler": handler, "payload": {"text": "alpha"}}],
        "variants": [{"id": "default"}, {"id": "terse", "start_data": {"style": "terse"}}],
        "repetitions": 2,
        "max_concurrency": 3,
        "trial_timeout_seconds": 60,
        **fields,
    }


_SUMMARY = {
    "agent": _AGENT_TYPE,
    "eval_suite": _SUITE_TYPE,
    "tasks": 1,
    "variants": 2,
    "repetitions": 2,
}


async def _eventually(check: Callable[[], Awaitable[T | None]], timeout: float = 10) -> T:
    """``check``'s first truthy result. Visibility trails a workflow's own state slightly."""
    async with asyncio.timeout(timeout):
        while not (result := await check()):
            await asyncio.sleep(0.05)
        return result


async def _closed(http: httpx.AsyncClient, workflow_id: str) -> dict[str, Any]:
    async def detail() -> dict[str, Any] | None:
        body = (await http.get(f"/api/experiments/{workflow_id}")).json()
        return body if body["experiment"]["closed"] else None

    return await _eventually(detail)


@pytest.mark.asyncio(loop_scope="module")
async def test_a_started_experiment_resolves_its_keys_and_reports_its_input_and_result(
    env, task_queue
) -> None:
    async with _http(env, task_queue) as http:
        started = await http.post("/api/experiments", json=_body())
        assert started.status_code == 200, started.text
        experiment = started.json()
        assert experiment["workflow_id"].startswith("agent-experiment-")
        assert experiment["summary"] == _SUMMARY

        detail = await _closed(http, experiment["workflow_id"])

    assert detail["experiment"]["execution_status"] == "COMPLETED"
    assert detail["experiment"]["summary"] == _SUMMARY
    assert detail["failure"] is None
    assert detail["result"] == {
        "experiment_id": experiment["workflow_id"],
        "experiment_run_id": experiment["run_id"],
        "trials": [],
    }
    request = detail["input"]
    assert (request["agent"], request["agent_task_queue"], request["eval_suite"]) == (
        _AGENT_TYPE,
        _AGENT_QUEUE,
        _SUITE_TYPE,
    )
    assert request["variants"][1] == {"id": "terse", "start_data": {"style": "terse"}}
    assert (request["repetitions"], request["max_concurrency"], request["trial_timeout_seconds"]) == (
        2,
        3,
        60,
    )
    execution = await env.client.get_workflow_handle(experiment["workflow_id"]).describe()
    assert execution.task_queue == task_queue


@pytest.mark.asyncio(loop_scope="module")
async def test_an_experiment_the_server_did_not_start_is_listed_with_its_memo_summary(
    env, task_queue
) -> None:
    async with _http(env, task_queue) as http:
        started = await http.post("/api/experiments", json=_body(experiment_id=f"own-{uuid.uuid4()}"))
        await _closed(http, started.json()["workflow_id"])

        async def listed() -> list[dict[str, Any]] | None:
            body = (await http.get("/api/experiments")).json()
            runs = body["experiments"]
            return runs if runs and runs[0]["summary"] else None

        [run] = await _eventually(listed)

    assert run["workflow_id"] == started.json()["workflow_id"]
    assert run["summary"] == _SUMMARY
    assert run["closed"] is True
    assert isinstance(run["created_at"], float) and isinstance(run["closed_at"], float)


@pytest.mark.asyncio(loop_scope="module")
async def test_a_failed_experiment_reports_its_error(env, task_queue) -> None:
    async with _http(env, task_queue) as http:
        started = await http.post("/api/experiments", json=_body(_FAIL))
        detail = await _closed(http, started.json()["workflow_id"])

    assert detail["experiment"]["execution_status"] == "FAILED"
    assert detail["result"] is None
    assert detail["failure"] == {"type": "AgentUnavailable", "message": "no agent answered"}
    assert detail["input"]["tasks"][0]["handler"] == _FAIL


@pytest.mark.asyncio(loop_scope="module")
async def test_a_running_experiment_id_cannot_start_another(env, task_queue) -> None:
    experiment_id = f"running-{uuid.uuid4()}"
    async with _http(env, task_queue) as http:
        first = await http.post("/api/experiments", json=_body(_WAIT, experiment_id=experiment_id))
        assert first.status_code == 200, first.text
        try:
            second = await http.post(
                "/api/experiments", json=_body(experiment_id=experiment_id)
            )
            running = (await http.get(f"/api/experiments/{experiment_id}")).json()
        finally:
            await env.client.get_workflow_handle(experiment_id).terminate()

    assert second.status_code == 409
    assert second.json()["error"] == "experiment_id_taken"
    assert running["experiment"]["closed"] is False
    assert running["result"] is None and running["failure"] is None
    assert running["input"]["tasks"][0]["handler"] == _WAIT


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize(
    ("fields", "status", "error"),
    [
        ({"agent": "nobody"}, 404, "unknown_agent"),
        ({"eval_suite": "nothing"}, 404, "unknown_eval_suite"),
    ],
    ids=["unknown-agent", "unknown-suite"],
)
async def test_unknown_keys_start_nothing(env, task_queue, fields, status, error) -> None:
    async with _http(env, task_queue) as http:
        response = await http.post("/api/experiments", json=_body(**fields))

    assert response.status_code == status
    assert response.json()["error"] == error


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize(
    ("retired", "error"),
    [({"agent_retired": True}, "agent_retired"), ({"suite_retired": True}, "eval_suite_retired")],
    ids=["retired-agent", "retired-suite"],
)
async def test_retired_agents_and_suites_start_no_experiments(
    env, task_queue, retired, error
) -> None:
    async with _http(env, task_queue, **retired) as http:
        response = await http.post("/api/experiments", json=_body())

    assert response.status_code == 409
    assert response.json()["error"] == error


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize(
    "fields",
    [
        {"tasks": [{"id": "same", "handler": "reply", "payload": {}}] * 2},
        {"repetitions": 0},
        {"unexpected": True},
    ],
    ids=["duplicate-task-ids", "zero-repetitions", "unknown-field"],
)
async def test_an_invalid_matrix_is_a_422(env, task_queue, fields) -> None:
    async with _http(env, task_queue) as http:
        response = await http.post("/api/experiments", json=_body(**fields))

    assert response.status_code == 422, response.text
    assert "detail" in response.json()


@pytest.mark.asyncio(loop_scope="module")
async def test_the_routes_refuse_what_is_not_an_experiment(env, task_queue) -> None:
    other = await env.client.start_workflow(
        "SomethingElse", id=f"not-an-experiment-{uuid.uuid4()}", task_queue=task_queue
    )
    elsewhere = await env.client.start_workflow(
        AGENT_EXPERIMENT_WORKFLOW,
        id=f"elsewhere-{uuid.uuid4()}",
        task_queue=f"unregistered-{uuid.uuid4()}",
    )
    async with _http(env, task_queue) as http:
        assert (await http.get(f"/api/experiments/{other.id}")).status_code == 404
        assert (await http.get(f"/api/experiments/{elsewhere.id}")).status_code == 404
        assert (await http.get("/api/experiments/no-such-experiment")).status_code == 404
        assert (await http.get("/api/experiments", params={"page_token": "!!"})).status_code == 400
        listed = (await http.get("/api/experiments")).json()["experiments"]
    assert all(run["workflow_id"] not in {other.id, elsewhere.id} for run in listed)
    for handle in (other, elsewhere):
        await handle.terminate()


@pytest.mark.asyncio(loop_scope="module")
async def test_no_registered_suites_list_no_experiments(env) -> None:
    store = InMemoryRegistryStore(RegistrySnapshot())
    app = create_agent_kit_app(registry_store=in_memory_registry_store(store))
    app.state.temporal = env.client
    app.state.registry_store = store
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as http:
        body = (await http.get("/api/experiments")).json()

    assert body == {"experiments": [], "next_page_token": None}
