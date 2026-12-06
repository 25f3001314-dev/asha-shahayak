# फ़ोटो से दावा: आज की स्थिति (AUDIT)

यह दस्तावेज़ कोड बदलने से पहले का audit है। आधार: branch `feature/v5-photo-claims`, commit `0737cd1` (branch `feature/v4-whatsapp-payment-journey` से), working tree साफ़ था। यहाँ जो लिखा है वह इस repo की फ़ाइलें पढ़कर और tests चलाकर लिखा गया है। जिसे पढ़कर या चलाकर नहीं देखा, उसे "मिलान बाकी" लिखा है।

## 0. Baseline (पूरा `pytest`, इस audit में खुद चलाया)

| डेटाबेस | नतीजा |
|---|---|
| SQLite (`.venv/bin/python -m pytest -q -p no:cacheprovider`) | **727 passed, 249 skipped** |
| असली PostgreSQL 16 (`/projects/sandbox/.pgtest/run.sh ...`) | **974 passed, 2 skipped** |

दस्तावेज़ में "677 passed, 248 skipped" लिखा था, वह पुरानी गिनती है। आज का baseline ऊपर की गिनती है। अंत में इससे कम नहीं होना चाहिए।

## 0.1 इस repo में क्या नहीं है

नीचे की चीज़ें इस repo में **नहीं मिलीं**। ये सिर्फ़ उपयोगकर्ता के Codespace में हैं और अभी push नहीं हुईं:

- `asha_shahayak/claims_intake/` (`readers.py`, `validation.py`, 9 tests)
- `.kiro/specs/asha-photo-claims/` (`requirements.md`, `design.md`, `tasks.md`)
- `docs/samples/incentive_form_page1.jpg`, `docs/samples/incentive_form_page2.jpg`
- `KIRO_PROMPT_HI.md`, `KIRO_NEXT_HI.md`, `docs/CSV_RULE_V2_HI.md`

इनके लिए स्थिति: **नहीं मिला (इस repo में नहीं; उपयोगकर्ता के Codespace में अनपुश्ड)**। हम इनकी नकल या अंदाज़े से नया संस्करण नहीं बनाएँगे। जो ज़रूरी है वह नए सिरे से बनेगा, और Codespace वाली फ़ाइलें बाद में आएँ तो नाम टकराने पर उन्हें हाथ से मिलाना होगा (खुला सवाल 1)।

`docs/samples/` में आज सिर्फ़ `demo_status.csv`, `voucher_example.csv`, `voucher_template.csv` और `README.md` हैं। फ़ॉर्म की कोई फ़ोटो नहीं है, इसलिए परिशिष्ट A के कॉलम जैसे लिखे हैं वैसे ही लिए जाएँगे और **"मिलान बाकी"** चिह्नित रहेंगे।

## 1. सेक्शन 4 की तालिका का मिलान

स्थिति: सही / आधा / ग़लत / नहीं मिला।

