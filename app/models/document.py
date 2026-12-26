"""Shared internal TypedDict models and EngineError for ContextForge."""

from __future__ import annotations

from typing import Literal, NotRequired, TypedDict

WarningCode = Literal["login_required", "not_found", "outdated", "injection", "partial", "other"]
SliceKind = Literal["section", "table", "chart"]


class Account(TypedDict):
    """4-string internal account dictionary consumed by crawler_service."""

    username: str
    password: str
    login_url: str
    cookie: str


class WarningItem(TypedDict):
    """Structured warning item shared across services."""

    code: WarningCode
    detail: str


class Candidate(TypedDict):
    """Discovered search candidate returned by discovery services."""

    url: str
    title: str
    snippet: str
    date: str | None


class Page(TypedDict):
    """Crawled web page returned by crawler_service.fetch_page."""

    url: str
    final_url: str
    html: str
    text: str
    date: str | None
    rendered: bool
    warnings: list[WarningItem]


class SearchResult(TypedDict):
    """Ranked search result returned by ranking service."""

    url: str
    title: str
    date: str | None
    trust: float
    why: str


class Evidence(TypedDict):
    """Extracted document slice produced by inspection_service."""

    slice_id: str
    kind: SliceKind
    title: str
    tokens: int
    content: str
    date: str | None
    warnings: list[WarningItem]


class Document(TypedDict):
    """Structured document representation built from a Page."""

    url: str
    slices: list[Evidence]
    warnings: list[WarningItem]
    final_url: NotRequired[str]
    title: NotRequired[str]
    date: NotRequired[str | None]


class EngineError(Exception):
    """Shared domain exception with exactly (code, message)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
