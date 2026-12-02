from __future__ import annotations

import pytest
from temporal_agent_kit.agent_protocol import (
    AgentClosed,
    AgentEvent,
    AgentStreamItem,
    AutoApprovalEvaluationError,
    CloseReason,
    MessageAccepted,
    MessageDisposition,
    MessageHandlerEnd,
    MessageHandlerError,
    ModelInteractionEnded,
    ModelInteractionStarted,
    ReplyDelta,
    SubagentMessageSent,
    TokenUsage,
    ToolErrorEvent,
    TurnStarted,
)
from temporal_agent_kit.evals import AgentEvents

ROOT = "a1b2c3"
CHILD = "a1b2c3-d4e5f6"
GRANDCHILD = "a1b2c3-d4e5f6-aabbcc"


def observed(
    payload: AgentStreamItem,
    *,
    agent: str = ROOT,
    turn: str = "turn-1",
    message: str | None = "message-1",
    timestamp: float = 0,
) -> AgentEvent:
    return AgentEvent(
        agent_id=agent,
        turn_id=turn,
        turn_number=1,
        message_id=message,
        timestamp=timestamp,
        event=payload,
    )


def test_views_keep_native_order_and_scope_to_envelope_ids() -> None:
    child_delta = observed(ReplyDelta(model_interaction_id="child-call", text="child"), agent=CHILD, turn="child-turn", timestamp=20)
    root_marker = observed(
        SubagentMessageSent(
            subagent_id=CHILD,
            agent_key="researcher",
            workflow_id="child-wf",
            handler="chat",
            subagent_turn=1,
        ),
        timestamp=15,
    )
    grandchild_delta = observed(
        ReplyDelta(model_interaction_id="grandchild-call", text="grandchild"), agent=GRANDCHILD, turn="grandchild-turn"
    )
    root_start = observed(TurnStarted(), turn="turn-2", message=None)
    root_delta = observed(ReplyDelta(model_interaction_id="root-call", text="root"), turn="turn-2", timestamp=10)
    supplied = [root_marker, child_delta, root_start, grandchild_delta, root_delta]
    events = AgentEvents(iter(supplied))

    assert events.all == supplied
    matching = events.of_type(ReplyDelta, TurnStarted)
    assert matching.all == [child_delta, root_start, grandchild_delta, root_delta]
    assert events.source_events.all == [root_marker, root_start, root_delta]
    assert matching.source_events.all == [root_start, root_delta]
    assert matching.for_agent(CHILD).all == [child_delta]
    assert matching.for_agent(CHILD).source_events.all == []
    assert AgentEvents([child_delta, root_marker], source_agent_id=ROOT).source_events.all == [
        root_marker
    ]
    assert events.for_turn("turn-2").of_type(TurnStarted).all[0] is root_start
    assert events.of_type(AgentClosed).all == []
    assert events.for_agent(ROOT).all == [root_marker, root_start, root_delta]
    assert events.for_turn("turn-1").all == [root_marker]
    assert events.for_agent(CHILD).all == [child_delta]
    events.all.clear()
    assert events.all[0] is root_marker


def test_handler_messages_keep_structured_data_and_message_ids_in_stream_order() -> None:
    events = AgentEvents(
        [
            observed(
                MessageAccepted(
                    handler="ask",
                    payload={"coordinates": [1, 2]},
                    disposition=MessageDisposition.OPENED,
                )
            ),
            observed(
                MessageAccepted(handler="ask", disposition=MessageDisposition.JOINED),
                message="joined",
            ),
            observed(ReplyDelta(model_interaction_id="model-call-1", text="draft")),
            observed(
                MessageHandlerEnd(output={"text": "child"}),
                agent=CHILD,
                turn="child-turn",
                message="child-message",
            ),
            observed(MessageHandlerEnd(output={"answer": 7}), message="joined"),
            observed(MessageHandlerError(message="handler failed")),
        ]
    )

    messages = events.handler_messages
    assert [
        (message.direction, message.agent_id, message.turn_id, message.message_id, message.payload)
        for message in messages
    ] == [
        ("input", ROOT, "turn-1", "message-1", {"coordinates": [1, 2]}),
        ("input", ROOT, "turn-1", "joined", {}),
        ("output", CHILD, "child-turn", "child-message", {"text": "child"}),
        ("output", ROOT, "turn-1", "joined", {"answer": 7}),
    ]
    assert events.source_events.for_message("joined").handler_messages == [messages[1], messages[3]]