| हिस्सा | फ़ाइल | स्थिति | ढकने वाला test | टिप्पणी |
|---|---|---|---|---|
| WhatsApp text और audio | `whatsapp.py`, `meta.py` | **सही** | `tests/test_whatsapp.py`, `tests/test_meta.py` | `_process_message` सिर्फ़ `text` और `audio` जानता है। असली नंबर का test बाकी |
| WhatsApp image और document | `whatsapp.py` | **सही (यानी नहीं बना)** | कोई नहीं | image या document आने पर `_process_message` चुपचाप `None` लौटाता है और `process_message` उसे `processed` चिह्नित कर देता है। ASHA को कोई जवाब नहीं जाता |
| आवाज़ से text, text से आवाज़ | `asr.py`, `tts.py`, `audio.py` | **सही** | `tests/test_audio.py`, `tests/test_tts.py`, `tests/test_whatsapp.py` | `asr.py` में `AsrStub` और `SarvamAsr`; `tts.py` में `synthesize_hindi` |
| text से दावा पढ़ना | `extraction.py` | **सही** | `tests/test_extraction.py`, `tests/test_extraction_dates.py`, `tests/test_demo_extraction.py` | सिर्फ़ 3 गतिविधियाँ |
| दर × संख्या | `rules.py`, `data/sample_rate_cards.csv` | **सही** | `tests/test_reconciliation.py` | दरें SAMPLE हैं। पैसा पूरे रुपये (int) है, paise नहीं |
| मंशा पहचानना | `intent.py` | **सही** | `tests/test_intent.py` | शब्दावली से। "दावा कहाँ है", "क्यों reject", "क्या छूटा" नहीं हैं |
| सबूत की अवस्थाएँ, जवाब की जाँच | `factset.py`, `validator.py`, `reconciliation.py` | **सही** | `tests/test_factset.py`, `tests/test_validator.py`, `tests/test_reconciliation.py` | `send_reply` हर जवाब पर `validate_reply` चलाता है |
| स्थिति-CSV (7 कॉलम) और registry | `status.py`, `registry.py` | **आधा** | `tests/test_registry.py`, `tests/test_demo_pipeline.py`, `tests/test_voucher_csv.py` | 7-कॉलम, 4-कॉलम और voucher (9-कॉलम) तीनों format बने हैं। दस्तावेज़ में voucher format का ज़िक्र नहीं है। v2 नहीं है |
| लॉगिन और भूमिकाएँ | `auth/` | **सही** | `tests/test_auth.py`, `tests/test_worker_isolation.py` | |
| दावा सेवा ANM→BCPM→MOIC→BAM | `claims_service/` | **सही** | `tests/test_claims_service.py` | विस्तार नीचे खंड 2.8 में |
| MOIC पोर्टल `/dashboard` | `dashboard.py`, `templates/dashboard.html` | **सही** | `tests/test_dashboard.py`, `tests/test_dashboard_security.py`, `tests/test_portal_copy.py` | CSV अपलोड, शिकायतें, सूचनाएँ हैं। **दावा-समीक्षा या फ़ोटो की कोई स्क्रीन नहीं।** `dashboard.py` में `claims_service` का कोई इस्तेमाल नहीं |
| सूचनाएँ (कतार) | `notices.py` | **सही** | `tests/test_statement_notices.py` | `NoticeStore`, `queue_notices`, `send_pending`। दावे के चरण बदलने पर सूचना नहीं बनती |
| browser demo bot | `demo_test_bot/` | **सही** | `tests/test_demo_*.py`, `tests/test_demo_security.py` | text और voice। फ़ोटो नहीं |
| शिकायत, ledger, government_integration | `complaints.py`, `ledger.py`, `government_integration/` | **सही** | `tests/test_complaints_api.py`, `tests/test_ledger.py`, `tests/test_government_*.py` | जैसे हैं वैसे रहेंगे |
| दस्तावेज़-पाठक और जाँच | `claims_intake/readers.py`, `validation.py` | **नहीं मिला (इस repo में नहीं; उपयोगकर्ता के Codespace में अनपुश्ड)** | नहीं मिला | 9 tests का दावा जाँचा नहीं जा सका |
| spec | `.kiro/specs/asha-photo-claims/` | **नहीं मिला (इस repo में नहीं; उपयोगकर्ता के Codespace में अनपुश्ड)** | लागू नहीं | |

**तालिका में न मिली मौजूदा चीज़ें:**
- `scripts/run_demo.sh` जो `cli demo-up` (`asha_shahayak/demo_up.py`) चलाता है। एक ही कमांड में demo डेटाबेस, secrets (`demo_run/.env.demo`) और accounts बनते हैं। test: `tests/test_demo_up.py`।
- `asha_shahayak/demo_login.py`: demo में sign-in का guarded prefill। test: `tests/test_demo_login.py`।
- voucher CSV format (`VOUCHER_HEADER`, `voucher_claim_line`) `StatusStore.import_csv` में, और `docs/samples/voucher_*.csv`।
- कई महीनों का statement (`whatsapp_statement_reply`) और payment-stage जवाब (`whatsapp_payment_stage_reply`), `government_integration/dashboards/voice_status.py` में।
- सूचना outbox `notices.py` (ऊपर)।
- `government_integration/demo_marker.py`: `is_demo_asha_id`, `badge`, `demo_claim_ids`। "SYNTHETIC/डेमो" चिह्न का मौजूदा पैटर्न यही है।
- `retention.py`: `run_retention` और `retention_loop`।

