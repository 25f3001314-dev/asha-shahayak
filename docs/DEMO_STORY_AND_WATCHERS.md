# Demo story and source watchers

## No government connection exists

This platform is not connected to any government system. A live connection to FAMS, PFMS, the
BCPM MIS, the ASHA Incentive App or a bank needs written permission from the system owner, an
interface specification and credentials. Until an administrator records that authorisation, a
connector cannot move to a connected status, and nothing here contacts anything by itself.
Everything below runs on demand, from a mock source or from a file an authorised person uploads.

## Source watchers (`government_integration/watchers.py`)

A watcher is one registration for one source: the ANM voucher feed, the BCPM MIS file, MOIC
approvals, BAM processing, FAMS and PFMS responses, the bank response file, and a mock live feed.
Each names the payment stages it can speak about and how to build its existing connector.
Running one goes through the ordinary `SyncEngine`, so the ledger rules do not change.

Each watcher reports when it last saw an event, its health (`never_seen`, `ok`, `stale`,
`failing`), and how many events it has produced, real and synthetic counted apart. It also
says whether any of its connectors is connected to a government system (always false today).

Adding a state or a new source is one call:

```python
registry.register(SourceWatcher(
    code="br_voucher_feed", title_en="BR voucher feed", title_hi="BR वाउचर फ़ीड",
    ledger_system="br_app", stages=(1, 2), adapter_system="asha_incentive_app",
    connector_codes={SourceMode.MOCK: "asha_incentive_app_mock"}))
```

## Demo story (`government_integration/demo_story.py`)

`python -m asha_shahayak.cli demo-story` builds five example workers (`DEMO-ASHA-001` to `005`)
and their journeys: a smooth one, one waiting at MOIC for 12 days, one waiting at BAM, one
accepted by PFMS with no bank credit, and one rejected by MOIC.

* Stages 1 to 6 use the real claim service. Stages 1 to 11 are also written as synthetic ledger
  events through the `mock_live_feed` watcher, so every timeline shows all stages.
* Synthetic events are stored with `source_mode = mock`. The database forces them to be
  unverified and never confirmed, so even the smooth journey shows `payment.confirmed = false`.
* Demo claims are recognised by the `DEMO-ASHA-` worker ID and by having only synthetic ledger
  events. Screens show a small badge, "डेमो डेटा", with the note "यह डेमो है, उदाहरण के लिए बनाया गया".
  A claim with any real event is never badged.
* It runs only in the demo state `ZZ`. `--state UP --allow-non-demo-state` writes the same
  demo workers into another state on purpose (use `--district` and `--block` to place them in
  an officer's area). It refuses to reuse a worker or user it did not create.
* It is idempotent. Demo officer accounts (and one demo ASHA account per demo worker, who records the work and builds the claim so the demo BCPM is a different person) have no valid password hash and cannot sign in.

## Trying the WhatsApp statement locally

The WhatsApp reply is only given to an ASHA the registry has bound to a phone, and the demo story does
not bind anyone. Two demo-only commands close that gap without Meta:

* `python -m asha_shahayak.cli demo-register --asha-id DEMO-ASHA-001 --phone 919800000001` registers and
  binds a demo ID to a test number. It accepts only IDs that start with `DEMO-ASHA-`, needs
  `ASHA_SESSION_SALT`, and the registry keeps a salted hash, not the number.
* `python -m asha_shahayak.cli demo-ask --phone 919800000001 "मेरा हिसाब"` prints the reply the webhook
  would give (same code, same validation). Nothing is sent.

The step-by-step guide for judges is `docs/project/DEMO_WALKTHROUGH_HI.md`. A sample officer CSV is in
`docs/samples/demo_status.csv`.
