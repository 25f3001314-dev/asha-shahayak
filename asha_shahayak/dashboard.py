import logging
import re
import tempfile
import uuid
from functools import partial
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData
from starlette.datastructures import UploadFile as FormUpload

from .audit import record_audit
from .claims_intake import review
from .claims_intake.store import read_photo
from .claims_intake.validation import _TEXT as _FLAG_TEXT
from .claims_intake.validation import active_rate_card
from .claims_service import ADVANCE, REJECT, RETURN, ClaimError, transition
from .auth.dependencies import COOKIE_NAME, authenticate_request, require_permission
from .auth.permissions import Permission
from .auth.principal import Principal
from .auth.service import AuthService
from .auth.tokens import AuthError, AuthNotConfigured, auth_is_configured, csrf_token
from .complaints import ComplaintStore
from .config import Settings, get_settings
from .db.engine import session_scope
from .db.models import Claim
from .demo_login import demo_login_prefill
from .db.enums import Role, SessionKind
from .ledger import Ledger
from .notices import NoticeStore, csv_notices, delay_alerts, queue_notices
from .notices import preview as notice_preview
from .registry import AshaRegistry
from .status import StatusStore


logger = logging.getLogger(__name__)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
router = APIRouter()
NO_STORE = {"Cache-Control": "no-store, max-age=0"}
REASON_CODES = ("missing_payment", "wrong_amount", "wrong_activity", "wrong_month", "other")
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
# Roles that have no MOIC Portal (dashboard) access but do have a payment tracking page.
PAYMENT_PAGE_ROLES = frozenset(
    {Role.ASHA, Role.ANM, Role.BAM, Role.DISTRICT_OFFICER, Role.STATE_OFFICER}
)

# Every state-changing route accepts the dashboard session cookie (with CSRF) or the
# legacy officer-token header, and needs the permission it names.
def _guard(permission: Permission):
    return require_permission(permission, allow_cookie=True, allow_legacy_officer=True)


def render(
    request: Request, data: dict, template: str = "dashboard.html", status_code: int = 200
) -> HTMLResponse:
    """Always render fresh: officers must never see a cached copy of the data."""
    message = data.get("message") or ""
    data["message_is_error"] = "error" in message.lower()
    return templates.TemplateResponse(
        request, template, data, status_code=status_code, headers=NO_STORE
    )


def system_warnings(settings: Settings, principal: Principal | None = None) -> list[str]:
    warnings = []
    if not settings.session_salt:
        warnings.append("ASHA_SESSION_SALT is not set, so registry upload is off. Start with scripts/run_demo.sh.")
    if principal is not None and principal.auth_method == "legacy_officer_token":
        warnings.append("This request used the shared officer token. Switch to user accounts.")
    return warnings


def pending_claims(settings: Settings, principal: Principal) -> list[dict]:
    """Photo and form claims waiting for this MOIC (empty for every other role)."""
    if principal.user_id is None or not principal.has(Permission.CLAIMS_APPROVE):
        return []
    with session_scope(settings) as db:
        return review.pending_for_moic(db, principal)


def _flag_notes(row: dict) -> list[str]:
    """Hindi reasons (checks failed, or info notes) of a v2 status row; empty for other rows."""
    if row.get("source") != "v2":
        return []
    notes = []
    for code in (row.get("row_flags") or "").split(","):
        if code in _FLAG_TEXT:
            text = _FLAG_TEXT[code][1]
            text = re.sub(r"^पंक्ति \{row\}( \(\{serial\}\))?:? ", "", text)
            notes.append(text)
    return notes


