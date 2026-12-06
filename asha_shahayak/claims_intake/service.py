"""The one entry point for photo claims: photo -> reader -> checks -> wait for yes -> claim.

WhatsApp and the browser demo bot both call `PhotoClaimService`, so the demo runs the real
pipeline and not a second, pretend one.

Guarantees (each has a test):
* Off unless ASHA_PHOTO_CLAIMS_ENABLED. Off means a polite reply and nothing recorded.
* A claim exists only after the ASHA's explicit yes, and never from a form the checks stopped.
* One message id is one submission, and one confirming message id is one confirmation:
  delivering either twice never reads, asks or records twice.
* Fail closed: a reader error, a missing key, a failed check, a refused claim or any unexpected
  error leaves no activity and no claim. The ASHA gets a short sentence saying nothing was recorded.
* The claim is made by a limited service account, never by the ASHA's own login, and only for
  the ASHA the caller's registry binding names. The account holds CLAIMS_RECORD and nothing else,
  and the officers' maker-checker rule treats it as the maker, so a BCPM can still enter the claim.
* Nothing here writes a payment or any paid amount.

The caller passes `bound_asha_id`: the ASHA ID the registry bound to the sender's phone (or the
signed-in demo user's own ID). It is never taken from the photo.

Mapping to claims_service (a design choice, see .kiro/specs/asha-photo-claims/design.md):
`ActivityType` is a closed set of ten and `build_claim` prices one unit per activity, but a form
line is `units x rate` under a serial (A5, A12...). Each form line is therefore recorded as one
`other_approved` activity (so the evidence, audit and maker-checker rows are the normal ones) and
becomes one claim item with `quantity = units`. The multiplication is done in `validation.py`, in
integer paise, and the item stores it with its evidence.
"""

import hashlib
import logging
import uuid
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Callable

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from ..audit import record_audit
from ..auth.permissions import Permission
from ..auth.principal import Principal
from ..claims_service import service as claims
from ..claims_service.service import ClaimError
from ..config import Settings
from ..db.enums import (
    ActivityType, ClaimSource, ClaimStatus, ConfigStatus, PhotoSubmissionStatus, RateSource, RateType, Role,
)
from ..db.models import Claim, ClaimItem, IncentiveHead, PhotoClaimSubmission, RateCardVersion, User, Worker
from ..government_integration.core.crypto import CryptoUnavailable
from ..government_integration.dashboards.worker_access import worker_for_registered_asha_id
from . import messages
from .readers import DocumentReader, ExtractedForm, ReaderError, build_reader, sniff_media_type
from .store import (
    alias_table, awaiting_submission, beneficiary_ref, load_result, save_result, store_photo,
)
from .validation import RateCard, ValidationResult, Verdict, active_rate_card, validate_form

logger = logging.getLogger(__name__)

#: channel -> the name of the limited service account and of the `auth_method` it acts with.
CHANNELS = {"whatsapp": "whatsapp-intake", "demo-bot": "demo-bot"}
_SERVICE_ASHA_ID = "SERVICE-{}"
_RATE_EFFECTIVE_FROM = date(2020, 1, 1)


@dataclass
class IntakeOutcome:
    """What the caller sends back to the ASHA, and what it may record about the message."""

    status: str  # disabled, unknown_worker, unsupported, too_large, storage_down, read_failed,
    #              incomplete, awaiting_confirmation, declined, confirmed, failed, nothing_pending,
    #              ask_again
    reply: str
    submission_id: uuid.UUID | None = None
    claim_id: uuid.UUID | None = None
    verdict: str | None = None
    duplicate: bool = False
    issues: list[dict] = field(default_factory=list)

    @property
    def recorded_nothing(self) -> bool:
        return self.claim_id is None


