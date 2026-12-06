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
    document_reader: str = "sarvam"
    gemini_api_key: SecretStr = SecretStr("")
    document_reader_timeout_seconds: int = 90
    document_reader_poll_interval_seconds: float = 2
    asha_demo_mode: bool = Field(
        False, validation_alias=AliasChoices("ASHA_DEMO_MODE")
    )
    photo_intake_retention_days: int = 30
    allow_duplicate_documents: bool = Field(
        False, validation_alias=AliasChoices("ASHA_ALLOW_DUPLICATE_DOCUMENTS")
    )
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
    # Demo only: with demo_enabled, let /chat work with no sign-in (as a guest that may look up any
    # ASHA ID). Set by `demo-up`. Never turn this on where the data is real.
    demo_open_chat: bool = False
    # Opt-in sign-in prefill for a demo. Used only when demo_enabled is true AND the named user
    # exists as an active account in the demo state ZZ (see demo_login.py). Never set these on
    # a real deployment.
    demo_login_username: str = ""
    demo_login_password: SecretStr = SecretStr("")
    bootstrap_admin_username: str = ""
    bootstrap_admin_password: SecretStr = SecretStr("")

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


@lru_cache
def get_settings() -> Settings:
    return Settings()
