"""Uttar Pradesh. The only state with working adapters (mock and platform-template file import).

Only facts read from a source (docs/integration/GOVERNMENT_INTEGRATION_RESEARCH.md, section 2 and 3) are marked
verified. The approval chain comes from a technical partner's publication (IHAT), not a
government document, and says so. No scheme identifier or incentive head code was found in any
source, so none is invented: the heads below are `sample` and are never written to
scheme_mappings."""

from .base import NOT_VERIFIED, SAMPLE, VERIFIED, IncentiveHeadEntry, StateProfile, SystemEntry

IHAT = "IHAT description of the UP ASHA Incentive Application (published history; may have changed)"

UTTAR_PRADESH = StateProfile(
    state_code="UP", state_name="Uttar Pradesh", verified=False,
    notice=("Partly verified. The approval chain is from a published description of the UP ASHA Incentive "
            "Application. System interfaces, scheme identifiers and incentive head codes are NOT verified; "
            "head names below are samples."),
    government_systems=(
        SystemEntry("asha_incentive_app", "UP ASHA Incentive Application", "voucher entry and approval",
                    "file_import", VERIFIED, IHAT),
        SystemEntry("bcpm_mis", "BCPM MIS", "block payment sheet and reports", "file_import", VERIFIED,
                    "nhm-bcpm.in menu labels (names only, no data format)"),
        SystemEntry("pfms", "PFMS", "payment processing after BAM upload", "file_import", VERIFIED, IHAT),
        SystemEntry("fams", "UP FAMS", "payment-file acceptance", "none_known", NOT_VERIFIED),
        SystemEntry("ekavach", "eKavach", "worker and claim records", "none_known", NOT_VERIFIED),
        SystemEntry("hfr", "ABDM Health Facility Registry", "facility mapping", "none_known", NOT_VERIFIED),
        SystemEntry("npci", "NPCI payment status", "bank credit status", "none_known", NOT_VERIFIED),
        SystemEntry("bank_response", "Bank payment response", "credit or failure", "file_import", NOT_VERIFIED),
    ),
    payment_application="UP ASHA Incentive Application with PFMS payment (verified only as a published description)",
    approval_hierarchy=("ASHA", "ANM", "BCPM", "MOIC", "BAM"),
    incentive_heads=(
        IncentiveHeadEntry("routine_incentive", "Routine incentives (sample name)", SAMPLE),
        IncentiveHeadEntry("immunisation", "Immunisation (sample name)", SAMPLE),
        IncentiveHeadEntry("institutional_delivery", "Institutional delivery (sample name)", SAMPLE),
    ),
    data_formats=("platform CSV payment-status template (not an official format)",),
    external_connector_types=("file_import", "mock"),
    authentication_method="none documented; file import by an authorised officer",
    payment_status_mappings={
        "ANM_VERIFIED": "anm_verified", "BCPM_VERIFIED": "bcpm_verified", "MOIC_APPROVED": "moic_approved",
        "BAM_PROCESSING_PENDING": "bam_processing_pending", "SENT_TO_PFMS": "sent_to_payment_system",
        "BANK_SUCCESS": "payment_success", "BANK_FAILURE": "payment_failed",
    },
    regional_languages=("hi", "en"),
    reporting_rules={"head_wise": True, "levels": ["state", "division", "district", "block", "asha"],
                     "monetary_unit": "paise"},
    retention_policy={"raw_payload_days": 90, "ledger": "kept; append-only", "personal_fields": "never stored"},
    fact_sources=(IHAT,),
)