# --- the limited account that makes the claim -------------------------------------------------
def _service_user(db: Session, channel: str) -> User:
    username = CHANNELS[channel]
    user = db.scalar(sa.select(User).where(User.username == username))
    if user is None:
        # A real users row (audit and maker-checker rest on actor_user_id) that nobody can sign in
        # to: inactive, and a password hash no password can match.
        user = User(username=username, display_name=f"{channel} intake (service account)", password_hash="!",
                    role=Role.ASHA.value, asha_id=_SERVICE_ASHA_ID.format(username.upper()), is_active=False)
        db.add(user)
        db.flush()
    return user


def intake_principal(db: Session, worker: Worker, channel: str) -> Principal:
    """A principal that can record work and build a claim for exactly this worker, and do nothing
    else. Built per request from the registry-bound worker, never from request input."""
    user = _service_user(db, channel)
    return Principal(
        username=user.username, role=Role.ASHA, permissions=frozenset({Permission.CLAIMS_RECORD}),
        auth_method=CHANNELS[channel], user_id=user.id, state_code=worker.state_code, asha_id=worker.asha_id)


# --- rate rows the claim items point at -------------------------------------------------------
def _ensure_rate_rows(db: Session, rates: RateCard, serials: set[str], approver: User, now: datetime):
    """The head and rate version for each serial. Demo rates are stored as SAMPLE_ONLY rows, so
    every reader of the claim sees they are not official (the approver is the inactive service
    account, which records who wrote the row, not an approval). A changed demo rate retires the old
    demo row and adds a new version. A differing OFFICIAL rate is a refusal (rate versions are immutable)."""
    found: dict[str, tuple[IncentiveHead, RateCardVersion]] = {}
    for serial in sorted(serials):
        entry = rates.get(serial)
        if entry is None:
            raise ClaimError("rate_unverified", "no verified rate for this line", 422)
        head = db.scalar(sa.select(IncentiveHead).where(
            IncentiveHead.state_code == "ALL", IncentiveHead.code == f"FORM-{serial}"))
        if head is None:
            head = IncentiveHead(code=f"FORM-{serial}", name=f"Incentive form line {serial}", scheme_code="PHOTO-FORM",
                                 state_code="ALL", description="Line of the monthly incentive form, from a photo claim.")
            db.add(head)
            db.flush()
        rate = db.scalar(sa.select(RateCardVersion).where(
            RateCardVersion.incentive_head_id == head.id, RateCardVersion.status == ConfigStatus.ACTIVE.value,
        ).order_by(RateCardVersion.version_no.desc()).limit(1))
        if rate is not None and rate.source_type == RateSource.SAMPLE_ONLY.value \
                and rate.rate_amount_paise != entry.rate_paise:
            # A changed demo rate supersedes the old demo row (retired, never edited). Earlier
            # claims keep pointing at the version they were priced with.
            rate.status = ConfigStatus.RETIRED.value
            db.flush()
            rate = None
        if rate is None:
            number = (db.scalar(sa.select(sa.func.max(RateCardVersion.version_no)).where(
                RateCardVersion.incentive_head_id == head.id)) or 0) + 1
            rate = RateCardVersion(
                incentive_head_id=head.id, version_no=number, rate_amount_paise=entry.rate_paise,
                rate_type=RateType.PER_UNIT.value, effective_from=_RATE_EFFECTIVE_FROM,
                source_type=RateSource.SAMPLE_ONLY.value, source_ref=f"{entry.basis} rate, not official",
                status=ConfigStatus.ACTIVE.value, approved_by_user_id=approver.id, approved_at=now)
            db.add(rate)
            db.flush()
        elif rate.rate_amount_paise != entry.rate_paise or rate.source_type == RateSource.OFFICIAL.value:
            raise ClaimError("rate_conflict", "the stored rate differs from the rate in use", 409)
        found[serial] = (head, rate)
    return found


