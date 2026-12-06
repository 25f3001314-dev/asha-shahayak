# Why ASHA payments are delayed, and why an ASHA cannot see the status

**What this document is.** An analysis built from this repository's own documents (`docs/integration/GOVERNMENT_INTEGRATION_RESEARCH.md`, `docs/integration/UP_PAYMENT_INTEGRATION.md`, `docs/project/CURRENT_SYSTEM_AUDIT.md`, `docs/PLATFORM_FOUNDATION.md`) and from the public pages those documents cite. **It is not measured data.** No government system was accessed, no payment was timed, and no ASHA or officer was interviewed. Numbers from public sources are quoted as published and were not checked independently. Where the repository could not verify something, this document says so.

## 1. The path a payment takes (Uttar Pradesh)

The chain below comes from a technical partner's public description of the UP ASHA Incentive Application (IHAT), summarised in `docs/integration/GOVERNMENT_INTEGRATION_RESEARCH.md` section 2. It is not a government document, and the later stages (FAMS, PFMS, bank) are **not verified** by this project.

1. The ASHA does the work and a voucher is raised.
2. The ANM verifies it.
3. The BCPM enters it at the block.
4. The MOIC approves it.
5. The BAM processes the financial record and prepares the payment file.
6. FAMS and PFMS carry the instruction onward.
7. The bank pays, or returns the payment.
8. The result is reconciled.

Each step is a different person, often a different system or file. The repository's own model has 11 stages (`docs/integration/PAYMENT_EVENT_MODEL.md`).

## 2. Why delays happen

These are the structural reasons the documents point to. None is a measured cause for any real claim.

| Reason | Where it comes from | Effect |
|---|---|---|
| Several hand-offs, each with its own queue | Chain above; the IHAT page says the earlier paper process involved "several people" | A claim can wait at any one desk and nobody upstream sees it |
| Paper vouchers and manual entry at the block | IHAT page: the app replaced "manual, paper-based entry"; how much paper remains in practice is **not verified** | Entry errors and re-entry |
| Files passed between systems (CSV or sheet upload, for example BAM to PFMS) | `docs/integration/UP_PAYMENT_INTEGRATION.md` | A file waits until someone uploads it. A wrong file is found late |
| Monthly cycles | The usual dates (ANM about the 20th, MOIC about the 28th, BAM about the 5th of the next month) are a common pattern, not a verified rule. The stuck view labels them "सामान्य चक्र, पक्का नहीं" | A claim that just misses a date waits for the next cycle |
| Rejections and returns without a visible reason | A return reason is stored only when the officer enters one. The ledger stores **no rejection reason** from FAMS or PFMS (`docs/integration/PAYMENT_EVENT_MODEL.md`) | The ASHA and the block cannot tell what to fix |
| Identity and account mismatches | A possible cause of bank returns. This project has no data on how often it happens | A payment returns after the long wait |
| Partial or delayed payments | IHAT lists "delayed and partial payments" among the problems the app set out to fix | The ASHA is paid less, or later, without an explanation |

## 3. Why an ASHA cannot see the status today

* **No ASHA-facing access.** The systems in the chain are used by officers. The IHAT description lists dashboards for district and state teams. This repository found no ASHA-facing status view and could not verify any (the BCPM MIS pages behind login were never opened).
* **Fragmented systems.** ANM, BCPM, MOIC, BAM, FAMS, PFMS and the bank each know only their own step. No one record follows a claim from end to end.
* **Status stops at the system boundary.** When a file leaves one system, the next system's progress does not flow back.
* **No stored reason.** Even an officer who sees a rejection may not be able to see why.
* **Channel.** An ASHA has WhatsApp and a basic phone, not a login to an officer portal.

## 4. What this prototype does about it

Everything here runs on mock data or files an authorised person uploads. See `README.md` and `docs/DEMO_STORY_AND_WATCHERS.md`.

| Gap | What the prototype adds | Limit |
|---|---|---|
| No single record of a claim | One 11-stage timeline per claim. Stages 1 to 6 come from the claim service, stages 7 to 11 from the event ledger | Real events for stages 7 to 11 need a file import or a live connection |
| Officers do not see where claims wait | A stuck-payment view: days at stage, who it waits on, and a cause **only when a stored record gives one**, otherwise UNKNOWN | Thresholds are configurable defaults, not government rules |
| Officers act in separate tools | A claim service where ANM, BCPM, MOIC and BAM each act in order and the claim shows who it waits for | It never pays. Approval is not payment |
| ASHA cannot see status | A Hindi WhatsApp statement ("मेरा हिसाब"), one line per month, also spoken as a voice note when text-to-speech is available | Only for the registry-bound ASHA. Mock-tested; live Meta and Sarvam not verified |
| ASHA learns about a delay only by asking | Delay alerts and notices made from the officer's CSV upload, queued after a preview | On demand only. No background scheduler |
| One source is hard to watch | Source watchers: last seen, health, events produced, real and synthetic counted apart | They run on demand. None is connected to a government system |
| Anyone could mistake a demo for a payment | The "डेमो डेटा" badge, database rules that forbid a mock event from being verified or confirmed | A demo is for explaining the idea only |

## 5. What only government access can fix

* Real status for FAMS, PFMS and bank stages without an officer's file upload. This needs written permission, an interface specification and credentials from each system owner.
* The reason behind a rejection or return, which exists only inside those systems.
* Linking the WhatsApp registry to the official ASHA master. Today the link is the ASHA ID only.
* Official rates and scheme head codes. The only rates here are a sample file marked `SAMPLE_ONLY`.
* Any claim about how long payments really take, which needs the real timestamps. This repository holds none.

## 6. How to read the numbers

The only figures quoted are the IHAT page's published ones (for example about 1.5 lakh ASHAs paid monthly, voucher-to-payment time reduced to about 15 days). They describe the state's own claims about its application, not this prototype and not any current delay. This prototype has not measured a delay in any real payment.
