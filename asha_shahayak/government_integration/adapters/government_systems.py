"""Connector preparation for FAMS, PFMS, eKavach, ABDM HFR and an NPCI-related status feed.

What is and is not known (docs/integration/GOVERNMENT_INTEGRATION_RESEARCH.md): no public interface
specification for any of these systems was verified. So:

* Every adapter here is a LIVE-mode connector whose honest status is DOCUMENTATION_PENDING.
  Nothing contacts a government system until an administrator has recorded an approved
  interface (endpoints, written authorisation) and moved the connector out of the pending
  statuses. This module never changes a connector's status itself.
* PFMSAdapter implements the eight PFMS operations of the specification as a thin client over
  endpoints the administrator configures from an APPROVED interface document. An operation with
  no configured endpoint returns DOCUMENTATION_PENDING. Payment execution is out of scope:
  `upload_payment_file` always returns NOT_SUPPORTED and every configured endpoint must be
  read-only, so nothing here can initiate a government payment.
* The other four adapters implement configuration validation and health only. Everything else
  is NOT_SUPPORTED.
* Responses coming from the in-repo mock government server are marked `synthetic`. A synthetic
  result can never be evidence of a sandbox or production connection.

Secrets are never held in settings (only `*_ref` names). Aadhaar numbers, phone numbers, full
account numbers and IFSC codes are stripped from every response; only masked references remain.
"""

import ipaddress
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from typing import Any, ClassVar
from urllib.parse import urlsplit

from ...connectors.base import Connector, HealthReport, LiveModeUnavailable
from ...db.enums import ConnectorStatus, SourceMode
from ..core.integration_config import ConfigError, check_no_secrets
from ..sanitize import strip_personal_fields
from ..status import may_contact_external
from ..transports.rest_client import (
    HttpResponse, HttpTransport, RestAuthError, RestClient, RestClientError, RestError, Token,
    TransportTimeout,
)

ENVIRONMENTS = ("sandbox", "production")
MIN_SCHEDULE_MINUTES = 5
_NAME = re.compile(r"^[A-Za-z0-9_.\-/]{1,120}$")
_ENDPOINT_NAME = re.compile(r"^[a-z_]{1,40}$")


@dataclass(frozen=True)
class SystemSpec:
    code: str
    name: str
    status: ConnectorStatus
    reason: str
    purpose: str


SYSTEM_SPECS: dict[str, SystemSpec] = {
    "fams": SystemSpec(
        "fams", "UP FAMS", ConnectorStatus.DOCUMENTATION_PENDING,
        "Whether and how FAMS takes part in the payment chain is not verified, and no interface "
        "document is available to this project.", "payment-file acceptance status"),
    "pfms": SystemSpec(
        "pfms", "PFMS", ConnectorStatus.DOCUMENTATION_PENDING,
        "No PFMS interface (REST, SFTP or file format) is documented to this project. The "
        "PFMS FAQ and public pages were not reachable when this was researched.",
        "payment acknowledgement, payment status and beneficiary validation responses"),
    "ekavach": SystemSpec(
        "ekavach", "eKavach", ConnectorStatus.DOCUMENTATION_PENDING,
        "eKavach was not reachable when this was researched and no interface document exists here.",
        "worker and claim records"),
    "hfr": SystemSpec(
        "hfr", "ABDM Health Facility Registry", ConnectorStatus.DOCUMENTATION_PENDING,
        "HFR documentation answered 403 when this was researched, so its interface is not verified.",
        "facility identifier mapping"),
    "npci": SystemSpec(
        "npci", "NPCI payment status", ConnectorStatus.DOCUMENTATION_PENDING,
        "NPCI documentation answered 403 when this was researched, so no authorised interface is "
        "known.", "bank credit status"),
}


class SettingsProblem(ConfigError):
    pass


# --- configuration validation -------------------------------------------------------------------
def _valid_ip(entry: str) -> bool:
    try:
        ipaddress.ip_network(entry, strict=False)
    except ValueError:
        return False
    return True