**दस्तावेज़ से टकराव (नाम और env):**
- `ASHA_DEMO_MODE` कहीं नहीं है। मौजूदा env `ASHA_DEMO_ENABLED` है (`config.py` में `demo_enabled`), जो `/chat`, `/api/*` चालू करता है। `ASHA_DEMO_MODE` (डेमो दरों के लिए) और `ASHA_PHOTO_CLAIMS_ENABLED` नए बनेंगे।
- `demo_up.py` के demo accounts: `demo-moic`, `demo-bcpm`, `demo-asha1` (ASHA ID `DEMO-ASHA-001`)। **`demo-anm` नहीं है** और `demo-asha` नाम भी नहीं। दस्तावेज़ का `demo-fast-forward` ANM के बिना नहीं चल सकता। DEMO_WALKTHROUGH_HI.md में भी `demo-anm` नहीं मिला।
- Appendix B का नमूना CSV `DEMO-ASHA-001..005` इस्तेमाल करता है। `DEMO_PHONES` में 5 demo ASHA हैं, नाम मेल खाते हैं।

## 2. नियमों का नक्शा

| जगह | क्या तय करती है |
|---|---|
| `rules.py` | `RateCard`, `load_rate_cards`, `find_rate_card`, `calculate_amount`। दर × संख्या (या `flat_monthly`)। पैसा पूरे रुपये में। `month_start` महीने से तारीख़ निकालता है |
| `extraction.py` | text से गतिविधि (3: `vaccination`, `home_visit`, `antenatal_visit`), महीना, संख्या (अंक और शब्द), राशि, तारीख़ के उम्मीदवार, आपात-शब्द। त्रुटि कोड (`activity_not_found`, `count_invalid`, `amount_out_of_range`, `date_needs_confirmation`, `month_not_found`) |
| `intent.py` | शब्दावली से मंशा: greeting, followup_status, grievance_request, payment_status, payment_stage, payment_statement। `intent_reply` के नियत जवाब |
| `validator.py` | `validate_reply`: जवाब की हर ₹ राशि और तारीख़ `FactSet` में होनी चाहिए; स्थिति-शब्द (pending, voucher, approval, payment, "लंबित" आदि) के लिए `payment_status` fact VERIFIED या SMS होना चाहिए; बहु-पंक्ति जवाब में हर पंक्ति अपने facts से। नाकाम होने पर `safe_fallback` |
| `factset.py` | `EvidenceState` (VERIFIED, SMS, DERIVED, REPORTED, UNKNOWN, CONFLICTING), `Fact`, `FactSet`, `factset_from_result`। "No evidence, no claim" का आधार |
| `reconciliation.py` | `reconcile_saved_text`: दर से अपेक्षित राशि, ASHA की बताई राशि से फ़र्क़ (`find_gap`), `Ledger` में प्रविष्टि, `StatusStore` से अधिकारी की स्थिति, और फ़र्क़ ≥ 0 या रिकॉर्ड न मिलने पर शिकायत का मसौदा |
| `gaps.py` | `find_gap`: अपेक्षित और बताई राशि का अंतर |
| `status.py` | अधिकारी की स्थिति (`officer_status`): stages `anm_pending`, `moic_pending`, `bam_pending`, `paid`; `STAGE_LABELS` में `paid` नहीं है (`paid` का पाठ `build_reply` में अलग लिखा है); CSV के तीन format; `head_aliases`; `find`, `heads_for_month`; `ALTER TABLE` से नए nullable कॉलम |
| `registry.py` | ASHA ID और फ़ोन का नमक-वाला hash; `bind_sender`, `resolve_sender` |
| `claims_service/` | मंच के भीतर का दावा-workflow (खंड 2.8) |
| `complaints.py` | शिकायत मसौदा, `latest_pending_for_sender`, `decide` (हाँ/नहीं) |
| `session.py` | `QueryMemory` (पिछली प्रविष्टि), `sender_hash` |
| `retention.py` | `run_retention` और `retention_loop`: intake payload, शिकायत मसौदे, QueryMemory, auth sessions, integration raw payload की सफ़ाई |

### 2.8 `claims_service` की जाँच (सवालों के जवाब, कोड पढ़कर और tests से)

