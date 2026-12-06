"""Opt-in sign-in prefill for demos.

The sign-in form is pre-filled only when ALL of these hold:
  * ASHA_DEMO_ENABLED is true,
  * ASHA_DEMO_LOGIN_USERNAME and ASHA_DEMO_LOGIN_PASSWORD are both set,
  * that user exists, is active, and belongs to the demo state ZZ.
Otherwise nothing is pre-filled. The user still signs in through the normal password check,
cookie and CSRF flow: this only fills two form fields, it never signs anyone in.
"""

import logging

import sqlalchemy as sa

from .config import Settings
from .db.engine import session_scope
from .db.models import User

logger = logging.getLogger(__name__)
DEMO_STATE = "ZZ"


def demo_login_refusal(settings: Settings) -> str | None:
    """Why the prefill is NOT active (None when it is). Returns a reason, never a secret."""
    username = settings.demo_login_username.strip().lower()
    password = settings.demo_login_password.get_secret_value()
    if not username and not password:
        return "not requested"
    if not settings.demo_enabled:
        return "ASHA_DEMO_ENABLED is not true"
    if not username or not password:
        return "ASHA_DEMO_LOGIN_USERNAME and ASHA_DEMO_LOGIN_PASSWORD must both be set"
    try:
        with session_scope(settings) as db:
            user = db.execute(sa.select(User).where(User.username == username)).scalar_one_or_none()
            if user is None:
                return "the named user does not exist"
            if not user.is_active:
                return "the named user is not active"
            if (user.state_code or "").upper() != DEMO_STATE:
                return f"the named user is not a demo (state {DEMO_STATE}) account"
    except Exception:  # a database hiccup must never turn into a prefill
        logger.exception("demo login prefill check failed")
        return "the user check failed"
    return None


def demo_login_prefill(settings: Settings) -> dict[str, str] | None:
    """The two form values, or None. Called for every sign-in page view."""
    if demo_login_refusal(settings) is not None:
        return None
    return {
        "username": settings.demo_login_username.strip().lower(),
        "password": settings.demo_login_password.get_secret_value(),
    }


def log_demo_login_status(settings: Settings) -> None:
    reason = demo_login_refusal(settings)
    if reason is None:
        logger.warning(
            "DEMO LOGIN PREFILL IS ACTIVE: the sign-in page shows the demo account '%s' with "
            "its password filled in. Demo use only; never enable this on a real deployment.",
            settings.demo_login_username.strip().lower(),
        )
    elif reason != "not requested":
        logger.warning("demo login prefill refused: %s", reason)