def _write_claim(db: Session, settings: Settings, principal: Principal, worker: Worker,
                 submission: PhotoClaimSubmission, result: ValidationResult, rates: RateCard,
                 now: datetime) -> Claim:
    """Record each form line as work and build the month's claim (or rebuild a returned one and
    send it back to the ANM). Raises ClaimError on any refusal; the caller rolls back."""
    year, month = result.year, result.month
    existing = db.scalar(sa.select(Claim).where(
        Claim.worker_id == worker.id, Claim.period_year == year, Claim.period_month == month))
    if existing is not None and existing.status != ClaimStatus.RETURNED_FOR_CORRECTION.value:
        raise ClaimError("claim_exists", "a claim for this month already exists", 409)

    rows = [r for r in result.rows if r.units > 0]
    if not rows:
        raise ClaimError("no_rows", "nothing to claim", 422)
    heads = _ensure_rate_rows(db, rates, {r.serial for r in rows}, _service_user(db, submission.channel), now)
    on = min(date(year, month, monthrange(year, month)[1]), now.date())

    activities = {}
    for row in rows:
        recorded = claims.record_activity(
            db, principal, worker, activity_type=ActivityType.OTHER_APPROVED.value, activity_date=on,
            beneficiary_ref=beneficiary_ref(settings, f"{worker.asha_id}|{year}-{month:02d}|{row.serial}"),
            evidence_ref=f"photo:{submission.id}")
        activities[row.serial] = recorded.activity

    created = existing is None
    if created:
        claim = Claim(
            claim_number=f"CLM-{worker.state_code}-{year}{month:02d}-{uuid.uuid4().hex[:8].upper()}",
            worker_id=worker.id, state_code=worker.state_code, period_year=year, period_month=month,
            claim_source=ClaimSource.ASHA_SUBMITTED.value, status=ClaimStatus.ANM_VERIFICATION_PENDING.value,
            submitted_at=now, status_changed_at=now, idempotency_key=f"build:{worker.id}:{year}-{month:02d}")
        db.add(claim)
        db.flush()
    else:
        claim = existing
        for item in db.scalars(sa.select(ClaimItem).where(ClaimItem.claim_id == claim.id, ClaimItem.status == "active")):
            item.status = "cancelled"
        db.flush()
    for row in rows:
        head, rate = heads[row.serial]
        db.add(ClaimItem(
            claim_id=claim.id, activity_id=activities[row.serial].id, incentive_head_id=head.id,
            rate_card_version_id=rate.id, quantity=row.units, unit_rate_paise=row.rate_paise,
            calculated_amount_paise=row.units * row.rate_paise, is_official_rate=False,
            calculation_evidence={
                "formula": "rate x units (one line of the incentive form)", "units": row.units,
                "rate_paise": row.rate_paise, "rate_source": RateSource.SAMPLE_ONLY.value,
                "rate_is_official": False, "rate_basis": row.rate_basis, "form_serial": row.serial,
                "form_line": row.row, "read_amount_paise": row.read_amount_paise,
                "flags": list(row.flags), "photo_submission_id": str(submission.id),
                "confidence": row.confidence,
            }))
    db.flush()
    claims._retotal(db, claim)
    record_audit(db, action="claims.claim_built", principal=principal, resource_type="claim", resource_id=str(claim.id),
                 detail={"claim_number": claim.claim_number, "added": len(rows), "cancelled": 0, "created": created,
                         "source": "photo"})
    db.flush()
    if not created:
        claims.resubmit(db, principal, claim, remarks="corrected form photo")
    return claim


