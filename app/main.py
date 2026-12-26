"""FastAPI application entrypoint for ContextForge."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.config import settings
from app.crawler import close_crawler
from app.models import EngineError
from app.routes.api import router as api_router
from app.security import redact_secrets

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("contextforge")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Manage startup and graceful crawler shutdown."""
    logger.info("ContextForge starting on %s:%s", settings.host, settings.port)
    yield
    await close_crawler()
    logger.info("ContextForge shutdown complete")


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    application = FastAPI(
        title="ContextForge",
        description="Agent Context Retrieval Engine (agent-search/1)",
        version="0.1.0",
        lifespan=lifespan,
    )

    @application.exception_handler(EngineError)
    async def _handle_engine_error(_request: Request, exc: EngineError) -> JSONResponse:
        safe_message = redact_secrets(exc.message)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": exc.code,
                    "message": safe_message,
                    "warnings": [w.model_dump() for w in exc.warnings],
                }
            },
        )

    application.include_router(api_router)
    return application


app = create_app()


if __name__ == "__main__":
    uvicorn.run("app.main:app", host=settings.host, port=settings.port, reload=False)
