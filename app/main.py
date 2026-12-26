"""FastAPI application entrypoint for ContextForge."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.config import settings
from app.models.document import EngineError
from app.models.responses import ErrorDetail, ErrorResponse
from app.routes.api import router as api_router
from app.security import redact_secrets
from app.services import crawler_service, orchestrator

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
# HTTPX's default INFO record includes the entire query string.
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("contextforge")

_ERROR_STATUS_MAP: dict[str, int] = {
    "unsupported": 400,
    "blocked": 403,
    "not_found": 404,
    "internal": 500,
}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Manage startup and graceful crawler shutdown."""
    logger.info("ContextForge starting on %s:%s", settings.host, settings.port)
    yield
    await orchestrator.close_pending_reports()
    await crawler_service.close_crawler()
    logger.info("ContextForge shutdown complete")


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    application = FastAPI(
        title="ContextForge",
        description="Agent Context Retrieval Engine (agent-search/1)",
        version="0.1.0",
        lifespan=lifespan,
        redirect_slashes=False,
    )

    @application.exception_handler(EngineError)
    async def _handle_engine_error(_request: Request, exc: EngineError) -> JSONResponse:
        code = exc.code if exc.code in _ERROR_STATUS_MAP else "internal"
        status_code = _ERROR_STATUS_MAP[code]
        safe_message = redact_secrets(exc.message)
        body = ErrorResponse(error=ErrorDetail(code=code, message=safe_message))  # type: ignore[arg-type]
        return JSONResponse(status_code=status_code, content=body.model_dump())

    @application.exception_handler(RequestValidationError)
    async def _handle_validation_error(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        body = ErrorResponse(
            error=ErrorDetail(code="unsupported", message="Invalid request payload.")
        )
        return JSONResponse(status_code=422, content=body.model_dump())

    application.include_router(api_router)
    return application


app = create_app()


if __name__ == "__main__":
    uvicorn.run("app.main:app", host=settings.host, port=settings.port, reload=False)
