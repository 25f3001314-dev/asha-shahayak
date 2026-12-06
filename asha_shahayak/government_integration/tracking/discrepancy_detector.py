"""Flags things in a claim's evidence that a person should look at. It reports; it never decides."""

from dataclasses import dataclass

from ..tracking.payment_timeline import StageState, Timeline


@dataclass(frozen=True)
class Discrepancy:
    code: str
    severity: str  # info | warning
    message: str


def detect(timeline: Timeline) -> list[Discrepancy]:
    found: list[Discrepancy] = []
    negative = [s for s in timeline.stages[:8] if s.state is StageState.NEGATIVE]
    response = timeline.stage(10)
    if negative and response.outcome == "reached" and response.state in (StageState.REPORTED, StageState.VERIFIED):
        found.append(Discrepancy(
            "success_after_rejection", "warning",
            f"A payment success is reported although stage {negative[0].number} ({negative[0].label}) "
            "was reported as rejected.",
        ))
    successes = {e.external_system for e in timeline.events
                 if not e.is_synthetic and e.event_type == "payment_success"}
    failures = {e.external_system for e in timeline.events
                if not e.is_synthetic and e.event_type in ("payment_failed", "payment_returned")}
    if successes and failures:
        found.append(Discrepancy("source_conflict", "warning",
                                 "Sources disagree: one reports payment success and another failure or return."))
    if response.outcome == "reversed":
        found.append(Discrepancy("reversal", "warning", "A payment was reversed after it was reported."))
    if response.state is StageState.REPORTED and response.outcome == "reached":
        found.append(Discrepancy("unverified_success", "info",
                                 "Payment success is reported but not verified or attested."))
    if timeline.stale:
        found.append(Discrepancy("stale", "info", "The newest real event is old; the status may have changed."))
    if timeline.data_origin == "mixed":
        found.append(Discrepancy("mixed_origin", "info",
                                 "Synthetic and real events exist for this claim. Only real events are used."))
    return found