- **MOIC का अस्वीकार और लौटाना कारण के साथ:** हाँ। `transition(..., "moic", "reject" | "return", reason=...)`। कारण खाली हो तो `reason_required` (422)। कारण `ApprovalHistory.reason` (255 अक्षर तक) में जाता है, और DB में constraint `negative_decision_needs_reason` भी है। reject पर status `REJECTED`, return पर `RETURNED_FOR_CORRECTION`। test: `test_reject_and_return_need_a_reason_and_are_recorded`।
- **राशि सिर्फ़ घट सकती है:** हाँ। MOIC के `advance` पर `approved_amount_paise` की छत `eligible_amount_paise` है। `amount > ceiling` पर `amount_above_previous` (422); घटाने पर कारण ज़रूरी। यही ANM (`verified`) और BCPM (`eligible`) पर भी लागू है। test: `test_an_amount_can_be_lowered_with_a_reason_and_never_raised`।
- **maker-checker:** हाँ। एक व्यक्ति एक दावे के दो चरण तय नहीं कर सकता (`earlier` जाँच), और जिसने दावा बनाया या जिसकी दर्ज की गई गतिविधि पर कोई item टिका है वह कोई भी चरण तय नहीं कर सकता (`_made_claim`)। tests: `test_a_stage_cannot_be_decided_twice_and_one_person_cannot_hold_two_stages`, `test_the_person_who_recorded_or_built_a_claim_cannot_enter_it`, `test_a_builder_alone_and_a_recorder_alone_are_each_blocked`, `test_an_independent_bcpm_can_still_enter_the_claim`।
- **`expected_version`:** हाँ, `stale_version` (409)।
- **भुगतान:** `claims_service` कभी `paid_amount_paise` नहीं लिखता और `claim_view` में `payment.confirmed` हमेशा `False` है। test: `test_no_service_status_is_external_or_paid`।
- **"BCPM के दर्ज किए दावे" का खुला मुद्दा, पक्का हुआ:** `BCPM` के पास `CLAIMS_RECORD` भी है और `CLAIMS_ENTER` भी, और `_require_record_rights` ASHA और BCPM दोनों को दावा बनाने देता है। लेकिन जो BCPM किसी दावे को बनाए या उसकी गतिविधि दर्ज करे, वह उसी दावे का BCPM-चरण नहीं कर सकता (`same_person`, 403)। यानी दावा बनाने वाला BCPM अपना दावा आगे नहीं बढ़ा सकता, दूसरे स्वतंत्र BCPM को करना होगा। फ़ोटो वाले नए flow में दावा ASHA (whatsapp-intake) की ओर से बनेगा, इसलिए यह नियम BCPM को नहीं रोकेगा, पर **demo में एक ही demo-bcpm से दावा दर्ज करके उसी से BCPM-चरण करने की कोशिश `same_person` से रुकेगी।** इसलिए `demo-fast-forward` को दावा बनाने वाले से अलग खाते से चरण चलाने होंगे (नीचे जोखिम 2)।

### जोखिम और अंतराल, जो नए flow को सीधे छूते हैं

1. **"whatsapp-intake" principal का `user_id` नहीं होता।** `record_activity` और `build_claim` दोनों `_require_record_rights` बुलाते हैं, जो `_require_named` से `principal.user_id is None` पर `named_account_required` (403) देता है। यानी `user_id` के बिना कोई principal दावा नहीं बना सकता। विकल्प: (क) हर registry-बंधी ASHA के लिए असली `users` खाता, (ख) `claims_service` में एक संकीर्ण अपवाद जो सिर्फ़ `auth_method == "whatsapp-intake"` को और सिर्फ़ उसी की ASHA के लिए खोले, (ग) एक साझा "whatsapp-intake" सेवा-उपयोगकर्ता खाता। **default: (ग)**। एक असली `users` पंक्ति (role ASHA, कोई login password नहीं, `asha_id` अलग-अलग नहीं बँधा), और ASHA की पहचान registry से हर बार जाँची जाए। कारण: audit और `_made_claim` `actor_user_id` पर टिके हैं और उन्हें बदलने की ज़रूरत नहीं पड़ती। इस पर `_reaches_worker` ASHA के लिए `worker_for_principal(principal)` देखता है, जो `principal.asha_id` से चलता है, इसलिए हर अनुरोध के लिए principal में उस ASHA का `asha_id` डालना होगा (साझा खाता सीधे नहीं चलेगा)। यह डिज़ाइन का ठोस काम है, FEAT के बाद के चरण में तय होगा।
2. **demo में ANM खाता नहीं है।** `DEMO_USERS` में सिर्फ़ moic, bcpm, asha1 हैं। `demo-fast-forward` को ANM और अलग BCPM खाते चाहिए (maker-checker के कारण दो अलग चरण एक व्यक्ति से नहीं होंगे)।
3. **एक ASHA और महीने का एक ही दावा।** `build_claim` का `idempotency_key` `build:{worker}:{year}-{month}` है। एक ही महीने की दूसरी फ़ोटो पुराने दावे में जुड़ेगी या (अगर दावा समीक्षा में है) `claim_already_in_review` से रुकेगी। "दोहराई गतिविधि / उस महीने का दावा पहले बन चुका" की जाँच इसी से बनेगी।
4. **ActivityType एक बंद enum है (10 मान)।** `record_activity` सिर्फ़ इन्हीं को मानता है (`maternal_health`, `immunization` आदि), और head से मेल `ActivityHeadMapping` तालिका से आता है। फ़ॉर्म की A-क्रम संख्याएँ (A5, A12, A40...) इनमें नहीं हैं। सबसे सुरक्षित default: फ़ोटो की हर पंक्ति `other_approved` के साथ दर्ज हो और `ActivityHeadMapping`/`IncentiveHead` में डेमो-केवल पंक्तियाँ हों; पर `build_claim` की गणना `quantity = 1` और प्रति-गतिविधि दर पर है, जबकि फ़ॉर्म "संख्या × दर" देता है। हर इकाई की अलग गतिविधि बनाना या `claims_service` में मात्रा-सहित item का रास्ता, दोनों में से एक चुनना होगा (खुला सवाल 5)।
5. **`claim_view` में MOIC का कारण `history[].reason` में है**, और सीधे `remarks` में नहीं। "क्यों reject हुआ" का जवाब `history` की आख़िरी `reject`/`return` प्रविष्टि के `reason` से बनेगा। अधिकारी का नाम नहीं, सिर्फ़ `role` मौजूद है, जो नियम के अनुकूल है।
6. **फ़ोटो का संदर्भ दावे से जोड़ने की कोई जगह नहीं।** `Activity.evidence_ref` है (`record_activity(... evidence_ref=...)`), पर `Claim` पर नहीं। नई तालिका Alembic `0010` से आएगी।

