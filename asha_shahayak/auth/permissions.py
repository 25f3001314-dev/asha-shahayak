"""Roles and the permissions each one holds.

Least privilege: a role gets only permissions for features that exist today. ANM, MOIC,
BAM, district and state officers can sign in and see who they are, and nothing else,
until the claim, approval and payment modules they act on are built. Adding a feature
means adding its permission here and granting it deliberately.
"""

from enum import StrEnum

from ..db.enums import Role


class Permission(StrEnum):
    AUTH_SELF = "auth:self"
    CHAT_USE = "chat:use"
    # Look up any ASHA ID in the chat. The legacy officer data carries no jurisdiction, so
    # this is only safe for roles trusted with the whole block's data.
    CHAT_ANY_WORKER = "chat:any_worker"
    DASHBOARD_VIEW = "dashboard:view"
    DASHBOARD_UPLOAD = "dashboard:upload"
    DASHBOARD_REGISTRY_RESET = "dashboard:registry_reset"
    DASHBOARD_REVIEW_COMPLAINTS = "dashboard:review_complaints"
    SYSTEM_HEALTH_DETAIL = "system:health_detail"
    USERS_MANAGE = "users:manage"
    # Run a payment-status import (mock or file). Recording it does not confirm anything.
    PAYMENTS_IMPORT = "payments:import"
    # Vouch that an imported file really is an authoritative payment record. Only an
    # attested import can confirm a payment; the officer's name is stored with it.
    PAYMENTS_ATTEST = "payments:attest"
    # Government integration layer. Held by ADMIN only until the routes that use them exist;
    # officer roles are granted deliberately then. Always limited to the user's own state.
    INTEGRATION_VIEW = "integration:view"  # connector status, sync runs, errors
    INTEGRATION_MANAGE = "integration:manage"  # configuration and status changes
    INTEGRATION_CREDENTIALS = "integration:credentials"  # store, rotate, revoke (never read)
    LEDGER_READ = "integration:ledger_read"  # payment event history
    LEDGER_WRITE = "integration:ledger_write"  # record or correct an event
    IDENTITY_VIEW = "integration:identity_view"  # masked identity mappings
    IDENTITY_MANAGE = "integration:identity_manage"  # propose, transfer, resolve conflicts
    # Reconciliation of payment responses against claims. Viewing the review queue, running the
    # engine, and deciding an item the engine would not decide are three separate grants.
    RECONCILE_VIEW = "integration:reconcile_view"
    RECONCILE_RUN = "integration:reconcile_run"
    RECONCILE_RESOLVE = "integration:reconcile_resolve"  # needs a reason; always audited
    # Payment transparency views. All read-only: none of them approves, pays or edits anything.
    # The worker permissions open only the signed-in ASHA's own records (bound to users.asha_id).
    WORKER_PAYMENTS_VIEW = "payments:worker_view"
    WORKER_GRIEVANCE_RAISE = "grievance:raise"
    # One tracking view per officer role, always limited to the officer's state and, where the
    # account carries one, district and block (ANM: assigned workers only).
    TRACKING_ANM = "tracking:anm"
    TRACKING_BCPM = "tracking:bcpm"
    TRACKING_MOIC = "tracking:moic"
    TRACKING_BAM = "tracking:bam"
    TRACKING_REGION = "tracking:region"  # district and state pipeline view
    # Claim workflow inside this platform. None of these pays anything: the last officer step
    # (BAM) only records that the financial record was processed. Payment evidence comes from
    # an attested import or a live official connector, never from these permissions.
    CLAIMS_RECORD = "claims:record"  # record work, build and resubmit a claim (ASHA: own only)
    CLAIMS_VERIFY = "claims:verify"  # ANM: verify the work of assigned ASHAs
    CLAIMS_ENTER = "claims:enter"  # BCPM: enter the verified claim
    CLAIMS_APPROVE = "claims:approve"  # MOIC: approve the claim
    CLAIMS_PROCESS = "claims:process"  # BAM: process the financial record
    # Officer status rows (the record the WhatsApp bot reads): MOIC approves or rejects a row,
    # the payment officer (BAM) records that funding was sent. Both are written to a shared log.
    STATUS_DECIDE = "status:decide"
    STATUS_FUND = "status:fund"


_BLOCK_OFFICER = frozenset(
    {
        Permission.AUTH_SELF,
        Permission.CHAT_USE,
        Permission.CHAT_ANY_WORKER,
        Permission.DASHBOARD_VIEW,
        Permission.DASHBOARD_UPLOAD,
        Permission.DASHBOARD_REGISTRY_RESET,
        Permission.DASHBOARD_REVIEW_COMPLAINTS,
        Permission.TRACKING_BCPM,
        Permission.CLAIMS_RECORD,
        Permission.CLAIMS_ENTER,
    }
)

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.ASHA: frozenset(
        {
            Permission.AUTH_SELF, Permission.CHAT_USE, Permission.WORKER_PAYMENTS_VIEW,
            Permission.WORKER_GRIEVANCE_RAISE, Permission.CLAIMS_RECORD,
        }
    ),
    Role.ANM: frozenset({Permission.AUTH_SELF, Permission.TRACKING_ANM, Permission.CLAIMS_VERIFY}),
    Role.BCPM: _BLOCK_OFFICER,
    # The MOIC Portal (/dashboard) is where the MOIC works, so MOIC holds the dashboard
    # permissions. BCPM keeps them too. Claim entry stays BCPM only, approval MOIC only.
    Role.MOIC: frozenset(
        {
            Permission.AUTH_SELF, Permission.DASHBOARD_VIEW, Permission.DASHBOARD_UPLOAD,
            Permission.DASHBOARD_REGISTRY_RESET, Permission.DASHBOARD_REVIEW_COMPLAINTS,
            Permission.TRACKING_MOIC, Permission.CLAIMS_APPROVE, Permission.STATUS_DECIDE,
        }
    ),
    # The BAM handles the financial record and the payment file, so the BAM reconciles.
    Role.BAM: frozenset(
        {
            Permission.AUTH_SELF, Permission.PAYMENTS_IMPORT, Permission.PAYMENTS_ATTEST,
            Permission.LEDGER_READ, Permission.RECONCILE_VIEW, Permission.RECONCILE_RUN,
            Permission.RECONCILE_RESOLVE, Permission.TRACKING_BAM, Permission.CLAIMS_PROCESS,
            Permission.STATUS_FUND,
        }
    ),
    # District and state officers read payment history and the review queue; they do not decide it.
    Role.DISTRICT_OFFICER: frozenset(
        {Permission.AUTH_SELF, Permission.LEDGER_READ, Permission.RECONCILE_VIEW, Permission.TRACKING_REGION}
    ),
    Role.STATE_OFFICER: frozenset(
        {
            Permission.AUTH_SELF, Permission.INTEGRATION_VIEW, Permission.LEDGER_READ,
            Permission.RECONCILE_VIEW, Permission.TRACKING_REGION,
        }
    ),
    Role.ADMIN: frozenset(Permission),
}

# What the shared ASHA_OFFICER_TOKEN header grants: the old dashboard, nothing more.
LEGACY_OFFICER_PERMISSIONS = frozenset(
    {
        Permission.DASHBOARD_VIEW,
        Permission.DASHBOARD_UPLOAD,
        Permission.DASHBOARD_REGISTRY_RESET,
        Permission.DASHBOARD_REVIEW_COMPLAINTS,
    }
)


def permissions_for(role: str | Role) -> frozenset[Permission]:
    try:
        return ROLE_PERMISSIONS[Role(role)]
    except ValueError:
        return frozenset()
