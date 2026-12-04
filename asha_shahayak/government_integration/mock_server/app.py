"""Mock government server (FastAPI). Synthetic data only.

Endpoints (the shapes are this project's own invention, NOT a government specification):

  POST /oauth/token                       client-credentials grant, tokens expire
  GET  /api/submissions/{reference}       submission status
  GET  /api/payment-responses/{reference} payment response (masked account only)
  POST /api/beneficiary-validation        validation of official beneficiary references
  POST /_control                          change behaviour: mode, token lifetime

Modes: ok, error (HTTP 500), unauthorized (401 on API calls), rate_limited (429), timeout (the
in-process transport raises a timeout; a real server sleeps `delay_seconds`).
"""

import asyncio
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from fastapi import Depends, FastAPI, Form, Header, HTTPException, Request
from pydantic import BaseModel

#: Reserved, never-resolving host name used for mock URLs.
MOCK_BASE_URL = "https://mock-government.invalid"
SYNTHETIC = "SYNTHETIC DEMONSTRATION DATA - NOT A REAL RECORD"
CLIENT_ID, CLIENT_SECRET = "mock-client-id", "mock-client-secret"

_SUBMISSIONS = {
    "SYN-SUB-001": {"status": "ACCEPTED"},
    "SYN-SUB-002": {"status": "REJECTED", "reason_code": "SYN-E01"},
}
_PAYMENTS = {
    "SYN-PAY-001": {"status": "CREDITED", "amount_paise": 150000, "masked_account": "XXXXXX4321"},
    "SYN-PAY-002": {"status": "FAILED", "amount_paise": 90000, "masked_account": "XXXXXX8765",
                    "reason_code": "SYN-E02"},
}
_BENEFICIARIES = {"SYN-BEN-001": "VALID", "SYN-BEN-002": "INVALID"}


@dataclass
class MockGovernmentState:
    mode: str = "ok"
    token_ttl_seconds: int = 3600
    delay_seconds: float = 5.0
    tokens: dict[str, datetime] = field(default_factory=dict)
    token_requests: int = 0
    api_requests: int = 0
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)

    @property
    def synthetic(self) -> bool:
        return True


class Control(BaseModel):
    mode: str | None = None
    token_ttl_seconds: int | None = None
    expire_all_tokens: bool = False


def create_mock_app(state: MockGovernmentState | None = None) -> FastAPI:
    state = state or MockGovernmentState()
    app = FastAPI(title="Mock government server (synthetic)", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.mock = state

    async def authorised(authorization: str | None = Header(default=None)) -> None:
        state.api_requests += 1
        if state.mode == "timeout":
            await asyncio.sleep(state.delay_seconds)
        if state.mode == "error":
            raise HTTPException(500, "mock failure")
        if state.mode == "rate_limited":
            raise HTTPException(429, "mock rate limit")
        if state.mode == "unauthorized":
            raise HTTPException(401, "mock unauthorised")
        scheme, _, value = (authorization or "").partition(" ")
        expiry = state.tokens.get(value) if scheme.lower() == "bearer" else None
        if expiry is None or expiry <= state.now():
            raise HTTPException(401, "token missing or expired")

    @app.post("/oauth/token")
    async def token(grant_type: str = Form(), client_id: str = Form(), client_secret: str = Form()) -> dict:
        state.token_requests += 1
        if state.mode == "error":
            raise HTTPException(500, "mock failure")
        if grant_type != "client_credentials" or client_id != CLIENT_ID or client_secret != CLIENT_SECRET:
            raise HTTPException(401, "invalid client")
        value = secrets.token_urlsafe(24)
        state.tokens[value] = state.now() + timedelta(seconds=state.token_ttl_seconds)
        return {"access_token": value, "token_type": "Bearer", "expires_in": state.token_ttl_seconds}

    @app.get("/api/submissions/{reference}", dependencies=[Depends(authorised)])
    async def submission(reference: str) -> dict:
        if reference not in _SUBMISSIONS:
            raise HTTPException(404, "unknown reference")
        return {"reference": reference, **_SUBMISSIONS[reference], "notice": SYNTHETIC}

    @app.get("/api/payment-responses/{reference}", dependencies=[Depends(authorised)])
    async def payment(reference: str) -> dict:
        if reference not in _PAYMENTS:
            raise HTTPException(404, "unknown reference")
        # A real response may carry a full account number; the mock includes one so that tests
        # prove the client strips it. It is a made-up number.
        return {"reference": reference, **_PAYMENTS[reference], "account_number": "000011112222",
                "notice": SYNTHETIC}

    @app.post("/api/beneficiary-validation", dependencies=[Depends(authorised)])
    async def validation(request: Request) -> dict:
        body = await request.json()
        refs = body.get("beneficiary_refs") if isinstance(body, dict) else None
        if not isinstance(refs, list) or not refs:
            raise HTTPException(422, "beneficiary_refs required")
        return {"results": [{"beneficiary_ref": r, "status": _BENEFICIARIES.get(r, "NOT_FOUND")} for r in refs],
                "notice": SYNTHETIC}

    @app.post("/_control")
    async def control(change: Control) -> dict:
        if change.mode is not None:
            if change.mode not in ("ok", "error", "unauthorized", "rate_limited", "timeout"):
                raise HTTPException(422, "unknown mode")
            state.mode = change.mode
        if change.token_ttl_seconds is not None:
            state.token_ttl_seconds = change.token_ttl_seconds
        if change.expire_all_tokens:
            state.tokens = {k: state.now() - timedelta(seconds=1) for k in state.tokens}
        return {"mode": state.mode, "token_ttl_seconds": state.token_ttl_seconds, "notice": SYNTHETIC}

    return app