## 3. WhatsApp बॉट का मौजूदा हाल (`whatsapp.py`)

- **संदेश type:** सिर्फ़ `text` और `audio`। बाकी (image, document, video, sticker...) के लिए कोई शाखा नहीं; `process_message` उन्हें `processed` चिह्नित कर देता है और ASHA को कुछ नहीं जाता।
- **Webhook:** `POST /webhooks/whatsapp` पहले `X-Hub-Signature-256` की HMAC-SHA256 जाँच (`verify_signature`) करता है, फिर तुरंत `{"received": true}` लौटाकर `process_payload` को `BackgroundTasks` में चलाता है। `GET` से verify-token जाँच होती है। Meta की सेटिंग पूरी न हो तो 503।
- **Idempotency:** `process_message` में `IntakeStore.save_or_get(source="whatsapp", external_message_id=message_id, ...)`। वही message ID दोबारा आए और status `processed` हो तो कुछ नहीं होता। तभी `failed` वाला दोबारा चल सकता है। payload में फ़ोन नहीं रखा जाता (`minimize_whatsapp_message`)।
- **text का रास्ता:** `reply_context_for_text`: (1) registry चालू हो तो `resolve_sender`; बिना बंधे भेजने वाले से `ASHA-...` ID माँगी जाती है और `bind_sender` से जोड़ी जाती है; (2) `_confirmation_context` (हाँ/नहीं और रद्द करने के शब्द); (3) alias सुधार; (4) `extract_claim`; (5) payment_statement और payment_stage के जवाब; (6) मंशा; (7) `reconcile_saved_text`। जवाब और `FactSet` लौटते हैं।
- **audio:** `media_client.download` → `voice_text` (`prepare_for_asr` / `to_wav_16k` → ASR) → वही `reply_context_for_text`; जवाब के आगे `मैंने सुना: "..."`। विफल होने पर सरल संदेश और status `failed`।
- **हाँ/नहीं की पुष्टि:** सिर्फ़ शिकायत के लिए। `latest_pending_for_sender(sender_hash)` से लंबित शिकायत मिलती है। `confirmation_value` सख़्त है: `_YES_TOKENS`, `_NO_TOKENS`, `_YES_PHRASES`, `_NO_PHRASES`, और हाँ और नहीं दोनों हों तो `None`। अस्पष्ट उत्तर पर 3 कोशिशों के बाद reset। `is_escape_command` ("रद्द", "cancel", "reset"...) सब मिटा देता है। **इसके लिए `session_salt` ज़रूरी है**, वरना पुष्टि बंद रहती है। दावे की पुष्टि के लिए अलग state नहीं है, बनानी होगी।
- **जवाब भेजना:** `send_reply` केवल `WA_REPLY=1` पर भेजता है, पहले `validate_reply` चलाता है, नाकाम हो तो `safe_fallback`। सफल होने पर `_send_voice` (`synthesize_hindi` → `to_ogg_opus` → `upload_media` → `send_audio`) कोशिश-भर करता है। **लेटेंट गड़बड़ी:** `send_reply` में `except AudioTooShortError:` शाखा `reply`/`facts`/`failed` नाम बनाती है जिनका कोई उपयोग नहीं, और वह इस ब्लॉक में कभी उठती भी नहीं। यह निष्क्रिय कोड है, व्यवहार नहीं बदलता।
- **`MediaClient`:** `download(media_id)` है, नाम और ब्योरा audio जैसे (`audio` चर)। image/document के लिए वही दो-चरण (Graph से URL, फिर बाइट) काम करेगा, सामान्य करना आसान है। आकार की कोई सीमा या content-type जाँच नहीं है।
- **सूचनाएँ:** `_deliver_queued_notices` ASHA के अगले **text** संदेश के बाद चलता है (audio के बाद नहीं), बशर्ते `WA_REPLY=1`, `session_salt` हो और `NoticeStore.pending(asha_id)` में कुछ हो। फ़ोन उसी समय संदेश से मिलता है और कहीं रखा नहीं जाता (registry में सिर्फ़ hash)। `notices.py` में दो प्रकार हैं: `delay_alert` और `csv_notice` (`MAX_ATTEMPTS = 3`, हर ASHA पर अधिकतम 5 CSV पंक्तियाँ, 90 दिन retention)। दावे के चरण-बदलाव की कोई सूचना आज नहीं बनती।