def _validate_environment(env: str, section: Any) -> list[str]:
    where, problems = f"environments.{env}", []
    if not isinstance(section, Mapping):
        return [f"{where}: must be an object"]
    url = section.get("base_url")
    if url is not None:
        parts = urlsplit(str(url))
        if parts.scheme != "https" or not parts.hostname:
            problems.append(f"{where}.base_url: must be an https URL")
        elif parts.username or parts.password or parts.query or parts.fragment:
            problems.append(f"{where}.base_url: must not carry credentials, a query or a fragment")
    for key in ("client_id_ref", "client_secret_ref", "username_ref", "private_key_ref", "certificate_ref"):
        if key in section and not _NAME.fullmatch(str(section[key] or "")):
            problems.append(f"{where}.{key}: must be the NAME of a stored secret, not a value")
    whitelist = section.get("ip_whitelist", [])
    if not isinstance(whitelist, list) or not all(isinstance(i, str) and _valid_ip(i) for i in whitelist):
        problems.append(f"{where}.ip_whitelist: must be a list of IP addresses or CIDR ranges")
    sftp = section.get("sftp")
    if sftp is not None:
        if not isinstance(sftp, Mapping) or not str(sftp.get("host", "")).strip():
            problems.append(f"{where}.sftp: needs a host")
        else:
            port = sftp.get("port", 22)
            if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
                problems.append(f"{where}.sftp.port: must be 1 to 65535")
            remote = str(sftp.get("remote_dir", "/"))
            if ".." in remote.split("/"):
                problems.append(f"{where}.sftp.remote_dir: must not contain '..'")
    for key in ("auth_endpoint",):
        value = section.get(key)
        if value is not None and (not str(value).startswith("/") or "://" in str(value) or ".." in str(value)):
            problems.append(f"{where}.{key}: must be a path starting with '/'")
    endpoints = section.get("endpoints", {})
    if not isinstance(endpoints, Mapping):
        problems.append(f"{where}.endpoints: must be an object")
        endpoints = {}
    for name, endpoint in endpoints.items():
        label = f"{where}.endpoints.{name}"
        if not _ENDPOINT_NAME.fullmatch(str(name)) or not isinstance(endpoint, Mapping):
            problems.append(f"{label}: invalid endpoint definition")
            continue
        path = str(endpoint.get("path", ""))
        if not path.startswith("/") or "://" in path or ".." in path:
            problems.append(f"{label}.path: must be a path starting with '/'")
        if str(endpoint.get("method", "GET")).upper() not in ("GET", "POST"):
            problems.append(f"{label}.method: must be GET or POST")
        if endpoint.get("purpose") != "read":
            problems.append(f"{label}.purpose: must be 'read'; payment initiation is not supported")
    return problems


def validate_connector_settings(settings: Mapping[str, Any]) -> list[str]:
    """Every problem with a government connector's non-secret settings (empty list means valid).

    Sandbox and production are separate sections and must not share a URL or a secret name."""
    problems: list[str] = []
    try:
        check_no_secrets(dict(settings))
    except ConfigError as error:
        problems.append(str(error))
    if settings.get("payment_initiation"):
        problems.append("payment_initiation: ASHA Sahayak does not initiate government payments")
    if settings.get("environment", "sandbox") not in ENVIRONMENTS:
        problems.append("environment: must be 'sandbox' or 'production'")
    interval = settings.get("poll_interval_minutes")
    if interval is not None and (not isinstance(interval, int) or isinstance(interval, bool)
                                 or interval < MIN_SCHEDULE_MINUTES):
        problems.append(f"poll_interval_minutes: must be a whole number of at least {MIN_SCHEDULE_MINUTES}")
    environments = settings.get("environments") or {}
    if not isinstance(environments, Mapping):
        return problems + ["environments: must be an object"]
    for env in environments:
        if env not in ENVIRONMENTS:
            problems.append(f"environments.{env}: unknown environment")
        else:
            problems.extend(_validate_environment(env, environments[env]))
    sandbox, production = environments.get("sandbox") or {}, environments.get("production") or {}
    if isinstance(sandbox, Mapping) and isinstance(production, Mapping):
        if sandbox.get("base_url") and sandbox.get("base_url") == production.get("base_url"):
            problems.append("sandbox and production must use different base URLs")
        for key in ("client_id_ref", "client_secret_ref", "private_key_ref", "certificate_ref"):
            if sandbox.get(key) and sandbox.get(key) == production.get(key):
                problems.append(f"sandbox and production must not share {key}")
    return problems


