# FAMS integration specification

What exists for UP FAMS. No FAMS page was fetched during research, and whether FAMS takes part in the UP ASHA payment chain is **NOT VERIFIED**. Nothing below states a FAMS API, file format, field or status code as fact.

## Status of each part

| Part | Status |
|---|---|
| Connector row, honest status, configuration validation, health check | Fully implemented |
| Mock government server answers (OAuth, status, payment response, beneficiary validation) | Working with synthetic data. These results are SYNTHETIC and never count as evidence of a connection |
| Official sandbox | None connected. Waiting for government permission |
| Official production | None connected. Waiting for government permission |
| `FamsAdapter`: configuration validation and health only | Fully implemented. Every other operation is NOT_SUPPORTED |
| FAMS API, SFTP or file formats, and whether FAMS reports a status to NHM-UP | Waiting for technical documentation |
| Credentials and sandbox access | Waiting for government permission |
| FAMS acceptance or rejection as a timeline stage (7) | Working with synthetic data and with authorised file imports (our template) when a bank response file carries `fams_accepted` or `fams_rejected`. Otherwise the stage shows as unknown |

## What the adapter does

Status `DOCUMENTATION_PENDING`. `FamsAdapter` validates a configuration the same way the other
adapters do and reports health from configuration only. `authenticate` raises an error that names the
missing documentation. It never contacts FAMS, and nothing is read from or written to FAMS.

## Stage 7 in the timeline

The timeline has a "FAMS accepted or rejected" stage because the specification lists it. A stage
shows evidence only if a source reports it. No stage is filled in from PFMS or the bank. If UP's FAMS
turns out not to be part of the chain, the stage stays unknown for UP and a state profile can say so.

## Needed from the system owner

The role FAMS plays for ASHA incentives, the interface (API, SFTP or file), the acceptance and rejection
status vocabulary and reason codes, the identifier that links a FAMS record to a claim or batch, and
written authorisation for read-only status access.
