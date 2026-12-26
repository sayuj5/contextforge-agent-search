"""HTTP API endpoints for ContextForge (agent-search/1)."""

from __future__ import annotations

from fastapi import APIRouter

from app.config import CONTRACT_VERSION
from app.models.requests import FindRequest, InspectRequest, OpenRequest
from app.models.responses import FindResponse, InspectResponse, OpenResponse
from app.services.orchestrator import run_find, run_inspect, run_open

router = APIRouter()


@router.get("/health")
async def health() -> dict[str, str]:
    """Liveness check."""
    return {"status": "ok", "contract": CONTRACT_VERSION}


@router.post("/find", response_model=FindResponse)
async def post_find(payload: FindRequest) -> FindResponse:
    """Discover and rank relevant sources."""
    return await run_find(payload)


@router.post("/inspect", response_model=InspectResponse)
async def post_inspect(payload: InspectRequest) -> InspectResponse:
    """Inspect a document and expose navigable sections."""
    return await run_inspect(payload)


@router.post("/open", response_model=OpenResponse)
async def post_open(payload: OpenRequest) -> OpenResponse:
    """Retrieve the exact content of a previously identified document slice."""
    return await run_open(payload)