## 4. demo bot का मौजूदा हाल (`demo_test_bot/main.py`, `index.html`)

- **routes:** `GET /chat` (पन्ना), `GET /api/health`, `POST /api/text`, `POST /api/voice`, और स्टैंडअलोन app पर `GET /`। सब `require_demo_enabled` के पीछे: `settings.demo_enabled` (`ASHA_DEMO_ENABLED`) बंद हो तो **404**। `/api/text` और `/api/voice` पर `require_permission(Permission.CHAT_USE)`; `/api/health` बिना लॉगिन सिर्फ़ `{"ok": true}`, लॉगिन पर और ब्योरा।
- **ASHA बंधन:** `_locked_asha_id`: `CHAT_ANY_WORKER` न हो तो उपयोगकर्ता सिर्फ़ अपनी `asha_id` देख सकता है, किसी और की ID माँगने पर वही वाक्य (`OWN_ID_ONLY_REPLY`)। `_scoped_session` में उपयोगकर्ता और `x-session-id` दोनों शामिल हैं।
- **सीमाएँ:** audio अधिकतम 5 MB (`MAX_AUDIO_BYTES`), कम से कम 1500 बाइट; text अधिकतम 5000 अक्षर।
- **`whatsapp.py` से दोबारा इस्तेमाल:** सिर्फ़ `ASHA_ID_PATTERN` और `reply_context_for_text`। यानी demo का text रास्ता वही है जो WhatsApp का। audio के लिए demo में **अपना** `transcribe_voice` (सीधे Sarvam STT) है, `whatsapp.voice_text` नहीं। भुगतान के सवाल `payment_status_reply` से अलग रास्ते पर जाते हैं।
- **sender:** `demo-{session}` (hash होकर शिकायत-पुष्टि में जाता है)।
- **उत्तर में आवाज़:** `attach_audio` से (TTS), `speak` फ़्लैग पर text के लिए भी।
- **फ़ोटो:** कोई route या बटन नहीं। `/api/photo` नया बनेगा, उसी `_demo_only` और `_chat_user` के साथ।
- **demo चलाना:** `bash scripts/run_demo.sh` → `cli demo-up`, जो `ASHA_DEMO_ENABLED=true` लगाता है, `demo_run/` में अलग SQLite बनाता है, और अपने secrets (`ASHA_INTEGRATION_ENCRYPTION_KEYS` सहित) बनाता है, इसलिए फ़ोटो का Fernet भंडारण demo में चल सकेगा।

## 5. गतिविधियों का मेल

| रास्ता | गतिविधि का नाम | से दर |
|---|---|---|
| text (`extraction.py`) | `vaccination`, `home_visit`, `antenatal_visit` | `data/sample_rate_cards.csv` (SAMPLE) |
| स्थिति-CSV का `head` | `vaccination`, `home_visit`, `institutional_delivery`, `family_planning`, ... | `head_aliases` तालिका |
| `claims_service` | `ActivityType` के 10 मान, और `IncentiveHead`/`ActivityHeadMapping` से head | `RateCardVersion` (OFFICIAL या SAMPLE_ONLY) |
| फ़ोटो (नया) | `A1` से `A74` | डेमो में A5, A12, A40 (सिर्फ़ `ASHA_DEMO_MODE=1`) |

