# CSV templates

These are this platform's own import layouts, **not official government formats**. Each file holds
only the header row. `example_state_payments.csv` is the made-up layout used by the example connector.

| File | Adapter | Notes |
|---|---|---|
| `asha_incentive_app.csv` | `AshaIncentiveAppFileConnector` | `record_kind` is `activity` or `voucher`; a voucher needs `claim_number` |
| `bcpm_mis.csv` | `BcpmMisFileConnector` | `stage` is one of `anm_verified`, `bcpm_entered`, `moic_approved`, `bam_processed`, `anm_rejected`, `bcpm_rejected`, `moic_rejected` |
| `bank_response.csv` | `BankResponseFileConnector` | One event per row; amounts in rupees with up to two decimals; times need a UTC offset |
| `example_state_payments.csv` | `ExampleStateFileConnector` | Example only |

Rules for every file: UTF-8, a unique id column, no unknown columns, no phone, Aadhaar or account
number columns (a file with one is refused as a whole). Synthetic sample files are in
`tests/fixtures/government/`.
