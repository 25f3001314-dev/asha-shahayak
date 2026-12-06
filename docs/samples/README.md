# Sample CSV files

- `voucher_example.csv`: three **fictional** voucher lines. The activity names are marked "EXAMPLE ONLY (fictional)" and the rates (11, 22, 33) are invented. They are not government rates.
- `voucher_template.csv`: only the header, for filling in from a paper voucher.

For each paper voucher line, type the printed line number, the printed activity text, how many times the ASHA did it (`count`) and the printed rate (`rate_rupees`). The amount is the amount **claimed** on the voucher (`count` x `rate_rupees`). It is not an approved or paid amount, and the platform does not verify the rate. `amount_rupees` may be left empty; if you fill it, it must equal `count` x `rate_rupees`.
Allowed `stage` values: `anm_pending`, `moic_pending`, `bam_pending`. `paid` is not accepted for voucher rows because a voucher records a claim, not a payment.