तीन नामकरण अलग हैं और आपस में जुड़े नहीं हैं। प्रस्ताव (default): text की 3 पुरानी गतिविधियाँ **जैसी हैं वैसी** चलें। फ़ोटो का `A`-क्रम एक नई alias तालिका (`ADMIN_CONFIGURED`, `head_aliases` के पैटर्न पर) से जुड़े। डेमो में alias नहीं, सीधे A-क्रम की डेमो दरें। "फ़ॉर्म की गतिविधि A-क्रम" और "पुरानी text गतिविधि" को आपस में अपने आप नहीं मिलाया जाएगा, क्योंकि कोई सत्यापित मिलान नहीं है। असली दरें और मिलान admin के सत्यापन के बाद ही।

## 6. `claims_intake/` और spec की जाँच

दोनों इस repo में **नहीं मिले (इस repo में नहीं; उपयोगकर्ता के Codespace में अनपुश्ड)**। इसलिए: (क) `readers.py` और `validation.py` कितने काम के हैं, यह नहीं जाँचा जा सकता; (ख) spec फ़ाइलों से टकराव सूची नहीं बन सकती। default: `claims_intake/` नए सिरे से इसी दस्तावेज़ की रूपरेखा पर बनेगा (`DocumentReader` interface, `MockDocumentReader`, `SarvamDocumentReader`, वैकल्पिक Gemini)। `.kiro/specs/asha-photo-claims/` नए सिरे से लिखे जाएँगे, और जब उपयोगकर्ता का अपना संस्करण push हो तो उसे हाथ से मिलाना होगा। जो कुछ सिर्फ़ mock से test हुआ है उसे "mock-tested" लिखा जाएगा, "live" नहीं।

## 7. खुले सवाल और चुने हुए default

| # | सवाल | default (कारण) |
|---|---|---|
| 1 | Codespace का `claims_intake/` और spec बाद में push हों तो नाम टकराएँगे | इस repo में नया बनाओ, टकराव होने पर उपयोगकर्ता मिलाए (अनपुश्ड काम पर अंदाज़ा नहीं) |
| 2 | फ़ॉर्म के असली कॉलम और शीर्षक | परिशिष्ट A जैसे हैं वैसे, "मिलान बाकी" चिह्न के साथ |
| 3 | असली दरें | कोई नहीं। डेमो A5=100, A12=200, A40=50 सिर्फ़ `ASHA_DEMO_MODE=1` पर, "डेमो दर" लेबल के साथ |
| 4 | whatsapp-intake principal का `user_id` (जोखिम 1) | एक सीमित सेवा-उपयोगकर्ता खाता, और ASHA की पहचान हर बार registry से |
| 5 | A-क्रम और `quantity = 1` वाला `build_claim` (जोखिम 4) | `claims_service` का मौजूदा रास्ता न तोड़ना: फ़ोटो की हर पंक्ति के लिए डेमो-केवल head और दर, और मात्रा का हिसाब इंजन-1 में; `claims_service` में बदलाव तभी जब बिना बदले संभव न हो |
| 6 | `demo-anm` और दो अलग BCPM खाते | `demo_up.py` में जोड़ना (maker-checker के लिए) |
| 7 | सूचना भेजने की सीमा (24-घंटे का window, फ़ोन सिर्फ़ hash में) | window खुला हो तो तुरंत; वरना कतार में, ASHA के अगले संदेश पर (`_deliver_queued_notices` का पैटर्न)। फ़ोन रखने और template भेजने का विकल्प P1, और सहमति के साथ ही |
| 8 | image न चले तो | single-page PDF में बदलना (Sarvam docs से जाँचकर) |
| 9 | `ASHA_DEMO_MODE` बनाम `ASHA_DEMO_ENABLED` | दोनों अलग रहें: पहला डेमो दरें, दूसरा `/chat` का पन्ना। `demo-up` दोनों लगाए |
| 10 | "फ़ोटो भेजने पर PHOTO_CLAIMS बंद हो" | विनम्र संदेश, कुछ दर्ज नहीं, message ID `processed` चिह्नित हो ताकि दोबारा न चले |
| 11 | CSV नियम v2 का पूरा पाठ (`docs/CSV_RULE_V2_HI.md`) इस repo में नहीं | सेक्शन 5.6 के सार से, P1 में |
| 12 | फ़ोटो एक से ज़्यादा पन्नों की हो | पहले एक पन्ना या PDF (10 पेज सीमा, Sarvam docs से जाँचकर) |
| 13 | `send_reply` की निष्क्रिय `except AudioTooShortError` शाखा | जैसी है वैसी छोड़ें (दायरे से बाहर), यहाँ सिर्फ़ दर्ज |

