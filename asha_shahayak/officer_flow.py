"""MOIC approval and payment-officer funding on the officer status rows.

These are the rows the WhatsApp bot reads, so every action here shows up in the ASHA's next
answer. MOIC approves or rejects (a reason is required to reject). The payment officer (BAM)
records the bank reference of the funding that was sent. This app does not move money: the
"funding sent" step is the officer's own record of a payment made elsewhere.

Both pages show one shared activity log, so each side can see what the other did.
Sign-in, roles, CSRF and audit come from the platform (see dashboard.py and auth/).
"""

import re
import sqlite3
from datetime import date, datetime, timezone
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .auth.dependencies import authenticate_request, require_permission
from .auth.permissions import Permission
from .auth.principal import Principal
from .auth.tokens import csrf_token
from .config import Settings, get_settings
import sqlalchemy as sa
from .db.engine import session_scope
from .db.models import Worker
from .dashboard import APPROVALS, NO_STORE, _login_context, audit, read_form, render
from .registry import AshaRegistry
from .status import StatusStore

router = APIRouter()
STAGE_TEXT = {
    "anm_pending": "ANM voucher pending",
    "moic_pending": "Waiting for MOIC",
    "bam_pending": "Approved, funding awaited",
    "paid": "Funding sent",
    "rejected": "Rejected by MOIC",
}
STAGE_CLASS = {"anm_pending": "grey", "moic_pending": "amber", "bam_pending": "blue",
               "paid": "green", "rejected": "red"}


class ActionLog:
    """Append-only list of who did what, shown to both officers."""

    def __init__(self, database_path: str) -> None:
        self.database_path = database_path
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS portal_actions (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "at TEXT NOT NULL, role TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, "
                "row_id INTEGER, asha_id TEXT, detail TEXT NOT NULL)"
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        return connection

    def add(self, principal: Principal, action: str, row: dict, detail: str) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO portal_actions (at, role, actor, action, row_id, asha_id, detail) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), str(principal.role.value),
                 principal.username, action, row["id"], row["asha_id"], detail),
            )

    def clear(self) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM portal_actions")

    def all(self) -> list[dict]:
        with self._connect() as db:
            return [dict(r) for r in db.execute(
                "SELECT at, role, actor, action, row_id, asha_id, detail FROM portal_actions ORDER BY id DESC")]


def _data(settings: Settings, principal: Principal, mode: str, message: str | None) -> dict:
    rows = StatusStore(settings.database_path).rows_with_id()
    log = ActionLog(settings.database_path).all()
    registry_ids = AshaRegistry(settings.database_path, settings.session_salt).ids() \
        if settings.session_salt else set()
    trail: dict[int, list[dict]] = {}
    for entry in reversed(log):
        trail.setdefault(entry["row_id"], []).append(entry)
    ashas = []
    shown = {a for a in ({r["asha_id"] for r in rows if r["asha_id"]} | registry_ids) if not a.startswith("DEMO-ASHA-")}
    for asha_id in sorted(shown):
        mine = [r for r in rows if r["asha_id"] == asha_id]
        amount = lambda r, key="approved_amount": r.get(key) or 0
        ashas.append({
            "asha_id": asha_id, "registered": asha_id in registry_ids, "rows": mine,
            "paid": sum(amount(r) for r in mine if r["stage"] == "paid"),
            "awaiting_payment": sum(amount(r) for r in mine if r["stage"] == "bam_pending"),
            "awaiting_moic": sum(amount(r, "claimed_amount") for r in mine if r["stage"] == "moic_pending"),
            "rejected": sum(amount(r, "claimed_amount") for r in mine if r["stage"] == "rejected"),
        })
    uses_cookie = principal.auth_method == "cookie" and principal.session_id is not None
    return {
        "mode": mode, "signed_in_as": principal.username, "can_sign_out": uses_cookie,
        "csrf_token": csrf_token(settings, principal.session_id) if uses_cookie else "",
        "rows": rows, "log": log, "trail": trail, "ashas": ashas,
        "stage_text": STAGE_TEXT, "stage_class": STAGE_CLASS,
        "moic_queue": [r for r in rows if r["stage"] == "moic_pending"],
        "payment_queue": [r for r in rows if r["stage"] == "bam_pending"],
        "counts": {s: sum(1 for r in rows if r["stage"] == s) for s in STAGE_TEXT},
        "can_register": bool(settings.session_salt) and principal.has(Permission.DASHBOARD_UPLOAD),
        "message": message,
    }


async def _page(request: Request, settings: Settings, permission: Permission, mode: str,
                template: str = "officer_flow.html", extra: dict | None = None):
    principal = await authenticate_request(request, settings, allow_cookie=True)
    if principal is None:
        return render(request, _login_context(settings), "login.html", status_code=401)
    if not principal.has(permission):
        raise HTTPException(status_code=403, detail="permission denied")
    message = (request.query_params.get("msg") or "")[:300] or None
    code = 409 if request.query_params.get("err") else 200
    return render(request, {**_data(settings, principal, mode, message), **(extra or {})}, template, status_code=code)


