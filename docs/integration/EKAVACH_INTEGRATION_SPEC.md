# eKavach integration specification

What exists for eKavach (`ekavach.nhm.up.gov.in`). The host gave no response from the research environment, so **everything about eKavach's interface, data and role is NOT VERIFIED**. Nothing below states an eKavach API, field or format as fact.

## Status of each part

| Part | Status |
|---|---|
| Connector row, honest status, configuration validation, health check | Fully implemented |
| Mock government server answers (OAuth, status, payment response, beneficiary validation) | Working with synthetic data. These results are SYNTHETIC and never count as evidence of a connection |
| Official sandbox | None connected. Waiting for government permission |
| Official production | None connected. Waiting for government permission |
| `EkavachAdapter`: configuration validation and health only | Fully implemented. Every other operation is NOT_SUPPORTED |
| eKavach worker and claim data feed, formats and API | Waiting for technical documentation |
| Credentials, approval to read worker or claim records | Waiting for government permission |
| Worker identity mapping to eKavach identifiers | Fully implemented as a mapping table (`worker_identity_mappings`), populated only from authorised data. Nothing is loaded from eKavach |

## What the adapter does

Status `DOCUMENTATION_PENDING`. It validates a configuration and reports health from it. It does not
contact eKavach, and no worker or claim record comes from it. The canonical worker and claim contracts
(`docs/schemas/worker.schema.json`, `claim.schema.json`) are what a future adapter would map into.

## Identity rules that already apply

* A government worker id is scoped to its source system, so an eKavach id and a BCPM id with the same
  value are two unrelated identifiers.
* Two workers claiming one identifier produce a `conflicted` mapping that a named person resolves.
  Code never merges them.
* Beneficiary identifiers are stored as keyed hashes plus a masked form. No Aadhaar, phone or account
  number is stored.

## Needed from the system owner

What eKavach holds for ASHAs, how it is reached, its identifiers, the update frequency, and written
authorisation for read-only access under a data-sharing agreement.
