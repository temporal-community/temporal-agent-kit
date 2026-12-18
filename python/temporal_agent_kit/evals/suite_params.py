"""Typed eval suite parameters, field references, and JSON conversion."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, JsonValue
from pydantic._internal._model_construction import ModelMetaclass


class _ParamsMeta(ModelMetaclass):
    def __getattr__(cls, name: str) -> Any:
        # Pydantic looks up inherited defaults before it installs the subclass's own fields.
        if name in cls.__dict__.get("__pydantic_fields__", {}):
            return _ParamRef(cls, name)
        return super().__getattr__(name)


class EvalSuiteParams(BaseModel, metaclass=_ParamsMeta):
    """Read-only, typed parameters published by an eval suite."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        if cls.model_config.get("extra") != "forbid" or not cls.model_config.get("frozen"):
            raise TypeError(f"{cls.__name__} must be frozen and forbid extra suite params")


@dataclass(frozen=True)
class _ParamRef:
    model: type[EvalSuiteParams]
    name: str

    def __bool__(self) -> bool:
        raise TypeError("Suite parameter references can only be used in a criterion")


class NoParams(EvalSuiteParams):
    """The parameter model for a suite with no tunable values."""


def _encode_params(params: EvalSuiteParams) -> dict[str, JsonValue]:
    return params.model_dump(mode="json", round_trip=True, by_alias=True, exclude_unset=True)


def _decode_params(
    params_type: type[EvalSuiteParams], data: dict[str, JsonValue] | None
) -> EvalSuiteParams:
    return params_type.model_validate_json(json.dumps(data if data is not None else {}))
