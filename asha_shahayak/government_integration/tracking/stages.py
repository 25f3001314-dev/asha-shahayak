"""The eleven payment stages and how a ledger event maps onto one.

The stages are the specification's, not a claim that every system shows every stage. The IHAT
page only documents ANM -> BCPM -> MOIC -> BAM -> BAM uploads the sheet to PFMS; whether a
state's FAMS or bank feed reports a stage is unverified, so a stage with no evidence is
UNKNOWN and is never filled in from a neighbouring stage.
"""

from dataclasses import dataclass

STAGES: tuple[tuple[int, str, str], ...] = (
    (1, "activity_recorded", "Activity recorded"),
    (2, "voucher_submitted", "Voucher submitted"),
    (3, "anm_verified", "ANM verified"),
    (4, "bcpm_entered_claim", "BCPM entered claim"),
    (5, "moic_approved", "MOIC approved"),
    (6, "bam_processed", "BAM processed financial record"),
    (7, "fams_decision", "FAMS accepted or rejected"),
    (8, "pfms_decision", "PFMS accepted or rejected"),
    (9, "payment_instruction_processed", "Payment instruction processed"),
    (10, "bank_response_received", "Bank or payment response received"),
    (11, "transaction_reconciled", "Transaction reconciled"),
)

# Outcomes. REACHED and the negative ones all mean "a source reported this"; whether the
# report is authoritative is a separate field on the stage.
REACHED, REJECTED, FAILED, RETURNED, REVERSED = "reached", "rejected", "failed", "returned", "reversed"
NEGATIVE = frozenset({REJECTED, FAILED, RETURNED, REVERSED})

# (event_type or new_status marker) -> (stage number, outcome). `status_observed` events carry
# one of the marker words in `new_status`; a correction names its corrected status the same way.
_BY_NAME: dict[str, tuple[int, str]] = {
    "activity_reported": (1, REACHED),
    "claim_submitted": (2, REACHED),
    "claim_verified": (3, REACHED),
    "anm_rejected": (3, REJECTED),
    "bcpm_entered": (4, REACHED),
    "bcpm_rejected": (4, REJECTED),
    "claim_approved": (5, REACHED),
    "moic_approved": (5, REACHED),
    "claim_rejected": (5, REJECTED),
    "moic_rejected": (5, REJECTED),
    "bam_processed": (6, REACHED),
    "fams_accepted": (7, REACHED),
    "fams_rejected": (7, REJECTED),
    "pfms_accepted": (8, REACHED),
    "pfms_rejected": (8, REJECTED),
    "payment_processing": (9, REACHED),
    "payment_success": (10, REACHED),
    "payment_failed": (10, FAILED),
    "payment_returned": (10, RETURNED),
    "payment_reversed": (10, REVERSED),
    "reconciled": (11, REACHED),
}

#: Words a source may report in `new_status`. Anything else is kept but maps to no stage.
STAGE_MARKERS = frozenset(_BY_NAME)


@dataclass(frozen=True)
class StageHit:
    number: int
    outcome: str


def stage_for(event_type: str, new_status: str | None) -> StageHit | None:
    """Which stage an event is evidence for, or None (an event that is not a stage, for
    example `sent_to_payment_system` or an unrecognised status word)."""
    marker = (new_status or "").lower()
    if marker in _BY_NAME:
        hit = _BY_NAME[marker]
    elif event_type in ("status_observed", "correction"):
        hit = None
    else:
        hit = _BY_NAME.get(event_type)
    return StageHit(*hit) if hit else None
