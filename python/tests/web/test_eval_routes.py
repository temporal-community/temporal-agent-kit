"""Eval suites are registered beside agents, and their runs are started, listed and read through
the server's eval routes.

The run tests use a local dev server, since the time-skipping test server has no visibility
queries. Every test gets its own task queue, so runs other tests leave are never in its list.
"""

from __future__ import annotations

import asyncio
import uuid
from urllib.parse import quote
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, TypeVar

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.testclient import TestClient
from temporalio import activity, workflow
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from temporal_agent_kit import agent
from temporal_agent_kit.agent_protocol import AgentEvent, MessageHandlerEnd, TurnEnded, TurnStarted
from temporal_agent_kit.evals import AgentTurn, AtMost, Check, EvaluatorInput, EvaluatorResult, EvalSuite, EvalSuiteInput, EvalSuiteParams
from temporal_agent_kit.evals.eval_workflow import eval_suite_schema
from temporal_agent_kit.evals.trajectory_activities import (
    CAPTURE_TRAJECTORY_ACTIVITY,
    CapturedTrajectory,
)
from temporal_agent_kit.web import (
    EvalSuiteRegistration,
    Registrations,
    create_agent_kit_app,
)
from temporal_agent_kit.web import app as app_module
from temporal_agent_kit.web.memory_registry_store import (
    InMemoryRegistryStore,
    in_memory_registry_store,
)
from temporal_agent_kit.web.evals import UNREADABLE_RESULT, get_eval_run
from temporal_agent_kit.web.registry import (
    AgentRegistration,
    registered_agent,
    registered_eval_suite,
    registry_view,
)
from temporal_agent_kit.web.registry_store import RegistrySnapshot
from temporal_agent_kit.web.task_queue_status import RegistryWorkers

T = TypeVar("T")

# A turn the capture stub refuses, as capture refuses a turn that is still running.
UNFINISHED_TURN = 99


@agent.evaluator_defn
async def reply_length(evaluation: EvaluatorInput) -> EvaluatorResult[int]:
    return EvaluatorResult(
        status="completed", value=len(evaluation.turn_events.source_events.reply_text or "")
    )


@agent.evaluator_defn
async def turn_count(evaluation: EvaluatorInput) -> EvaluatorResult[int]:
    return EvaluatorResult(status="completed", value=1)


@workflow.defn(name="OlderRouteEvals")
class OlderRouteEvals:
    """A suite built against an earlier Kit, which returned evaluator results in one mapping."""

    @workflow.run
    async def run(self, source: AgentTurn) -> dict[str, object]:
        return {"schema_version": 1, "source": source.model_dump(mode="json"), "results": {}}


class RouteParams(EvalSuiteParams):
    max_length: int = 10


@agent.eval_suite_defn(name="RouteEvals")
class RouteEvals(EvalSuite[RouteParams]):
    checks = (Check(reply_length, criterion=AtMost(RouteParams.max_length)),)
    observations = (turn_count,)


@activity.defn(name=CAPTURE_TRAJECTORY_ACTIVITY)
async def capture(source: AgentTurn) -> CapturedTrajectory:
    if source.turn_number == UNFINISHED_TURN:
        raise ApplicationError(
            f"Turn {UNFINISHED_TURN} has not completed.", type="TurnNotCompleted", non_retryable=True
        )
    events = (TurnStarted(), MessageHandlerEnd(output={"text": "Hello."}), TurnEnded())
    return CapturedTrajectory(
        turn_id="turn-1",
        events=[
            AgentEvent(
                agent_id="source",
                turn_id="turn-1",
                turn_number=source.turn_number,
                timestamp=0,
                event=event,
            )
            for event in events
        ],
    )


def _suite_registration(key: str = "route-evals", **fields: Any) -> dict[str, Any]:
    return {
        "key": key,
        "workflow_type": "RouteEvals",
        "task_queue": "evals-queue",
        "label": "Route evals",
        "description": "Judges a reply's length.",
        "schema": eval_suite_schema(RouteEvals),
        **fields,
    }


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


@pytest.fixture
def store() -> InMemoryRegistryStore:
    return InMemoryRegistryStore()


