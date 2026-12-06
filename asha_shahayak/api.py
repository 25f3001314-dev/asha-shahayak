import asyncio
import logging
import json
import secrets
from pathlib import Path
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from typing import Annotated, Any

from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from demo_test_bot.main import router as demo_router

from .auth.routes import router as auth_router
from .auth.service import AuthService
from .auth.tokens import auth_is_configured
from .config import Settings, get_settings
from .demo_login import log_demo_login_status
from .connectors.routes import router as payments_router
from .government_integration.routes import router as integration_router
from .claims_service.routes import router as claims_router
from .government_integration.dashboard_routes import router as payment_dashboard_router
from .government_integration.console_routes import page_router as console_page_router, router as console_router
from .complaints import ComplaintStore
from .data_handler import CsvDataHandler
from .dashboard import router as dashboard_router
from .officer_flow import router as officer_flow_router
from .db.engine import dispose_engines, ensure_schema, session_scope
from .middleware import RequestContextMiddleware
from .reconciliation import reconcile_saved_text
from .retention import retention_loop
from .storage import IntakeStore
from .whatsapp import router as whatsapp_router

logger = logging.getLogger(__name__)


class IntakeRequest(BaseModel):
    source: str = Field(pattern=r"^(whatsapp|ivr|sms)$")
    external_message_id: str = Field(min_length=1, max_length=255)
    payload: dict[str, Any]


class IntakeResponse(BaseModel):
    receipt_id: str
    received_at: datetime
    duplicate: bool
    status: str = "queued"


class ReconcileRequest(BaseModel):
    external_message_id: str = Field(min_length=1, max_length=255)
    text: str = Field(min_length=1)
    # The caller (which holds the API key) vouches for which worker this is. Without it
    # no block payment record is looked up, so one worker's record can't reach another.
    asha_id: str | None = Field(default=None, min_length=1, max_length=64)


class ComplaintDecision(BaseModel):
    confirm: bool


def get_store(settings: Annotated[Settings, Depends(get_settings)]) -> IntakeStore:
    return IntakeStore(settings.database_path, settings.receipt_prefix)


def get_settings_value(settings: Annotated[Settings, Depends(get_settings)]) -> Settings:
    return settings


def require_api_key(
    settings: Annotated[Settings, Depends(get_settings)],
    x_api_key: Annotated[str | None, Header(alias="x-api-key")] = None,
) -> None:
    if (
        not settings.api_key
        or not x_api_key
        or not secrets.compare_digest(
            x_api_key.encode("utf-8"), settings.api_key.encode("utf-8")
        )
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="api key required")


def _prepare_platform(settings: Settings) -> None:
    """Migrate the platform database and create the first admin if configured."""
    ensure_schema(settings)
    username = settings.bootstrap_admin_username.strip()
    password = settings.bootstrap_admin_password.get_secret_value()
    if not (username and password):
        return
    if not auth_is_configured(settings):
        logger.warning("bootstrap admin skipped: ASHA_AUTH_SECRET_KEY is not set")
        return
    try:
        with session_scope(settings) as db:
            created = AuthService(db, settings).bootstrap_admin(username, password)
    except ValueError as error:  # e.g. password too short; never log the password itself
        logger.error("bootstrap admin not created: %s", error)
        return
    logger.info("bootstrap admin %s", "created" if created else "skipped: users already exist")


@asynccontextmanager
async def lifespan(_: FastAPI):
    get_settings.cache_clear()
    settings = get_settings()
    if Path(settings.registry_csv_path).exists() and Path(settings.status_csv_path).exists():
        handler = CsvDataHandler(settings.registry_csv_path, settings.status_csv_path)
        handler.load()
        app.state.csv_data = handler
    await run_in_threadpool(_prepare_platform, settings)
    await run_in_threadpool(log_demo_login_status, settings)
    retention_task = None
    if settings.retention_interval_hours > 0:
        retention_task = asyncio.create_task(retention_loop(settings))
    try:
        yield
    finally:
        if retention_task is not None:
            retention_task.cancel()
            with suppress(asyncio.CancelledError):
                await retention_task
        dispose_engines()


