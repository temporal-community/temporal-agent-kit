from __future__ import annotations

import sys

import genai_prices
import pytest
from temporal_agent_kit.agent_protocol import (
    AgentEvent,
    AgentStreamItem,
    ModelInteractionEnded,
    ModelInteractionStarted,
    TokenUsage,
)
from temporal_agent_kit.evals import ModelTokens, ModelUsage, model_tokens, price_models

ROOT = "root"
CHILD = "root-child"


def observed(payload: AgentStreamItem, *, agent: str = ROOT) -> AgentEvent:
    return AgentEvent(agent_id=agent, turn_id="turn-1", turn_number=1, timestamp=0, event=payload)


def call(
    call_id: str,
    usage: TokenUsage | None,
    *,
    model: str | None = "gpt-4o-mini",
    started_model: str | None = None,
    agent: str = ROOT,
) -> list[AgentEvent]:
    return [
        observed(ModelInteractionStarted(model_interaction_id=call_id, model=started_model), agent=agent),
        observed(ModelInteractionEnded(model_interaction_id=call_id, model=model, usage=usage), agent=agent),
    ]


def only_model(events: list[AgentEvent]) -> ModelTokens:
    (tokens,) = model_tokens(events)
    return tokens


def tokens(model: str | None, *, calls: int = 1, unreported: int = 0, **counts: int) -> ModelTokens:
    return ModelTokens(
        model=model,
        calls=calls,
        input_tokens=counts.get("input_tokens", 0),
        cached_tokens=counts.get("cached_tokens", 0),
        output_tokens=counts.get("output_tokens", 0),
        thought_tokens=counts.get("thought_tokens", 0),
        unreported_calls=unreported,
    )


def only_priced(models: list[ModelTokens]) -> ModelUsage:
    (priced,) = price_models(models).models
    return priced


# ---------------------------------------------------------------------------
# Token totals
# ---------------------------------------------------------------------------


def test_calls_to_one_model_are_summed_with_cached_input() -> None:
    usage = TokenUsage(input_tokens=1_000, cached_tokens=200, output_tokens=500)

    assert only_model(call("one", usage) + call("two", usage)) == tokens(
        "gpt-4o-mini", calls=2, input_tokens=2_000, cached_tokens=400, output_tokens=1_000
    )


def test_no_model_calls_total_to_an_empty_list() -> None:
    assert model_tokens([]) == []


def test_thoughts_reported_apart_from_output_are_counted_as_output() -> None:
    usage = TokenUsage(input_tokens=100, output_tokens=50, thought_tokens=30, total_tokens=180)
    totals = only_model(call("one", usage, model="gemini-2.5-flash"))

    assert (totals.output_tokens, totals.thought_tokens) == (80, 30)


@pytest.mark.parametrize(
    "usage",
    [
        TokenUsage(input_tokens=100, output_tokens=50, thought_tokens=30, total_tokens=150),
        TokenUsage(input_tokens=100, output_tokens=50, thought_tokens=30),
    ],
    ids=["thoughts-inside-output", "no-total"],
)
def test_thoughts_not_provably_apart_from_output_are_not_added(usage: TokenUsage) -> None:
    totals = only_model(call("one", usage))

    assert (totals.output_tokens, totals.thought_tokens) == (50, 30)


def test_calls_without_input_or_output_counts_are_unreported_and_not_summed() -> None:
    totals = only_model(
        call("one", None)
        + call("two", TokenUsage(output_tokens=5))
        + call("three", TokenUsage(input_tokens=10, output_tokens=5))
    )

    assert (totals.calls, totals.unreported_calls) == (3, 2)
    assert (totals.input_tokens, totals.output_tokens) == (10, 5)


def test_model_falls_back_to_the_started_event_and_unnamed_calls_sort_last() -> None:
    usage = TokenUsage(input_tokens=10, output_tokens=5)
    totals = model_tokens(
        call("one", usage, model=None, started_model="gpt-4o-mini")
        + call("two", usage, model=None)
        + call("three", usage, model="gpt-4o")
    )

    assert [(entry.model, entry.calls) for entry in totals] == [
        ("gpt-4o", 1),
        ("gpt-4o-mini", 1),
        (None, 1),
    ]


def test_subagent_calls_are_included() -> None:
    usage = TokenUsage(input_tokens=10, output_tokens=5)
    totals = only_model(
        call("same-id", usage)
        + call("same-id", usage, model=None, started_model="gpt-4o-mini", agent=CHILD)
    )

    assert (totals.calls, totals.input_tokens) == (2, 20)


# ---------------------------------------------------------------------------
# Pricing
# ---------------------------------------------------------------------------


def test_known_model_totals_are_priced_with_cached_input() -> None:
    totals = tokens("gpt-4o-mini", calls=2, input_tokens=2_000, cached_tokens=400, output_tokens=1_000)

    result = price_models([totals])

    assert result.pricing == f"genai-prices {genai_prices.__version__}"
    (priced,) = result.models
    assert ModelTokens.model_validate(priced.model_dump()) == totals
    # 1,600 uncached at $0.15/MTok, 400 cache reads at $0.075/MTok, 1,000 out at $0.6/MTok.
    assert priced.cost_usd == pytest.approx(0.00087)
    assert priced.price is not None
    assert (priced.price.provider, priced.price.model) == ("openai", "gpt-4o-mini")
    assert "$0.15/input MTok" in priced.price.rates
    assert priced.price_error is None


def test_unknown_model_keeps_its_totals_with_a_price_error() -> None:
    priced = only_priced([tokens("no-such-model-anywhere", input_tokens=10, output_tokens=5)])

    assert (priced.input_tokens, priced.output_tokens) == (10, 5)
    assert priced.cost_usd is None
    assert priced.price is None
    assert priced.price_error is not None and "no-such-model-anywhere" in priced.price_error


def test_provider_prefixed_model_is_looked_up_under_that_provider() -> None:
    priced = only_priced([tokens("openai/gpt-4o", input_tokens=10, output_tokens=5)])
    unknown = only_priced([tokens("no-such-provider/gpt-4o", input_tokens=10, output_tokens=5)])

    assert priced.model == "openai/gpt-4o"
    assert priced.price is not None and priced.price.provider == "openai"
    assert priced.cost_usd is not None
    assert unknown.cost_usd is None
    assert unknown.price_error is not None and "no-such-provider" in unknown.price_error


def test_unnamed_or_wholly_unreported_models_are_not_priced() -> None:
    unnamed, unreported = price_models(
        [
            tokens(None, input_tokens=10, output_tokens=5),
            tokens("gpt-4o-mini", calls=2, unreported=2),
        ]
    ).models

    assert (unnamed.cost_usd, unnamed.price_error) == (None, "No event named the model")
    assert (unreported.cost_usd, unreported.price_error) == (
        None,
        "No call reported its token usage",
    )


def test_without_genai_prices_totals_are_kept_but_unpriced(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "genai_prices", None)

    result = price_models([tokens("gpt-4o-mini", input_tokens=10, output_tokens=5)])

    assert result.pricing is None
    (priced,) = result.models
    assert (priced.input_tokens, priced.output_tokens, priced.cost_usd) == (10, 5, None)
    assert priced.price_error == "Install temporal-agent-kit[experiments] to price usage"