def page_data(settings: Settings, principal: Principal) -> dict:
    complaint_store = ComplaintStore(settings.database_path)
    ledger = Ledger(settings.database_path, settings.receipt_prefix)
    statuses = StatusStore(settings.database_path).all()
    registry_ids = AshaRegistry(
        settings.database_path, settings.session_salt
    ).ids()
    rows_by_asha: dict[str, list[dict]] = {}
    for row in statuses:
        if row["asha_id"]:
            rows_by_asha.setdefault(row["asha_id"], []).append(row)
    merged_rows = []
    for asha_id in sorted(registry_ids | set(rows_by_asha)):
        # Every status row of the ASHA is listed (a voucher has many lines per month).
        for row in rows_by_asha.get(asha_id) or [{}]:
            merged_rows.append(
                {
                    "asha_id": asha_id,
                    "registered": asha_id in registry_ids,
                    "month": row.get("month", ""),
                    "head": row.get("head", ""),
                    "claimed_amount": row.get("claimed_amount", ""),
                    "approved_amount": row.get("approved_amount", ""),
                    "source": row.get("source", ""),
                    "rate_rupees": row.get("rate_rupees", ""),
                    "unit_count": row.get("unit_count", ""),
                    "stage": row.get("stage", ""),
                    "stage_date": row.get("stage_date", ""),
                    "units": row.get("units", ""),
                    "remark": row.get("remark", ""),
                    "flagged": bool(row.get("flagged")),
                    "flags_hi": _flag_notes(row),
                }
            )
    uses_cookie = principal.auth_method == "cookie" and principal.session_id is not None
    return {
        # Only cookie sessions need (and get) a CSRF token; header credentials aren't
        # sent automatically by a browser, so they can't be forged cross-site.
        "csrf_token": csrf_token(settings, principal.session_id) if uses_cookie else "",
        "signed_in_as": principal.username,
        "can_sign_out": uses_cookie,
        "complaints": complaint_store.confirmed(),
        "entries": ledger.entries(),
        "gaps": ledger.gaps(),
        "statuses": statuses,
        "registry_ids": registry_ids,
        "merged_rows": merged_rows,
        "has_uploaded_data": bool(statuses or registry_ids),
        "reason_codes": REASON_CODES,
        "warnings": system_warnings(settings, principal),
        "pending_claims": pending_claims(settings, principal),
        "message": None,
    }


async def read_form(request: Request) -> FormData:
    return await request.form()


async def read_upload(form: FormData, name: str) -> bytes:
    upload = form.get(name)
    if not isinstance(upload, FormUpload):
        raise HTTPException(status_code=422, detail=f"{name} is required")
    content = await upload.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413, detail=f"{name} is larger than {MAX_UPLOAD_BYTES // 2**20} MiB"
        )
    return content


def _write_audit(
    settings: Settings,
    principal: Principal,
    action: str,
    resource_type: str | None,
    resource_id: str | None,
    detail: dict | None,
) -> None:
    with session_scope(settings) as db:
        record_audit(
            db,
            action=action,
            principal=principal,
            resource_type=resource_type,
            resource_id=resource_id,
            detail=detail,
        )