def _back(path: str, message: str, error: bool = False, anchor: str = "") -> RedirectResponse:
    query = {"msg": message, **({"err": "1"} if error else {})}
    return RedirectResponse(f"{path}?{urlencode(query)}{anchor}", status_code=303)


async def approvals_page(request: Request, settings: Annotated[Settings, Depends(get_settings)]):
    return await _page(request, settings, Permission.STATUS_DECIDE, "moic")


async def funding_page(request: Request, settings: Annotated[Settings, Depends(get_settings)]):
    return await _page(request, settings, Permission.STATUS_FUND, "payment", "payment_flow.html")


def _today() -> str:
    return date.today().isoformat()


async def approve(
    row_id: int, request: Request,
    principal: Annotated[Principal, Depends(require_permission(Permission.STATUS_DECIDE, allow_cookie=True))],
    settings: Annotated[Settings, Depends(get_settings)],
):
    form = await read_form(request)
    store = StatusStore(settings.database_path)
    try:
        row = store.get_row(row_id)
        if not row:
            raise ValueError("payment row not found")
        raw = str(form.get("approved_amount") or "").strip()
        amount = int(raw) if raw else (row["claimed_amount"] if row["claimed_amount"] is not None else 0)
        if amount < 0:
            raise ValueError("amount cannot be negative")
        if row["claimed_amount"] is not None and amount > row["claimed_amount"]:
            raise ValueError("approved amount cannot be more than the claimed amount")
        comment = str(form.get("comment") or "").strip()[:200]
        updated = store.advance(row_id, expected_stage="moic_pending", new_stage="bam_pending",
                                stage_date=_today(),
                                remark=f"Approved by {principal.username}" + (f": {comment}" if comment else ""),
                                approved_amount=amount)
    except ValueError as error:
        return _back("/dashboard/approvals", f"Error: {error}", True)
    ActionLog(settings.database_path).add(
        principal, "approved", updated,
        f"{updated['head']} {updated['month']}: approved ₹{updated['approved_amount']} "
        f"(claimed ₹{updated['claimed_amount']}). Sent to payment officer."
        + (f" Comment: {comment}" if comment else ""))
    await audit(settings, principal, "status.approve", resource_type="officer_status",
                resource_id=str(row_id), detail={"approved": updated["approved_amount"]})
    return _back("/dashboard/approvals",
                 f"Approved {updated['asha_id']} {updated['head']} ₹{updated['approved_amount']}. "
                 "The payment officer can now record the funding.")


def _reopen_photo_claim(settings: Settings, intake_id: str) -> None:
    """The MOIC rejected every row of a photo form: free that month so the ASHA can send a corrected form.
    The rejected rows stay on record; only the old work entries are retired."""
    import hashlib
    import uuid

    from .db.models import Activity, Claim, PhotoIntake

    try:
        intake_uuid = uuid.UUID(str(intake_id))
    except ValueError:
        return
    with session_scope(settings) as db:
        intake = db.get(PhotoIntake, intake_uuid)
        claim = db.get(Claim, intake.claim_id) if intake is not None and intake.claim_id else None
        if claim is None or claim.status not in {"claim_created", "anm_verification_pending", "returned_for_correction"}:
            return
        for activity in db.scalars(sa.select(Activity).where(Activity.evidence_ref == f"photo-intake:{intake.id}")):
            activity.verification_status = "rejected"
            activity.dedup_key = hashlib.sha256(f"{activity.dedup_key}|retired|{intake.id}".encode()).hexdigest()
        claim.status = "returned_for_correction"


async def reject(
    row_id: int, request: Request,
    principal: Annotated[Principal, Depends(require_permission(Permission.STATUS_DECIDE, allow_cookie=True))],
    settings: Annotated[Settings, Depends(get_settings)],
):
    reason = str((await read_form(request)).get("reason") or "").strip()
    try:
        if not reason:
            raise ValueError("a reason is required to reject, so the ASHA can be told why")
        updated = StatusStore(settings.database_path).advance(
            row_id, expected_stage="moic_pending", new_stage="rejected",
            stage_date=_today(), remark=reason[:200])
    except ValueError as error:
        return _back("/dashboard/approvals", f"Error: {error}", True)
    if updated.get("intake_id"):
        same_form = [r for r in StatusStore(settings.database_path).rows_with_id() if r["intake_id"] == updated["intake_id"]]
        if same_form and all(r["stage"] == "rejected" for r in same_form):
            _reopen_photo_claim(settings, updated["intake_id"])
    ActionLog(settings.database_path).add(
        principal, "rejected", updated, f"{updated['head']} {updated['month']}: rejected. Reason: {reason[:200]}")
    await audit(settings, principal, "status.reject", resource_type="officer_status", resource_id=str(row_id))
    return _back("/dashboard/approvals", f"Rejected {updated['asha_id']} {updated['head']}. The ASHA will be told the reason.")