class PhotoClaimService:
    def __init__(self, settings: Settings, reader: DocumentReader | None = None, *,
                 clock: Callable[[], datetime] | None = None):
        self.settings = settings
        self._reader = reader
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    # -- helpers
    def _now(self) -> datetime:
        return self._clock()

    def _worker(self, db: Session, bound_asha_id: str | None) -> Worker | None:
        return worker_for_registered_asha_id(db, bound_asha_id)

    def _rates(self, db: Session) -> RateCard:
        return active_rate_card(self.settings, alias_table(db))

    def _validate(self, db: Session, worker: Worker, form: ExtractedForm, now: datetime) -> ValidationResult:
        status = None
        if form.year and form.month:
            status = db.scalar(sa.select(Claim.status).where(
                Claim.worker_id == worker.id, Claim.period_year == form.year, Claim.period_month == form.month))
        return validate_form(
            form, rates=self._rates(db), bound_asha_id=worker.asha_id, today=now.date(),
            min_confidence=self.settings.photo_min_confidence, existing_claim_status=status)

    def _duplicate(self, submission: PhotoClaimSubmission) -> IntakeOutcome:
        stored = load_result(self.settings, submission)
        reply = (stored.reply if stored and stored.reply else None) or messages.ALREADY_SEEN
        return IntakeOutcome(submission.status, reply, submission.id, submission.claim_id, submission.verdict,
                             duplicate=True, issues=[i.as_dict() for i in stored.validation.issues]
                             if stored and stored.validation else [])

    # -- a photo arrives
    def submit_photo(self, db: Session, *, channel: str, message_id: str, bound_asha_id: str | None,
                     content: bytes) -> IntakeOutcome:
        """Read and check a photo and ask the ASHA to confirm. Nothing is recorded as a claim.
        Commits the submission before the reader runs, so a retried message finds it."""
        if channel not in CHANNELS or not message_id:
            raise ValueError("a known channel and a message id are required")
        if not self.settings.photo_claims_enabled:
            return IntakeOutcome("disabled", messages.DISABLED)
        worker = self._worker(db, bound_asha_id)
        if worker is None:
            return IntakeOutcome("unknown_worker", messages.UNKNOWN_WORKER)
        prior = db.scalar(sa.select(PhotoClaimSubmission).where(
            PhotoClaimSubmission.channel == channel, PhotoClaimSubmission.message_id == message_id))
        if prior is not None:
            return self._duplicate(prior) if prior.worker_id == worker.id else IntakeOutcome(
                "duplicate", messages.ALREADY_SEEN, duplicate=True)
        if len(content) > self.settings.photo_max_bytes:
            return IntakeOutcome("too_large", messages.TOO_LARGE)
        media_type = sniff_media_type(content)
        if media_type is None:
            return IntakeOutcome("unsupported", messages.UNSUPPORTED)

        now = self._now()
        try:
            submission = store_photo(self.settings, db, worker=worker, channel=channel, message_id=message_id,
                                     content=content, media_type=media_type, now=now)
            record_audit(db, action="claims_intake.photo_received", actor_label=CHANNELS[channel],
                         resource_type="photo_claim_submission", resource_id=str(submission.id),
                         detail={"channel": channel, "media_type": media_type, "bytes": len(content)})
            for older in db.scalars(sa.select(PhotoClaimSubmission).where(
                    PhotoClaimSubmission.worker_id == worker.id, PhotoClaimSubmission.id != submission.id,
                    PhotoClaimSubmission.status == PhotoSubmissionStatus.AWAITING_CONFIRMATION.value)):
                older.status = PhotoSubmissionStatus.SUPERSEDED.value
            db.commit()
        except CryptoUnavailable:
            db.rollback()
            return IntakeOutcome("storage_down", messages.STORAGE_DOWN)
        except IntegrityError:  # the same message id raced in from another worker thread
            db.rollback()
            prior = db.scalar(sa.select(PhotoClaimSubmission).where(
                PhotoClaimSubmission.channel == channel, PhotoClaimSubmission.message_id == message_id))
            return self._duplicate(prior) if prior is not None else IntakeOutcome("failed", messages.CLAIM_FAILED)

        try:
            reader = self._reader or build_reader(self.settings)
            if hasattr(reader, "bind"):  # the demo script writes the bound ASHA's ID on its form
                reader.bind(worker.asha_id)
            form = reader.read(content, media_type)
            if not isinstance(form, ExtractedForm):
                raise ReaderError("malformed", "not a form")
        except ReaderError as error:
            return self._finish_unread(db, submission, error.code, getattr(self._reader, "name", None))
        except Exception as error:  # a reader bug must not become a claim
            logger.error("photo reader crashed: %s", type(error).__name__)
            return self._finish_unread(db, submission, "crash", None)

        try:
            validation = self._validate(db, worker, form, now)
            reply = messages.reply_for_validation(validation)
            incomplete = validation.verdict is Verdict.INCOMPLETE
            submission.status = (PhotoSubmissionStatus.INCOMPLETE if incomplete
                                 else PhotoSubmissionStatus.AWAITING_CONFIRMATION).value
            submission.verdict = validation.verdict.value
            submission.period_year, submission.period_month = validation.year, validation.month
            submission.reader, submission.rate_basis = form.reader or None, validation.rate_basis
            save_result(self.settings, submission, form=form, validation=validation, reply=reply)
            db.commit()
        except (CryptoUnavailable, SQLAlchemyError):
            db.rollback()
            return self._finish_unread(db, db.get(PhotoClaimSubmission, submission.id), "store", None)
        return IntakeOutcome(submission.status, reply, submission.id, None, validation.verdict.value,
                             issues=[i.as_dict() for i in validation.issues])

    def _finish_unread(self, db: Session, submission: PhotoClaimSubmission | None, code: str,
                       reader_name: str | None) -> IntakeOutcome:
        if submission is not None:
            submission.status = PhotoSubmissionStatus.READ_FAILED.value
            submission.reader = reader_name
            try:
                save_result(self.settings, submission, form=None, validation=None, reply=messages.READ_FAILED)
                db.commit()
            except (CryptoUnavailable, SQLAlchemyError):
                db.rollback()
        logger.warning("photo claim not read: %s", code)
        return IntakeOutcome("read_failed", messages.READ_FAILED, submission.id if submission else None)

    # -- the ASHA answers
    def answer(self, db: Session, *, channel: str, message_id: str, bound_asha_id: str | None,
               yes: bool | None) -> IntakeOutcome:
        """The ASHA's reply to what was read. `yes` is True, False, or None for an unclear answer
        (the caller parses the text). Only True can make a claim."""
        if channel not in CHANNELS or not message_id:
            raise ValueError("a known channel and a message id are required")
        if not self.settings.photo_claims_enabled:
            return IntakeOutcome("disabled", messages.DISABLED)
        worker = self._worker(db, bound_asha_id)
        if worker is None:
            return IntakeOutcome("unknown_worker", messages.UNKNOWN_WORKER)

        answered = db.scalar(sa.select(PhotoClaimSubmission).where(
            PhotoClaimSubmission.channel == channel, PhotoClaimSubmission.confirm_message_id == message_id,
            PhotoClaimSubmission.worker_id == worker.id))
        if answered is not None:  # this very message was already handled
            return self._replay_answer(answered)

        now = self._now()
        pending = awaiting_submission(db, worker.id, now, self.settings.photo_confirm_window_hours)
        if pending is None:
            db.commit()  # keeps an "expired" mark
            return IntakeOutcome("nothing_pending", messages.NOTHING_PENDING)
        if yes is None:
            return IntakeOutcome("ask_again", messages.ASK_AGAIN, pending.id)
        pending.confirm_message_id = message_id
        if yes is False:
            pending.status = PhotoSubmissionStatus.DECLINED.value
            record_audit(db, action="claims_intake.declined", actor_label=CHANNELS[channel],
                         resource_type="photo_claim_submission", resource_id=str(pending.id), detail={"channel": channel})
            db.commit()
            return IntakeOutcome("declined", messages.DECLINED, pending.id)
        return self._confirm(db, channel, worker, pending, now)

    def _replay_answer(self, submission: PhotoClaimSubmission) -> IntakeOutcome:
        if submission.status == PhotoSubmissionStatus.CONFIRMED.value:
            stored = load_result(self.settings, submission)
            reply = messages.confirmed_message(stored.validation) if stored and stored.validation else messages.ALREADY_DONE
            return IntakeOutcome("confirmed", reply, submission.id, submission.claim_id, submission.verdict, duplicate=True)
        reply = messages.DECLINED if submission.status == PhotoSubmissionStatus.DECLINED.value else messages.CLAIM_FAILED
        return IntakeOutcome(submission.status, reply, submission.id, duplicate=True)

    def _fail(self, db: Session, submission_id, message_id: str, status: PhotoSubmissionStatus, reply: str) -> IntakeOutcome:
        db.rollback()
        # Compare-and-set: only a submission still waiting can be moved. A concurrent yes that
        # already CONFIRMED it must not be overwritten by this (losing) attempt.
        moved = db.execute(sa.update(PhotoClaimSubmission).where(
            PhotoClaimSubmission.id == submission_id,
            PhotoClaimSubmission.status == PhotoSubmissionStatus.AWAITING_CONFIRMATION.value,
        ).values(status=status.value, confirm_message_id=message_id)).rowcount
        db.commit()
        if not moved:
            current = db.get(PhotoClaimSubmission, submission_id)
            if current is not None:
                db.refresh(current)
                if current.status == PhotoSubmissionStatus.CONFIRMED.value:
                    return self._replay_answer(current)  # the other yes won: tell her the truth
        return IntakeOutcome(status.value, reply, submission_id)

    def _confirm(self, db: Session, channel: str, worker: Worker, pending: PhotoClaimSubmission,
                 now: datetime) -> IntakeOutcome:
        submission_id, message_id = pending.id, pending.confirm_message_id
        stored = load_result(self.settings, pending)
        if stored is None or stored.form is None or stored.validation is None:
            return self._fail(db, submission_id, message_id, PhotoSubmissionStatus.FAILED, messages.CLAIM_FAILED)
        try:
            # Checked again now: the rates, the month's claim or the registry may have changed since.
            fresh = self._validate(db, worker, stored.form, now)
            if fresh.verdict is Verdict.INCOMPLETE:
                outcome = self._fail(db, submission_id, message_id, PhotoSubmissionStatus.INCOMPLETE,
                                     messages.incomplete_message(fresh))
                outcome.verdict = fresh.verdict.value
                return outcome
            if [r.as_dict() for r in fresh.rows] != [r.as_dict() for r in stored.validation.rows]:
                return self._fail(db, submission_id, message_id, PhotoSubmissionStatus.FAILED, messages.CLAIM_FAILED)
            principal = intake_principal(db, worker, channel)
            claim = _write_claim(db, self.settings, principal, worker, pending, fresh, self._rates(db), now)
            pending.status = PhotoSubmissionStatus.CONFIRMED.value
            pending.claim_id = claim.id
            save_result(self.settings, pending, form=stored.form, validation=fresh, reply=messages.confirmed_message(fresh))
            record_audit(db, action="claims_intake.claim_confirmed", principal=principal, resource_type="claim",
                         resource_id=str(claim.id),
                         detail={"channel": channel, "submission_id": str(pending.id), "verdict": fresh.verdict.value,
                                 "rate_basis": fresh.rate_basis,
                                 "message": hashlib.sha256(message_id.encode()).hexdigest()[:12]})
            reply = messages.confirmed_message(fresh)
            claim_id = claim.id
            db.commit()
        except (ClaimError, CryptoUnavailable, SQLAlchemyError) as error:
            logger.warning("photo claim refused: %s", getattr(error, "code", type(error).__name__))
            return self._fail(db, submission_id, message_id, PhotoSubmissionStatus.FAILED, messages.CLAIM_FAILED)
        except Exception as error:  # nothing unexpected may leave a half-made claim
            logger.error("photo claim crashed: %s", type(error).__name__)
            return self._fail(db, submission_id, message_id, PhotoSubmissionStatus.FAILED, messages.CLAIM_FAILED)
        return IntakeOutcome("confirmed", reply, submission_id, claim_id, fresh.verdict.value,
                             issues=[i.as_dict() for i in fresh.issues])
