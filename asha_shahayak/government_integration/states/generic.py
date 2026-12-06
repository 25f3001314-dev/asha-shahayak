"""Generic: a state-independent starting point. Nothing in it is verified. It states what an administrator must establish
with the state before any connector is configured. No URL, scheme identifier or system is claimed."""

from .base import StateProfile

GENERIC = StateProfile(
    state_code="GEN", state_name="Generic", verified=False,
    notice="TEMPLATE, NOT VERIFIED. No source for any state's payment systems, heads or formats was read. "
           "Replace every entry from the state's own documents before use.",
    government_systems=(),
    payment_application="not verified",
    approval_hierarchy=(),
    data_formats=(),
    external_connector_types=("file_import",),
    authentication_method="unknown",
    payment_status_mappings={},
    regional_languages=("en",),
    reporting_rules={"verified": False},
    retention_policy={"raw_payload_days": 90, "personal_fields": "never stored"},
)