async def fund(
    row_id: int, request: Request,
    principal: Annotated[Principal, Depends(require_permission(Permission.STATUS_FUND, allow_cookie=True))],
    settings: Annotated[Settings, Depends(get_settings)],
):
    reference = str((await read_form(request)).get("reference") or "").strip()
    try:
        if not reference:
            raise ValueError("enter the payment reference (bank transaction ID) first")
        updated = StatusStore(settings.database_path).advance(
            row_id, expected_stage="bam_pending", new_stage="paid",
            stage_date=_today(), remark=f"Ref {reference[:60]}")
    except ValueError as error:
        return _back("/dashboard/funding", f"Error: {error}", True)
    ActionLog(settings.database_path).add(
        principal, "funding sent", updated,
        f"{updated['head']} {updated['month']}: ₹{updated['approved_amount']} recorded as sent. Reference {reference[:60]}.")
    await audit(settings, principal, "status.fund", resource_type="officer_status", resource_id=str(row_id))
    return _back("/dashboard/funding",
                 f"Funding of ₹{updated['approved_amount']} recorded for {updated['asha_id']}. "
                 "She will see it as paid in the WhatsApp bot.")


_ASHA_ID = re.compile(r"^[A-Za-z0-9_-]{2,32}$")
_PHONE = re.compile(r"^[0-9]{10,15}$")


async def register_asha(
    request: Request,
    principal: Annotated[Principal, Depends(require_permission(Permission.DASHBOARD_UPLOAD, allow_cookie=True))],
    settings: Annotated[Settings, Depends(get_settings)],
):
    """Register one ASHA: her ID, name and WhatsApp number. She then sends her ASHA ID once on
    WhatsApp from that number to link it. Nothing here is sample data."""
    form = await read_form(request)
    asha_id = str(form.get("asha_id") or "").strip().upper()
    name = str(form.get("name") or "").strip()[:200]
    phone = re.sub(r"[\s+-]", "", str(form.get("phone") or ""))
    try:
        if not _ASHA_ID.match(asha_id):
            raise ValueError("ASHA ID can only have letters, numbers, - and _")
        if not name:
            raise ValueError("enter her name")
        if not _PHONE.match(phone):
            raise ValueError("enter the WhatsApp number with digits only")
        if not settings.session_salt:
            raise ValueError("ASHA_SESSION_SALT is not set on the server")
        AshaRegistry(settings.database_path, settings.session_salt).import_csv(
            f"asha_id,phone_number\n{asha_id},{phone}\n".encode()
        )
        with session_scope(settings) as db:
            exists = db.scalar(sa.select(Worker.id).where(sa.func.upper(Worker.asha_id) == asha_id))
            if exists is None:
                db.add(Worker(
                    asha_id=asha_id, full_name=name, state_code=(principal.state_code or "ZZ").upper(),
                    district_code=principal.district_code, block_code=principal.block_code,
                    registration_status="registered",
                ))
    except ValueError as error:
        return _back("/dashboard/register", f"Error: {error}", True)
    await audit(settings, principal, "asha.register", resource_type="asha", resource_id=asha_id)
    return _back("/dashboard/register", f"Registered {asha_id}. She should now send her ASHA ID once on WhatsApp from that number.")


router.add_api_route("/dashboard/approvals", approvals_page, methods=["GET"], response_class=HTMLResponse, include_in_schema=False)
router.add_api_route("/dashboard/funding", funding_page, methods=["GET"], response_class=HTMLResponse, include_in_schema=False)
router.add_api_route("/dashboard/approvals/{row_id}/approve", approve, methods=["POST"], response_model=None, include_in_schema=False)
router.add_api_route("/dashboard/approvals/{row_id}/reject", reject, methods=["POST"], response_model=None, include_in_schema=False)
router.add_api_route("/dashboard/funding/{row_id}/pay", fund, methods=["POST"], response_model=None, include_in_schema=False)
router.add_api_route("/dashboard/ashas", register_asha, methods=["POST"], response_model=None, include_in_schema=False)


async def register_page(request: Request, settings: Annotated[Settings, Depends(get_settings)]):
    return await _page(request, settings, Permission.DASHBOARD_UPLOAD, "moic", "register_asha.html")


router.add_api_route("/dashboard/register", register_page, methods=["GET"], response_class=HTMLResponse, include_in_schema=False)


async def approved_page(request: Request, settings: Annotated[Settings, Depends(get_settings)]):
    return await _page(request, settings, Permission.STATUS_DECIDE, "moic", "approved_claims.html")


router.add_api_route("/dashboard/approved", approved_page, methods=["GET"], response_class=HTMLResponse, include_in_schema=False)


async def asha_detail_page(asha_id: str, request: Request, settings: Annotated[Settings, Depends(get_settings)]):
    if not _ASHA_ID.match(asha_id):
        raise HTTPException(status_code=404, detail="not found")
    return await _page(request, settings, Permission.STATUS_DECIDE, "moic", "asha_detail.html", {"asha_id": asha_id})


router.add_api_route("/dashboard/asha/{asha_id}", asha_detail_page, methods=["GET"], response_class=HTMLResponse, include_in_schema=False)
