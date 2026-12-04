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
     [(f"{GI}/transports/webhook_receiver.py", "        if self.db.scalar(sa.select(IntegrationWebhookEvent.id).where(\n"
       "                IntegrationWebhookEvent.state_code == connector.state_code,",
       "        if False and self.db.scalar(sa.select(IntegrationWebhookEvent.id).where(\n"
       "                IntegrationWebhookEvent.state_code == connector.state_code,")],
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
]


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
