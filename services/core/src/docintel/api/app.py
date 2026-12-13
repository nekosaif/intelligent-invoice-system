import logging
import urllib.request
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, create_engine, text
from starlette.exceptions import HTTPException
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from docintel import metrics
from docintel.api import auth, config, erasure, files, invoices, reconcile, search, stats
from docintel.auth.deps import AuthGate
from docintel.auth.passwords import dummy_hash
from docintel.auth.sessions import hmac_key
from docintel.config import Settings, get_settings
from docintel.db.session import get_sessionmaker
from docintel.logging import configure_logging

log = logging.getLogger(__name__)
_TIMEOUT_S = 3


def _check_db(engine: Engine) -> str:
    """Reachable and migrated: before `make migrate` there is no alembic_version table."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1 FROM alembic_version"))
    except Exception as e:
        log.warning("readyz: db unreachable", extra={"error": type(e).__name__})
        return "error"
    return "ok"


def _check_blob(endpoint: str) -> str:
    # SeaweedFS S3 serves an unauthenticated /healthz.
    try:
        with urllib.request.urlopen(f"{endpoint}/healthz", timeout=_TIMEOUT_S) as r:  # noqa: S310 (URL from settings)
            ok = r.status == 200
    except OSError as e:
        log.warning("readyz: blob unreachable", extra={"error": type(e).__name__})
        return "error"
    return "ok" if ok else "error"


def _http_error(_: Request, exc: HTTPException) -> JSONResponse:
    """Errors are `{code, detail?}`. Raise HTTPException(status, "code") or
    HTTPException(status, {"code": ..., "detail": ...}); Starlette's own 404/405 become
    "not_found"/"method_not_allowed"."""
    body = exc.detail if isinstance(exc.detail, dict) else {"code": exc.detail}
    if isinstance(exc.detail, str) and " " in exc.detail:
        body = {"code": exc.detail.lower().replace(" ", "_")}
    return JSONResponse(body, exc.status_code, headers=exc.headers)


def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    # Field locations only: the default body echoes the submitted input (passwords included).
    where = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})
    return JSONResponse({"code": "invalid_request", "detail": ", ".join(where)}, 422)


def _internal_error(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse({"code": "internal_error"}, 500)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    if settings.GROUNDING_MODE == "off" and not settings.EVAL_MODE:  # contracts §5
        raise RuntimeError("GROUNDING_MODE=off is an evaluation ablation; set EVAL_MODE=true")
    configure_logging()
    engine = create_engine(
        settings.DATABASE_URL, pool_pre_ping=True, connect_args={"connect_timeout": _TIMEOUT_S}
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        dummy_hash()  # computed now, so the first unknown-email login is not faster than later ones
        if settings.SESSION_SECRET_FILE.exists():
            hmac_key(settings.SESSION_SECRET_FILE)  # a short secret stops startup, not a login
        yield
        engine.dispose()
        await get_sessionmaker().kw["bind"].dispose()

    router = APIRouter(prefix="/api/v1")

    @router.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/readyz")
    def readyz(response: Response) -> dict[str, str]:
        result = {"db": _check_db(engine), "blob": _check_blob(settings.S3_ENDPOINT)}
        if "error" in result.values():
            response.status_code = 503
        return result

    router.include_router(auth.router)
    router.include_router(files.router)
    router.include_router(invoices.router)
    router.include_router(search.router)
    router.include_router(stats.router)
    router.include_router(erasure.router)
    router.include_router(reconcile.router)
    router.include_router(config.router)
    # Only the OpenAPI document is served, no interactive docs.
    app = FastAPI(
        title="docintel",
        lifespan=lifespan,
        openapi_url="/api/v1/openapi.json",
        docs_url=None,
        redoc_url=None,
    )
    app.state.settings = settings
    app.include_router(router)
    app.include_router(metrics.router)  # root /metrics, internal only (ruling R4)
    app.exception_handler(HTTPException)(_http_error)
    app.exception_handler(RequestValidationError)(_validation_error)
    app.exception_handler(Exception)(_internal_error)
    # Deny by default: every path needs a caller except auth.deps.OPEN_PATHS.
    app.add_middleware(AuthGate)
    # Outermost (added last), so AuthGate sees the real client: request.client comes from
    # X-Forwarded-For only when the peer is Caddy. Uvicorn does the same in compose; repeating
    # it here keeps the app correct without those flags.
    app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=settings.FORWARDED_ALLOW_IPS)
    return app