## 8. आगे का क्रम

इस audit के बाद सीधे सेक्शन 7 की P0 सूची पर, ऊपर के default के साथ। payment का कोई नया लेखन नहीं (नए modules में `paid` या `paid_amount_paise` का grep हर चरण में)।

## 9. बनाने के बाद की स्थिति

ऊपर के सेक्शन 1 से 8 **कोड बदलने से पहले** के audit हैं और वैसे ही रखे गए हैं (उनमें "नहीं बना" का मतलब उस समय की स्थिति है)। नीचे की तालिका आज की स्थिति है। विवरण `.kiro/specs/asha-photo-claims/design.md` में।

**Tests:** SQLite 934 passed, 322 skipped (baseline 727/249)। PostgreSQL 16: 1254 passed, 2 skipped (baseline 974/2)। नए modules में `paid_amount_paise`, ledger या भुगतान का कोई लेखन नहीं (test और grep से जाँचा)। Alembic head 0010।

| हिस्सा | स्थिति |
|---|---|
| दस्तावेज़-पाठक (Sarvam `doc_ai` SDK, Gemini वैकल्पिक, mock, offline demo पाठक) | बना। **Sarvam और Gemini सिर्फ़ mock से test हुए, असली सेवा पर नहीं** |
| इंजन-1 (जाँच, OK / REVIEW / INCOMPLETE, हिंदी सुझाव) | बना, 26 mutants सब पकड़े गए |
| encrypted फ़ोटो भंडार, retention (90 दिन), audited पढ़ना | बना |
| WhatsApp `image` और `document`, हाँ/नहीं, दावा बनना | बना। **असली नंबर पर test नहीं, mock-tested** |
| flag बंद होने पर विनम्र संदेश, text/audio पहले जैसे | बना, tested |
| demo bot `/api/photo`, `/api/notices`, कैमरा बटन (वही pipeline) | बना |
| MOIC समीक्षा स्क्रीन (फ़ोटो, zoom, ⚠, तीन बटन, राशि का खेत नहीं) | बनी, tested |
| चरणों के संदेश (text और आवाज़), "क्यों reject हुआ?", "मेरा दावा कहाँ है?", "क्या छूटा?" | बने। WhatsApp पर संदेश आशा के **अगले संदेश के बाद** जाते हैं। आवाज़ (TTS, pace 0.9) mock-tested |
| `demo-fast-forward`, `demo-anm`, `demo-up` में flags | बने |
| CSV नियम v2 (`docs/CSV_RULE_V2_HI.md`, यहाँ नए सिरे से बना) | बना, पुराने 4 और 7 कॉलम चलते हैं |
| रेट-सूची का मसौदा CLI (`rate-card-draft`, `rate-card-verify`) | बना, mock-tested। **असली फ़ॉर्म की फ़ोटो पर नहीं चला, और सत्यापित सूची को अभी कोई engine पढ़ता नहीं** |
| सहमति, फ़ोन का encrypted भंडारण और बंद window के लिए Meta template | **नहीं बना** (P1) |
| असली दरें | **नहीं हैं**। डेमो दरें काल्पनिक हैं, सिर्फ़ `ASHA_DEMO_MODE=1` पर |

सेक्शन 7 के खुले सवालों के चुने हुए default (और जो बाद में बदले) `design.md` में दर्ज हैं। उनमें से बदला हुआ: सवाल 5 (हर पंक्ति `FORM-A<n>` head और `quantity = units` के साथ, `claims_service` बिना बदले), सवाल 6 (एक ही BCPM खाता काफ़ी है क्योंकि दावा intake खाता दर्ज करता है), सवाल 8 (image सीधे चलती है, PDF में बदलना नहीं पड़ा)। `claims_intake/` और spec उपयोगकर्ता के Codespace से मिलाना बाकी है (नए modules अलग-अलग रखे गए हैं ताकि हाथ से मिलाना आसान रहे)।