def require_valid_settings(settings: Mapping[str, Any]) -> None:
    problems = validate_connector_settings(settings)
    if problems:
        raise SettingsProblem("; ".join(problems))


def environment_section(settings: Mapping[str, Any], environment: str | None = None) -> dict[str, Any]:
    env = environment or settings.get("environment", "sandbox")
    return dict((settings.get("environments") or {}).get(env) or {})


# --- results -----------------------------------------------------------------------------------
class ResultStatus(StrEnum):
    OK = "ok"
    FAILED = "failed"
    NOT_SUPPORTED = "NOT_SUPPORTED"
    DOCUMENTATION_PENDING = "DOCUMENTATION_PENDING"
    AUTHORIZATION_PENDING = "AUTHORIZATION_PENDING"
    NOT_CONFIGURED = "NOT_CONFIGURED"
    DISABLED = "DISABLED"


@dataclass(frozen=True)
class SystemResult:
    status: ResultStatus
    operation: str
    message: str = ""
    data: Any = None
    synthetic: bool = False
    error_code: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status is ResultStatus.OK

    @property
    def proves_connection(self) -> bool:
        """A synthetic answer proves nothing about a government system."""
        return self.ok and not self.synthetic


_PENDING_RESULT = {
    ConnectorStatus.DOCUMENTATION_PENDING: ResultStatus.DOCUMENTATION_PENDING,
    ConnectorStatus.AUTHORIZATION_PENDING: ResultStatus.AUTHORIZATION_PENDING,
    ConnectorStatus.NOT_CONFIGURED: ResultStatus.NOT_CONFIGURED,
    ConnectorStatus.DISABLED: ResultStatus.DISABLED,
}


def mask_reference(value: Any) -> str | None:
    """'XXXXXX1234': keep only the last four characters of a bank reference."""
    text = re.sub(r"\s", "", str(value or ""))
    return None if not text else "X" * max(len(text) - 4, 0) + text[-4:]


def clean_response(payload: Any) -> Any:
    """Remove personal fields, then reduce any `masked_*` reference to its last four characters."""
    cleaned, _ = strip_personal_fields(payload)

    def mask(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: (mask_reference(v) if str(k).startswith("masked_") else mask(v)) for k, v in node.items()}
        if isinstance(node, list):
            return [mask(item) for item in node]
        return node

    return mask(cleaned)


# --- adapters -----------------------------------------------------------------------------------
class GovernmentSystemAdapter(Connector):
    """Base for the five systems. Supports configuration validation and honest status only."""

    mode: ClassVar[SourceMode] = SourceMode.LIVE
    system: ClassVar[str]
    capabilities: ClassVar[tuple[str, ...]] = ()

    def __init__(
        self, settings: Mapping[str, Any] | None = None, *,
        status: ConnectorStatus | str = ConnectorStatus.DOCUMENTATION_PENDING,
    ) -> None:
        self.settings = dict(settings or {})
        self.connector_status = ConnectorStatus(status)

    @property
    def spec(self) -> SystemSpec:
        return SYSTEM_SPECS[self.system]

    @property
    def environment(self) -> str:
        return self.settings.get("environment", "sandbox")

    def validate_configuration(self) -> list[str]:
        return validate_connector_settings(self.settings)

    def health_check(self) -> HealthReport:
        """Configuration only. Never contacts the external system."""
        problems = self.validate_configuration()
        if problems:
            return HealthReport(False, self.mode, "invalid configuration: " + "; ".join(problems)[:200])
        if not may_contact_external(self.connector_status):
            return HealthReport(False, self.mode, f"{self.connector_status.value}: {self.spec.reason}"[:240])
        return HealthReport(True, self.mode, "configuration is valid; connectivity is tested separately")

    def authenticate(self) -> None:
        raise LiveModeUnavailable(f"{self.spec.name} has no documented authentication: {self.spec.reason}")

    def get_last_sync_status(self, **options: Any) -> Any:
        return {"live_status": self.connector_status.value, "reason": self.spec.reason,
                "system": self.system, "environment": self.environment}


