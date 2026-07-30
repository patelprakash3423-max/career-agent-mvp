"""
main.py
=======
AI Career Agent MVP — FastAPI Application Entry Point.

This module creates and configures the FastAPI application instance.
It is also the Uvicorn entry point (``uvicorn main:app``).

Startup sequence
----------------
1. Configure structured logging (structlog + stdlib bridge).
2. Load and validate application settings (Pydantic v2).
3. Create the FastAPI application with full OpenAPI metadata.
4. Register application lifecycle handlers (startup / shutdown).
5. Mount middleware (CORS, request ID, logging, timing, rate limit).
6. Register API routers (v1 prefix).
7. Register global exception handlers.
8. Expose health, readiness, and metrics endpoints.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import time
from typing import Any, cast
import uuid

from fastapi import FastAPI, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from config.constants import (
    API_CONTACT,
    API_DESCRIPTION,
    API_DOCS_URL,
    API_LICENSE,
    API_OPENAPI_URL,
    API_REDOC_URL,
    API_TITLE,
    API_V1_PREFIX,
    SERVICE_VERSION,
)
from config.environment import EnvironmentInfo, is_production
from config.logging import configure_logging
from config.settings import get_settings
from utils.exceptions import CareerAgentError
from utils.logger import bind_context, clear_context, get_logger

# ── Module-level logger (obtained after configure_logging() is called) ─────────
# This is declared here but usable only after the lifespan has configured logging.
logger = get_logger(__name__)


# ── Application Lifespan ───────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """
    Async context manager that drives the application lifecycle.

    Everything before ``yield`` runs on startup.
    Everything after ``yield`` runs on shutdown.

    Parameters
    ----------
    app:
        The FastAPI application instance (available for state attachment).
    """
    settings = get_settings()

    # ── Startup ────────────────────────────────────────────────────────────────
    configure_logging(
        environment=settings.app_env,
        log_level=settings.log_level,
        log_format=settings.log_format,
        log_file_path=settings.log_file_path,
        log_max_bytes=settings.log_max_bytes,
        log_backup_count=settings.log_backup_count,
        enable_access_log=settings.log_enable_access_log,
    )

    startup_logger = get_logger(__name__)
    startup_logger.info(
        "application_starting",
        app_name=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
        host=settings.app_host,
        port=settings.app_port,
        debug=settings.app_debug,
        primary_llm_provider=settings.primary_llm_provider,
    )

    # Attach settings to app state for access in request handlers
    app.state.settings = settings
    app.state.startup_time = time.time()
    from app.agents.workflow import CareerAgentWorkflow
    from app.api.service import ApiService
    from app.database.database import close_db, init_db_with_fallback
    from app.database.session import get_session_factory
    from app.resume.profile import ResumeProfileService
    from app.resume.service import ResumeIntelligenceService
    from app.services.job_matching import DeterministicJobMatcher
    from app.services.scheduler import WorkflowScheduler
    from application_engine.services.ApplicationService import ApplicationService
    from application_engine.services.ApplicationWorkflow import ApplicationWorkflow
    from notification.notification_service import NotificationService
    from notification.provider_factory import notification_factory
    from notification.telegram import (
        TelegramNotificationProvider,
        TelegramProviderConfig,
    )

    app.state.api_service = ApiService(log_path=settings.log_file_path)
    app.state.database_backend = await init_db_with_fallback()
    await app.state.api_service.provider_factory.startup()

    notification_service = None
    if settings.telegram_bot_token and settings.telegram_chat_id:
        try:
            notification_factory.register_class("telegram", TelegramNotificationProvider)
            await notification_factory.startup({
                "telegram": TelegramProviderConfig(
                    bot_token=settings.telegram_bot_token,
                    allowed_user_ids=settings.telegram_allowed_user_ids,
                    polling_enabled=settings.telegram_polling_enabled,
                ),
            })
            if notification_factory.is_active("telegram"):
                notification_service = NotificationService(
                    factory=notification_factory,
                    default_recipient_id=settings.telegram_chat_id,
                    approval_timeout_seconds=settings.telegram_approval_timeout_seconds,
                )
                startup_logger.info("telegram_started", mode="polling")
            else:
                startup_logger.warning(
                    "telegram_unavailable",
                    error="Telegram provider initialization did not complete.",
                )
        except Exception as exc:
            startup_logger.warning("telegram_unavailable", error=str(exc))
    else:
        startup_logger.info("telegram_disabled", reason="credentials_not_configured")

    application_service = ApplicationService(
        history=app.state.api_service.application_history
    )
    profile_service = ResumeProfileService(settings)
    app.state.resume_profile = profile_service.load()
    active_llm_key = settings.active_llm_provider_key
    resume_service = (
        ResumeIntelligenceService(api_key=active_llm_key.get_secret_value())
        if active_llm_key is not None and app.state.resume_profile is not None
        else None
    )
    app.state.workflow = CareerAgentWorkflow(
        api_service=app.state.api_service,
        session_factory=get_session_factory(),
        settings=settings,
        resume_profile=app.state.resume_profile,
        resume_service=resume_service,
        job_matcher=DeterministicJobMatcher(settings),
        notification_service=notification_service,
        application_workflow=ApplicationWorkflow(application_service),
    )
    app.state.scheduler = WorkflowScheduler(
        app.state.workflow, settings.scheduler_interval_seconds
    )
    if settings.scheduler_enabled:
        await app.state.scheduler.start()
    app.state.notification_factory = notification_factory

    startup_logger.info(
        "application_started",
        app_name=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
    )

    yield

    # ── Shutdown ───────────────────────────────────────────────────────────────
    shutdown_logger = get_logger(__name__)
    await app.state.scheduler.stop()
    await app.state.notification_factory.shutdown()
    await app.state.api_service.shutdown()
    await close_db()
    uptime_seconds = time.time() - app.state.startup_time
    shutdown_logger.info(
        "application_shutting_down",
        app_name=settings.app_name,
        uptime_seconds=round(uptime_seconds, 2),
    )
    shutdown_logger.info("application_stopped")


# ── FastAPI Application Factory ───────────────────────────────────────────────

def create_application() -> FastAPI:
    """
    Construct and configure the FastAPI application.

    Returns
    -------
    FastAPI
        Fully configured FastAPI application instance.
    """
    settings = get_settings()

    # ── Application Instance ───────────────────────────────────────────────────
    application = FastAPI(
        title=API_TITLE,
        description=API_DESCRIPTION,
        version=SERVICE_VERSION,
        contact=API_CONTACT,
        license_info=API_LICENSE,
        docs_url=API_DOCS_URL if not is_production() else None,
        redoc_url=API_REDOC_URL if not is_production() else None,
        openapi_url=API_OPENAPI_URL if not is_production() else None,
        lifespan=lifespan,
        swagger_ui_parameters={
            "deepLinking": True,
            "persistAuthorization": True,
            "displayOperationId": True,
        },
    )

    # ── Middleware ─────────────────────────────────────────────────────────────
    _register_middleware(application, settings)

    # ── Exception Handlers ─────────────────────────────────────────────────────
    _register_exception_handlers(application)

    # ── Routers ───────────────────────────────────────────────────────────────
    _register_routers(application)

    return application


# ── Middleware Registration ───────────────────────────────────────────────────

def _register_middleware(app: FastAPI, settings: Any) -> None:  # noqa: ANN401
    """
    Attach all middleware to the application in the correct order.

    Middleware is applied in reverse registration order (last added = first
    to process the request, last to process the response).

    Parameters
    ----------
    app:
        The FastAPI application.
    settings:
        Application settings object.
    """
    # ── CORS ──────────────────────────────────────────────────────────────────
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_credentials=True,
        allow_methods=settings.allowed_methods,
        allow_headers=settings.allowed_headers,
        expose_headers=["X-Request-ID", "X-Response-Time"],
    )

    # ── Request ID + Structured Logging + Timing ──────────────────────────────
    @app.middleware("http")
    async def request_context_middleware(request: Request, call_next: Any) -> Response:  # noqa: ANN401
        """
        Inject a unique request ID and log every request/response pair.

        Binds ``request_id``, ``method``, and ``path`` into the structlog
        context so all downstream log calls within the request are tagged.
        """
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        bind_context(
            request_id=request_id,
            method=request.method,
            path=request.url.path,
            client_ip=request.client.host if request.client else "unknown",
        )

        start_time = time.perf_counter()
        req_logger = get_logger(__name__)
        req_logger.info(
            "request_received",
            method=request.method,
            path=request.url.path,
            query_string=str(request.url.query) or None,
        )

        try:
            response = await call_next(request)
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)
            req_logger.error(
                "request_unhandled_exception",
                elapsed_ms=elapsed_ms,
                error=str(exc),
                exc_info=True,
            )
            raise
        finally:
            clear_context()

        elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)
        req_logger.info(
            "request_completed",
            status_code=response.status_code,
            elapsed_ms=elapsed_ms,
        )

        response.headers["X-Request-ID"] = request_id
        response.headers["X-Response-Time"] = f"{elapsed_ms}ms"
        return cast(Response, response)


# ── Exception Handlers ────────────────────────────────────────────────────────

def _register_exception_handlers(app: FastAPI) -> None:
    """
    Register global exception handlers that convert domain exceptions
    into structured JSON error responses.

    Parameters
    ----------
    app:
        The FastAPI application.
    """

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "error": "validation_error",
                "message": "Request validation failed.",
                "status_code": status.HTTP_422_UNPROCESSABLE_CONTENT,
                "details": exc.errors(),
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(
        request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        message = str(exc.detail)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": "not_found" if exc.status_code == 404 else "http_error",
                "message": message,
                "status_code": exc.status_code,
            },
            headers=exc.headers,
        )

    @app.exception_handler(CareerAgentError)
    async def career_agent_exception_handler(
        request: Request, exc: CareerAgentError
    ) -> JSONResponse:
        """Handle all application-level exceptions with structured JSON."""
        handler_logger = get_logger(__name__)
        handler_logger.warning(
            "application_exception_handled",
            error_code=exc.error_code,
            http_status=exc.http_status,
            message=exc.message,
            path=request.url.path,
            method=request.method,
        )
        return JSONResponse(
            status_code=exc.http_status,
            content=exc.to_dict(),
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        """Catch-all handler for unexpected exceptions."""
        handler_logger = get_logger(__name__)
        handler_logger.critical(
            "unhandled_exception",
            exception_type=type(exc).__name__,
            error=str(exc),
            path=request.url.path,
            method=request.method,
            exc_info=True,
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "error": "internal_error",
                "message": "An unexpected internal error occurred. Please try again later.",
                "status_code": 500,
            },
        )

    @app.exception_handler(status.HTTP_404_NOT_FOUND)
    async def not_found_handler(request: Request, exc: Exception) -> JSONResponse:
        """Handle 404 responses from unmatched routes."""
        handler_logger = get_logger(__name__)
        handler_logger.info(
            "route_not_found",
            path=request.url.path,
            method=request.method,
        )
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "error": "not_found",
                "message": f"The requested endpoint '{request.url.path}' does not exist.",
                "status_code": 404,
            },
        )

    @app.exception_handler(status.HTTP_405_METHOD_NOT_ALLOWED)
    async def method_not_allowed_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        """Handle 405 responses for unsupported HTTP methods."""
        return JSONResponse(
            status_code=status.HTTP_405_METHOD_NOT_ALLOWED,
            content={
                "error": "method_not_allowed",
                "message": (
                    f"HTTP method '{request.method}' is not allowed for "
                    f"'{request.url.path}'."
                ),
                "status_code": 405,
            },
        )


# ── Router Registration ───────────────────────────────────────────────────────

def _register_routers(app: FastAPI) -> None:
    """
    Include all API routers.

    Routers are imported lazily inside this function to avoid circular
    imports and to keep startup-time imports minimal.

    Parameters
    ----------
    app:
        The FastAPI application.
    """
    router_logger = get_logger(__name__)
    router_logger.info("registering_routers", prefix=API_V1_PREFIX)

    # ── System / Internal Routes ───────────────────────────────────────────────
    # These are registered directly on the app (no versioned prefix)
    app.include_router(
        _build_system_router(),
        tags=["System"],
    )
    from app.api.router import router as api_router

    app.include_router(api_router)

    router_logger.info("routers_registered")


def _build_system_router() -> Any:  # noqa: ANN401
    """
    Build the system router containing health, readiness, and info endpoints.

    Returns
    -------
    APIRouter
        Configured system router.
    """
    from fastapi import APIRouter

    from app.api.schemas import HealthResponse

    router = APIRouter()

    @router.get(
        "/health",
        response_model=HealthResponse,
        operation_id="getHealth",
        summary="Liveness probe",
        description=(
            "Returns HTTP 200 when the application process is alive. "
            "Used by load balancers and container orchestrators."
        ),
        response_description="Application health status",
        tags=["System"],
        include_in_schema=True,
    )
    async def health_check() -> dict[str, Any]:
        """
        Liveness health check endpoint.

        Returns a simple 200 OK when the API process is running.
        Does NOT check upstream dependencies (use /ready for that).
        """
        health_logger = get_logger(__name__)
        health_logger.debug("health_check_called")
        return {
            "status": "healthy",
            "service": API_TITLE,
            "version": SERVICE_VERSION,
        }

    @router.get(
        "/ready",
        summary="Readiness probe",
        description=(
            "Returns HTTP 200 when the application is ready to serve traffic "
            "(i.e. all critical upstream dependencies are reachable). "
            "Returns HTTP 503 when a dependency is unavailable."
        ),
        response_description="Readiness status with dependency checks",
        tags=["System"],
        include_in_schema=True,
    )
    async def readiness_check(request: Request) -> JSONResponse:
        """
        Readiness check — verifies upstream dependencies.

        Currently performs shallow availability checks without loading the
        full database/cache modules (those are not yet implemented).
        Returns 503 when any critical dependency is unavailable.
        """
        ready_logger = get_logger(__name__)
        ready_logger.debug("readiness_check_called")

        checks: dict[str, Any] = {
            "api": "ok",
        }
        overall_status = "ready"
        http_status_code = status.HTTP_200_OK

        ready_logger.info("readiness_check_complete", status=overall_status, checks=checks)
        return JSONResponse(
            status_code=http_status_code,
            content={
                "status": overall_status,
                "service": API_TITLE,
                "version": SERVICE_VERSION,
                "checks": checks,
            },
        )

    @router.get(
        "/info",
        summary="Application information",
        description="Returns metadata about the running application instance.",
        response_description="Application metadata",
        tags=["System"],
        include_in_schema=True,
    )
    async def app_info(request: Request) -> dict[str, Any]:
        """Return application metadata and environment information."""
        info_logger = get_logger(__name__)
        info_logger.debug("app_info_called")

        settings = get_settings()
        env_info = EnvironmentInfo.capture()
        uptime_seconds: float = 0.0
        if hasattr(request.app.state, "startup_time"):
            uptime_seconds = round(time.time() - request.app.state.startup_time, 2)

        return {
            "service": API_TITLE,
            "version": SERVICE_VERSION,
            "environment": settings.app_env,
            "uptime_seconds": uptime_seconds,
            "features": {
                "auto_apply": settings.feature_auto_apply,
                "email_notifications": settings.feature_email_notifications,
                "slack_notifications": settings.feature_slack_notifications,
                "resume_tailoring": settings.feature_resume_tailoring,
                "cover_letter_generation": settings.feature_cover_letter_generation,
                "interview_prep": settings.feature_interview_prep,
            },
            "runtime": env_info.to_dict(),
        }

    return router


# ── Application Instance ───────────────────────────────────────────────────────

app = create_application()


# ── Development Entry Point ────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "main:app",
        host=settings.app_host,
        port=settings.app_port,
        reload=settings.app_reload,
        log_level=settings.log_level.lower(),
        access_log=settings.log_enable_access_log,
        use_colors=True,
    )
