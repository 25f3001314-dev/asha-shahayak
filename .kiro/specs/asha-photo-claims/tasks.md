# Tasks: photo claims

Status after the build. Test counts at each step: SQLite passed/skipped, PostgreSQL passed/skipped.

- [x] 1. Audit and `docs/PHOTO_CLAIMS_AS_IS_HI.md` (baseline SQLite 727/249, PostgreSQL 974/2)
- [x] 2. Flags, migration 0010, readers (Sarvam `doc_ai`, Gemini, mock), engine 1, messages, encrypted store with retention, service, tests, mutation check (SQLite 842/288, PG 1128/2)
- [x] 3. WhatsApp image and document branches, yes/no, claim questions, stage notices, TTS pace, demo bot `/api/photo` and `/api/notices` (SQLite 869/314, PG 1182/2)
- [x] 4. MOIC review screen, `demo-up` additions, offline demo reader, `demo-fast-forward` (SQLite 882/322, PG 1202/2)
- [x] 5. CSV rule v2, rate card draft and verify CLI (SQLite 934/322, PG 1254/2)
- [x] 6. Docs: these spec files, README honest limits and env vars, `DEMO_WALKTHROUGH_HI.md`, Render pre-deploy checklist, audit status section

Open (not built):

- [ ] Run with a real WhatsApp number and real ASHAs
- [ ] Measure OCR accuracy on handwritten forms; match the schema to the real form
- [ ] Verified rates, and wiring the verified rate card file into the claim engines
- [ ] Consent, encrypted phone storage and Meta template for a closed 24-hour window
- [ ] Live test of Sarvam `doc_ai`, Gemini, WhatsApp send and TTS
- [ ] Merge with the user's unpushed Codespace files (`whatsapp.py`, `data/status_v2_sample (1).csv`, `docs/samples/ASHA_PROJECT_FULL_HI.md`)
