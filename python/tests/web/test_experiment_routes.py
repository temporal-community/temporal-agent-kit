"""Experiments are started, listed and read through the server's experiment routes.

A stand-in ``AgentExperiment`` on the suite's queue records the memo, publishes the experiment's
start and end events, takes a stop, and returns a result as the real one does, so these tests cover
the routes without running agents. They use a local dev
server, since the time-skipping test server has no visibility queries, and every test gets its
own task queue, so experiments other tests leave are never in its list.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, TypeVar

import httpx
import pytest
import pytest_asyncio
from temporalio import workflow
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.contrib.workflow_streams import WorkflowStream
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from temporal_agent_kit.evals import (
    EXPERIMENT_EVENTS_TOPIC,
    EXPERIMENT_MEMO,
    EXPERIMENT_STOP_MEMO,
    STOP_EXPERIMENT_UPDATE,
    AgentExperimentResult,
    ExperimentEnded,
    ExperimentEvent,
    ExperimentStarted,
    ExperimentStop,
    ExperimentStopping,
    ExperimentSummary,
    StopExperimentAck,
    StopExperimentRequest,
)
from temporal_agent_kit.evals.agent_experiment import AgentExperimentInput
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
    @workflow.init
    def __init__(self, request: AgentExperimentInput) -> None:
        self._events = WorkflowStream().topic(EXPERIMENT_EVENTS_TOPIC, type=ExperimentEvent)
        self._stop: ExperimentStop | None = None

    @workflow.run
    async def run(self, request: AgentExperimentInput) -> AgentExperimentResult:
        workflow.upsert_memo(
            {EXPERIMENT_MEMO: ExperimentSummary.of(request).model_dump(mode="json")}
        )
        self._publish(ExperimentStarted(trials=0, max_concurrency=request.max_concurrency))
        handler = request.tasks[0].message.type
        if handler == _FAIL:
            raise ApplicationError("no agent answered", type="AgentUnavailable", non_retryable=True)
        if handler == _WAIT:
            await workflow.wait_condition(lambda: self._stop is not None)
        self._publish(ExperimentEnded(outcome="completed" if self._stop is None else "stopped"))
        info = workflow.info()
        return AgentExperimentResult(
            experiment_id=info.workflow_id, experiment_run_id=info.run_id, trials=[], stop=self._stop
        )

    @workflow.update(name=STOP_EXPERIMENT_UPDATE)
    def stop(self, request: StopExperimentRequest) -> StopExperimentAck:
        if self._stop is None:
            self._stop = ExperimentStop(reason=request.reason, requested_at=workflow.now())
            workflow.upsert_memo({EXPERIMENT_STOP_MEMO: self._stop.model_dump(mode="json")})
            self._publish(ExperimentStopping(stop=self._stop, in_flight=0, not_started=0))
            return StopExperimentAck(already_stopping=False, in_flight=0, not_started=0)
        return StopExperimentAck(already_stopping=True, in_flight=0, not_started=0)

    def _publish(self, event: ExperimentStarted | ExperimentStopping | ExperimentEnded) -> None:
        self._events.publish(ExperimentEvent(timestamp=workflow.now(), event=event))


async def _polled(env: WorkflowEnvironment, workflow_id: str) -> bool:
    history = await env.client.get_workflow_handle(workflow_id).fetch_history()
    return any(
        event.HasField("workflow_execution_update_accepted_event_attributes")
        for event in history.events
    )


def _frames(body: str) -> list[tuple[str, dict[str, Any]]]:
    """Server-sent events as (event name, data)."""
    frames = []
    for block in body.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        frames.append((fields["event"], json.loads(fields["data"])))
    return frames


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


def _suite(
    task_queue: str, key: str = "route-evals", workflow_type: str = _SUITE_TYPE
) -> dict[str, Any]:
    return {
        "key": key,
        "workflow_type": workflow_type,
        "task_queue": task_queue,
        "label": "Route evals",
        "description": "Scores the agent.",
        "schema": {
            "eval_suite": workflow_type,
            "source": "tests:ExperimentRouteEvals",
            "checks": ["passes"],
            "observations": [],
            "params": {
                "type": "object",
                "additionalProperties": False,
                "properties": {"limit": {"type": "integer", "default": 5}},
            },
        },
    }


def _http(
    env: WorkflowEnvironment,
    task_queue: str,
    *,
    agent_retired: bool = False,
    suite_retired: bool = False,
    other_suites: tuple[dict[str, Any], ...] | list[dict[str, Any]] = (),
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
        EvalSuiteRegistration.model_validate(_suite(task_queue))
    ).model_copy(update={"retired": suite_retired})
    suites = [
        suite,
        *(registered_eval_suite(EvalSuiteRegistration.model_validate(s)) for s in other_suites),
    ]
    store = InMemoryRegistryStore(
        RegistrySnapshot(agents={agent.key: agent}, eval_suites={s.key: s for s in suites})
    )
    app = create_agent_kit_app(registry_store=in_memory_registry_store(store))
    app.state.temporal = env.client
    app.state.registry_store = store
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _body(handler: str = "reply", **fields: Any) -> dict[str, Any]:
    return {
        "agent": "route-agent",
        "default_eval_suite": "route-evals",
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
        "stop": None,
    }
    request = detail["input"]
    assert (request["agent"], request["agent_task_queue"], request["default_eval_suite"]) == (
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
    assert detail["input"]["tasks"][0]["message"]["type"] == _FAIL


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
    assert running["input"]["tasks"][0]["message"]["type"] == _WAIT


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize(
    ("fields", "status", "error"),
    [
        ({"agent": "nobody"}, 404, "unknown_agent"),
        ({"default_eval_suite": "nothing"}, 404, "unknown_eval_suite"),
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
        {"default_eval_suite": None},
    ],
    ids=["duplicate-task-ids", "zero-repetitions", "unknown-field", "no-suite-for-a-task"],
)
async def test_an_invalid_matrix_is_a_422(env, task_queue, fields) -> None:
    async with _http(env, task_queue) as http:
        response = await http.post("/api/experiments", json=_body(**fields))

    assert response.status_code == 422, response.text
    assert "detail" in response.json()


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("with_default", [True, False], ids=["with-default", "without-default"])
async def test_tasks_name_their_own_suites_by_key_and_each_runs_on_its_queue(
    env, task_queue, with_default
) -> None:
    other_suites = [
        _suite(task_queue, key="same-queue-evals", workflow_type="SameQueueEvals"),
        _suite("billing-evals", key="billing-evals", workflow_type="BillingEvals"),
    ]
    tasks = [
        {"id": "alpha", "handler": "reply", "payload": {}, "eval_suite": "same-queue-evals"},
        {
            "id": "beta",
            "handler": "reply",
            "payload": {},
            "eval_suite": "billing-evals",
            "eval_params": {"limit": 2},
        },
    ]
    if with_default:
        tasks.append({"id": "gamma", "handler": "reply", "payload": {}})
    body = _body(tasks=tasks) if with_default else _body(tasks=tasks, default_eval_suite=None)
    async with _http(env, task_queue, other_suites=other_suites) as http:
        started = await http.post("/api/experiments", json=body)
        assert started.status_code == 200, started.text
        detail = await _closed(http, started.json()["workflow_id"])

    request = detail["input"]
    assert request["default_eval_suite"] == (_SUITE_TYPE if with_default else None)
    assert [task.get("eval_suite") for task in request["tasks"]] == [
        "SameQueueEvals",
        "BillingEvals",
        *([None] if with_default else []),
    ]
    assert request["tasks"][1]["eval_params"] == {"limit": 2}
    # The experiment runs on the first suite's queue, so only the billing suite is listed.
    assert request["eval_task_queues"] == {"BillingEvals": "billing-evals"}
    assert detail["experiment"]["summary"]["eval_suite"] is None
    execution = await env.client.get_workflow_handle(started.json()["workflow_id"]).describe()
    assert execution.task_queue == task_queue


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize(
    ("other_suites", "task_fields", "status", "error"),
    [
        pytest.param([], {"eval_suite": "nothing"}, 404, "unknown_eval_suite", id="unknown"),
        pytest.param(
            [_suite("q", key="limited-evals", workflow_type="LimitedEvals")],
            {"eval_suite": "limited-evals", "eval_params": {"limit": True}},
            422,
            "invalid_eval_params",
            id="params-for-the-task-suite",
        ),
        pytest.param(
            [_suite("elsewhere", key="moved-evals")],
            {"eval_suite": "moved-evals"},
            422,
            "eval_suite_conflict",
            id="one-type-two-queues",
        ),
    ],
)
async def test_task_suites_are_checked_before_an_experiment_starts(
    env, task_queue, other_suites, task_fields, status, error
) -> None:
    tasks = [
        {"id": "alpha", "handler": "reply", "payload": {}, **task_fields},
        {"id": "beta", "handler": "reply", "payload": {}, "eval_suite": "route-evals"},
    ]
    async with _http(env, task_queue, other_suites=other_suites) as http:
        response = await http.post("/api/experiments", json=_body(tasks=tasks))

    assert response.status_code == status, response.text
    assert response.json()["error"] == error


@pytest.mark.asyncio(loop_scope="module")
async def test_a_retired_task_suite_starts_nothing(env, task_queue) -> None:
    tasks = [{"id": "alpha", "handler": "reply", "payload": {}, "eval_suite": "route-evals"}]
    async with _http(env, task_queue, suite_retired=True) as http:
        response = await http.post("/api/experiments", json=_body(tasks=tasks, default_eval_suite=None))

    assert response.status_code == 409
    assert response.json()["error"] == "eval_suite_retired"


@pytest.mark.asyncio(loop_scope="module")
async def test_task_params_the_suite_schema_accepts_reach_the_experiment(env, task_queue) -> None:
    tasks = [{"id": "alpha", "handler": "reply", "payload": {}, "eval_params": {"limit": 3}}]
    async with _http(env, task_queue) as http:
        started = await http.post("/api/experiments", json=_body(tasks=tasks))
        assert started.status_code == 200, started.text
        detail = await _closed(http, started.json()["workflow_id"])

    assert detail["input"]["tasks"][0]["eval_params"] == {"limit": 3}


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize(
    ("params", "reason"),
    [
        pytest.param({"limit": True}, "$.limit: True is not of type 'integer'", id="boolean"),
        pytest.param({"limit": "3"}, "$.limit: '3' is not of type 'integer'", id="string"),
        pytest.param({"limt": 3}, "Additional properties are not allowed", id="unknown-param"),
    ],
)
async def test_task_params_the_suite_schema_refuses_start_nothing(
    env, task_queue, params, reason
) -> None:
    tasks = [{"id": "alpha", "handler": "reply", "payload": {}, "eval_params": params}]
    async with _http(env, task_queue) as http:
        response = await http.post("/api/experiments", json=_body(tasks=tasks))

    assert response.status_code == 422, response.text
    body = response.json()
    assert body["error"] == "invalid_eval_params"
    assert "task 'alpha'" in body["message"] and reason in body["message"]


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
        assert (await http.get(f"/api/experiments/{other.id}/events")).status_code == 404
        assert (await http.post(f"/api/experiments/{elsewhere.id}/stop")).status_code == 404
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


@pytest.mark.asyncio(loop_scope="module")
async def test_events_follow_a_running_experiment_until_a_stop_ends_it(env, task_queue) -> None:
    async with _http(env, task_queue) as http:
        experiment = (await http.post("/api/experiments", json=_body(_WAIT))).json()
        workflow_id = experiment["workflow_id"]
        following = asyncio.create_task(http.get(f"/api/experiments/{workflow_id}/events"))
        # Stop only once the route is following the running experiment: its long-poll Update is
        # in the experiment's history.
        async with asyncio.timeout(20):
            while not await _polled(env, workflow_id):
                await asyncio.sleep(0.05)
        stopped = await http.post(
            f"/api/experiments/{workflow_id}/stop", json={"reason": "every trial fails"}
        )
        assert stopped.status_code == 200, stopped.text
        assert stopped.json() == {"already_stopping": False, "in_flight": 0, "not_started": 0}
        async with asyncio.timeout(20):
            events = await following

        assert events.status_code == 200
        assert events.headers["content-type"].startswith("text/event-stream")
        frames = _frames(events.text)
        assert [name for name, _ in frames] == [
            "experiment_started",
            "experiment_stopping",
            "experiment_ended",
        ]
        assert [data["resume_offset"] for _, data in frames] == [1, 2, 3]
        assert frames[1][1]["stop"]["reason"] == "every trial fails"
        assert frames[2][1]["outcome"] == "stopped"
        assert all("timestamp" in data for _, data in frames)

        resumed = await http.get(f"/api/experiments/{workflow_id}/events", params={"from_offset": 2})
        assert [name for name, _ in _frames(resumed.text)] == ["experiment_ended"]

        listed = (await http.get("/api/experiments")).json()["experiments"]
        detail = (await http.get(f"/api/experiments/{workflow_id}")).json()
    (run,) = [run for run in listed if run["workflow_id"] == workflow_id]
    assert run["stop"]["reason"] == "every trial fails"
    assert detail["experiment"]["stop"] == run["stop"]
    assert detail["result"]["stop"] == run["stop"]


@pytest.mark.asyncio(loop_scope="module")
async def test_a_stop_without_a_body_records_no_reason(env, task_queue) -> None:
    async with _http(env, task_queue) as http:
        workflow_id = (await http.post("/api/experiments", json=_body(_WAIT))).json()["workflow_id"]
        stopped = await http.post(f"/api/experiments/{workflow_id}/stop")
        assert stopped.status_code == 200, stopped.text
        async with asyncio.timeout(20):
            await env.client.get_workflow_handle(workflow_id).result()
        detail = (await http.get(f"/api/experiments/{workflow_id}")).json()
    assert detail["experiment"]["stop"]["reason"] is None


@pytest.mark.asyncio(loop_scope="module")
async def test_a_closed_experiment_cannot_be_stopped(env, task_queue) -> None:
    async with _http(env, task_queue) as http:
        workflow_id = (await http.post("/api/experiments", json=_body())).json()["workflow_id"]
        async with asyncio.timeout(20):
            await env.client.get_workflow_handle(workflow_id).result()
        stopped = await http.post(f"/api/experiments/{workflow_id}/stop", json={})
        detail = (await http.get(f"/api/experiments/{workflow_id}")).json()

    assert stopped.status_code == 409
    assert stopped.json()["error"] == "experiment_not_running"
    assert detail["experiment"]["stop"] is None
