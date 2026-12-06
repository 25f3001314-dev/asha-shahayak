"""Two officer portals on one shared record.

* MOIC (Medical Officer In-Charge) approves or rejects ASHA payment claims.
* Payment officer (BAM) releases funding for approved claims.

Every action is written to an append-only activity log that BOTH portals show,
and every action updates the same status rows the WhatsApp bot reads, so the
ASHA sees the change on her next question.
"""

import hashlib
import hmac
import secrets
import sqlite3
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from .config import Settings, get_settings
from .registry import AshaRegistry
from .status import StatusStore

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
router = APIRouter()
NO_STORE = {"Cache-Control": "no-store, max-age=0"}
COOKIE = "asha_portal"
SESSION_SECONDS = 8 * 60 * 60

ROLES = {
    "moic": {
        "title": "चिकित्सा अधिकारी प्रभारी (MOIC) पोर्टल",
        "english": "Medical Officer In-Charge (MOIC) Portal",
        "home": "/moic",
        "login": "/moic/login",
    },
    "payment": {
        "title": "भुगतान अधिकारी पोर्टल",
        "english": "Payment Officer (BAM) Portal",
        "home": "/payment",
        "login": "/payment/login",
    },
}
STAGE_TEXT = {
    "anm_pending": "ANM voucher pending",
    "moic_pending": "Waiting for MOIC",
    "bam_pending": "Approved, funding awaited",
    "paid": "Funding sent",
    "rejected": "Rejected by MOIC",
}
STAGE_CLASS = {
    "anm_pending": "grey",
    "moic_pending": "amber",
    "bam_pending": "blue",
    "paid": "green",
    "rejected": "red",
}


# --- activity log ------------------------------------------------------------

class PortalLog:
    def __init__(self, database_path: str) -> None:
        self.database_path = database_path
        if database_path != ":memory:":
            Path(database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS portal_actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    at TEXT NOT NULL,
                    role TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    row_id INTEGER,
                    asha_id TEXT,
                    detail TEXT NOT NULL
                )
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        return connection

    def add(self, role: str, actor: str, action: str, row: dict, detail: str) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO portal_actions (at, role, actor, action, row_id, asha_id, detail) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                    role, actor, action, row.get("id"), row.get("asha_id"), detail,
                ),
            )

    def clear(self) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM portal_actions")

    def all(self) -> list[dict]:
        with self._connect() as db:
            return [dict(r) for r in db.execute(
                "SELECT at, role, actor, action, row_id, asha_id, detail "
                "FROM portal_actions ORDER BY id DESC"
            ).fetchall()]


# --- session cookie ----------------------------------------------------------

def _key(settings: Settings) -> bytes:
    return (settings.portal_secret or settings.session_salt or settings.officer_token).encode("utf-8")


