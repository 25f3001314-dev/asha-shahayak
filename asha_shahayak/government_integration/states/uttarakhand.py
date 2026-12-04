"""Uttarakhand: a TEMPLATE. Nothing in it is verified. It states what an administrator must establish
with the state before any connector is configured. No URL, scheme identifier or system is claimed."""

from .base import StateProfile

UTTARAKHAND = StateProfile(
    state_code="UK", state_name="Uttarakhand", verified=False,
    notice="TEMPLATE, NOT VERIFIED. No source for Uttarakhand's payment systems, heads or formats was read. "
           "Replace every entry from the state's own documents before use.",
    government_systems=(),
    payment_application="not verified",
    approval_hierarchy=(),
    data_formats=(),
    external_connector_types=("file_import",),
    authentication_method="unknown",
    payment_status_mappings={},
    regional_languages=("hi", "en",),
    reporting_rules={"verified": False},
    retention_policy={"raw_payload_days": 90, "personal_fields": "never stored"},
)