@pytest.fixture
def app(store: InMemoryRegistryStore, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    async def no_workers(_client, task_queues):
        list(task_queues)
        return RegistryWorkers()

    monkeypatch.setattr(app_module, "describe_task_queue_workers", no_workers)
    app = create_agent_kit_app(registry_store=in_memory_registry_store(store))
    app.state.temporal = object()
    app.state.registry_store = store
    return app


def _suites(client: TestClient) -> dict[str, dict[str, Any]]:
    return {suite["key"]: suite for suite in client.get("/api/eval-suites").json()["eval_suites"]}


def test_registered_suites_are_listed_with_their_evaluators_by_role(app: FastAPI) -> None:
    client = TestClient(app)

    response = client.post("/api/eval-suites", json={"eval_suites": [_suite_registration()]})

    assert response.status_code == 200, response.text
    assert [suite["key"] for suite in response.json()["eval_suites"]] == ["route-evals"]
    suite = _suites(client)["route-evals"]
    assert suite["checks"] == ["reply_length"]
    assert suite["observations"] == ["turn_count"]
    assert suite["retired"] is False
    assert "worker" in suite


def test_a_suites_registration_is_given_back_as_registered(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TASK_QUEUE_PREFIX", "ws-1")
    client = TestClient(app)
    registration = _suite_registration()
    client.post("/api/eval-suites", json={"eval_suites": [registration]})

    assert _suites(client)["route-evals"]["task_queue"] == "ws-1-evals-queue"
    assert client.get("/api/eval-suites/route-evals/registration").json() == registration
    assert client.get("/api/eval-suites/nobody/registration").status_code == 404


def test_a_schema_for_another_suite_is_a_422(app: FastAPI) -> None:
    response = TestClient(app).post(
        "/api/eval-suites",
        json={"eval_suites": [_suite_registration(workflow_type="OtherEvals")]},
    )

    assert response.status_code == 422
    assert response.json()["error"] == "invalid_registration"


def test_a_workflow_type_registered_as_an_agent_cannot_be_a_suite(app: FastAPI) -> None:
    client = TestClient(app)
    client.post(
        "/api/agents",
        json={
            "agents": [
                {
                    "key": "agent",
                    "workflow_type": "RouteEvals",
                    "task_queue": "q",
                    "label": "Agent",
                    "description": "An agent.",
                }
            ]
        },
    )

    response = client.post("/api/eval-suites", json={"eval_suites": [_suite_registration()]})

    assert response.status_code == 409
    assert response.json()["error"] == "registry_conflict"
    assert _suites(client) == {}


def test_a_retired_suite_is_listed_but_starts_no_runs_and_a_deleted_one_is_gone(
    app: FastAPI,
) -> None:
    client = TestClient(app)
    client.post("/api/eval-suites", json={"eval_suites": [_suite_registration()]})

    assert client.post("/api/eval-suites/route-evals/retire").status_code == 200
    assert _suites(client)["route-evals"]["retired"] is True
    refused = client.post(
        "/api/evals", json={"suite": "route-evals", "session_id": "s", "turn_number": 1}
    )
    assert refused.status_code == 409
    assert refused.json()["error"] == "eval_suite_retired"

    assert client.delete("/api/eval-suites/route-evals").status_code == 200
    assert _suites(client) == {}
    assert client.post("/api/eval-suites/route-evals/retire").status_code == 404
    unknown = client.post(
        "/api/evals", json={"suite": "route-evals", "session_id": "s", "turn_number": 1}
    )
    assert unknown.status_code == 404
    assert unknown.json()["error"] == "unknown_eval_suite"


async def test_suites_given_at_startup_are_registered_beside_agents(
    store: InMemoryRegistryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def connect(**_config: Any) -> object:
        return object()

    monkeypatch.setattr(app_module.ClientConfig, "load_client_connect_config", lambda: {})
    monkeypatch.setattr(app_module.Client, "connect", connect)
    app = create_agent_kit_app(
        registry_store=in_memory_registry_store(store),
        registrations=Registrations(
            eval_suites=[EvalSuiteRegistration.model_validate(_suite_registration())]
        ),
    )

    async with app.router.lifespan_context(app):
        stored = await store.read()

    assert list(stored.snapshot.eval_suites) == ["route-evals"]
    assert stored.snapshot.eval_suites["route-evals"].checks == ["reply_length"]


def test_suites_given_at_startup_are_checked_before_the_app_is_built(
    store: InMemoryRegistryStore,
) -> None:
    with pytest.raises(ValueError, match="schema document describes"):
        create_agent_kit_app(
            registry_store=in_memory_registry_store(store),
            registrations=Registrations(
                eval_suites=[
                    EvalSuiteRegistration.model_validate(
                        _suite_registration(workflow_type="OtherEvals")
                    )
                ]
            ),
        )


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def env() -> AsyncIterator[WorkflowEnvironment]:
    env = await WorkflowEnvironment.start_local(data_converter=pydantic_data_converter)
    yield env
    await env.shutdown()


@pytest_asyncio.fixture(loop_scope="module")
async def task_queue(env: WorkflowEnvironment) -> AsyncIterator[str]:
    """A queue of its own with a worker running ``RouteEvals`` on it."""
    task_queue = f"evals-{uuid.uuid4()}"
    async with Worker(
        env.client,
        task_queue=task_queue,
        workflows=[RouteEvals, OlderRouteEvals],
        activities=[capture],
        workflow_runner=UnsandboxedWorkflowRunner(),
    ):
        yield task_queue


# The registered agent the sessions evaluated here belong to. No worker polls its queue: the
# capture stub never reads a session.
_SESSION_TYPE = "SourceAgent"
_SESSION_QUEUE = "route-eval-sessions"


async def _source(env: WorkflowEnvironment) -> tuple[str, str]:
    """A session to evaluate: the capture stub never reads it, so nothing runs it."""
    handle = await env.client.start_workflow(
        _SESSION_TYPE, id=f"source-{uuid.uuid4()}", task_queue=_SESSION_QUEUE
    )
    assert handle.result_run_id is not None
    return handle.id, handle.result_run_id


def _http(env: WorkflowEnvironment, task_queue: str) -> httpx.AsyncClient:
    suite = registered_eval_suite(
        EvalSuiteRegistration.model_validate(_suite_registration(task_queue=task_queue))
    )
    agent = registered_agent(
        AgentRegistration(
            key="source-agent",
            workflow_type=_SESSION_TYPE,
            task_queue=_SESSION_QUEUE,
            label="Source agent",
            description="The sessions these tests evaluate.",
        )
    )
    store = InMemoryRegistryStore(
        RegistrySnapshot(agents={agent.key: agent}, eval_suites={suite.key: suite})
    )
    app = create_agent_kit_app(registry_store=in_memory_registry_store(store))
    app.state.temporal = env.client
    app.state.registry_store = store
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _eventually(check: Callable[[], Awaitable[T | None]], timeout: float = 10) -> T:
    """``check``'s first truthy result. Visibility trails a workflow's own state slightly."""
    async with asyncio.timeout(timeout):
        while not (result := await check()):
            await asyncio.sleep(0.05)
        return result


async def _closed(http: httpx.AsyncClient, workflow_id: str) -> dict[str, Any]:
    async def detail() -> dict[str, Any] | None:
        body = (await http.get(f"/api/evals/{workflow_id}")).json()
        return body if body["run"]["closed"] else None

    return await _eventually(detail)


async def _listed(http: httpx.AsyncClient, count: int) -> list[dict[str, Any]]:
    async def listed() -> list[dict[str, Any]] | None:
        runs = (await http.get("/api/evals")).json()["evals"]
        return runs if len(runs) >= count and all(r["source"] for r in runs) else None

    return await _eventually(listed)


@pytest.mark.asyncio(loop_scope="module")
async def test_a_started_run_reports_its_source_and_its_result(env, task_queue) -> None:
    session_id, session_run = await _source(env)
    async with _http(env, task_queue) as http:
        started = await http.post(
            "/api/evals",
            json={"suite": "route-evals", "session_id": session_id, "turn_number": 1},
        )
        assert started.status_code == 200, started.text
        run = started.json()
        source = {"workflow_id": session_id, "run_id": session_run, "turn_number": 1}
        assert run["suite"] == "route-evals"
        assert run["source"] == source

        detail = await _closed(http, run["workflow_id"])
        assert detail["run"]["execution_status"] == "COMPLETED"
        assert detail["failure"] is None
        result = detail["result"]
        assert result["verdict"] == "pass"
        assert result["checks"]["reply_length"]["outcome"] == "pass"
        assert result["checks"]["reply_length"]["criterion"] == {"value": 10, "operator": "lte"}
        assert result["observations"]["turn_count"]["value"] == 1

        [listed] = await _listed(http, 1)
        assert listed["workflow_id"] == run["workflow_id"]
        assert listed["source"] == source
        assert listed["verdict"] == "pass", "the list carries the verdict, without the result"


@pytest.mark.asyncio(loop_scope="module")
async def test_a_run_applies_params_its_suite_schema_accepts(env, task_queue) -> None:
    session_id, _ = await _source(env)
    start = {"suite": "route-evals", "session_id": session_id, "turn_number": 1}
    async with _http(env, task_queue) as http:
        refused = await http.post("/api/evals", json={**start, "params": {"max_length": "3"}})
        started = await http.post("/api/evals", json={**start, "params": {"max_length": 3}})
        assert started.status_code == 200, started.text
        detail = await _closed(http, started.json()["workflow_id"])

    assert refused.status_code == 422
    assert refused.json()["error"] == "invalid_eval_params"
    assert "$.max_length: '3' is not of type 'integer'" in refused.json()["message"]
    assert detail["result"]["params"] == {"max_length": 3}
    assert detail["result"]["checks"]["reply_length"]["criterion"] == {"value": 3, "operator": "lte"}


@pytest.mark.asyncio(loop_scope="module")
async def test_a_run_the_server_did_not_start_is_listed_with_its_source(env, task_queue) -> None:
    """Named the way an experiment names its trials' runs, with slashes, which the console sends
    as one encoded path segment."""
    session_id, session_run = await _source(env)
    source = AgentTurn(workflow_id=session_id, run_id=session_run, turn_number=2)
    handle = await env.client.start_workflow(
        RouteEvals.run, EvalSuiteInput(source=source), id=f"agent-experiment/{uuid.uuid4()}/0/eval", task_queue=task_queue
    )
    async with _http(env, task_queue) as http:
        [listed] = await _listed(http, 1)
        assert listed["workflow_id"] == handle.id
        assert listed["source"] == source.model_dump(mode="json")
        assert (await _closed(http, quote(handle.id, safe="")))["result"]["source"] == listed["source"]


@pytest.mark.asyncio(loop_scope="module")
async def test_runs_under_one_reused_workflow_id_are_listed_and_read_apart(env, task_queue) -> None:
    session_id, session_run = await _source(env)
    reused = f"reused-eval-{uuid.uuid4()}"
    run_ids = []
    for turn in (1, 2):
        handle = await env.client.start_workflow(
            RouteEvals.run,
            EvalSuiteInput(source=AgentTurn(workflow_id=session_id, run_id=session_run, turn_number=turn)),
            id=reused,
            task_queue=task_queue,
        )
        async with asyncio.timeout(10):
            await handle.result()
        assert handle.result_run_id is not None
        run_ids.append(handle.result_run_id)
    async with _http(env, task_queue) as http:
        listed = await _listed(http, 2)
        assert {(run["workflow_id"], run["run_id"]) for run in listed} == {(reused, r) for r in run_ids}
        for turn, run_id in zip((1, 2), run_ids, strict=True):
            detail = (await http.get(f"/api/evals/{reused}", params={"run_id": run_id})).json()
            assert detail["run"]["run_id"] == run_id
            assert detail["result"]["source"]["turn_number"] == turn


@pytest.mark.asyncio(loop_scope="module")
async def test_a_result_in_another_shape_reads_as_unreadable_rather_than_failing(
    env, task_queue
) -> None:
    session_id, session_run = await _source(env)
    handle = await env.client.start_workflow(
        OlderRouteEvals.run,
        AgentTurn(workflow_id=session_id, run_id=session_run, turn_number=1),
        id=f"older-eval-{uuid.uuid4()}",
        task_queue=task_queue,
    )
    async with asyncio.timeout(10):
        await handle.result()
    older = registered_eval_suite(
        EvalSuiteRegistration.model_validate(
            _suite_registration("older", workflow_type="OlderRouteEvals", task_queue=task_queue)
            | {"schema": eval_suite_schema(RouteEvals) | {"eval_suite": "OlderRouteEvals"}}
        )
    )
    registry = registry_view(RegistrySnapshot(eval_suites={older.key: older}))

    detail = await get_eval_run(env.client, registry, handle.id)

    assert detail is not None
    assert detail.result is None
    assert detail.failure is not None and detail.failure.type == UNREADABLE_RESULT


@pytest.mark.asyncio(loop_scope="module")
async def test_a_run_whose_capture_fails_reports_the_captures_error(env, task_queue) -> None:
    session_id, _ = await _source(env)
    async with _http(env, task_queue) as http:
        started = await http.post(
            "/api/evals",
            json={"suite": "route-evals", "session_id": session_id, "turn_number": UNFINISHED_TURN},
        )
        detail = await _closed(http, started.json()["workflow_id"])

    assert detail["run"]["execution_status"] == "FAILED"
    assert detail["run"]["verdict"] is None, "a run that returned nothing has no verdict"
    assert detail["result"] is None
    assert detail["failure"] == {
        "type": "TurnNotCompleted",
        "message": f"Turn {UNFINISHED_TURN} has not completed.",
    }


@pytest.mark.asyncio(loop_scope="module")
async def test_runs_are_paged(env, task_queue) -> None:
    session_id, _ = await _source(env)
    async with _http(env, task_queue) as http:
        ids = []
        for turn in (1, 2, 3):
            started = await http.post(
                "/api/evals",
                json={"suite": "route-evals", "session_id": session_id, "turn_number": turn},
            )
            ids.append(started.json()["workflow_id"])

        # Page only once the listing shows every run closed: it lists running runs first, so a
        # run that closed between the two page requests would move from one page to the other.
        async def all_closed() -> list[dict[str, Any]] | None:
            runs = (await http.get("/api/evals")).json()["evals"]
            return runs if len(runs) >= 3 and all(run["closed"] for run in runs) else None

        await _eventually(all_closed)

        first = (await http.get("/api/evals", params={"page_size": 2})).json()
        rest = (
            await http.get(
                "/api/evals", params={"page_size": 2, "page_token": first["next_page_token"]}
            )
        ).json()

    # Visibility orders running runs first and closed ones by when they closed, which for runs
    # this close together is not the order they started; paging is what this checks.
    paged = [run["workflow_id"] for run in first["evals"] + rest["evals"]]
    assert len(first["evals"]) == 2
    assert sorted(paged) == sorted(ids)
    assert rest["next_page_token"] is None


@pytest.mark.asyncio(loop_scope="module")
async def test_the_routes_refuse_what_is_not_theirs(env, task_queue) -> None:
    other = await env.client.start_workflow(
        "SomethingElse", id=f"not-an-eval-{uuid.uuid4()}", task_queue=task_queue
    )
    async with _http(env, task_queue) as http:
        no_session = await http.post(
            "/api/evals",
            json={"suite": "route-evals", "session_id": "no-such-session", "turn_number": 1},
        )
        assert no_session.status_code == 404
        assert no_session.json()["error"] == "unknown_session"

        # A workflow that exists but is no registered agent's session is refused the same way,
        # so a suite never reads the history of the registry, another eval run or anything else.
        not_a_session = await http.post(
            "/api/evals", json={"suite": "route-evals", "session_id": other.id, "turn_number": 1}
        )
        assert not_a_session.status_code == 404
        assert not_a_session.json()["error"] == "unknown_session"

        no_turn = await http.post(
            "/api/evals", json={"suite": "route-evals", "session_id": other.id, "turn_number": 0}
        )
        assert no_turn.status_code == 422

        assert (await http.get(f"/api/evals/{other.id}")).status_code == 404
        assert (await http.get("/api/evals/no-such-run")).status_code == 404
        assert (await http.get("/api/evals", params={"page_token": "!!"})).status_code == 400