class FamsAdapter(GovernmentSystemAdapter):
    name = "fams"
    system = "fams"


class EkavachAdapter(GovernmentSystemAdapter):
    name = "ekavach"
    system = "ekavach"


class HfrAdapter(GovernmentSystemAdapter):
    name = "hfr"
    system = "hfr"


class NpciStatusAdapter(GovernmentSystemAdapter):
    """Status adapter for bank credit confirmation, only where an authorised interface exists."""

    name = "npci"
    system = "npci"


class _ClientCredentialsProvider:
    """Fetches a token with the client-credentials grant. The id and secret come from
    `secret_provider(name)` at the moment of use and are not kept."""

    def __init__(self, transport: HttpTransport, url: str, secret_provider: Callable[[str], str],
                 timeout: float, clock: Callable[[], datetime]):
        self.transport, self.url, self.secret_provider = transport, url, secret_provider
        self.timeout, self.clock = timeout, clock

    def fetch(self) -> Token:
        from urllib.parse import urlencode

        body = urlencode({"grant_type": "client_credentials", "client_id": self.secret_provider("client_id"),
                          "client_secret": self.secret_provider("client_secret")}).encode()
        try:
            response = self.transport.send(
                "POST", self.url, {"Content-Type": "application/x-www-form-urlencoded",
                                   "Accept": "application/json"}, body, self.timeout)
        except TransportTimeout as error:
            raise RestAuthError("the token endpoint did not answer in time") from error
        if response.status != 200:
            raise RestAuthError(f"the token endpoint answered {response.status}")
        payload = response.json()
        value = payload.get("access_token") if isinstance(payload, dict) else None
        if not value:
            raise RestAuthError("the token response had no access token")
        expires_in = payload.get("expires_in")
        expires_at = self.clock() + timedelta(seconds=int(expires_in)) if isinstance(expires_in, (int, float)) else None
        return Token(str(value), expires_at)