def test_final_reply_requires_disambiguation_even_within_one_turn() -> None:
    delta = observed(ReplyDelta(model_interaction_id="model-call-1", text="draft"))
    child = observed(MessageHandlerEnd(output={"text": "child"}), agent=CHILD, turn="child-turn")
    joined = observed(MessageHandlerEnd(output={"text": "joined"}), message="joined")
    final = observed(MessageHandlerEnd(output={"text": "final"}))
    later = observed(MessageHandlerEnd(output={"text": "later"}), turn="turn-2", message="later")
    events = AgentEvents([delta, child, joined, final, later])

    assert events.replies == [child, joined, final, later]
    with pytest.raises(ValueError, match="multiple completed replies"):
        _ = events.for_agent(ROOT).for_turn("turn-1").reply_text
    assert events.for_agent(ROOT).for_turn("turn-1").for_message("message-1").reply_text == "final"
    assert events.for_agent(CHILD).reply_text == "child"
    assert events.for_turn("turn-2").reply_text == "later"


@pytest.mark.parametrize(
    ("output", "text"),
    [(None, None), ({"answer": 7}, None), ({"text": 7}, None), ({"text": ""}, "")],
)
def test_reply_text_comes_only_from_completed_output(
    output: dict[str, object] | None, text: str | None
) -> None:
    supplied = [observed(ReplyDelta(model_interaction_id="model-call-1", text="streamed draft"))]
    if output is not None:
        supplied.append(observed(MessageHandlerEnd(output=output)))

    assert AgentEvents(supplied).reply_text == text


def test_usage_aggregates_reported_fields_and_keeps_real_zero() -> None:
    events = AgentEvents(
        [
            observed(ModelInteractionStarted(model_interaction_id="root-call")),
            observed(
                ModelInteractionEnded(
                    model_interaction_id="root-call",
                    usage=TokenUsage(input_tokens=5, output_tokens=0, total_tokens=8),
                )
            ),
            observed(
                ModelInteractionStarted(model_interaction_id="child-call"),
                agent=CHILD,
                turn="child-turn",
            ),
            observed(
                ModelInteractionEnded(
                    model_interaction_id="child-call",
                    usage=TokenUsage(input_tokens=7, output_tokens=0),
                ),
                agent=CHILD,
                turn="child-turn",
            ),
        ]
    )

    assert events.model_call_count == 2
    assert events.total_usage == TokenUsage(input_tokens=12, output_tokens=0)
    assert events.for_agent(ROOT).total_usage == TokenUsage(
        input_tokens=5, output_tokens=0, total_tokens=8
    )


def test_usage_is_unknown_for_unreported_or_unfinished_calls() -> None:
    start = observed(ModelInteractionStarted(model_interaction_id="model-call-1"))
    completed = observed(
        ModelInteractionEnded(
            model_interaction_id="model-call-1", usage=TokenUsage(input_tokens=7)
        )
    )
    unreported = observed(
        ModelInteractionEnded(model_interaction_id="joined-call"), message="joined"
    )
    other_start = observed(
        ModelInteractionStarted(model_interaction_id="other-call"), message="other"
    )

    assert AgentEvents([]).total_usage == TokenUsage()
    assert AgentEvents([start, completed, unreported]).total_usage == TokenUsage()
    assert AgentEvents([other_start, start, completed]).total_usage == TokenUsage()
    assert AgentEvents([completed]).total_usage == TokenUsage(input_tokens=7)


def test_diagnostics_keep_trajectory_order_and_close_reason_is_agent_specific() -> None:
    events = AgentEvents(
        [
            observed(
                AutoApprovalEvaluationError(
                    tool_id="evaluation-tool",
                    tool_name="search",
                    evaluation_id="eval-1",
                    evaluator="approver",
                    message="approval eval failed",
                )
            ),
            observed(ToolErrorEvent(tool_id="tool-1", tool_name="search", message="tool failed")),
            observed(MessageHandlerError(message="handler failed")),
            observed(AgentClosed(reason=CloseReason.REQUESTED), turn="", message=None),
            observed(
                AgentClosed(reason=CloseReason.IDLE_TIMEOUT_EXPIRED),
                agent=CHILD,
                turn="",
                message=None,
            ),
        ]
    )

    assert events.errors == ["approval eval failed", "tool failed", "handler failed"]
    with pytest.raises(ValueError, match="multiple agent closes"):
        _ = events.close_reason
    assert events.for_agent(ROOT).close_reason is CloseReason.REQUESTED
    assert events.for_agent(CHILD).close_reason is CloseReason.IDLE_TIMEOUT_EXPIRED
    assert events.for_turn("turn-1").close_reason is None
