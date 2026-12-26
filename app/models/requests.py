"""Pydantic v2 HTTP request schemas for agent-search/1."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.document import Account


class AccountInput(BaseModel):
    """Optional JSON account credentials; converted to 4-string Account only at crawler boundary."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(default="", max_length=256)
    password: str = Field(default="", max_length=256, repr=False)
    login_url: str = Field(default="", max_length=2048)
    cookie: str = Field(default="", max_length=4096, repr=False)

    def __repr__(self) -> str:
        return f"AccountInput(login_url={self.login_url!r}, has_cookie={bool(self.cookie)})"

    def to_internal(self) -> Account:
        """Convert to the exact 4-string internal Account TypedDict."""
        return {
            "username": self.username,
            "password": self.password,
            "login_url": self.login_url,
            "cookie": self.cookie,
        }


class FreshnessInput(BaseModel):
    """Freshness constraint requiring a positive integer max_age_days."""

    model_config = ConfigDict(extra="forbid")

    max_age_days: int = Field(gt=0)


class SourceInput(BaseModel):
    """Supplied site search URL."""

    model_config = ConfigDict(extra="forbid")

    search_url: str = Field(min_length=1, max_length=2048)


class FindRequest(BaseModel):
    """Request schema for POST /find."""

    model_config = ConfigDict(extra="forbid")

    contract: Literal["agent-search/1"]
    query: str = Field(min_length=1, max_length=1000)
    role: str | None
    freshness: FreshnessInput | None
    source: SourceInput | None = None
    account: AccountInput | None = None

    @field_validator("query")
    @classmethod
    def _clean_query(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("query must not be blank")
        return cleaned


class InspectRequest(BaseModel):
    """Request schema for POST /inspect."""

    model_config = ConfigDict(extra="forbid")

    contract: Literal["agent-search/1"]
    url: str = Field(min_length=1, max_length=2048)
    query: str = Field(max_length=1000)
    account: AccountInput | None = None


class OpenRequest(BaseModel):
    """Request schema for POST /open."""

    model_config = ConfigDict(extra="forbid")

    contract: Literal["agent-search/1"]
    url: str = Field(min_length=1, max_length=2048)
    slice_id: str = Field(min_length=1, max_length=200)
    account: AccountInput | None = None
