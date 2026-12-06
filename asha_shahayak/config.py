from functools import lru_cache

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration; thresholds are intentionally tunable."""

    database_path: str = "asha_shahayak.sqlite3"
    # Platform database (users, sessions, audit, payment domain). Empty means "use the
    # same SQLite file as database_path", so existing deployments keep working.
    # Set a postgresql:// URL to run the platform tables on PostgreSQL. The legacy
    # chatbot stores (intake, ledger, complaints, registry, officer_status) still use
    # database_path (SQLite) until they are ported.
    database_url: SecretStr = Field(
        SecretStr(""),
        validation_alias=AliasChoices("ASHA_DATABASE_URL", "DATABASE_URL"),
    )
    auto_migrate: bool = True
    # Government integration layer. Comma-separated Fernet keys; the first encrypts, all
    # decrypt (so a key can be rotated). Empty means encryption at rest is unavailable and
    # the layer refuses to store a secret or a raw payload instead of storing it in clear.
    integration_encryption_keys: SecretStr = Field(
        SecretStr(""), validation_alias=AliasChoices("ASHA_INTEGRATION_ENCRYPTION_KEYS")
    )
    # Keyed-hash secret for beneficiary and PFMS identifiers (HMAC-SHA256). Separate from
    # the encryption keys so rotating those does not change every stored hash.
    integration_hash_key: SecretStr = Field(
        SecretStr(""), validation_alias=AliasChoices("ASHA_INTEGRATION_HASH_KEY")
    )
    integration_payload_retention_days: int = 90
    # Days at one stage after which a claim is listed as stuck, per stage code (anm, bcpm, moic, bam,
    # fams, pfms, bank, reconciliation, asha). Missing codes use the defaults in dashboards/stuck_payments.py.
    stuck_after_days: dict[str, int] = Field(default_factory=dict)
    # Calls per minute per caller address on the webhook, import and console endpoints (0 = off).
    # In-process only: see government_integration/rate_limit.py.
    integration_rate_limit_per_minute: int = 120
    registry_csv_path: str = "registry.csv"
    status_csv_path: str = "status.csv"
    confidence_high_threshold: float = 0.9
    confidence_medium_threshold: float = 0.6
    receipt_prefix: str = "ASHA"
    officer_token: str = ""
    api_key: str = ""
    meta_verify_token: str = Field(
        "",
        validation_alias=AliasChoices("ASHA_META_VERIFY_TOKEN", "WHATSAPP_VERIFY_TOKEN"),
    )
    meta_access_token: str = Field(
        "",
        validation_alias=AliasChoices("ASHA_META_ACCESS_TOKEN", "WHATSAPP_ACCESS_TOKEN"),
    )
    meta_phone_number_id: str = Field(
        "",
        validation_alias=AliasChoices("ASHA_META_PHONE_NUMBER_ID", "WHATSAPP_PHONE_NUMBER_ID"),
    )
    meta_app_secret: str = Field(
        "",
        validation_alias=AliasChoices("ASHA_META_APP_SECRET", "WHATSAPP_APP_SECRET"),
    )
    meta_graph_version: str = Field(
        "v20.0",
        validation_alias=AliasChoices("ASHA_META_GRAPH_VERSION", "WHATSAPP_GRAPH_VERSION"),
    )
    sarvam_api_key: str = ""
    sarvam_api_url: str = "https://api.sarvam.ai/speech-to-text"
    session_salt: str = Field(
        "",
        validation_alias=AliasChoices("ASHA_SESSION_SALT", "SESSION_SALT"),
    )

    # --- Authentication and RBAC -------------------------------------------------
    # Signing key for access tokens and dashboard CSRF tokens (>= 32 characters).
    # Without it every login endpoint answers 503: authentication fails closed.
    auth_secret_key: SecretStr = SecretStr("")
    auth_issuer: str = "asha-shahayak"
    access_token_ttl_seconds: int = 15 * 60
    refresh_token_ttl_seconds: int = 7 * 24 * 3600
    dashboard_session_ttl_seconds: int = 8 * 3600
    login_max_failed_attempts: int = 5
    login_lockout_seconds: int = 15 * 60
    password_min_length: int = 12
    # scrypt cost. Defaults follow OWASP (N=2**15, r=8, p=3); tests lower N for speed.
    password_scrypt_n: int = 2**15
    password_scrypt_r: int = 8
    password_scrypt_p: int = 3
    # Browser cookies are Secure unless explicitly disabled for plain-http local runs.
    cookie_secure: bool = True
    # The shared ASHA_OFFICER_TOKEN is still accepted, but only in the
    # `x-officer-token` header (never in a URL), and can be switched off.
    legacy_officer_token_enabled: bool = True
    # The chat demo (/chat, /api/text, /api/voice, /api/health) is off unless enabled,
    # and even then every call needs a signed-in user with the chat permission.
    demo_enabled: bool = False
    # Opt-in sign-in prefill for a demo. Used only when demo_enabled is true AND the named user
    # exists as an active account in the demo state ZZ (see demo_login.py). Never set these on
    # a real deployment.
    demo_login_username: str = ""
    demo_login_password: SecretStr = SecretStr("")
    bootstrap_admin_username: str = ""
    bootstrap_admin_password: SecretStr = SecretStr("")

    # --- Photo claims (a photographed incentive form becomes a claim) -----------------
    # The whole flow is off unless this is true. When off, an image or document message gets
    # a polite "not switched on" reply and nothing is recorded.
    photo_claims_enabled: bool = False
    # Demo rates (A5, A12, A40) exist only while this is true. Never set it on a real deployment:
    # there are no verified rates yet, and without it a form with no verified rate makes no claim.
    demo_mode: bool = False
    # Which reader turns a photo into form fields: sarvam (default), gemini (optional) or mock.
    doc_reader: str = "sarvam"
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = "gemini-2.0-flash"
    # Largest accepted photo or PDF, in bytes.
    photo_max_bytes: int = 5 * 1024 * 1024
    # A value read below this confidence is flagged for the ASHA and the MOIC.
    photo_min_confidence: float = 0.8
    # Give up on the reader after this many seconds (the claim is then not made).
    doc_ai_timeout_seconds: float = 90.0
    doc_ai_poll_seconds: float = 3.0
    # How long the ASHA has to say yes or no to what was read.
    photo_confirm_window_hours: int = 24
    # Encrypted photos and read results are removed after this many days.
    photo_retention_days: int = 90

    # --- Data retention ----------------------------------------------------------
    intake_payload_retention_days: int = 30
    complaint_draft_retention_days: int = 7
    auth_session_retention_days: int = 30
    # Hours between automatic retention runs inside the server; 0 turns them off.
    retention_interval_hours: int = 24

    model_config = SettingsConfigDict(
        env_prefix="ASHA_",
        env_file=".env",
        populate_by_name=True,
    )


def check_demo_mode_safe(settings: Settings) -> None:
    """Refuse to start with the scripted reader and invented demo rates next to real Meta credentials."""
    if settings.demo_mode and settings.photo_claims_enabled and (
            settings.meta_access_token.strip() or settings.meta_phone_number_id.strip()):
        raise RuntimeError(
            "ASHA_DEMO_MODE=1 with ASHA_PHOTO_CLAIMS_ENABLED=1 and real WhatsApp (Meta) credentials is refused: "
            "demo mode invents rates and forms. Unset one of them.")


@lru_cache
def get_settings() -> Settings:
    return Settings()