async def audit(
    settings: Settings,
    principal: Principal,
    action: str,
    *,
    resource_type: str | None = None,
    resource_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """Best-effort: a hiccup in the audit store is logged loudly but does not stop an
    officer's upload. Revisit once every deployment runs the platform database."""
    try:
        await run_in_threadpool(
            _write_audit, settings, principal, action, resource_type, resource_id, detail
        )
    except Exception:
        logger.exception("audit write failed for action %s", action)


# --- Sign in / out ---------------------------------------------------------------------
def _login_context(settings: Settings, message: str | None = None) -> dict:
    return {
        "message": message,
        "auth_ready": auth_is_configured(settings),
        # Only ever set for an opted-in ZZ demo account (see demo_login.py).
        "prefill": demo_login_prefill(settings),
    }


async def login_page(
    request: Request, settings: Annotated[Settings, Depends(get_settings)]
) -> HTMLResponse | RedirectResponse:
    principal = await authenticate_request(request, settings, allow_cookie=True)
    if principal is not None:
        return RedirectResponse("/dashboard", status_code=303)
    return render(request, _login_context(settings), "login.html")


def _sign_in(settings: Settings, username: str, password: str):
    with session_scope(settings) as db:
        return AuthService(db, settings).login(username, password, kind=SessionKind.DASHBOARD)


async def login_submit(
    request: Request, settings: Annotated[Settings, Depends(get_settings)]
) -> HTMLResponse | RedirectResponse:
    form = await read_form(request)
    username, password = str(form.get("username") or ""), str(form.get("password") or "")
    try:
        pair = await run_in_threadpool(_sign_in, settings, username, password)
    except AuthNotConfigured:
        return render(
            request,
            _login_context(settings, "Error: sign-in is not configured. Run bash scripts/run_demo.sh."),
            "login.html",
            status_code=503,
        )
    except AuthError:
        # One message for every failure: unknown user, wrong password, locked, inactive.
        return render(
            request,
            _login_context(settings, "Error: invalid username or password."),
            "login.html",
            status_code=401,
        )
    landing = "/dashboard/payments" if Role(pair.user.role) in PAYMENT_PAGE_ROLES else "/dashboard"
    response = RedirectResponse(landing, status_code=303)
    response.headers.update(NO_STORE)
    response.set_cookie(
        COOKIE_NAME,
        pair.access_token,
        max_age=pair.expires_in,
        httponly=True,  # not readable by page scripts, so XSS can't steal it
        secure=settings.cookie_secure,
        samesite="strict",  # not sent on cross-site requests
        path="/dashboard",
    )
    return response


def _sign_out(settings: Settings, principal: Principal) -> None:
    if principal.session_id is not None:
        with session_scope(settings) as db:
            AuthService(db, settings).logout(principal.session_id, principal=principal)


async def logout(
    principal: Annotated[Principal, Depends(require_permission(Permission.AUTH_SELF, allow_cookie=True))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> RedirectResponse:
    await run_in_threadpool(_sign_out, settings, principal)
    response = RedirectResponse("/dashboard/login", status_code=303)
    response.headers.update(NO_STORE)
    response.delete_cookie(COOKIE_NAME, path="/dashboard")
    return response


# --- Dashboard -------------------------------------------------------------------------
async def dashboard_page(
    request: Request, settings: Annotated[Settings, Depends(get_settings)]
) -> HTMLResponse:
    principal = await authenticate_request(
        request, settings, allow_cookie=True, allow_legacy_officer=True
    )
    if principal is None:
        # 401 with the sign-in form: browsers show the form, API clients see the status.
        return render(request, _login_context(settings), "login.html", status_code=401)
    if not principal.has(Permission.DASHBOARD_VIEW):
        raise HTTPException(status_code=403, detail="permission denied")
    return render(request, page_data(settings, principal))


async def save_reason(
    complaint_id: str,
    request: Request,
    principal: Annotated[Principal, Depends(_guard(Permission.DASHBOARD_REVIEW_COMPLAINTS))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> RedirectResponse:
    form = await read_form(request)
    reason_code = str(form.get("reason_code") or "")
    if reason_code not in REASON_CODES:
        raise HTTPException(status_code=422, detail="invalid reason code")
    try:
        ComplaintStore(settings.database_path).set_reason(complaint_id, reason_code)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    await audit(
        settings, principal, "complaint.set_reason",
        resource_type="complaint", resource_id=complaint_id, detail={"reason_code": reason_code},
    )
    return RedirectResponse("/dashboard", status_code=303)


async def upload_status(
    request: Request,
    principal: Annotated[Principal, Depends(_guard(Permission.DASHBOARD_UPLOAD))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> HTMLResponse:
    content = await read_upload(await read_form(request), "file")
    outcome = {"result": "rejected"}
    try:
        known = AshaRegistry(settings.database_path, settings.session_salt).ids()
        count = StatusStore(settings.database_path).import_csv(
            content, rates=active_rate_card(settings), registered_ids=known or None)
        data = page_data(settings, principal)
        data["message"] = f"{count} status rows stored"
        outcome = {"result": "stored", "rows": count}
    except ValueError as error:
        data = page_data(settings, principal)
        data["message"] = f"CSV error: {error}"
    await audit(settings, principal, "upload.status", resource_type="status_csv", detail=outcome)
    return render(request, data)


async def _csv_notice_plan(request: Request, settings: Settings, principal: Principal):
    content = await read_upload(await read_form(request), "file")
    try:
        return await run_in_threadpool(partial(csv_notices, settings, content, principal=principal))
    except ValueError as error:
        raise HTTPException(status_code=400, detail=f"CSV error: {error}") from error


async def notices_csv_preview(
    request: Request,
    principal: Annotated[Principal, Depends(_guard(Permission.DASHBOARD_UPLOAD))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> JSONResponse:
    """Count and sample of the Hindi notices an officer CSV would produce. Stores and sends nothing."""
    notices, skipped, rows = await _csv_notice_plan(request, settings, principal)
    result = {"rows": rows, **notice_preview(notices, skipped, NoticeStore(settings.database_path))}
    await audit(settings, principal, "notices.csv_preview", resource_type="status_csv", detail={"rows": rows})
    return JSONResponse(result, headers=NO_STORE)


async def notices_csv_queue(
    request: Request,
    principal: Annotated[Principal, Depends(_guard(Permission.DASHBOARD_UPLOAD))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> JSONResponse:
    """Queue the notices (needs form field confirm=yes). Queued notices go out only on an explicit send."""
    form = await read_form(request)
    if form.get("confirm") != "yes":
        raise HTTPException(status_code=400, detail="preview first, then repeat with confirm=yes")
    content = await read_upload(form, "file")
    try:
        notices, skipped, rows = await run_in_threadpool(partial(csv_notices, settings, content, principal=principal))
    except ValueError as error:
        raise HTTPException(status_code=400, detail=f"CSV error: {error}") from error
    result = queue_notices(NoticeStore(settings.database_path), notices)
    await audit(settings, principal, "notices.csv_queue", resource_type="status_csv",
                detail={"rows": rows, **result})
    return JSONResponse({"rows": rows, **result, "nothing_sent": True}, headers=NO_STORE)


async def notices_delay_alerts(
    request: Request,
    principal: Annotated[Principal, Depends(_guard(Permission.DASHBOARD_UPLOAD))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> JSONResponse:
    """Delay alerts for registry-bound ASHAs. Preview by default; form field confirm=yes queues them."""
    form = await read_form(request)
    notices, skipped = await run_in_threadpool(partial(delay_alerts, settings, principal=principal))
    store = NoticeStore(settings.database_path)
    if form.get("confirm") == "yes":
        result = {**queue_notices(store, notices), "nothing_sent": True}
        await audit(settings, principal, "notices.delay_queue", resource_type="delay_alerts", detail=result)
    else:
        result = notice_preview(notices, skipped, store)
    return JSONResponse(result, headers=NO_STORE)


async def upload_registry(
    request: Request,
    principal: Annotated[Principal, Depends(_guard(Permission.DASHBOARD_UPLOAD))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> HTMLResponse:
    content = await read_upload(await read_form(request), "file")
    outcome = {"result": "rejected"}
    try:
        count = AshaRegistry(
            settings.database_path, settings.session_salt
        ).import_csv(content)
        data = page_data(settings, principal)
        data["message"] = f"{count} ASHA registrations stored"
        outcome = {"result": "stored", "rows": count}
    except ValueError as error:
        data = page_data(settings, principal)
        data["message"] = f"Registration CSV error: {error}"
    await audit(settings, principal, "upload.registry", resource_type="registry_csv", detail=outcome)
    return render(request, data)


async def upload_dashboard_data(
    request: Request,
    principal: Annotated[Principal, Depends(_guard(Permission.DASHBOARD_UPLOAD))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> HTMLResponse:
    form = await read_form(request)
    registry_content = await read_upload(form, "registry_file")
    status_content = await read_upload(form, "status_file")
    outcome: dict[str, Any] = {"result": "rejected"}
    try:
        with tempfile.TemporaryDirectory() as directory:
            validation_path = str(Path(directory) / "validation.sqlite3")
            AshaRegistry(validation_path, settings.session_salt).import_csv(registry_content)
            StatusStore(validation_path).import_csv(status_content)  # format errors stop here
        registry_count = AshaRegistry(
            settings.database_path, settings.session_salt
        ).import_csv(registry_content, replace=True)
        status_count = StatusStore(settings.database_path).import_csv(
            status_content, replace=True, rates=active_rate_card(settings),
            registered_ids=AshaRegistry(settings.database_path, settings.session_salt).ids() or None,
        )
        message = (
            f"Uploaded {registry_count} ASHA registrations and "
            f"{status_count} officer status rows"
        )
        outcome = {"result": "replaced", "registry_rows": registry_count, "status_rows": status_count}
    except ValueError as error:
        message = f"CSV error: {error}"
    data = page_data(settings, principal)
    data["message"] = message
    await audit(settings, principal, "upload.replace_all", resource_type="dashboard_data", detail=outcome)
    return render(request, data)


async def reset_registry(
    request: Request,
    principal: Annotated[Principal, Depends(_guard(Permission.DASHBOARD_REGISTRY_RESET))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> RedirectResponse:
    form = await read_form(request)
    asha_id = str(form.get("asha_id") or "").strip()
    if not asha_id:
        raise HTTPException(status_code=422, detail="asha_id is required")
    try:
        AshaRegistry(settings.database_path, settings.session_salt).reset(asha_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    await audit(
        settings, principal, "registry.reset_binding",
        resource_type="asha", resource_id=asha_id.upper(),
    )
    return RedirectResponse("/dashboard", status_code=303)


# --- Claim review (MOIC) ---------------------------------------------------------------
DECISIONS = {"approve": ADVANCE, "reject": REJECT, "return": RETURN}
DONE_TEXT = {
    "approve": "दावा मंज़ूर किया गया। (यह प्लेटफ़ॉर्म का एक चरण है, आगे BAM देखेगा।)",
    "reject": "दावा अस्वीकार किया गया। कारण ASHA को बताया जाएगा।",
    "return": "दावा सुधार के लिए लौटाया गया।",
}
PHOTO_HEADERS = {**NO_STORE, "X-Content-Type-Options": "nosniff",
                 "Content-Security-Policy": "default-src 'none'; sandbox"}


def _review_context(settings: Settings, principal: Principal, claim_id: str, message: str | None = None):
    with session_scope(settings) as db:
        claim = review.claim_for(db, principal, claim_id)
        if claim is None:
            return None
        data = review.review_data(settings, db, claim)
    uses_cookie = principal.auth_method == "cookie" and principal.session_id is not None
    data.update(csrf_token=csrf_token(settings, principal.session_id) if uses_cookie else "",
                signed_in_as=principal.username, message=message)
    return data


async def claim_review_page(
    claim_id: str,
    request: Request,
    principal: Annotated[Principal, Depends(_guard(Permission.CLAIMS_APPROVE))],
    settings: Annotated[Settings, Depends(get_settings)],
    done: str | None = None,
) -> HTMLResponse:
    data = await run_in_threadpool(_review_context, settings, principal, claim_id, DONE_TEXT.get(done or ""))
    if data is None:
        raise HTTPException(status_code=404, detail="that claim is not in your records")
    return render(request, data, "claim_review.html")


async def claim_photo(
    claim_id: str,
    principal: Annotated[Principal, Depends(_guard(Permission.CLAIMS_APPROVE))],
    settings: Annotated[Settings, Depends(get_settings)],
):
    """The form photo, only for an officer who reaches this ASHA. Each read is audited."""
    def load():
        with session_scope(settings) as db:
            try:
                claim = db.get(Claim, uuid.UUID(claim_id))
            except ValueError:
                claim = None
            sub = review.submission_for(db, claim) if claim else None
            if sub is None:
                raise ClaimError("photo_not_found", "that photo is not in your records", 404)
            try:
                # read_photo does the scope check and the audit row; a refusal is committed first.
                return read_photo(settings, db, principal, sub.id)
            except ClaimError:
                db.commit()
                raise
    try:
        content, media_type = await run_in_threadpool(load)
    except ClaimError as error:
        raise HTTPException(status_code=error.status_code, detail=error.message) from error
    return Response(content, media_type=media_type, headers=PHOTO_HEADERS)


def _decide(settings: Settings, principal: Principal, claim_id: str, action: str, reason: str, version: int):
    with session_scope(settings) as db:
        claim = review.claim_for(db, principal, claim_id)
        if claim is None:
            raise ClaimError("claim_not_found", "that claim is not in your records", 404)
        # No amount is passed: the MOIC approves the amount as it stands, never a new one.
        transition(db, principal, claim, "moic", DECISIONS[action], reason=reason, expected_version=version)


async def claim_decision(
    claim_id: str,
    request: Request,
    principal: Annotated[Principal, Depends(_guard(Permission.CLAIMS_APPROVE))],
    settings: Annotated[Settings, Depends(get_settings)],
) -> HTMLResponse | RedirectResponse:
    form = await read_form(request)
    action = str(form.get("decision") or "")
    if action not in DECISIONS:
        raise HTTPException(status_code=422, detail="invalid decision")
    try:
        version = int(str(form.get("expected_version") or ""))
    except ValueError as error:
        raise HTTPException(status_code=422, detail="expected_version is required") from error
    reason = str(form.get("reason") or "")
    try:
        await run_in_threadpool(_decide, settings, principal, claim_id, action, reason, version)
    except ClaimError as error:
        # Refusals are recorded too (who tried what), then the page shows the plain reason.
        await audit(settings, principal, "claims.moic.refused", resource_type="claim", resource_id=claim_id,
                    detail={"decision": action, "code": error.code})
        if error.status_code == 404:
            raise HTTPException(status_code=404, detail=error.message) from error
        data = await run_in_threadpool(_review_context, settings, principal, claim_id, f"Error: {error.message}")
        if data is None:
            raise HTTPException(status_code=404, detail=error.message) from error
        return render(request, data, "claim_review.html", status_code=error.status_code)
    return RedirectResponse(f"/dashboard/claims/{claim_id}?done={action}", status_code=303)


router.add_api_route("/dashboard/claims/{claim_id}", claim_review_page, methods=["GET"], response_class=HTMLResponse)
router.add_api_route("/dashboard/claims/{claim_id}/photo", claim_photo, methods=["GET"], response_model=None)
router.add_api_route("/dashboard/claims/{claim_id}/decision", claim_decision, methods=["POST"], response_model=None)
router.add_api_route("/dashboard", dashboard_page, methods=["GET"], response_class=HTMLResponse)
router.add_api_route(
    "/dashboard/login", login_page, methods=["GET"], response_class=HTMLResponse, response_model=None
)
router.add_api_route("/dashboard/login", login_submit, methods=["POST"], response_model=None)
router.add_api_route("/dashboard/logout", logout, methods=["POST"], response_model=None)
router.add_api_route(
    "/dashboard/complaints/{complaint_id}/reason",
    save_reason,
    methods=["POST"],
    response_model=None,
)
router.add_api_route("/dashboard/status", upload_status, methods=["POST"])
router.add_api_route("/dashboard/notices/csv/preview", notices_csv_preview, methods=["POST"])
router.add_api_route("/dashboard/notices/csv/queue", notices_csv_queue, methods=["POST"])
router.add_api_route("/dashboard/notices/delay-alerts", notices_delay_alerts, methods=["POST"])
router.add_api_route("/dashboard/registry", upload_registry, methods=["POST"])
router.add_api_route("/dashboard/data", upload_dashboard_data, methods=["POST"])
router.add_api_route(
    "/dashboard/registry/reset", reset_registry, methods=["POST"], response_model=None
)
