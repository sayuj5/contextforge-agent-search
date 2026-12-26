"""HTTP API endpoints for ContextForge (agent-search/1)."""

from __future__ import annotations

from fastapi import APIRouter, Header

from app.config import CONTRACT_VERSION
from app.models import (
    Account,
    FindRequest,
    FindResponse,
    InspectRequest,
    InspectResponse,
    OpenRequest,
    OpenResponse,
)
from app.services.orchestrator import run_find, run_inspect, run_open

router = APIRouter()


def _account_from_headers(
    x_account_id: str | None = Header(default=None, alias="X-Account-ID"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> Account:
    account_id = (x_account_id or "anonymous").strip() or "anonymous"
    bearer = None
    if authorization and authorization.lower().startswith("bearer "):
        bearer = authorization[7:].strip() or None
    return Account(account_id=account_id, bearer_token=bearer)


@router.get("/health")
async def health() -> dict[str, str]:
    """Liveness check."""
    return {"status": "ok", "contract": CONTRACT_VERSION}


@router.post("/find", response_model=FindResponse)
async def post_find(
    payload: FindRequest,
    x_account_id: str | None = Header(default=None, alias="X-Account-ID"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> FindResponse:
    """Discover and rank relevant sources."""
    account = _account_from_headers(x_account_id, authorization)
    return await run_find(payload, account=account)


@router.post("/inspect", response_model=InspectResponse)
async def post_inspect(
    payload: InspectRequest,
    x_account_id: str | None = Header(default=None, alias="X-Account-ID"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> InspectResponse:
    """Inspect a document and expose navigable sections."""
    account = _account_from_headers(x_account_id, authorization)
    return await run_inspect(payload, account=account)


@router.post("/open", response_model=OpenResponse)
async def post_open(
    payload: OpenRequest,
    x_account_id: str | None = Header(default=None, alias="X-Account-ID"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> OpenResponse:
    """Retrieve the exact content of a previously identified document slice."""
    account = _account_from_headers(x_account_id, authorization)
    return await run_open(payload, account=account)