def _sign(settings: Settings, payload: str) -> str:
    return hmac.new(_key(settings), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def make_cookie(settings: Settings, role: str, actor: str) -> str:
    payload = f"{role}|{actor}|{int(time.time()) + SESSION_SECONDS}"
    return f"{payload}|{_sign(settings, payload)}"


def read_cookie(settings: Settings, value: str | None) -> tuple[str, str] | None:
    if not value or not _key(settings):
        return None
    parts = value.split("|")
    if len(parts) != 4:
        return None
    role, actor, expires, signature = parts
    payload = "|".join(parts[:3])
    if not hmac.compare_digest(signature, _sign(settings, payload)):
        return None
    if not expires.isdigit() or int(expires) < time.time() or role not in ROLES:
        return None
    return role, actor


def require_role(role: str):
    def dependency(
        request: Request, settings: Annotated[Settings, Depends(get_settings)]
    ) -> str:
        session = read_cookie(settings, request.cookies.get(COOKIE))
        if not session or session[0] != role:
            raise HTTPException(
                status_code=status.HTTP_303_SEE_OTHER,
                headers={"Location": ROLES[role]["login"]},
            )
        return session[1]
    return dependency


def credentials_ok(settings: Settings, role: str, username: str, password: str) -> bool:
    expected_user = settings.moic_username if role == "moic" else settings.payment_username
    expected_pass = settings.moic_password if role == "moic" else settings.payment_password
    if not expected_pass or not _key(settings):
        return False
    user_ok = secrets.compare_digest(username.strip().encode(), expected_user.encode())
    pass_ok = secrets.compare_digest(password.encode(), expected_pass.encode())
    return user_ok and pass_ok


# --- login / logout ----------------------------------------------------------

def login_view(request: Request, role: str, error: str | None = None, code: int = 200):
    return templates.TemplateResponse(
        request, "portal_login.html",
        {"role": role, "info": ROLES[role], "error": error}, status_code=code, headers=NO_STORE,
    )


def make_login_routes(role: str) -> None:
    async def show(request: Request, settings: Annotated[Settings, Depends(get_settings)]):
        session = read_cookie(settings, request.cookies.get(COOKIE))
        if session and session[0] == role:
            return RedirectResponse(ROLES[role]["home"], status_code=303)
        return login_view(request, role)

    async def submit(
        request: Request,
        username: Annotated[str, Form()],
        password: Annotated[str, Form()],
        settings: Annotated[Settings, Depends(get_settings)],
    ):
        if not credentials_ok(settings, role, username, password):
            return login_view(request, role, "Wrong username or password.", 401)
        response = RedirectResponse(ROLES[role]["home"], status_code=303)
        response.set_cookie(
            COOKIE, make_cookie(settings, role, username.strip()), max_age=SESSION_SECONDS,
            httponly=True, samesite="strict", secure=request.url.scheme == "https",
        )
        return response

    router.add_api_route(ROLES[role]["login"], show, methods=["GET"], response_class=HTMLResponse)
    router.add_api_route(ROLES[role]["login"], submit, methods=["POST"], response_class=HTMLResponse)


async def logout(request: Request, settings: Annotated[Settings, Depends(get_settings)]):
    session = read_cookie(settings, request.cookies.get(COOKIE))
    target = ROLES[session[0]]["login"] if session else "/moic/login"
    response = RedirectResponse(target, status_code=303)
    response.delete_cookie(COOKIE)
    return response


# --- shared page data --------------------------------------------------------

def page_data(settings: Settings, role: str, actor: str) -> dict:
    rows = StatusStore(settings.database_path).rows_with_id()
    log = PortalLog(settings.database_path).all()
    registry_ids = AshaRegistry(settings.database_path, settings.session_salt).ids() \
        if settings.session_salt else set()
    trail: dict[int, list[dict]] = {}
    for entry in reversed(log):
        trail.setdefault(entry["row_id"], []).append(entry)
    ashas = []
    for asha_id in sorted({r["asha_id"] for r in rows if r["asha_id"]} | registry_ids):
        mine = [r for r in rows if r["asha_id"] == asha_id]
        total = lambda stage: sum(r["approved_amount"] or 0 for r in mine if r["stage"] == stage)
        ashas.append({
            "asha_id": asha_id,
            "registered": asha_id in registry_ids,
            "rows": mine,
            "paid": total("paid"),
            "awaiting_payment": total("bam_pending"),
            "awaiting_moic": sum(r["claimed_amount"] or r["approved_amount"] or 0
                                 for r in mine if r["stage"] == "moic_pending"),
            "rejected": sum(r["claimed_amount"] or 0 for r in mine if r["stage"] == "rejected"),
        })
    count = lambda stage: sum(1 for r in rows if r["stage"] == stage)
    return {
        "role": role, "info": ROLES[role], "actor": actor, "rows": rows, "log": log,
        "trail": trail, "ashas": ashas, "stage_text": STAGE_TEXT, "stage_class": STAGE_CLASS,
        "moic_queue": [r for r in rows if r["stage"] == "moic_pending"],
        "payment_queue": [r for r in rows if r["stage"] == "bam_pending"],
        "counts": {s: count(s) for s in STAGE_TEXT},
        "message": None, "can_seed": bool(settings.session_salt),
    }


def render(request: Request, template: str, data: dict, code: int = 200) -> HTMLResponse:
    data["message_is_error"] = "error" in (data.get("message") or "").lower() or code >= 400
    return templates.TemplateResponse(request, template, data, status_code=code, headers=NO_STORE)


def today() -> str:
    return date.today().isoformat()


def _open(request: Request, settings: Settings, role: str, actor: str, template: str,
          message: str | None = None, code: int = 200) -> HTMLResponse:
    data = page_data(settings, role, actor)
    data["message"] = message
    return render(request, template, data, code)


def _flash(request: Request) -> tuple[str | None, int]:
    message = request.query_params.get("msg")
    return (message[:300] if message else None), (409 if request.query_params.get("err") else 200)


def _back(role: str, message: str, error: bool = False) -> RedirectResponse:
    from urllib.parse import urlencode
    query = {"msg": message}
    if error:
        query["err"] = "1"
    return RedirectResponse(f"{ROLES[role]['home']}?{urlencode(query)}", status_code=303)


# --- MOIC --------------------------------------------------------------------

async def moic_home(
    request: Request,
    actor: Annotated[str, Depends(require_role("moic"))],
    settings: Annotated[Settings, Depends(get_settings)],
):
    return _open(request, settings, "moic", actor, "moic.html", *_flash(request))


async def moic_approve(
    row_id: int, request: Request,
    actor: Annotated[str, Depends(require_role("moic"))],
    settings: Annotated[Settings, Depends(get_settings)],
    approved_amount: Annotated[str, Form()] = "",
):
    store = StatusStore(settings.database_path)
    row = store.get_row(row_id)
    try:
        if not row:
            raise ValueError("payment row not found")
        amount = int(approved_amount) if approved_amount.strip() else (
            row["claimed_amount"] if row["claimed_amount"] is not None else row["approved_amount"])
        if amount < 0:
            raise ValueError("amount cannot be negative")
        updated = store.advance(
            row_id, expected_stage="moic_pending", new_stage="bam_pending",
            stage_date=today(), remark=f"Approved by {actor}", approved_amount=amount,
        )
    except ValueError as error:
        return _back("moic", f"Error: {error}", True)
    PortalLog(settings.database_path).add(
        "moic", actor, "approved", updated,
        f"{updated['head']} {updated['month']}: approved ₹{updated['approved_amount']}"
        f" (claimed ₹{updated['claimed_amount']}). Sent to payment officer.",
    )
    return _back("moic",
                 f"Approved {updated['asha_id']} {updated['head']} ₹{updated['approved_amount']}. "
                 "The payment officer can now release funding.")


async def moic_reject(
    row_id: int, request: Request,
    actor: Annotated[str, Depends(require_role("moic"))],
    settings: Annotated[Settings, Depends(get_settings)],
    reason: Annotated[str, Form()] = "",
):
    reason = reason.strip()
    try:
        if not reason:
            raise ValueError("a reason is required to reject, so the ASHA can be told why")
        updated = StatusStore(settings.database_path).advance(
            row_id, expected_stage="moic_pending", new_stage="rejected",
            stage_date=today(), remark=reason[:200],
        )
    except ValueError as error:
        return _back("moic", f"Error: {error}", True)
    PortalLog(settings.database_path).add(
        "moic", actor, "rejected", updated,
        f"{updated['head']} {updated['month']}: rejected. Reason: {reason[:200]}",
    )
    return _back("moic",
                 f"Rejected {updated['asha_id']} {updated['head']}. The ASHA will be told the reason.")


async def moic_load_samples(
    request: Request,
    actor: Annotated[str, Depends(require_role("moic"))],
    settings: Annotated[Settings, Depends(get_settings)],
):
    from .samples import load_samples
    try:
        count = load_samples(settings)
        PortalLog(settings.database_path).clear()
    except ValueError as error:
        return _back("moic", f"Error: {error}", True)
    return _back("moic",
                 f"Loaded 3 sample ASHAs with {count} payment rows.")


# --- payment officer ---------------------------------------------------------

async def payment_home(
    request: Request,
    actor: Annotated[str, Depends(require_role("payment"))],
    settings: Annotated[Settings, Depends(get_settings)],
):
    return _open(request, settings, "payment", actor, "payment.html", *_flash(request))


async def payment_pay(
    row_id: int, request: Request,
    actor: Annotated[str, Depends(require_role("payment"))],
    settings: Annotated[Settings, Depends(get_settings)],
    reference: Annotated[str, Form()] = "",
):
    reference = reference.strip()
    try:
        if not reference:
            raise ValueError("enter the payment reference (bank transaction ID) first")
        updated = StatusStore(settings.database_path).advance(
            row_id, expected_stage="bam_pending", new_stage="paid",
            stage_date=today(), remark=f"Ref {reference[:60]}",
        )
    except ValueError as error:
        return _back("payment", f"Error: {error}", True)
    PortalLog(settings.database_path).add(
        "payment", actor, "funding sent", updated,
        f"{updated['head']} {updated['month']}: ₹{updated['approved_amount']} sent to ASHA. "
        f"Reference {reference[:60]}.",
    )
    return _back("payment",
                 f"Funding of ₹{updated['approved_amount']} recorded for {updated['asha_id']}. "
                 "She will see it as paid in the WhatsApp bot.")


router.add_api_route("/moic", moic_home, methods=["GET"], response_class=HTMLResponse)
router.add_api_route("/moic/rows/{row_id}/approve", moic_approve, methods=["POST"], response_class=HTMLResponse)
router.add_api_route("/moic/rows/{row_id}/reject", moic_reject, methods=["POST"], response_class=HTMLResponse)
router.add_api_route("/moic/samples", moic_load_samples, methods=["POST"], response_class=HTMLResponse)
router.add_api_route("/payment", payment_home, methods=["GET"], response_class=HTMLResponse)
router.add_api_route("/payment/rows/{row_id}/pay", payment_pay, methods=["POST"], response_class=HTMLResponse)
router.add_api_route("/logout", logout, methods=["GET", "POST"])
make_login_routes("moic")
make_login_routes("payment")


async def home(request: Request):
    return templates.TemplateResponse(request, "home.html", {}, headers=NO_STORE)


router.add_api_route("/", home, methods=["GET"], response_class=HTMLResponse, include_in_schema=False)
