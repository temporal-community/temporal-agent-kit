"""Typed eval suite parameters, field references, and JSON conversion."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, JsonValue


class EvalSuiteParams(BaseModel):
    """Read-only, typed parameters published by an eval suite.

    Reading a field on the class, as in ``AtMost(MyParams.max_words)``, gives a reference that
    the suite fills in with each run's value. Reading it on an instance gives the value.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        config = cls.model_config
        if config.get("extra") != "forbid" or not config.get("frozen") or not config.get("strict"):
            raise TypeError(f"{cls.__name__} must be frozen, strict, and forbid extra suite params")
        # Pydantic removes fields from the class once it is built, so these take their place.
        for name in cls.__pydantic_fields__:
            setattr(cls, name, _FieldRef(name))


class _FieldRef:
    """A params class attribute that reads as a reference to its field.

    A non-data descriptor, so an instance's own value wins. While a subclass is being built it
    reads as absent: pydantic looks up each field's default on the class, and has to find the
    parent's default there, not a reference.
    """

    def __init__(self, name: str) -> None:
        self.name = name

    def __get__(self, instance: object, owner: type[EvalSuiteParams]) -> _ParamRef:
        if self.name not in owner.__dict__.get("__pydantic_fields__", {}):
            raise AttributeError(self.name)
        return _ParamRef(owner, self.name)


@dataclass(frozen=True)
class _ParamRef:
    model: type[EvalSuiteParams]
    name: str

    def __bool__(self) -> bool:
        raise TypeError("Suite parameter references can only be used in a criterion")

    def __str__(self) -> str:
        raise TypeError("Suite parameter references can only be used in a criterion")

    def __format__(self, format_spec: str) -> str:
        raise TypeError("Suite parameter references can only be used in a criterion")


class NoParams(EvalSuiteParams):
    """The parameter model for a suite with no tunable values."""


def _encode_params(params: EvalSuiteParams) -> dict[str, JsonValue]:
    return params.model_dump(mode="json", round_trip=True, by_alias=True, exclude_unset=True)


def _decode_params(
    params_type: type[EvalSuiteParams], data: dict[str, JsonValue] | None
) -> EvalSuiteParams:
    return params_type.model_validate_json(json.dumps(data if data is not None else {}))