class PfmsAdapter(GovernmentSystemAdapter):
    """The eight PFMS operations, over endpoints taken from an approved interface document.

    `transport` sends the HTTP request (a fake or the mock server in tests). `secret_provider`
    maps "client_id" / "client_secret" to the stored values at the moment of use."""

    name = "pfms"
    system = "pfms"
    capabilities = ("get_access_token", "refresh_token", "submit_authorized_request", "check_submission_status",
                    "fetch_payment_response", "fetch_beneficiary_validation", "reconcile_transactions")

    def __init__(
        self, settings: Mapping[str, Any] | None = None, *,
        status: ConnectorStatus | str = ConnectorStatus.DOCUMENTATION_PENDING,
        transport: HttpTransport | None = None,
        secret_provider: Callable[[str], str] | None = None,
        timeout: float = 10.0, max_retries: int = 2, sleep: Callable[[float], None] = lambda _s: None,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        super().__init__(settings, status=status)
        self.transport, self.secret_provider = transport, secret_provider
        self.timeout, self.max_retries, self._sleep, self._clock = timeout, max_retries, sleep, clock
        self._client: RestClient | None = None

    # --- plumbing ---------------------------------------------------------------------------
    @property
    def synthetic(self) -> bool:
        return bool(getattr(self.transport, "synthetic", False))

    def _result(self, operation: str, status: ResultStatus, message: str = "", **kw: Any) -> SystemResult:
        return SystemResult(status, operation, message, synthetic=self.synthetic, **kw)

    def _gate(self, operation: str) -> SystemResult | None:
        """Why this operation cannot run now, or None when it may."""
        pending = _PENDING_RESULT.get(self.connector_status)
        if pending is not None:
            return self._result(operation, pending, f"{self.connector_status.value}: {self.spec.reason}")
        problems = self.validate_configuration()
        if problems:
            return self._result(operation, ResultStatus.FAILED, "; ".join(problems)[:240], error_code="invalid_configuration")
        if self.transport is None or self.secret_provider is None:
            return self._result(operation, ResultStatus.NOT_CONFIGURED, "no transport or credentials are wired in")
        section = environment_section(self.settings)
        if not section.get("base_url"):
            return self._result(operation, ResultStatus.NOT_CONFIGURED, f"no {self.environment} base_url is configured")
        return None

    def _endpoint(self, operation: str, name: str) -> dict[str, Any] | SystemResult:
        endpoint = (environment_section(self.settings).get("endpoints") or {}).get(name)
        if not endpoint:
            return self._result(operation, ResultStatus.DOCUMENTATION_PENDING,
                                f"no approved '{name}' endpoint is configured for {self.environment}")
        return dict(endpoint)

    def _rest(self) -> RestClient:
        if self._client is None:
            section = environment_section(self.settings)
            auth = section.get("auth_endpoint")
            provider = None
            if auth:
                provider = _ClientCredentialsProvider(
                    self.transport, section["base_url"].rstrip("/") + auth, self.secret_provider,  # type: ignore[arg-type]
                    self.timeout, self._clock)
            self._client = RestClient(
                self.transport, section["base_url"], connector_status=self.connector_status,  # type: ignore[arg-type]
                token_provider=provider, timeout=self.timeout, max_retries=self.max_retries,
                sleep=self._sleep, clock=self._clock)
        return self._client

    def _failure(self, operation: str, error: Exception) -> SystemResult:
        if isinstance(error, RestAuthError):
            code = "authentication_failed"
        elif isinstance(error, RestClientError):
            code = "request_rejected"
        else:
            code = "unavailable"
        return self._result(operation, ResultStatus.FAILED, str(error)[:200], error_code=code)

    def _call(self, operation: str, endpoint_name: str, *, params: Mapping[str, str] | None = None,
              body: Any = None) -> SystemResult:
        blocked = self._gate(operation)
        if blocked is not None:
            return blocked
        endpoint = self._endpoint(operation, endpoint_name)
        if isinstance(endpoint, SystemResult):
            return endpoint
        path = str(endpoint["path"])
        for key, value in (params or {}).items():
            path = path.replace("{" + key + "}", str(value))
        if "{" in path:
            return self._result(operation, ResultStatus.FAILED, "a required path parameter is missing",
                                error_code="bad_request")
        try:
            response = self._rest().request(str(endpoint.get("method", "GET")).upper(), path, json_body=body)
            data = clean_response(response.json())
        except RestError as error:
            return self._failure(operation, error)
        return self._result(operation, ResultStatus.OK, data=data)

    # --- the specified operations -----------------------------------------------------------
    def get_access_token(self) -> SystemResult:
        """Obtain a token. The token stays inside the client; only its expiry is reported."""
        blocked = self._gate("get_access_token")
        if blocked is not None:
            return blocked
        if not environment_section(self.settings).get("auth_endpoint"):
            return self._result("get_access_token", ResultStatus.DOCUMENTATION_PENDING,
                                "no approved authentication endpoint is configured")
        try:
            client = self._rest()
            client._bearer()
        except RestError as error:
            return self._failure("get_access_token", error)
        return self._result("get_access_token", ResultStatus.OK, data=self._token_info(client))

    def refresh_token(self) -> SystemResult:
        blocked = self._gate("refresh_token")
        if blocked is not None:
            return blocked
        if not environment_section(self.settings).get("auth_endpoint"):
            return self._result("refresh_token", ResultStatus.DOCUMENTATION_PENDING,
                                "no approved authentication endpoint is configured")
        try:
            client = self._rest()
            client._bearer(refresh=True)
        except RestError as error:
            return self._failure("refresh_token", error)
        return self._result("refresh_token", ResultStatus.OK, data=self._token_info(client))

    @staticmethod
    def _token_info(client: RestClient) -> dict[str, Any]:
        token = client._token
        return {"obtained": token is not None,
                "expires_at": token.expires_at.isoformat() if token and token.expires_at else None}

    def submit_authorized_request(self, endpoint: str, *, params: Mapping[str, str] | None = None,
                                  body: Any = None) -> SystemResult:
        """Call one configured, read-only endpoint by name. Free-form URLs are not accepted."""
        if not _ENDPOINT_NAME.fullmatch(endpoint or ""):
            return self._result("submit_authorized_request", ResultStatus.FAILED, "invalid endpoint name",
                                error_code="bad_request")
        return self._call("submit_authorized_request", endpoint, params=params, body=body)

    def upload_payment_file(self, *_args: Any, **_kwargs: Any) -> SystemResult:
        return self._result(
            "upload_payment_file", ResultStatus.NOT_SUPPORTED,
            "ASHA Sahayak tracks and explains payments; it does not execute or upload them. "
            "Uploads happen in the government's own system by the authorised officer.")

    def check_submission_status(self, reference: str) -> SystemResult:
        return self._call("check_submission_status", "submission_status", params={"reference": reference})

    def fetch_payment_response(self, reference: str) -> SystemResult:
        return self._call("fetch_payment_response", "payment_response", params={"reference": reference})

    def fetch_beneficiary_validation(self, beneficiary_refs: list[str]) -> SystemResult:
        """Official beneficiary references only. Aadhaar numbers and bank numbers are refused."""
        if not beneficiary_refs or any(not _NAME.fullmatch(str(r)) or re.fullmatch(r"\d{9,}", str(r))
                                       for r in beneficiary_refs):
            return self._result("fetch_beneficiary_validation", ResultStatus.FAILED,
                                "send official beneficiary references, never an Aadhaar or account number",
                                error_code="bad_request")
        return self._call("fetch_beneficiary_validation", "beneficiary_validation",
                          body={"beneficiary_refs": list(beneficiary_refs)})

    def reconcile_transactions(self, expected: list[Mapping[str, Any]],
                               observed: list[Mapping[str, Any]]) -> SystemResult:
        """Compare what we expected with what a payment response said, by reference and amount in
        paise. A local calculation: it contacts nothing and changes nothing."""
        seen = {str(o.get("reference")): o for o in observed if o.get("reference")}
        matched, mismatched, missing = [], [], []
        for item in expected:
            ref = str(item.get("reference"))
            other = seen.pop(ref, None)
            if other is None:
                missing.append(ref)
            elif other.get("amount_paise") == item.get("amount_paise"):
                matched.append(ref)
            else:
                mismatched.append({"reference": ref, "expected_paise": item.get("amount_paise"),
                                   "observed_paise": other.get("amount_paise")})
        return self._result("reconcile_transactions", ResultStatus.OK, data={
            "matched": matched, "mismatched": mismatched, "missing_in_response": missing,
            "unexpected_in_response": sorted(seen)})

    # --- generic Connector contract ---------------------------------------------------------
    def authenticate(self) -> None:
        result = self.get_access_token()
        if not result.ok:
            raise LiveModeUnavailable(f"pfms authentication: {result.status.value} {result.message}")

    def fetch_payment_responses(self, **options: Any):
        from ...connectors.base import NotSupported

        raise NotSupported("pfms payment responses are fetched one reference at a time with fetch_payment_response")


ADAPTERS: dict[str, type[GovernmentSystemAdapter]] = {
    "fams": FamsAdapter, "pfms": PfmsAdapter, "ekavach": EkavachAdapter, "hfr": HfrAdapter,
    "npci": NpciStatusAdapter,
}


def seed_government_system_rows(service, state_code: str | None = None, systems: tuple[str, ...] | None = None) -> list:
    """Create the LIVE connector rows (idempotent) at their honest pending status."""
    existing = {c.connector_code for c in service.list()}
    created = []
    for code in systems or tuple(SYSTEM_SPECS):
        spec = SYSTEM_SPECS[code]
        if code not in existing:
            row = service.create(code, spec.name, SourceMode.LIVE, state_code=state_code, initial_status=spec.status)
            row.status_reason = spec.reason[:240]
            created.append(row)
    return created


__all__ = [
    "ADAPTERS", "EkavachAdapter", "FamsAdapter", "GovernmentSystemAdapter", "HfrAdapter", "NpciStatusAdapter",
    "PfmsAdapter", "ResultStatus", "SYSTEM_SPECS", "SystemResult", "SettingsProblem", "clean_response",
    "environment_section", "mask_reference", "require_valid_settings", "seed_government_system_rows",
    "validate_connector_settings",
]
