"""Mutation check for the V3 guarantees (development tool, not part of the application).

For each protection, remove it from the source, run the tests that should notice, and report whether
the mutant was CAUGHT (a test failed) or SURVIVED (nothing noticed, a gap in the tests). Every file is
restored afterwards, even on error. Run from anywhere:

    .venv/bin/python tools/mutation_check.py [name-fragment ...]

It edits files in the working tree while it runs, so do not run it while editing the same files.
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
GI = "asha_shahayak/government_integration"
T = "tests/test_government_"
CS = "asha_shahayak/claims_service"
CLAIMS_TESTS = "tests/test_claims_service.py"
CORE = [f"{T}integration.py", f"{T}sync.py", f"{T}reconciliation.py", "tests/test_payment_dashboards.py",
        f"{T}systems.py", f"{T}security.py"]

MUTATIONS = [
    ("V3 ledger append-only trigger removed (migration 0007)",
     [("asha_shahayak/migrations/versions/0007_government_integration.py",
       '"""Refuse UPDATE and DELETE on `table` (evidence must not be rewritten)."""\n',
       '"""Refuse UPDATE and DELETE on `table` (evidence must not be rewritten)."""\n    return\n')],
     [f"{T}integration.py"]),
    ("V3 state isolation: scope no longer filters reads",
     [(f"{GI}/access.py", "        return statement.where(model.state_code == self.state_code)",
       "        return statement")],
     CORE),
    ("V3 state isolation: another state's record may be written",
     [(f"{GI}/access.py", '        if requested and requested.strip().upper() != self.state_code:',
       '        if False:')],
     CORE),
    ("V3 PRODUCTION_CONNECTED without a passed production test",
     [(f"{GI}/status.py", "    if new is ConnectorStatus.PRODUCTION_CONNECTED and not production_test_passed:",
       "    if False:")],
     [f"{T}integration.py", f"{T}systems.py"]),
    ("V3 connected status without authorisation",
     [(f"{GI}/status.py", "        if not authorization_reference or authorized_by is None:", "        if False:")],
     [f"{T}integration.py", f"{T}systems.py"]),
    ("V3 mock connector may be marked connected",
     [(f"{GI}/status.py", "        if mode is not SourceMode.LIVE:", "        if False:")],
     [f"{T}integration.py", f"{T}systems.py"]),
    ("V3 secrets and tokens are no longer stripped from stored payloads",
     [(f"{GI}/sanitize.py", "|password|secret|token|authorization)", ")")],
     [f"{T}security.py", f"{T}integration.py", f"{T}sync.py", f"{T}systems.py"]),
    ("V3 credential metadata returns the encrypted secret",
     [(f"{GI}/core/credential_manager.py", 'storage="encrypted" if row.encrypted_secret is not None else "reference",',
       'storage=str(row.encrypted_secret),')],
     [f"{T}integration.py", f"{T}systems.py"]),
    ("V3 webhook signature is not compared",
     [(f"{GI}/core/request_signing.py", "    if not hmac.compare_digest(expected.hexdigest(), str(signature)):",
       "    if False:")],
     [f"{T}sync.py", f"{T}security.py", f"{T}integration.py"]),
    ("V3 webhook timestamp freshness is not checked",
     [(f"{GI}/core/request_signing.py", "    if age > tolerance_seconds:", "    if False:")],
     [f"{T}sync.py", f"{T}security.py", f"{T}integration.py"]),
    ("V3 webhook replay is not detected",
     # Replay has two layers (an explicit check, then the unique key). Removing only the first one is an
     # equivalent mutant, because the unique key still refuses the repeat, so both are removed.
     [(f"{GI}/transports/webhook_receiver.py", "        if self.db.scalar(sa.select(IntegrationWebhookEvent.id).where(\n"
       "                IntegrationWebhookEvent.state_code == connector.state_code,",
       "        if False and self.db.scalar(sa.select(IntegrationWebhookEvent.id).where(\n"
       "                IntegrationWebhookEvent.state_code == connector.state_code,"),
      (f"{GI}/transports/webhook_receiver.py", "        except sa.exc.IntegrityError as error:\n            raise WebhookRejected(\"this request was already received\") from error",
       "        except ZeroDivisionError as error:\n            raise WebhookRejected(\"this request was already received\") from error")],
     [f"{T}sync.py", f"{T}security.py"]),
    ("V3 webhook accepted by a connector that is not connected",
     [(f"{GI}/transports/webhook_receiver.py", "        if (not connector.enabled or", "        if (False and not connector.enabled or")],
     [f"{T}sync.py", f"{T}security.py"]),
    ("V3 webhook accepted by a connector that is not in a connected status",
     [(f"{GI}/transports/webhook_receiver.py", "                or connector.status not in {s.value for s in CONNECTED}):", "                ):")],
     [f"{T}sync.py", f"{T}security.py"]),
    ("V3 reconciliation auto-matches without a strong identifier",
     [(f"{GI}/reconciliation/engine.py", "            best.strong and best.identity_score >= self.rules.auto_threshold",
       "            best.identity_score >= 0")],
     [f"{T}reconciliation.py"]),
    ("V3 reconciliation auto-matches an unverified source",
     [(f"{GI}/reconciliation/engine.py", "        if self.rules.require_verified_source and event.verification_result not in AUTHORITATIVE:",
       "        if False:")],
     [f"{T}reconciliation.py"]),
    ("V3 reconciliation auto-matches a partial payment",
     [(f"{GI}/reconciliation/engine.py", "        if amount < expected:", "        if False:")],
     [f"{T}reconciliation.py"]),
    ("V3 reconciliation reconciles synthetic events",
     [(f"{GI}/reconciliation/engine.py", "            if event.is_synthetic:\n                summary.skipped_synthetic += 1",
       "            if False:\n                summary.skipped_synthetic += 1")],
     [f"{T}reconciliation.py"]),
    ("V3 an unverified success is shown as confirmed payment",
     [(f"{GI}/tracking/payment_timeline.py", "    if response.outcome == REACHED and response.state is StageState.VERIFIED:",
       "    if response.outcome == REACHED:")],
     [f"{T}sync.py", f"{T}reconciliation.py", "tests/test_payment_dashboards.py"]),
    ("V3 mock events are treated as real evidence",
     [(f"{GI}/ledger.py", "        is_synthetic = source_mode is SourceMode.MOCK", "        is_synthetic = False")],
     CORE),
    ("V3 same idempotency key with a different payload is accepted",
     [(f"{GI}/ledger.py", "            if existing.source_payload_hash != digest:", "            if False:")],
     [f"{T}integration.py", f"{T}sync.py"]),
    ("V3 rate limiter lets every call through",
     [(f"{GI}/rate_limit.py", "            if len(hits) >= limit:", "            if False:")],
     [f"{T}security.py"]),
    ("V3 retention deletes the wrong raw payloads",
     [(f"{GI}/retention.py", "expired = IntegrationRawPayload.retain_until < now",
       "expired = IntegrationRawPayload.retain_until > now")],
     [f"{T}security.py"]),
    # --- V4 guarantees: claim service, synthetic data, WhatsApp statement, stuck-payment scope ---
    ("V4 claim service: any role may act at any stage",
     [(f"{CS}/service.py", "    if principal.role is not stage.role or not principal.has(stage.permission):", "    if False:")],
     [CLAIMS_TESTS]),
    ("V4 claim service: a stage may be skipped (order not checked)",
     [(f"{CS}/service.py", "    if claim.status != stage.from_status.value:", "    if False:")],
     [CLAIMS_TESTS]),
    ("V4 claim service: an amount may be raised at a later stage",
     [(f"{CS}/service.py", "            if amount < 0 or amount > ceiling:", "            if amount < 0:")],
     [CLAIMS_TESTS]),
    ("V4 claim service: the BAM step marks the claim as sent to a payment batch (a paid-looking status)",
     [(f"{CS}/service.py", "ClaimStatus.MOIC_APPROVED,\n              ClaimStatus.BAM_PROCESSING_PENDING,",
       "ClaimStatus.MOIC_APPROVED,\n              ClaimStatus.BANK_SUCCESS,")],
     [CLAIMS_TESTS, "tests/test_demo_story.py"]),
    ("V4 claim service: claim view reports a payment as confirmed",
     [(f"{CS}/service.py", '"payment": {"confirmed": False,', '"payment": {"confirmed": True,')],
     [CLAIMS_TESTS]),
    ("V4 synthetic (mock) ledger events are no longer forced to unverified",
     [(f"{GI}/ledger.py", "        if is_synthetic:\n            verification_result = VerificationResult.UNVERIFIED",
       "        if False:\n            verification_result = VerificationResult.UNVERIFIED")],
     ["tests/test_demo_story.py", f"{T}integration.py"]),
    ("V4 a demo (synthetic) response is shown as a confirmed payment",
     [(f"{GI}/tracking/payment_timeline.py", "    if response.state in (StageState.UNKNOWN, StageState.SYNTHETIC):",
       "    if response.state is StageState.UNKNOWN:")],
     ["tests/test_demo_story.py", "tests/test_payment_dashboards.py"]),
    ("V4 statement lines are not validated one by one",
     [("asha_shahayak/validator.py", "    if factset.lines:\n        return _validate_lines(reply_text, factset)",
       "    if False:\n        return _validate_lines(reply_text, factset)")],
     ["tests/test_statement_notices.py"]),
    ("V4 statement shows claims of every worker, not only the bound ASHA",
     [(f"{GI}/dashboards/voice_status.py", "    claims = list(db.scalars(sa.select(Claim).where(Claim.worker_id == worker.id)\n                             .order_by(Claim.period_year.desc(), Claim.period_month.desc(),",
       "    claims = list(db.scalars(sa.select(Claim)\n                             .order_by(Claim.period_year.desc(), Claim.period_month.desc(),")],
     ["tests/test_statement_notices.py"]),
    ("V4 statement answers a sender the registry has no worker for",
     [(f"{GI}/dashboards/voice_status.py", "            if worker is None:\n                return NOT_SHOWN, FactSet()\n            extra = officer_status_lines(",
       "            if False:\n                return NOT_SHOWN, FactSet()\n            extra = officer_status_lines(")],
     ["tests/test_statement_notices.py"]),
    ("V4 stuck view: an officer sees workers outside the account's area",
     [(f"{GI}/dashboards/stuck_payments.py", "        .where(Claim.worker_id.in_(ids), Claim.status.notin_(_DONE))",
       "        .where(Claim.status.notin_(_DONE))")],
     ["tests/test_stuck_payments.py"]),
    ("V4 stuck view: an officer with no block is shown every block (scope fails open)",
     [(f"{GI}/dashboards/common.py", '        if not principal.block_code:\n            raise ScopeError("no block is assigned to this account")',
       "        if False:\n            raise ScopeError(\"no block is assigned to this account\")")],
     ["tests/test_stuck_payments.py", "tests/test_payment_dashboards.py"]),
    ("V4 officer CSV notice is sent to an ASHA who is not registry-bound",
     [("asha_shahayak/notices.py", "        elif asha_id not in bound:", "        elif False:")],
     ["tests/test_statement_notices.py"]),
    ("V4 a demo ASHA's CSV notice loses the demo badge",
     [("asha_shahayak/notices.py", "        if is_demo_asha_id(asha_id):\n            lines.insert(", "        if False:\n            lines.insert(")],
     ["tests/test_demo_walkthrough.py"]),
    ("V4 review: delay alerts ignore the officer's block",
     [("asha_shahayak/notices.py", "            if not _reaches(db, principal, worker):\n                skipped.append(Skipped(asha_id, OUT_OF_SCOPE))\n                continue\n",
       "")],
     ["tests/test_statement_notices.py"]),
    ("V4 review: CSV notices ignore the officer's block",
     [("asha_shahayak/notices.py", "            if principal is not None and not reach[asha_id]:", "            if False:")],
     ["tests/test_statement_notices.py"]),
    ("V4 review: send does not check the number against the registry binding",
     [("asha_shahayak/notices.py", '        if registry.resolve_sender(phone) != row["asha_id"]:', "        if False:")],
     ["tests/test_statement_notices.py"]),
    ("V4 review: the maker of a claim may also decide it",
     [(f"{CS}/service.py", "    if _made_claim(db, principal, claim):", "    if False:")],
     [CLAIMS_TESTS]),
    ("V4 review: a demo claim with no ledger events loses the badge",
     [(f"{GI}/demo_marker.py", "    if eventless:", "    if False:")],
     ["tests/test_statement_notices.py"]),
    ("V4 review: number words match inside other words",
     [(f"{GI}/dashboards/voice_status.py", "_NUMBER_WORDS[w] for w in words if w in _NUMBER_WORDS",
       "_NUMBER_WORDS[w] for w in _NUMBER_WORDS if w in lowered")],
     ["tests/test_statement_notices.py"]),
    ("V4 review: one failing statement line blanks the whole reply",
     [(f"{GI}/dashboards/voice_status.py", "    if len(good) < len(pairs):", "    if len(good) < len(pairs):\n        return safe_fallback(receipt_id), FactSet()\n    if False:")],
     ["tests/test_statement_notices.py"]),
    ("V4 review: purge also deletes queued notices",
     [("asha_shahayak/notices.py", "status IN ('sent', 'failed') AND created_at", "status IN ('sent', 'failed', 'queued') AND created_at")],
     ["tests/test_statement_notices.py"]),
    ("V4 follow-up: demo prefill is shown for a user outside the ZZ demo state",
     [("asha_shahayak/demo_login.py", 'if (user.state_code or "").upper() != DEMO_STATE:', "if False:")],
     ["tests/test_demo_login.py"]),
    ("V4 follow-up: demo prefill is shown although demo mode is off",
     [("asha_shahayak/demo_login.py", "    if not settings.demo_enabled:", "    if False:")],
     ["tests/test_demo_login.py"]),
    ("V4 follow-up: demo prefill is shown for an inactive user",
     [("asha_shahayak/demo_login.py", "            if not user.is_active:", "            if False:")],
     ["tests/test_demo_login.py"]),
    ("V4 follow-up: voucher amount_rupees is not checked against count x rate",
     [("asha_shahayak/status.py", 'if given and _whole(given, "amount_rupees", line_number, minimum=0) != amount:', "if False:")],
     ["tests/test_voucher_csv.py"]),
    ("V4 follow-up: a voucher row may be marked paid",
     [("asha_shahayak/status.py", 'VOUCHER_STAGES = ("anm_pending", "moic_pending", "bam_pending")',
       'VOUCHER_STAGES = ("anm_pending", "moic_pending", "bam_pending", "paid")')],
     ["tests/test_voucher_csv.py"]),
    ("V4 follow-up: a voucher claim is read back as an approved amount",
     [("asha_shahayak/status.py", '            data["approved_amount"] = None', "            pass")],
     ["tests/test_voucher_csv.py"]),
    ("V4 follow-up: a reply shows a voucher amount without the claim label",
     [("asha_shahayak/status.py", '    return f"वाउचर पर दावा: ₹{row[\'claimed_amount\']}। {VOUCHER_NOTE_HI}"',
       '    return f"₹{row[\'claimed_amount\']}"')],
     ["tests/test_voucher_csv.py"]),
    ("V4 follow-up: demo-up honours a real ASHA_DATABASE_URL",
     [("asha_shahayak/demo_up.py", '    os.environ["ASHA_DATABASE_URL"] = ""', "    pass")],
     ["tests/test_demo_up.py"]),
    ("V4 follow-up: demo-up re-keys an account outside the ZZ demo state",
     [("asha_shahayak/demo_up.py", 'elif (user.state_code or "").upper() == DEMO_STATE and not verify_password',
       "elif not verify_password")],
     ["tests/test_demo_up.py"]),
]

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mutations_photo_claims import MUTATIONS as PHOTO_CLAIM_MUTATIONS  # noqa: E402

MUTATIONS += PHOTO_CLAIM_MUTATIONS


def run(tests: list[str]) -> tuple[int, str]:
    result = subprocess.run([PY, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *tests],
                            cwd=ROOT, capture_output=True, text=True)
    last = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else result.stderr[-200:]
    return result.returncode, last


def run_mutations(selected: list[str] | None = None) -> list[str]:
    survivors = []
    for name, edits, tests in MUTATIONS:
        if selected and not any(s.lower() in name.lower() for s in selected):
            continue
        backups: dict[str, str] = {}
        try:
            for rel, old, new in edits:
                path = ROOT / rel
                backups.setdefault(rel, path.read_text(encoding="utf-8"))
                text = path.read_text(encoding="utf-8")
                if old not in text:
                    raise SystemExit(f"MUTATION TARGET NOT FOUND: {name}: {old[:70]!r}")
                path.write_text(text.replace(old, new, 1), encoding="utf-8")
            code, summary = run(tests)
        finally:
            for rel, original in backups.items():
                (ROOT / rel).write_text(original, encoding="utf-8")
        if code == 0:
            survivors.append(name)
        print(f"{'CAUGHT  ' if code else 'SURVIVED'} {name}  [{summary}]", flush=True)
    return survivors


if __name__ == "__main__":
    code, summary = run(CORE)
    print(f"baseline (unmutated): {summary}")
    if code:
        raise SystemExit("baseline must be green before mutating")
    lost = run_mutations(sys.argv[1:] or None)
    print(f"{len(lost)} survivor(s)" + (": " + "; ".join(lost) if lost else ""))
    sys.exit(1 if lost else 0)
