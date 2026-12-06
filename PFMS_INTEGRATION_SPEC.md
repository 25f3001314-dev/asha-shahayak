# PFMS integration specification

What exists for the Public Financial Management System (PFMS) and what does not. The PFMS FAQ PDF and the PFMS public pages were unreachable when this was researched, and no PFMS interface document is available to this project. **Every PFMS API path, field name, file layout, authentication scheme and status code is NOT VERIFIED.** Nothing below states one as fact. The only PFMS fact in the repository is the IHAT page's mention that the BAM uploads a sheet to PFMS.

## Status of each part

| Part | Status |
|---|---|
| Connector row, honest status, configuration validation, health check | Fully implemented |
| Mock government server answers (OAuth, status, payment response, beneficiary validation) | Working with synthetic data. These results are SYNTHETIC and never count as evidence of a connection |
| Official sandbox | None connected. Waiting for government permission |
| Official production | None connected. Waiting for government permission |
| `PfmsAdapter`: configurable thin client over endpoints an administrator enters from an approved interface document | Fully implemented, exercised only against the mock server (synthetic) |
| PFMS API, SFTP or file formats | Waiting for technical documentation |
| Credentials, IP allow-listing, certificates, sandbox access | Waiting for government permission |
| Payment file upload to PFMS | Not supported by design. `upload_payment_file` always returns NOT_SUPPORTED |
| PFMS acceptance or rejection as a timeline stage (8) | Working with synthetic data and with authorised file imports (our template) when a file carries `pfms_accepted` or `pfms_rejected` |

## What the adapter does

Status `DOCUMENTATION_PENDING`. The adapter implements the eight operations the V3 specification names
for PFMS, as a read-only client:

| Operation | Behaviour |
|---|---|
| `validate_configuration` | Checks the configuration shape: https base URL, secret *names* (never values), IP allow-list, SFTP block, endpoint paths. Does not contact anything |
| `get_access_token`, `refresh_token` | OAuth client-credentials against the configured auth endpoint. The token stays inside the client and is never returned or logged. Refreshed before expiry and once after a rejected token |
| `submit_authorized_request` | Calls one configured, read-only endpoint **by name**. A free-form URL is refused |
| `check_submission_status`, `fetch_payment_response` | Read-only calls to configured endpoints. Only masked data is returned |
| `fetch_beneficiary_validation` | Takes official beneficiary references. Aadhaar-like or account-like values are refused |
| `reconcile_transactions` | A local comparison of expected and reported amounts in paise. Contacts nothing |
| `upload_payment_file` | Always NOT_SUPPORTED. This application never initiates a government payment |

Without a configured endpoint an operation returns DOCUMENTATION_PENDING rather than guessing. A
connector that may not contact the outside (any pending status) makes no request at all. Failures are
returned as results; timeouts and server errors retry with backoff, an authentication failure does not.

## Configuration shape (this project's own, to be matched to the real document later)

`environments.sandbox` and `environments.production` are separate sections that may not share a base
URL or a secret name. Each holds `base_url`, `auth_endpoint`, `client_id_ref`, `client_secret_ref`,
`ip_whitelist` and `endpoints` (`name`: `method`, `path`, `purpose`). Secrets are entered once through
the credential endpoint, stored encrypted or as an environment reference, and never returned.

## Becoming connected

1. The PFMS owner provides the interface document and written authorisation.
2. An administrator records the authorisation reference and configures the endpoints.
3. A sandbox test passes against the owner's sandbox, and the connector moves to `SANDBOX_CONNECTED`.
4. Production needs a recorded, passed, authorised production test, then `PRODUCTION_CONNECTED`.

None of this has happened. Until it does, the dashboards show PFMS stages only from imported files or
as unknown.