app = FastAPI(
    title="ASHA Shahayak",
    description="Durable, confirmation-first payment claim intake.",
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
app.add_middleware(RequestContextMiddleware)
app.include_router(auth_router)
app.include_router(payments_router)
app.include_router(integration_router)
app.include_router(payment_dashboard_router)
app.include_router(claims_router)
app.include_router(console_router)
app.include_router(console_page_router)
app.include_router(dashboard_router)
app.include_router(officer_flow_router)


@app.exception_handler(StarletteHTTPException)
async def _expired_form_session(request, exc):
    """A browser form posted from the officer pages after its session ended (for example the
    server restarted) goes back to the sign-in page instead of showing raw JSON."""
    from fastapi.exception_handlers import http_exception_handler
    from fastapi.responses import RedirectResponse

    form = request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded")
    if (
        exc.status_code == 401 and form and request.method == "POST"
        and request.url.path.startswith(("/dashboard/ashas", "/dashboard/approvals/", "/dashboard/funding/")) and "authorization" not in request.headers
    ):
        return RedirectResponse("/dashboard/login", status_code=303)
    return await http_exception_handler(request, exc)
app.include_router(whatsapp_router)
# /chat, /api/health, /api/text, /api/voice: off unless ASHA_DEMO_ENABLED, and every
# data route needs a signed-in user. See demo_test_bot/main.py.
app.include_router(demo_router)


@app.post(
    "/v1/intake",
    response_model=IntakeResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def intake(
    request: IntakeRequest,
    store: Annotated[IntakeStore, Depends(get_store)],
    _: Annotated[None, Depends(require_api_key)],
) -> IntakeResponse:
    receipt_id, duplicate, received_at = store.save_or_get(
        source=request.source,
        external_message_id=request.external_message_id,
        payload_json=json.dumps(request.payload, ensure_ascii=False, sort_keys=True),
    )
    return IntakeResponse(
        receipt_id=receipt_id,
        received_at=received_at,
        duplicate=duplicate,
    )


@app.post("/v1/reconcile", status_code=status.HTTP_202_ACCEPTED)
async def reconcile(
    request: ReconcileRequest,
    settings: Annotated[Settings, Depends(get_settings_value)],
    _: Annotated[None, Depends(require_api_key)],
) -> dict[str, Any]:
    intake_store = IntakeStore(settings.database_path, settings.receipt_prefix)
    intake_receipt, duplicate, received_at = intake_store.save_or_get(
        source="text",
        external_message_id=request.external_message_id,
        payload_json=json.dumps({"text": request.text}, ensure_ascii=False),
    )
    if duplicate and intake_store.status_for(request.external_message_id) == "processed":
        return {
            "receipt_id": intake_receipt,
            "received_at": received_at,
            "duplicate": True,
            "status": "already_received",
        }
    worker = {"asha_id": request.asha_id.strip().upper()} if request.asha_id else {}
    try:
        result = reconcile_saved_text(request.text, intake_receipt, settings, **worker)
    except ValueError as error:
        intake_store.mark_status(intake_receipt, "failed")
        raise HTTPException(status_code=422, detail=str(error)) from error
    except Exception:
        intake_store.mark_status(intake_receipt, "failed")
        raise
    intake_store.mark_status(intake_receipt, "processed")
    response: dict[str, Any] = {**result, "duplicate": duplicate}
    if result["status"] == "medical_emergency":
        response["received_at"] = received_at
        response["message"] = "Payment claim nahi bana. Emergency help ke liye 108/112 verify karke call karein."
    return response


@app.post("/v1/complaints/{complaint_id}/decision")
async def complaint_decision(
    complaint_id: str,
    decision: ComplaintDecision,
    settings: Annotated[Settings, Depends(get_settings_value)],
    _: Annotated[None, Depends(require_api_key)],
) -> dict[str, Any]:
    try:
        return ComplaintStore(settings.database_path).decide(complaint_id, decision.confirm)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.middleware("http")
async def _log_wa_webhook(request, call_next):
    response = await call_next(request)
    if request.url.path == "/webhooks/whatsapp" and request.method == "POST":
        logging.getLogger(__name__).info("WA_WEBHOOK status=%s", response.status_code)
    return response
