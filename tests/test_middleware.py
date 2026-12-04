import re

import sqlalchemy as sa

from asha_shahayak.db.engine import session_scope
from asha_shahayak.db.enums import Role
from asha_shahayak.db.models import AuditEvent

from .conftest import TEST_PASSWORD

HEX32 = re.compile(r"^[0-9a-f]{32}$")


async def test_every_response_carries_a_request_id_and_security_headers(client):
    response = await client.get("/dashboard")
    assert HEX32.match(response.headers["x-request-id"])
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"


async def test_a_well_formed_inbound_request_id_is_kept(client):
    response = await client.get("/dashboard", headers={"x-request-id": "trace-abc-12345"})
    assert response.headers["x-request-id"] == "trace-abc-12345"


async def test_a_malformed_inbound_request_id_is_replaced(client):
    for hostile in ("short", "has spaces in it!!", "x" * 200, "line\\nbreak-0000"):
        response = await client.get("/dashboard", headers={"x-request-id": hostile})
        assert HEX32.match(response.headers["x-request-id"]), hostile


async def test_audit_rows_record_the_request_id_of_the_call_that_caused_them(client, settings, make_user):
    username = make_user(Role.BCPM)
    response = await client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": TEST_PASSWORD},
        headers={"x-request-id": "login-request-0001"},
    )
    assert response.status_code == 200
    with session_scope(settings) as db:
        ids = list(db.scalars(sa.select(AuditEvent.request_id).where(AuditEvent.action == "auth.login")))
    assert "login-request-0001" in ids
