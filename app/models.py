"""Shared typed structures, request/response schemas, and error types for ContextForge."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SliceKind = Literal["section", "table", "chart"]
WarningSeverity = Literal["info", "warning", "error"]


class Account(BaseModel):
    """Authenticated session context for isolated crawling and caching."""

    model_config = ConfigDict(extra="forbid")

    account_id: str = Field(default="anonymous", min_length=1, max_length=128)
    headers: dict[str, str] = Field(default_factory=dict)
    cookies: dict[str, str] = Field(default_factory=dict)
    bearer_token: str | None = Field(default=None, repr=False)
    label: str | None = None

    def __repr__(self) -> str:
        return f"Account(account_id={self.account_id!r}, label={self.label!r})"

    def __str__(self) -> str:
        return self.__repr__()


class WarningItem(BaseModel):
    """Structured non-fatal warning surfaced to calling agents."""

    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    severity: WarningSeverity = "warning"
    details: dict[str, Any] | None = None


class Candidate(BaseModel):
    """Discovered search candidate prior to ranking."""

    model_config = ConfigDict(extra="forbid")

    url: str
    title: str
    snippet: str = ""
    date: str | None = None
    source_type: str = "web"
    raw_score: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)


class Page(BaseModel):
    """Fetched web page produced by Member A's crawler."""

    model_config = ConfigDict(extra="forbid")

    url: str
    final_url: str
    status_code: int
    title: str = ""
    html: str = ""
    text: str = ""
    content_type: str = "text/html"
    date: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    warnings: list[WarningItem] = Field(default_factory=list)
    partial: bool = False
    requires_auth: bool = False
    account_id: str = "anonymous"


class SearchResult(BaseModel):
    """Ranked search result returned by POST /find."""

    model_config = ConfigDict(extra="forbid")

    url: str
    title: str
    date: str | None = None
    trust: float = Field(ge=0.0, le=1.0)
    why: str


class Evidence(BaseModel):
    """Extracted document slice produced by Member C's inspector."""

    model_config = ConfigDict(extra="forbid")

    slice_id: str
    kind: SliceKind
    title: str
    content: str
    tokens: int = Field(ge=0)
    date: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class Document(BaseModel):
    """Structured document representation built from a fetched Page."""

    model_config = ConfigDict(extra="forbid")

    url: str
    final_url: str
    title: str = ""
    date: str | None = None
    account_id: str = "anonymous"
    slices: list[Evidence] = Field(default_factory=list)
    warnings: list[WarningItem] = Field(default_factory=list)
    content_hash: str = ""


class EngineError(Exception):
    """Structured domain error mapped to predictable HTTP JSON responses."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        status_code: int = 400,
        warnings: list[WarningItem] | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.warnings = warnings or []
        self.details = details


# ---------------------------------------------------------------------------
# HTTP API Request & Response Schemas (agent-search/1)
# ---------------------------------------------------------------------------


class FreshnessConstraint(BaseModel):
    """Freshness filter requiring max_age_days as a positive integer."""

    model_config = ConfigDict(extra="forbid")

    max_age_days: int = Field(gt=0)


class SourceConstraint(BaseModel):
    """Optional supplied site search URL."""

    model_config = ConfigDict(extra="forbid")

    search_url: str = Field(min_length=1)


class FindRequest(BaseModel):
    """Request body for POST /find."""

    model_config = ConfigDict(extra="forbid")

    contract: Literal["agent-search/1"]
    query: str = Field(min_length=1, max_length=1000)
    role: str | None = Field(default=None, max_length=200)
    freshness: FreshnessConstraint | None = None
    source: SourceConstraint | None = None

    @field_validator("query")
    @classmethod
    def _strip_non_empty_query(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("query must not be blank")
        return cleaned


class FindResponse(BaseModel):
    """Response body for POST /find."""

    model_config = ConfigDict(extra="forbid")

    results: list[SearchResult] = Field(default_factory=list)
    warnings: list[WarningItem] = Field(default_factory=list)


class InspectRequest(BaseModel):
    """Request body for POST /inspect."""

    model_config = ConfigDict(extra="forbid")

    contract: Literal["agent-search/1"]
    url: str = Field(min_length=1, max_length=2048)
    query: str | None = Field(default="", max_length=1000)


class OutlineEntry(BaseModel):
    """Single navigable section/table/chart in a document outline."""

    model_config = ConfigDict(extra="forbid")

    slice_id: str
    kind: SliceKind
    title: str
    tokens: int = Field(ge=0)


class InspectResponse(BaseModel):
    """Response body for POST /inspect."""

    model_config = ConfigDict(extra="forbid")

    outline: list[OutlineEntry] = Field(default_factory=list)
    warnings: list[WarningItem] = Field(default_factory=list)


class OpenRequest(BaseModel):
    """Request body for POST /open."""

    model_config = ConfigDict(extra="forbid")

    contract: Literal["agent-search/1"]
    url: str = Field(min_length=1, max_length=2048)
    slice_id: str = Field(min_length=1, max_length=256)


class OpenResponse(BaseModel):
    """Response body for POST /open."""

    model_config = ConfigDict(extra="forbid")

    slice_id: str
    kind: SliceKind
    content: str
    date: str | None = None
    warnings: list[WarningItem] = Field(default_factory=list)
