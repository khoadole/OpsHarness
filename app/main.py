"""Application factory: wiring, startup recovery, error envelopes and logging.

Run with: uvicorn app.main:create_app --factory
"""

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, MutableMapping
from contextlib import asynccontextmanager
from typing import Any

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.agent.harness import Harness
from app.agent.state import AgentState, utcnow
from app.api import approvals, runs
from app.api.runs import ApiError
from app.config import Settings
from app.database import Database
from app.llm.mock import RuleBasedProvider
from app.llm.provider import OpenAIProvider, Provider
from app.tools.implementations import load_fixtures

logger = structlog.get_logger("opsharness.app")

SECRET_PATTERN = re.compile(r"sk-[A-Za-z0-9_\-]{8,}")
SENSITIVE_KEYS = ("api_key", "authorization", "password", "secret", "token_value")


def configure_logging(settings: Settings) -> None:
    """JSON logs on stdout. A final processor redacts known secrets from every event."""
    secrets = [settings.openai_api_key.get_secret_value()] if settings.openai_api_key else []
    secrets = [s for s in secrets if s]

    def redact(_: Any, __: str, event: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
        for key, value in event.items():
            if any(marker in key.lower() for marker in SENSITIVE_KEYS):
                event[key] = "[REDACTED]"
            elif isinstance(value, str):
                for secret in secrets:
                    value = value.replace(secret, "[REDACTED]")
                event[key] = SECRET_PATTERN.sub("[REDACTED]", value)
        return event

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.format_exc_info,
            redact,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelNamesMapping().get(settings.log_level.upper(), logging.INFO)
        ),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=False,
    )


def build_provider(settings: Settings) -> Provider:
    if settings.llm_provider == "openai":
        key = settings.openai_api_key.get_secret_value() if settings.openai_api_key else ""
        if not key:
            raise RuntimeError("OPENAI_API_KEY is required when LLM_PROVIDER=openai")
        return OpenAIProvider.from_api_key(key, settings.openai_model)
    return RuleBasedProvider()


def create_app(settings: Settings | None = None, provider: Provider | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(settings)
        db = Database(settings.database_url)
        db.create_schema()
        interrupted, expired = db.recover(utcnow())
        llm = provider or build_provider(settings)

        async def checkpoint(state: AgentState) -> None:
            await asyncio.to_thread(db.save_state, state)

        app.state.db = db
        app.state.harness = Harness(
            llm, load_fixtures(settings.data_dir), settings, checkpoint=checkpoint
        )
        logger.info(
            "app_started",
            provider=llm.name,
            interrupted_runs=interrupted,
            expired_approvals=expired,
        )
        yield
        db.engine.dispose()

    app = FastAPI(title="OpsHarness", version="0.1.0", lifespan=lifespan)
    app.include_router(runs.router)
    app.include_router(approvals.router)

    @app.middleware("http")
    async def log_requests(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        started = time.monotonic()
        response = await call_next(request)
        logger.info(
            "http_request",
            method=request.method,
            path=request.url.path,
            status=response.status_code,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        return response

    @app.exception_handler(ApiError)
    async def api_error(_: Request, exc: ApiError) -> JSONResponse:
        return error_response(exc.status_code, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{"loc": [str(part) for part in e["loc"]], "msg": e["msg"]} for e in exc.errors()]
        return error_response(422, "VALIDATION_ERROR", "Invalid request.", details)

    @app.exception_handler(Exception)
    async def unexpected_error(_: Request, exc: Exception) -> JSONResponse:
        logger.error("unhandled_error", error=type(exc).__name__)
        return error_response(500, "INTERNAL_ERROR", "Unexpected server error.")

    @app.exception_handler(SQLAlchemyError)
    async def persistence_error(_: Request, exc: SQLAlchemyError) -> JSONResponse:
        logger.error("persistence_error", error=type(exc).__name__)
        return error_response(503, "PERSISTENCE_UNAVAILABLE", "Database is unavailable.")

    return app


def error_response(
    status: int, code: str, message: str, details: list[dict[str, Any]] | None = None
) -> JSONResponse:
    body: dict[str, Any] = {"code": code, "message": message}
    if details:
        body["details"] = details
    return JSONResponse(status_code=status, content={"error": body})
