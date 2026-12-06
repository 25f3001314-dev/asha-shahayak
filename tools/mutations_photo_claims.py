"""Mutations for the photo claims guarantees, run through tools/mutation_check.py:

    .venv/bin/python tools/mutation_check.py "V5 photo claims"
"""

PC = ["tests/test_claims_intake_validation.py", "tests/test_claims_intake_pipeline.py",
      "tests/test_claims_intake_readers.py"]
VAL = "asha_shahayak/claims_intake/validation.py"
SVC = "asha_shahayak/claims_intake/service.py"
STORE = "asha_shahayak/claims_intake/store.py"

_CASES = (
    ("an amount that differs from units x rate is not flagged", VAL,
     "if claimed_paise is not None and claimed_paise != expected:", "if False:"),
    ("a form that lists one activity twice is accepted", VAL, "        if count > 1:", "        if False:"),
    ("low confidence is not flagged", VAL, "    elif line.confidence < min_confidence:", "    elif False:"),
    ("a value read very poorly is still used", VAL,
     "if line.confidence is not None and line.confidence < UNREADABLE_BELOW:", "if False:"),
    ("demo rates are active without ASHA_DEMO_MODE", VAL,
     "card = demo_rate_card() if settings.demo_mode else RateCard()", "card = demo_rate_card()"),
    ("a future month is accepted", VAL,
     "    elif (form.year, form.month) > (today.year, today.month):", "    elif False:"),
    ("another ASHA's form is accepted", VAL,
     "    elif form.asha_id.strip().upper() != bound_asha_id.strip().upper():", "    elif False:"),
    ("a second claim for the month is not refused", VAL,
     '    elif existing_claim_status is not None and existing_claim_status != "returned_for_correction":',
     "    elif False:"),
    ("a wrong total is not flagged", VAL,
     "    if form.total_paise is not None and rows and form.total_paise", "    if False and form.total_paise"),
    ("a line with no rate is priced anyway", VAL, "    if rate is None:\n        add(make_issue(\"rate_unverified\"",
     "    if False:\n        add(make_issue(\"rate_unverified\""),
    ("a no still makes a claim", SVC, "        if yes is False:", "        if False:"),
    ("an unclear answer makes a claim", SVC, "        if yes is None:", "        if False:"),
    ("a repeated confirming message is handled again", SVC, "        if answered is not None:", "        if False:"),
    ("the flag is ignored when the ASHA answers", SVC,
     'raise ValueError("a known channel and a message id are required")\n'
     '        if not self.settings.photo_claims_enabled:\n'
     '            return IntakeOutcome("disabled", messages.DISABLED)\n'
     '        worker = self._worker(db, bound_asha_id)\n'
     '        if worker is None:\n'
     '            return IntakeOutcome("unknown_worker", messages.UNKNOWN_WORKER)\n\n'
     '        answered',
     'raise ValueError("a known channel and a message id are required")\n'
     '        worker = self._worker(db, bound_asha_id)\n'
     '        if worker is None:\n'
     '            return IntakeOutcome("unknown_worker", messages.UNKNOWN_WORKER)\n\n'
     '        answered'),
    ("the flag is ignored when a photo arrives", SVC,
     '        if not self.settings.photo_claims_enabled:\n'
     '            return IntakeOutcome("disabled", messages.DISABLED)\n'
     '        worker = self._worker(db, bound_asha_id)\n'
     '        if worker is None:\n'
     '            return IntakeOutcome("unknown_worker", messages.UNKNOWN_WORKER)\n'
     '        prior',
     '        worker = self._worker(db, bound_asha_id)\n'
     '        if worker is None:\n'
     '            return IntakeOutcome("unknown_worker", messages.UNKNOWN_WORKER)\n'
     '        prior'),
    ("the form is not checked again at the yes", SVC,
     "            if fresh.verdict is Verdict.INCOMPLETE:", "            if False:"),
    ("a reader crash is not caught", SVC,
     "        except Exception as error:  # a reader bug must not become a claim",
     "        except KeyboardInterrupt as error:"),
    ("the intake account may approve claims", SVC, "permissions=frozenset({Permission.CLAIMS_RECORD})",
     "permissions=frozenset({Permission.CLAIMS_RECORD, Permission.CLAIMS_APPROVE})"),
    ("the intake account can sign in", SVC, "_SERVICE_ASHA_ID.format(username.upper()), is_active=False)",
     "_SERVICE_ASHA_ID.format(username.upper()), is_active=True)"),
    ("a refused claim is not rolled back", SVC,
     "    def _fail(self, db: Session, submission_id, message_id: str, status: PhotoSubmissionStatus, reply: str) -> IntakeOutcome:\n        db.rollback()",
     "    def _fail(self, db: Session, submission_id, message_id: str, status: PhotoSubmissionStatus, reply: str) -> IntakeOutcome:\n        db.flush()"),
    ("the photo is stored unencrypted", STORE, "encrypted_photo=box.encrypt(content)", "encrypted_photo=content"),
    ("any officer may read a photo", STORE, "        and _reaches_worker(db, principal, worker)\n", "        and True\n"),
    ("the intake account may read a photo", STORE,
     "        and principal.auth_method not in INTAKE_AUTH_METHODS\n", "        and True\n"),
    ("retention keeps the photo", STORE, "encrypted_photo=None, encrypted_result=None, purged_at=now",
     "purged_at=now"),
    ("a message may carry a payment word", "asha_shahayak/claims_intake/messages.py",
     '_PAYMENT_WORDS = ("भुगतान",', '_PAYMENT_WORDS = ("भुगतान_",'),
)

MUTATIONS = [(f"V5 photo claims: {name}", [(file, old, new)], PC) for name, file, old, new in _CASES]
