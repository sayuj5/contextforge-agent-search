"""Pydantic v2 HTTP response schemas for agent-search/1."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.document import SliceKind, WarningCode


class WarningOut(BaseModel):
    """Public warning shape: {code, detail}."""

    model_config = ConfigDict(extra="forbid")

    code: WarningCode
    detail: str


class SearchResultItem(BaseModel):
    """Single result in POST /find response."""

    model_config = ConfigDict(extra="forbid")

    url: str
    title: str
    date: str | None = None
    trust: float = Field(ge=0.0, le=1.0)
    why: str = Field(max_length=300)


class FindResponse(BaseModel):
    """Response schema for POST /find: only {results}."""

    model_config = ConfigDict(extra="forbid")

    results: list[SearchResultItem] = Field(default_factory=list)


class OutlineItem(BaseModel):
    """Single outline entry in POST /inspect response."""

    model_config = ConfigDict(extra="forbid")

    slice_id: str
    kind: SliceKind
    title: str
    tokens: int = Field(ge=0)


class InspectResponse(BaseModel):
    """Response schema for POST /inspect: only {outline, warnings}."""

    model_config = ConfigDict(extra="forbid")

    outline: list[OutlineItem] = Field(default_factory=list)
    warnings: list[WarningOut] = Field(default_factory=list)


class OpenResponse(BaseModel):
    """Response schema for POST /open."""

    model_config = ConfigDict(extra="forbid")

    slice_id: str
    kind: SliceKind
    content: str
    date: str | None = None
    warnings: list[WarningOut] = Field(default_factory=list)


class ErrorDetail(BaseModel):
    """Structured error detail."""

    model_config = ConfigDict(extra="forbid")

    code: Literal["unsupported", "blocked", "not_found", "internal"]
    message: str


class ErrorResponse(BaseModel):
    """Public error envelope: {error: {code, message}}."""

    model_config = ConfigDict(extra="forbid")

    error: ErrorDetail
