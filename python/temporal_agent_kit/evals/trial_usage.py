"""Token usage of an agent turn by model, and its cost.

:func:`model_tokens` totals the model calls in captured events. It is pure and imports nothing
beyond the event models, so an eval suite's workflow runs it on the trajectory it captured.
:func:`price_models` prices those totals with genai-prices, which the ``price_usage`` Activity
runs outside the workflow.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from pydantic import BaseModel
from temporalio import activity

from temporal_agent_kit.agent_protocol import (
    AgentEvent,
    ModelInteractionEnded,
    ModelInteractionStarted,
    TokenUsage,
)

__all__ = [
    "PRICE_USAGE_ACTIVITY",
    "ModelPriceRef",
    "ModelTokens",
    "ModelUsage",
    "TrialUsage",
    "model_tokens",
    "price_models",
    "price_usage",
]

PRICE_USAGE_ACTIVITY = "agentkit.eval.price_usage"

PRICING_EXTRA_MISSING = "Install temporal-agent-kit[experiments] to price usage"


class ModelTokens(BaseModel):
    """Every completed call to one model, its token counts summed."""

    # The model name as the events reported it. ``None`` when no event named one.
    model: str | None
    # Completed model interactions with this model.
    calls: int
    # Includes cached tokens, as ``TokenUsage.input_tokens`` does.
    input_tokens: int
    cached_tokens: int
    # Billed output: see :func:`model_tokens` for when thought tokens are added.
    output_tokens: int
    thought_tokens: int
    # Calls whose usage was missing or lacked input or output counts. They are not counted in
    # the token sums.
    unreported_calls: int


class ModelPriceRef(BaseModel):
    """The genai-prices entry a model's usage was priced with."""

    # The genai-prices provider ID, such as "openai".
    provider: str
    # The genai-prices model ID the reported name matched.
    model: str
    # The matched rates as genai-prices describes them, such as "$0.15/input MTok, ...".
    rates: str


class ModelUsage(ModelTokens):
    """One model's token totals and their cost."""

    # ``None`` when the totals could not be priced.
    cost_usd: float | None
    price: ModelPriceRef | None
    # Why the totals could not be priced, such as an unknown model.
    price_error: str | None


class TrialUsage(BaseModel):
    """A trial's model usage across its agent and every subagent, by model, priced."""

    # Sorted by model name, with unnamed calls last.
    models: list[ModelUsage]
    # The pricing data's source, such as "genai-prices 0.1.13". ``None`` when genai-prices is
    # not installed.
    pricing: str | None


def model_tokens(events: Sequence[AgentEvent]) -> list[ModelTokens]:
    """Total every completed model interaction in ``events`` by model, subagents included.

    Sorted by model name, with unnamed calls last. A call's model is its
    ``ModelInteractionEnded`` event's ``model``, or else the matching
    ``ModelInteractionStarted`` event's.

    Providers count reasoning differently: Gemini reports thought tokens apart from output,
    while OpenAI and Pydantic AI include reasoning in output. A call's billed output is
    ``output_tokens + thought_tokens`` only when it reports both ``thought_tokens`` and
    ``total_tokens``, and ``total_tokens >= input_tokens + output_tokens + thought_tokens``;
    otherwise it is ``output_tokens`` as reported.
    """
    started_models: dict[tuple[str, str], str] = {}
    totals: dict[str | None, ModelTokens] = {}
    for item in events:
        event = item.event
        if isinstance(event, ModelInteractionStarted):
            if event.model is not None:
                started_models[item.agent_id, event.model_interaction_id] = event.model
            continue
        if not isinstance(event, ModelInteractionEnded):
            continue
        model = event.model or started_models.get((item.agent_id, event.model_interaction_id))
        entry = totals.get(model)
        if entry is None:
            entry = totals[model] = ModelTokens(
                model=model,
                calls=0,
                input_tokens=0,
                cached_tokens=0,
                output_tokens=0,
                thought_tokens=0,
                unreported_calls=0,
            )
        entry.calls += 1
        usage = event.usage
        if usage is None or usage.input_tokens is None or usage.output_tokens is None:
            entry.unreported_calls += 1
            continue
        entry.input_tokens += usage.input_tokens
        entry.cached_tokens += usage.cached_tokens or 0
        entry.output_tokens += _billed_output(usage, usage.input_tokens, usage.output_tokens)
        entry.thought_tokens += usage.thought_tokens or 0
    return [totals[model] for model in sorted(totals, key=lambda m: (m is None, m or ""))]


def _billed_output(usage: TokenUsage, input_tokens: int, output_tokens: int) -> int:
    thoughts, total = usage.thought_tokens, usage.total_tokens
    if thoughts and total is not None and total >= input_tokens + output_tokens + thoughts:
        return output_tokens + thoughts
    return output_tokens


def price_models(models: Sequence[ModelTokens]) -> TrialUsage:
    """Price each model's totals with genai-prices, in the order given.

    Each model is priced on its totals, so a provider's per-request tiered prices are
    approximated. A ``provider/model`` name is looked up under that provider. A model that
    cannot be priced keeps its totals, with ``cost_usd`` ``None`` and the reason in
    ``price_error``. Without genai-prices installed, no model is priced.
    """
    try:
        import genai_prices
    except ImportError:
        return TrialUsage(
            models=[_unpriced(tokens, PRICING_EXTRA_MISSING) for tokens in models], pricing=None
        )

    priced: list[ModelUsage] = []
    for tokens in models:
        if tokens.model is None:
            priced.append(_unpriced(tokens, "No event named the model"))
            continue
        if tokens.calls == tokens.unreported_calls:
            priced.append(_unpriced(tokens, "No call reported its token usage"))
            continue
        provider, slash, name = tokens.model.partition("/")
        if not slash:
            provider, name = "", tokens.model
        usage = genai_prices.Usage(
            input_tokens=tokens.input_tokens,
            cache_read_tokens=tokens.cached_tokens,
            output_tokens=tokens.output_tokens,
        )
        try:
            calculation = genai_prices.calc_price(usage, name, provider_id=provider or None)
        except LookupError as exc:
            priced.append(_unpriced(tokens, str(exc)))
            continue
        cost: Decimal = calculation.total_price
        priced.append(
            ModelUsage(
                **tokens.model_dump(),
                cost_usd=float(cost),
                price=ModelPriceRef(
                    provider=calculation.provider.id,
                    model=calculation.model.id,
                    rates=str(calculation.model_price),
                ),
                price_error=None,
            )
        )
    return TrialUsage(models=priced, pricing=f"genai-prices {genai_prices.__version__}")


def _unpriced(tokens: ModelTokens, reason: str) -> ModelUsage:
    return ModelUsage(**tokens.model_dump(), cost_usd=None, price=None, price_error=reason)


@activity.defn(name=PRICE_USAGE_ACTIVITY)
async def price_usage(models: list[ModelTokens]) -> TrialUsage:
    """Price a turn's token totals by model with genai-prices."""
    return price_models(models)
