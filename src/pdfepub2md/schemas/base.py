"""Shared model configuration and the RFC 3339 timestamp type."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    PlainSerializer,
    WithJsonSchema,
)


def _to_utc(value: datetime) -> datetime:
    """Normalise to UTC.

    METADATA_SCHEMA.md §2: "Timestamps are UTC only; local-time ambiguity has no
    place in provenance." Naive datetimes are rejected upstream by ``AwareDatetime``.
    """
    return value.astimezone(UTC)


def _format_rfc3339(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


Rfc3339 = Annotated[
    AwareDatetime,
    AfterValidator(_to_utc),
    PlainSerializer(_format_rfc3339, return_type=str),
    WithJsonSchema({"type": "string", "format": "date-time"}),
]


def utc_now() -> datetime:
    return datetime.now(UTC)


class Contract(BaseModel):
    """Base for every INTERFACES.md payload.

    ``extra="forbid"`` mirrors ``additionalProperties: false``, which the document
    sets at every level. INTERFACES.md preamble: a payload failing validation is a
    ``deterministic`` error attributed to its producer, so forbidding unknown keys
    at the model is the whole enforcement mechanism.
    """

    model_config = ConfigDict(extra="forbid", use_enum_values=False, validate_assignment=True)
