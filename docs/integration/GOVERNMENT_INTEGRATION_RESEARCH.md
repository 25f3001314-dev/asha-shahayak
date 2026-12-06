# Government integration research (V3, Part 1)

Research date: sandbox session for branch `feature/v3-government-integration-layer`.
Scope: what is publicly known about the systems an ASHA incentive payment passes through in
Uttar Pradesh (UP), what this application has built, and what is still blocked.

**Method and limits.** Only public pages were read, over read-only HTTPS. No government system
was logged into, no credentials were used, no API was called. A source that could not be fetched,
or whose content could not be read, is marked **not verified** and nothing in this document relies
on it. Statements that came from an unverified third-party summary (the UP voucher workflow, PFMS
integration modes, API Setu listings) are treated as unverified unless a source below confirms them.

Rule used throughout: nothing here authorises this application to fake a status, invent a
transaction, initiate a payment, or touch a government system without written authorisation.

## 1. Source audit

| # | Source | Result | Used for |
|---|---|---|---|
| 1 | [IHAT: The ASHA Incentive Application](https://www.ihat.in/resources/the-asha-incentive-application/) | **Fetched and read** (HTTP 200) | Published historical workflow, scale figures |
| 2 | `nhm-bcpm.in` (UP BCPM MIS) | **Partly read.** Home page HTML (HTTP 200) lists menu labels; the page redirects to `login.php` and nothing behind login was accessed | Existence of an ASHA master, Sangini master, unit rate, Payment Status and head-wise incentive reports |
| 3 | `ekavach.nhm.up.gov.in` | **Not verified.** No response from the sandbox (connection failed) | Nothing |
| 4 | [ArgusoftOpen/medplat](https://github.com/ArgusoftOpen/medplat) | **Cloned and read** at commit `753b790`; code search only, nothing executed | Reference architecture, negative findings below |
| 5 | [digitalpublicgoods.net/r/medplat](https://digitalpublicgoods.net/r/medplat) | **Fetched and read** (HTTP 200) | Licence claim, scope description |
| 6 | PFMS_DBT_FAQ.pdf (pfms.nic.in) | **Not verified.** `pfms.nic.in`, `pfms.gov.in` and the guessed PDF paths gave no response, retried | Nothing |
| 7 | cga.nic.in `SOPDBTOM146dt28112025.pdf` | **Not verified.** `cga.nic.in` answers (HTTP 200) but the PDF path tried returned a 404 page. The real URL is unknown, so the document was not read | Nothing |
| 8 | [NirvyaLabs/Krama-Core](https://github.com/NirvyaLabs/Krama-Core) | **Cloned and read** at commit `5275999` (README and directory layout only) | Patterns, licence |
| 9 | [API Setu directory](https://directory.apisetu.gov.in) | **Reached** (HTTP 200) but it is a script-rendered catalogue; no listing was read. Any claim about which health or payment APIs it lists is **not verified** | Nothing |
| 10 | UP FAMS | **Not verified.** No FAMS page was fetched | Nothing |
| 11 | ABDM Health Facility Registry (`hfr.abdm.gov.in`) | **Not verified.** HTTP 403 to the sandbox | Nothing |
| 12 | NPCI (`npci.org.in`) | **Not verified.** HTTP 403 to the sandbox | Nothing |
| 13 | GoI DBT documents, bank reconciliation standards, other state ASHA payment apps | **Not verified.** Not fetched in this phase. Candidate sources to read when a network path exists are listed in section 9 | Nothing |

Because sources 3, 6, 7, 10, 11, 12 and 13 are unread, **no document format, field name, API path,
authentication scheme or status code for eKavach, PFMS, FAMS, HFR or NPCI is stated anywhere in
this repository as fact.** The CSV template in `connectors/file_import.py` is this platform's own.

## 2. Verified official functionality (read directly from a source)

From the IHAT page (a technical support partner's publication, not a government document):

* UP rolled out an "IT-enabled real-time ASHA Incentive application" in September 2018, an
  integrated Android and web application to track and monitor ASHA incentive payment and
  performance. It also covers ASHA Sanginis.
* The stated problems it replaced: manual, paper-based entry by several people; no tracking of
  which voucher was submitted and when; delayed and partial payments; status unknown to all
  stakeholders.
* Stated objectives: digitise BCPM paper formats, reduce delay, track head-wise incentives,
  provide data for physical and financial review, and make payment timely and transparent.
* Stated figures (all as published by IHAT, not independently checked): about 1.5 lakh ASHAs paid
  monthly; INR 2887 crore disbursed September 2018 to March 2022; 64 lakh transactions; about 193
  lakh SMS sent; share of ASHAs paid rose from 75% to consistently above 90%; voucher-to-payment
  time reduced to about 15 days.
* Dashboards exist for real-time disbursement status "under different heads at the state,
  division, district, block and ASHA level", used by district and state community process teams.

From the `nhm-bcpm.in` home page menu (labels only): Dashboard, Mapping MIS, Beneficiary Master,
ASHA Master, SANGINI Master, VHSNC Entry, Unit rate, FY Progress Reports (ASHA-wise and
Sangini-wise incentive), Progress Reports (head-wise, block-wise), Payment Status, State Budget
Reports and State Payment Status or Count. This confirms those report names exist. It does not
tell us any data format, and the data behind them is login-only.

From the MEDPlat DPG page: MEDPlat is described as a mobile-first, offline-enabled low-code
community health platform, owned by Argusoft India Limited, listed as a Digital Public Good since
18 October 2023, with the licence given as **ECL-2.0**.

## 3. Published historical implementation details

These describe how a system worked when written about. They may have changed.

**UP voucher-to-payment workflow (IHAT page, read).**
ASHA fills an incentive voucher and submits it to the ANM, who verifies and returns it. The ASHA
then submits it to the BCPM. The BCPM enters voucher details "in a format in line with the PFMS
system", and submits a head-wise and ASHA-wise payment sheet through the portal. The MOIC
approves the sheet in head-wise format and forwards it to the BAM, or rejects it back to the BCPM
with remarks. The BAM uploads the approved payment sheet "on the PFMS portal", and payment is
processed to the ASHA's bank account. Later, BCPM, MOIC and BAM were allowed ASHA-by-ASHA entry
and approval instead of one batch approval.

Consequences for this design:

* The chain ANM, BCPM, MOIC, BAM matches the claim statuses already in `db/enums.py`
  (`ANM_VERIFIED`, `BCPM_VERIFIED`, `MOIC_APPROVED`, `BAM_PROCESSING_PENDING`).
* The page says the BAM uploads to the **PFMS portal**. It does not mention FAMS. The statuses
  `SENT_TO_FAMS` and `FAMS_ACCEPTED` in our enum therefore come from the product specification,
  and **whether and how FAMS sits in the UP chain is not verified.**
* The page does not describe any API, file format, or status feed between the BAM upload and the
  bank. Whether PFMS sends status back to NHM-UP systems, and in which form, is **not verified.**

**MEDPlat (code read, commit `753b790`).** Java 17 Spring Boot backend, AngularJS web UI, an
Android app with offline sync, PostgreSQL 15, a database-driven form and report engine.
Licence: the repository `LICENSE` file is the **Eclipse Public License v2.0 (EPL-2.0)**, while the
DPG registry page says **ECL-2.0**. These differ. Until the owner clarifies, treat EPL-2.0 (the
file in the repository) as the operative licence, and see section 8.

What MEDPlat does **not** contain, searched in code:

* No incentive calculation or payment workflow. The only incentive traces are two unused mobile
  API path constants (`retriveIncentiveDetailsForAsha`, `retrieveIncentivePaymentData`) and a form
  catalogue row `INCPAY`. They hold no PFMS, FAMS or BCPM integration.
* Bank fields exist only on beneficiary records, not on a payment pipeline.
* So MEDPlat is **not** a source for the UP incentive payment API, and nothing in it can be
  assumed to describe the UP system.

Security observations from MEDPlat worth avoiding (read in code): MD5 password hashing, and
`permitAll` on `/api/mobile/**` and `/api/member/**`. This application uses neither pattern.

**Krama-Core (README and layout read).** Python and FastAPI, PostgreSQL, early development.
Directory names relevant to us: `adapters/` (per-country adapters with a shared `base.py`),
`gateway/` (`circuit_breaker.py`, `retry.py`, `health.py`), `compliance/` (engine and policies),
`crypto/`, `hip/`, `hiu/`, `abha/`. Used only as a pattern reference: a per-jurisdiction adapter
family behind one base class, and gateway utilities for retry, circuit breaking and health. No
source file was read in detail and **no code was copied.**

## 4. Publicly available API documentation

None that applies. In this research no public API specification was read for UP ASHA incentive
status, BCPM MIS, eKavach, FAMS, PFMS payment status, or bank status. API Setu was reached but its
catalogue was not read, so whether it lists any relevant API is **not verified.** ABDM and HFR
public documentation was blocked (HTTP 403), so it is **not verified** too.

## 5. APIs that require government onboarding (assumed, not verified)

These are the places where an authorised integration would normally need onboarding, because the
systems are not open to the public. This is a planning assumption, not a finding.

* **PFMS payment status or file exchange.** PFMS is a Central government system. Access for a
  third-party application would need sponsorship by the State Health Society and onboarding by the
  PFMS team. The modes available (API, SFTP, file export, portal download) are **not verified.**
* **UP FAMS.** Not verified in any respect, including whether it is an API or a portal.
* **BCPM MIS and eKavach.** These are login-gated NHM-UP systems. Any data exchange would need a
  written request through the State Health Society or NHM-UP, and documentation from the system owner.
* **Bank status.** A bank or the sponsor bank would supply return or credit files to the paying
  authority, not to a third party. A third-party view of them needs the paying authority to share
  them (approved file import) or to authorise a feed.
* **ABDM HFR, NPCI.** Registry and payment-network facilities are available through their own
  onboarding programmes. Their terms are **not verified.**

## 6. Unpublished or private APIs

Everything the BCPM MIS web application and its Android clients call internally is private.
**This project does not scrape, replay, reverse engineer or call those endpoints.** The same holds
for the web interfaces of eKavach, PFMS and FAMS. If an endpoint is not documented to us by its
owner, it is out of scope.

## 7. Features implemented in this application

State at the start of V3, from `docs/project/CURRENT_SYSTEM_AUDIT.md`, `docs/PLATFORM_FOUNDATION.md` and the code:

| Capability | State |
|---|---|
| Sign-in, roles (ASHA, ANM, BCPM, MOIC, BAM, district, state, admin), audit | Fully implemented |
| PostgreSQL and SQLite schema (`workers`, activities, rate cards, claims, approvals, payment batches, transactions, status events, reconciliation records, grievances, integration logs) with DB-enforced rules | Fully implemented |
| Rule: approved is not paid; mock can never confirm; bank or PFMS confirmation needs a live source; attested import needs a named officer | Fully implemented, tested on both databases |
| `MOCK` connector (synthetic, stamped, cannot confirm) | Working with synthetic data |
| `FILE_IMPORT` connector (this platform's own CSV template, optional attestation by an officer with `payments:attest`) | Working with authorised file imports, in our template only |
| `LIVE` connector | **Does not exist.** `get_connector("live")` raises `LiveModeUnavailable` |
| Claim creation, incentive calculation, approval workflow service, payment batch creation | Not built (tables only) |
| Worker payment dashboard, grievance workflow, Hindi voice status answers from verified events | Not built before V3 |
| Official rate card | Not available, only a file marked `SAMPLE_ONLY` |
| Any connection to eKavach, BCPM MIS, FAMS, PFMS, bank, HFR, NPCI | **None** |

## 8. Licences of reference material

| Project | Licence (from the file in the clone) | Handling |
|---|---|---|
| ArgusoftOpen/medplat | `LICENSE` file is Eclipse Public License v2.0. GitHub reports EPL-2.0. The DPG registry says ECL-2.0. **Conflict recorded, owner clarification needed.** | Read for ideas and negative findings only. No code, schema, text or form definitions copied. EPL-2.0 is weak copyleft, so copying would carry obligations we do not want |
| NirvyaLabs/Krama-Core | Apache License 2.0 (`LICENSE` file) | Pattern reference only. No code copied, so no notice is carried. If any file is ever adapted, Apache-2.0 attribution and a NOTICE entry are required |
| IHAT page, DPG page | Publication text, no licence read | Facts summarised in our own words with a link |

The clones live outside the repository (`/projects/sandbox/medplat`, `/projects/sandbox/krama-core`)
and are not committed.

## 9. Classification of each target system

Definitions: **Verified** = read from an official or published source in section 1. **Historical**
= published account that may be out of date. **Public docs** = a public specification was read.
**Onboarding** = would need government permission or documents. **Private** = internal, not
documented to us.

| System | Verified | Historical | Public docs | Onboarding needed | Private | Built here | Needs future authorisation |
|---|---|---|---|---|---|---|---|
| ASHA voucher workflow (ANM, BCPM, MOIC, BAM) | IHAT page | Yes (2018 to 2022 account) | No | n/a | n/a | Statuses in schema; no workflow service yet | Any import from BCPM MIS |
| BCPM MIS (`nhm-bcpm.in`) | Menu labels only | Yes | No | Yes | Its APIs | Nothing connects | Yes |
| eKavach | Not verified | No | No | Yes (assumed) | Yes | Nothing | Yes |
| UP FAMS | Not verified | Not verified | No | Yes (assumed) | Yes | Nothing | Yes |
| PFMS | BAM upload mentioned by IHAT | Yes | No | Yes (assumed) | Yes | Nothing | Yes |
| Bank and NPCI status | Not verified | No | No | Yes (assumed) | Yes | Nothing | Yes |
| ABDM HFR | Not verified | No | No | Yes (assumed) | n/a | Nothing | Yes |
| API Setu | Reached, listings not read | No | Not verified | Yes (per API provider) | n/a | Nothing | Yes |
| MEDPlat | Code read | n/a | n/a | n/a | n/a | Not used | n/a |
| Other state ASHA payment apps | Not verified | Not verified | Not verified | Not verified | n/a | State isolation designed (see architecture) | Per state |

Further public sources to read when a network path allows: the PFMS DBT FAQ and any public PFMS
API or file-format notes, the DBT Mission and CGA guidance on DBT payment-status processes, NPCI's
public documents on APBS and NACH return codes, ABDM HFR developer pages, and published state ASHA
incentive portals (for example from Bihar, Rajasthan, Odisha), checking each licence and terms before use.

## 10. Implementation status for each capability

The labels are the ones the product specification asks for. A capability can have more than one.

| Capability | Fully implemented | Synthetic data | Authorised file import | Official sandbox or production | Waiting for permission | Waiting for documentation |
|---|---|---|---|---|---|---|
| Payment tables, constraints, audit | Yes | | | | | |
| Mock status events | | Yes | | | | |
| Our-template CSV import with attestation | | | Yes (our template only) | | | |
| Official-format file import (PFMS, FAMS, bank) | | | | | Yes | Yes |
| eKavach, BCPM MIS data feed | | | | | Yes | Yes |
| FAMS and PFMS API, SFTP or webhook | | | | | Yes | Yes |
| Bank and NPCI status | | | | | Yes | Yes |
| HFR facility lookup | | | | | Yes | Yes |
| Connector framework, state isolation, sync, reconciliation, dashboards, voice status (V3 phases 2 to 8) | Yes, see `docs/integration/GOVERNMENT_CONNECTOR_ARCHITECTURE.md` | Yes (mock adapters, mock government server) | Yes (our templates only) | | | |
| Official sandbox or production connection | **None. No sandbox or production connection exists or is claimed.** | | | | | |

Updated at the end of V3. Per-system detail is in `docs/integration/UP_PAYMENT_INTEGRATION.md`, `docs/integration/PFMS_INTEGRATION_SPEC.md`, `docs/integration/FAMS_INTEGRATION_SPEC.md` and `docs/integration/EKAVACH_INTEGRATION_SPEC.md`.

## 11. Open questions for the government owners

1. Does UP route ASHA incentive payments through FAMS, PFMS directly, or both, and what status
   does each return to NHM-UP?
2. Can NHM-UP share the PFMS file or SFTP formats, or an approved periodic export, with a
   third-party transparency tool?
3. Which official identifier ties a voucher to a payment line (head code, ASHA ID, beneficiary
   code, sanction or batch number)?
4. What are the official head-wise rates for the current financial year?
5. Who can sign the authorisation for read-only status access, and under which data-sharing terms?
6. Which MEDPlat licence applies, EPL-2.0 or ECL-2.0 (owner question, affects only reuse of its code)?
