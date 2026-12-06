# ASHA Shahayak: पूरा प्रोजेक्ट (Kiro के लिए एकमात्र मुख्य दस्तावेज़)

## 0. Kiro, पहले यह पढ़ो
- यही एक मुख्य दस्तावेज़ है। `KIRO_PROMPT_HI.md`, `KIRO_NEXT_HI.md` और `CSV_RULE_V2_HI.md` की सारी ज़रूरी बातें इसमें मिला दी गई हैं। कहीं टकराव हो तो **यही दस्तावेज़ मान्य है।** `.kiro/specs/asha-photo-claims/` की `requirements.md`, `design.md`, `tasks.md` को इसके अनुसार अपडेट करो।
- **यह छोटा update नहीं है, पूरा build है।** सिर्फ़ docs बदलना मत। docs सबसे अंत में, और सिर्फ़ उसी के हिसाब से जो सच में बन चुका हो।
- काम का क्रम: ① **AUDIT** (सेक्शन 3) → ② टकराव और सवाल साफ़ करना → ③ बनाना (सेक्शन 7) → ④ जाँच (सेक्शन 9) → ⑤ हिंदी में छोटी रिपोर्ट।
- रुकना मत। जहाँ कुछ पक्का न हो, वहाँ सबसे सुरक्षित विकल्प चुनो, कारण `design.md` में लिखो, और आगे बढ़ो।
- कल demo है। समय कम पड़े तो सेक्शन 7 की P0 सूची पूरी करो (असली Sarvam की जगह `Mock` पाठक से भी चलेगा)।

## 1. प्रोजेक्ट एक पन्ने में
आज ASHA का मासिक प्रोत्साहन फ़ॉर्म कागज़ पर भरा जाता है और अधिकारियों के पास पहुँचता है। ASHA को पता नहीं चलता कि दावा किस चरण पर है, कहाँ रुका है, या क्यों लौटाया गया।

हमारा समाधान: ASHA अपने भरे फ़ॉर्म की **फ़ोटो WhatsApp बॉट पर भेजती है।** Sarvam Document AI उसे पढ़ता है। **नियम-इंजन (कोड, LLM नहीं)** जाँचता है और ASHA को सीधी भाषा में बताता है कि क्या सही है, क्या छूटा है और कैसे ठीक करे। ASHA "हाँ" कहकर पक्का करती है। दावा ANM → BCPM → MOIC के चरणों से जाता है। MOIC अपने पोर्टल पर फ़ोटो और ⚠ निशान देखकर **मंज़ूर / अस्वीकार / लौटाओ** करता है। **हर बदलाव ASHA को क्रम से WhatsApp पर (text और आवाज़ में) मिलता है।** ASHA कभी भी पूछ सकती है "मेरा दावा कहाँ है?", "क्यों reject हुआ?"।

**इस फ्लो में भुगतान, गैप-जाँच या शिकायत की कोई बात नहीं है।** दावे की कहानी MOIC की मंज़ूरी (या अस्वीकार या लौटाने) पर पूरी हो जाती है।

## 2. असली फ्लो (क्रम से)
**ASHA की तरफ़ से:**
1. महीने के अंत में फ़ॉर्म की फ़ोटो (या PDF) WhatsApp बॉट पर भेजती है। "Document" के रूप में भेजे तो फ़ोटो साफ़ रहती है।
2. बॉट तुरंत कहता है: "फ़ोटो मिल गई, पढ़ रहे हैं।"
3. बॉट बताता है क्या पढ़ा, क्या सही है, क्या छूटा या अस्पष्ट है, और कैसे ठीक करे (जैसे "पेज सीधा रखकर रोशनी में दोबारा फ़ोटो लें")।
4. बॉट पूछता है "सही है? हाँ/नहीं।" "हाँ" के बिना कुछ दर्ज नहीं होता। "नहीं" पर क्या ठीक करना है बताता है।
5. "हाँ" पर दावा बनता है। उसके बाद ASHA को क्रम से संदेश मिलते हैं: ① फ़ोटो मिली ② पढ़ ली ③ पुष्टि हुई, दावा जमा ④ ANM के पास ⑤ BCPM के पास ⑥ MOIC के पास ⑦ मंज़ूर, या लौटाया (कारण के साथ), या अस्वीकार (कारण के साथ)।
6. वह कभी भी पूछ सकती है: "मेरा दावा कहाँ है?", "क्यों reject हुआ?", "क्या छूटा?"। जवाब text और आवाज़ दोनों में।

**MOIC की तरफ़ से:** पोर्टल (`/dashboard`) पर लॉगिन → "मंज़ूरी बाकी" सूची → दावा खोलो: फ़ोटो, पढ़ा हुआ डेटा और ⚠ निशान साथ-साथ → तीन बटन: **मंज़ूर / अस्वीकार (कारण ज़रूरी) / सुधार के लिए लौटाओ (कारण ज़रूरी)।** राशि बदलने का कोई खेत नहीं।

**Demo में:** असली WhatsApp नंबर का पूरा test अभी बाकी है। इसलिए demo का मुख्य ज़रिया **`demo_test_bot` (ब्राउज़र वाला बॉट)** होगा, जिसमें फ़ोटो भेजने का बटन जुड़ेगा। वह **वही pipeline** चलाएगा जो WhatsApp चलाएगा, कोई अलग नकली रास्ता नहीं (सेक्शन 6)।

## 3. AUDIT: पहला काम (कोड बदलने से पहले)
असली working tree पढ़ो (संभवतः branch `feature/v4-whatsapp-payment-journey`; कुछ फ़ाइलें अभी commit नहीं हैं, उन्हें मत हटाना)। फिर `docs/PHOTO_CLAIMS_AS_IS_HI.md` बनाओ। उसमें ये हों:
1. **सेक्शन 4 की तालिका का मिलान:** हर पंक्ति के आगे "सही / आधा / ग़लत / नहीं मिला", फ़ाइल का नाम, और कौन सा test उसे ढकता है।
2. **नियमों का नक्शा:** "नियम" (rules) कहाँ-कहाँ हैं (`rules.py`, `extraction.py`, `intent.py`, `validator.py`, `reconciliation.py`, `factset.py`, `status.py`, `claims_service/`) और हर एक क्या तय करता है।
3. **WhatsApp बॉट का मौजूदा हाल:** `whatsapp.py` कौन से संदेश type संभालता है, session और "हाँ/नहीं" पुष्टि कैसे चलती है, सूचनाएँ (`notices.py`) कैसे जाती हैं।
4. **demo bot का मौजूदा हाल:** `demo_test_bot/main.py` और `index.html` में कौन से routes (`/api/text`, `/api/voice`, `/chat`, `/api/health`) हैं, लॉगिन और `ASHA_DEMO_ENABLED` कैसे लगते हैं, और वह `whatsapp.py` के कौन से फ़ंक्शन दोबारा इस्तेमाल करता है।
5. **गतिविधियों का मेल:** आज text वाला रास्ता सिर्फ़ 3 गतिविधियाँ जानता है (`vaccination`, `home_visit`, `antenatal_visit`)। फ़ॉर्म में लगभग 74 हैं। दोनों कैसे साथ चलेंगी (सेक्शन 5.5 देखो)।
6. **`claims_intake/` और spec की जाँच:** Kiro की पिछली रिपोर्ट के हिसाब से `readers.py` और `validation.py` बने हैं। असल में कितना काम का है, और spec फ़ाइलों में इस दस्तावेज़ से कहाँ-कहाँ टकराव है।
7. **खुले सवाल:** जो पक्का नहीं है उसकी सूची, हर एक के आगे सबसे सुरक्षित default। **audit के बाद रुककर जवाब का इंतज़ार मत करो**, default के साथ बनाते चलो और `design.md` में लिखो।
8. baseline: पूरा `pytest` (पिछली बार 677 passed, 248 skipped)। अंत में इससे कम नहीं होना चाहिए।

## 4. अभी repo में क्या बना है (मेरी जानकारी; audit में पक्का करो)
| हिस्सा | फ़ाइल | स्थिति |
|---|---|---|
| WhatsApp बॉट: text और audio संदेश | `whatsapp.py`, `meta.py` | बना, mock-tested। असली नंबर का पूरा test बाकी |
| WhatsApp: image और document संदेश | `whatsapp.py` | **नहीं बना** (आज सिर्फ़ `text` और `audio`) |
| आवाज़ → text और text → आवाज़ (Sarvam) | `asr.py`, `tts.py`, `audio.py` | बना |
| text से दावा पढ़ना (गतिविधि, महीना, संख्या, राशि) | `extraction.py` | बना, 3 गतिविधियाँ |
| दर × संख्या का हिसाब | `rules.py`, `data/sample_rate_cards.csv` | बना, दरें **SAMPLE** हैं |
| मंशा पहचानना (शब्दावली से) | `intent.py` | बना |
| सबूत की अवस्थाएँ और जवाब की जाँच ("No evidence, no claim") | `factset.py`, `validator.py`, `reconciliation.py` | बना |
| अधिकारी का स्थिति-CSV (7 कॉलम) और ASHA registry (फ़ोन hash) | `status.py`, `registry.py` | बना, v2 नहीं |
| लॉगिन और भूमिकाएँ (ASHA, ANM, BCPM, MOIC, BAM...) | `auth/` | बना |
| दावा सेवा: ANM → BCPM → MOIC → BAM, maker-checker, राशि सिर्फ़ घट सकती है | `claims_service/` | बनी |
| MOIC पोर्टल (`/dashboard`): CSV अपलोड, शिकायतें, लेज़र | `dashboard.py`, `templates/dashboard.html` | बना। फ़ोटो देखने की स्क्रीन नहीं |
| सूचनाएँ (कतार, ASHA के अगले संदेश पर भेजना) | `notices.py` | बनी |
| browser वाला demo bot (text और voice) | `demo_test_bot/` | बना। फ़ोटो भेजना नहीं |
| शिकायत, ledger, government_integration | `complaints.py`, `ledger.py`, `government_integration/` | बने। **जैसे हैं वैसे रहें, नए फ्लो से न जुड़ें** |
| दस्तावेज़-पाठक (Sarvam `doc_ai`, Gemini वैकल्पिक, mock) और जाँच | `claims_intake/readers.py`, `validation.py` | Kiro के अनुसार बने, 9 tests। WhatsApp या दावे से जुड़े नहीं |
| spec | `.kiro/specs/asha-photo-claims/` | बना, अपडेट चाहिए |

**अभी नहीं बना (यही बनाना है):** image/document का WhatsApp रास्ता, फ़ोटो का encrypted भंडारण, ASHA की हाँ/नहीं पुष्टि, दावा बनाना, MOIC की समीक्षा स्क्रीन, हर चरण पर क्रम से संदेश, "क्यों reject हुआ?" का जवाब, demo bot में फ़ोटो, `demo-fast-forward`, CSV नियम v2, फ़ॉर्म की रेट-सूची।

## 5. नियम

### 5.1 अटल नियम (इन्हें मत तोड़ना)
- **No evidence, no claim.** राशि, तारीख़ और स्थिति कभी LLM तय नहीं करेगा। सब गणित कोड में, पैसा integer paise में (float नहीं)। हर जवाब पर मौजूदा `validator` चलेगा।
- **भुगतान की कोई बात नहीं** नए फ्लो में: न संदेशों में, न MOIC की नई स्क्रीन में। मौजूदा भुगतान, ledger, शिकायत और `government_integration` वाला कोड जैसा है वैसा रहे। नया कोड कभी `paid` या `paid_amount_paise` नहीं लिखेगा।
- **दावे के चरण** ANM → BCPM → MOIC और **maker-checker** (जिसने दावा बनाया या दर्ज किया वह उसे मंज़ूर नहीं कर सकता) जैसे हैं वैसे रहें। राशि सिर्फ़ घट सकती है, कारण के साथ। MOIC राशि बढ़ा या बदल नहीं सकता। BAM वाला आगे का हिस्सा जैसा है वैसा रहे, नए फ्लो में उस पर कुछ नहीं।
- **Feature flag:** पूरा नया फ्लो `ASHA_PHOTO_CLAIMS_ENABLED` (default `0`) के पीछे। बंद हो तो image/document आने पर बॉट सिर्फ़ विनम्र संदेश दे ("फ़ोटो से दावा अभी चालू नहीं है") और कुछ दर्ज न करे। text और audio का व्यवहार बिल्कुल पहले जैसा। demo में `ASHA_PHOTO_CLAIMS_ENABLED=1` और `ASHA_DEMO_MODE=1`।
- **Fail-closed:** OCR, पुष्टि, TTS या किसी जाँच में कुछ फेल हुआ तो दावा नहीं बनेगा, और ASHA को सरल संदेश जाएगा।
- **Idempotency:** WhatsApp message ID unique key है। वही संदेश दोबारा आए तो दूसरा दावा या दूसरा संदेश नहीं। Meta webhook की signature जाँच बनी रहे।
- **Privacy:** फ़ोन नंबर सिर्फ़ hash में। फ़ोटो में लाभार्थियों के नाम हो सकते हैं, इसलिए फ़ोटो encrypted रखो (`ASHA_INTEGRATION_ENCRYPTION_KEYS` वाला Fernet), retention के बाद हटाओ (`retention.py` का पैटर्न), और सिर्फ़ scope-जाँच वाले authenticated route से दिखाओ। लाभार्थी का संदर्भ hash रूप में (`ASHA_INTEGRATION_HASH_KEY` का HMAC पैटर्न)। logs में नाम या नंबर नहीं।
- **ईमानदार लेबल:** जो सिर्फ़ mock से test हुआ उसे "mock-tested" लिखो, "live" नहीं। demo डेटा पर "SYNTHETIC/डेमो" चिह्न।
- Secrets सिर्फ़ env में। नई env `.env.example` में। नई dependency पर `pyproject.toml` और `requirements.lock` दोनों। नई तालिकाएँ Alembic migration से, पुरानी migrations मत बदलो।

### 5.2 इंजन-1: दस्तावेज़ जाँच (गणित और नियम, सिर्फ़ कोड)
मॉड्यूल `asha_shahayak/claims_intake/`। नतीजा तीन में से एक: **OK**, **REVIEW** (flags के साथ MOIC को दिखेगा), **INCOMPLETE** (दावा नहीं बनेगा)।
- **हर पंक्ति:** फ़ॉर्म की क्रम संख्या (`A` + संख्या) रेट-सूची से मिलाओ। संख्या पूरी और ≥ 0, तर्कसंगत सीमा में। कुल = संख्या × दर। ASHA की लिखी राशि और हमारी गणना में फ़र्क़ हो तो flag लगाओ और **हमारी गणना** मानो। एक से ज़्यादा संभावित मिलान या कम confidence हो तो REVIEW।
- **पूरा दस्तावेज़:** महीना और वर्ष पहचाना गया और भविष्य का नहीं। ASHA ID या नाम registry से मेल खाए। कुल योग = पंक्तियों का योग। वही गतिविधि दोबारा न हो (`activity_dedup_key`)। उस महीने का दावा पहले बन चुका हो तो बताओ। ज़रूरी फ़ील्ड मौजूद हों (महीना, ASHA, कम से कम एक पंक्ति)। हस्ताक्षर या सत्यापन की जगह भरी है या नहीं, जहाँ फ़ॉर्म माँगता है।
- **मार्गदर्शन:** हर flag के साथ: कोड, हिंदी में कारण, कौन सी पंक्ति, confidence, और **ठीक कैसे करें** का सीधा सुझाव (धुंधली फ़ोटो, कटा पेज, अधूरा हस्ताक्षर, पढ़ी न जाने वाली संख्या के लिए अलग-अलग सुझाव)।
- **INCOMPLETE** पर ASHA को ठीक-ठीक बताओ क्या छूटा और दोबारा फ़ोटो भेजने को कहो।
- Sarvam से ग़लत, खाली या देर से जवाब आए तो भी कोई दावा न बने और ASHA को सरल संदेश मिले। `MockDocumentReader` से सबके tests।
- **दस्तावेज़-पाठक:** `DocumentReader` interface; `SarvamDocumentReader` (default), `GeminiDocumentReader` (वैकल्पिक, default बंद, `ASHA_DOC_READER=gemini` और `ASHA_GEMINI_API_KEY` से), `MockDocumentReader`। चुनाव env `ASHA_DOC_READER=sarvam|gemini|mock`।

### 5.3 इंजन-2: ASHA को जवाब (हिंदी text और मानवीय आवाज़)
- इनपुट: दावे की स्थिति और इतिहास (`claim_view`, `ApprovalHistory`, `FactSet`)। आउटपुट: छोटा हिंदी संदेश (**टेम्पलेट, LLM नहीं**) → `validator` → TTS।
- **कब बोलेगा:** (क) फ़ोटो मिलते ही, (ख) पढ़ा हुआ दिखाते और पूछते समय, (ग) हर स्थिति-बदलाव पर इसी क्रम में: जमा → ANM के पास → BCPM के पास → MOIC के पास → मंज़ूर / लौटाया / अस्वीकार, (घ) ASHA के सवाल पर।
- **सवाल** `intent.py` में जोड़ो: दावा कहाँ है, क्यों reject हुआ, क्या छूटा। अस्वीकार या लौटाने का कारण MOIC के लिखे शब्दों में (साफ़ करके, `_clean_text` जैसा), साथ में अगला कदम। अधिकारी का नाम नहीं, सिर्फ़ भूमिका। `remark` खाली हो तो "कारण दर्ज नहीं", कारण का अंदाज़ा नहीं।
- **संदेश-शैली के उदाहरण** (सब टेम्पलेट, `validator` से गुज़रें): "फ़ॉर्म मिल गया, पढ़ा जा रहा है।" / "फ़ॉर्म में ये पढ़ा गया: … क्या यह सही है? हाँ या नहीं लिखें।" / "आपका दावा जमा हो गया। अभी यह ANM के पास है।" / "आपका दावा MOIC ने मंज़ूर कर दिया है।" / "आपका दावा सुधार के लिए लौटाया गया है। कारण: … कृपया ठीक करके फ़ोटो दोबारा भेजें।"
- **आवाज़ (Sarvam Bulbul, `tts.py`):** docs से मौजूदा model, speaker और pace देखकर सबसे स्वाभाविक हिंदी आवाज़ चुनो। छोटे वाक्य, बोलचाल की सरल हिंदी, अंक शब्दों में ("तीन सौ रुपये"), महीना बोलकर, धीमी रफ़्तार। text और voice दोनों भेजो; TTS फेल हो तो text काफ़ी।
- ASHA की आवाज़ का सवाल (ASR, Saaras) पहले जैसा चले।
- **हर दावे की timeline** (किस चरण पर, कब) "मेरा दावा" पर दिखे। `government_integration/tracking/payment_timeline.py` का पैटर्न और `ApprovalHistory` इस्तेमाल करो, लेकिन भुगतान के चरण नहीं।
- **सूचना भेजने की सीमा (विकल्प; `design.md` में कारण लिखो):** registry में फ़ोन सिर्फ़ hash में है और WhatsApp का 24-घंटे का window होता है। (क) window खुला हो तो तुरंत भेजो (`notices.py` + `_deliver_queued_notices` का पैटर्न)। (ख) बंद हो तो या तो ASHA की सहमति से फ़ोन encrypted रखकर Meta-approved template भेजो, या कतार में रखकर अगले संदेश पर। जो सुरक्षित हो वही चुनो। demo में window खुला होगा, और demo bot में सूचना सीधे चैट में दिखेगी।

### 5.4 दावा बनाना (मौजूदा `claims_service` के साथ)
- नया समानांतर रास्ता नहीं। `record_activity` → `build_claim` → `transition` का ही उपयोग।
- WhatsApp की ASHA platform का `users` खाता नहीं है; वह registry से बंधी है (फ़ोन hash → `asha_id`, `worker_for_registered_asha_id`)। इसलिए एक सीमित **"whatsapp-intake" service principal**: सिर्फ़ `CLAIMS_RECORD`, सिर्फ़ उसी registry-बंधी ASHA के लिए, audit में चैनल "whatsapp" (या "demo-bot")। `ClaimSource.ASHA_SUBMITTED`। फ़ोटो का संदर्भ दावे से जुड़ा।
- **`demo-fast-forward` CLI:** demo ANM/BCPM खातों से चरण पूरे करे और "SYNTHETIC/डेमो" चिह्न रखे, ताकि मंच पर तुरंत MOIC का चरण दिखे। असली रास्ते में कोई चरण मत छोड़ो या ढीला मत करो।
- demo खाते मौजूदा `cli create-user` से (`demo-asha`, `demo-anm`, `demo-bcpm`, `demo-moic`), जैसा `docs/project/DEMO_WALKTHROUGH_HI.md` में है।

### 5.5 रेट-सूची और गतिविधियों का मेल
- असली सत्यापित दरें अभी नहीं हैं। **कोई दर अंदाज़े से मत लिखो।**
- डेमो रेट-सूची अलग रखो (`SAMPLE_ONLY` या `ADMIN_CONFIGURED`), सिर्फ़ ये काल्पनिक दरें: **A5 = ₹100, A12 = ₹200, A40 = ₹50** प्रति इकाई। ये **सिर्फ़ `ASHA_DEMO_MODE=1` पर** चलें। बिना उसके, सत्यापित दर न हो तो दावा नहीं बनेगा और ASHA को सरल संदेश जाएगा। डेमो दर हर जगह "डेमो दर" लिखकर दिखे, कभी "आधिकारिक हक़" की तरह नहीं।
- **P2:** फ़ॉर्म की फ़ोटो (`docs/samples/incentive_form_page1.jpg`, `incentive_form_page2.jpg`) को Sarvam से पढ़वाकर `data/incentive_rate_card_form_draft.csv` बनाने वाला CLI, हर पंक्ति `verified=false`। admin कमांड से, स्रोत-संदर्भ के साथ ही verified होंगी।
- **मेल:** text वाली 3 पुरानी गतिविधियाँ जैसी हैं वैसी चलें। फ़ोटो वाला रास्ता `A`-क्रम संख्या से चलेगा। दोनों के बीच alias तालिका रखो (मौजूदा `head_aliases` का पैटर्न), जो `ADMIN_CONFIGURED` हो।

### 5.6 अधिकारी का स्थिति-CSV: नियम v2 (फ़ॉर्म के हिसाब से)
**एक पंक्ति = एक ASHA, एक महीना, फ़ॉर्म की एक गतिविधि।** पूरा officer-facing पाठ `docs/CSV_RULE_V2_HI.md` में, नमूना `docs/samples/status_v2_sample.csv` में। सार:
- header (हूबहू): `asha_id,month,head,units,claimed_amount,approved_amount,stage,stage_date,remark`
- `head` = फ़ॉर्म की क्रम संख्या के आगे `A` (A1 से A74, रेट-सूची में जो हों)। `units` = माह में किया गया कार्य। `claimed_amount` = "आशा द्वारा" राशि। `approved_amount` = "BCPM द्वारा" राशि। **दर CSV में नहीं**, रेट-सूची से आती है।
- `stage`: `anm_pending`, `bcpm_pending` (नया), `moic_pending`, `bam_pending`, `paid`, `returned` (नया), `rejected` (नया)। `returned` और `rejected` पर `remark` ज़रूरी और `approved_amount` = 0।
- **फ़ॉर्मेट की ग़लती = पूरी फ़ाइल रुके** (पंक्ति संख्या के साथ, मौजूदा `ValueError` शैली): header, month, stage, संख्याएँ, `head` का रूप, `stage_date` का रूप, खाली `remark`।
- **अर्थ की ग़लती = फ़ाइल चले, पंक्ति पर ⚠:** units × दर ≠ claimed, approved > claimed, approved > units × दर, दोहराई पंक्ति, registry में न होना। जिस `head` की सत्यापित दर नहीं, वहाँ गणना-जाँच छोड़ो और सिर्फ़ ℹ "दर सत्यापित नहीं"।
- **पुराने format चलते रहें:** 7-कॉलम header और सबसे पुराना 4-कॉलम (`activity,month,status,amount`), और पुराने `head` नाम (`vaccination`, `home_visit`, `institutional_delivery`, `family_planning`, हिंदी नाम)। इनमें `units` और `remark` खाली।
- कोड: `status.py` (नया header, नए stages, `officer_status` में `units` INTEGER और `remark` TEXT, उसी `ALTER` तरीके से), `STAGE_LABELS`, `stage_text` (`dashboard.html`), `data_handler.py` का pending हिसाब, `factset.py` और `whatsapp.py` के जवाब। `dashboard.html` का नियम वाला हिस्सा हिंदी में। flag वाली पंक्ति को बॉट "जाँच में" बताए, पक्का नहीं। जाँच का फ़ंक्शन **इंजन-1 के साथ साझा** हो, दो जगह दो नियम नहीं।

## 6. डिज़ाइन
- **मॉड्यूल:** `claims_intake/` में `readers.py` (पाठक), `validation.py` (इंजन-1), `service.py` (पूरा flow जोड़ने वाला: फ़ोटो → पाठक → जाँच → पुष्टि-प्रतीक्षा → दावा), `store.py` (encrypted फ़ोटो और पढ़ा हुआ नतीजा, retention), `messages.py` (इंजन-2 के टेम्पलेट)। नई तालिकाएँ Alembic से।
- **एक ही pipeline, दो दरवाज़े:** `claims_intake.service` का एक ही फ़ंक्शन WhatsApp handler (`whatsapp.py`) और demo bot (`demo_test_bot/main.py`) दोनों बुलाएँ। demo अलग नकली रास्ता न बने।
- **WhatsApp:** `_process_message` में `image` और `document` शाखाएँ। `MediaClient` को सामान्य बनाओ। Meta को तुरंत 200, असली काम background task में। पुष्टि का "हाँ/नहीं" मौजूदा शिकायत-पुष्टि जैसे पैटर्न पर (session, `_YES_TOKENS`)।
- **Sarvam Document AI:** नया **`doc_ai`** API (`extract` से schema-आधारित फ़ील्ड, `parse` से पूरा पाठ)। पुराना `document_intelligence` API deprecated है, मत लगाना। docs: https://docs.sarvam.ai/api/api-guides-tutorials/document-intelligence/overview (MCP: https://docs.sarvam.ai/_mcp/server)। SDK, parameters और file formats (image सीधे चलती है या नहीं, PDF की 10 पेज सीमा) docs से जाँचकर ही। image सीधे न चले तो single-page PDF में बदलो। भाषा `hi-IN`। job async है: बनाओ, poll करो (timeout, retry, backoff)।
- **Extraction schema:** फ़ॉर्म के कॉलम (परिशिष्ट A), हर फ़ील्ड के साथ confidence। हाथ की लिखावट में OCR ग़लत हो सकता है, इसलिए कम confidence पर flag और ASHA की पुष्टि।
- **demo bot में बदलाव:** `POST /api/photo` (वही लॉगिन और `ASHA_DEMO_ENABLED` जाँच, वही आकार और type सीमाएँ), `index.html` में फ़ोटो भेजने का बटन, जवाब text और आवाज़ दोनों में दिखें, "हाँ/नहीं" मौजूदा text के रास्ते से, और "मेरा दावा" की timeline। MOIC का हिस्सा मौजूदा `/dashboard` पर।
- **env (`.env.example` में):** `ASHA_PHOTO_CLAIMS_ENABLED`, `ASHA_DEMO_MODE`, `ASHA_DOC_READER`, `ASHA_GEMINI_API_KEY` (वैकल्पिक), `ASHA_SARVAM_API_KEY` (मौजूदा), फ़ोटो का अधिकतम आकार।

## 7. बनाने की सूची
**P0 (कल की demo के लिए ज़रूरी):**
1. AUDIT और `docs/PHOTO_CLAIMS_AS_IS_HI.md` (सेक्शन 3)।
2. फ़ॉर्म के कॉलम पक्के करो (फ़ोटो से, या परिशिष्ट A मानकर और "मिलान बाकी" लिखकर)।
3. feature flag, demo mode और डेमो रेट-सूची (5.5)।
4. `claims_intake/service.py`, `store.py` और `messages.py`; इंजन-1 में मार्गदर्शन और flags।
5. WhatsApp `image` और `document` रास्ता + ASHA की हाँ/नहीं पुष्टि + दावा बनाना (5.4)।
6. **demo bot में `/api/photo` और बटन।**
7. MOIC पोर्टल की समीक्षा स्क्रीन (फ़ोटो, पढ़ा डेटा, ⚠, तीन बटन; CSRF और `expected_version` वाले मौजूदा उपाय बने रहें; हर कार्रवाई audit और `ApprovalHistory` में)।
8. इंजन-2: क्रम से संदेश, "क्यों reject हुआ?", "मेरा दावा कहाँ है?", "क्या छूटा?", text और आवाज़।
9. `demo-fast-forward`।

**P1:** CSV नियम v2 (5.6); MOIC पोर्टल पर फ़ोटो में zoom; Gemini fallback का test (mock से); बेहतर मार्गदर्शन-सुझाव; सूचना भेजने की सहमति और template वाला विकल्प।
**P2:** फ़ॉर्म की फ़ोटो से रेट-सूची import CLI (5.5)।

## 8. Demo स्क्रिप्ट (यही चलकर दिखना चाहिए)
1. demo bot में ASHA लॉगिन करके फ़ॉर्म की फ़ोटो भेजती है (`Mock` या असली Sarvam)।
2. बॉट पढ़ा हुआ और मार्गदर्शन दिखाता है। एक दोष वाला फ़ॉर्म पहले, ताकि "क्या छूटा" दिखे। फिर सही फ़ॉर्म पर ASHA "हाँ" कहती है।
3. `demo-fast-forward` से दावा MOIC चरण पर पहुँचता है।
4. MOIC पोर्टल पर फ़ोटो और ⚠ देखकर एक दावा **अस्वीकार** (कारण के साथ) और दूसरा **मंज़ूर**।
5. ASHA के चैट में text और आवाज़ में संदेश आते हैं।
6. ASHA पूछती है "क्यों reject हुआ?" और जवाब मिलता है।
7. "मेरा दावा" पर पूरी timeline।

## 9. परीक्षण और "पूरा कब माना जाएगा"
सब offline, mock से, नेटवर्क के बिना:
- image संदेश → पढ़ना → मार्गदर्शन → पुष्टि → दावा। "नहीं" पर कुछ दर्ज नहीं।
- वही message ID दोबारा → दूसरा दावा नहीं।
- INCOMPLETE, कम confidence, गणित में फ़र्क़, दोहराई गतिविधि, Sarvam timeout या खाली जवाब।
- feature flag बंद → image पर विनम्र संदेश, कुछ दर्ज नहीं, text और audio पहले जैसे।
- MOIC reject → ASHA को संदेश; "क्यों reject हुआ?" → सही कारण; `validator` बिना सबूत की राशि या तारीख़ रोके।
- maker-checker न टूटे; "whatsapp-intake" principal दूसरी ASHA का दावा न बना सके; MOIC राशि बढ़ा न सके।
- TTS फेल → text जाए। फ़ोटो encrypted, retention के बाद हटे, scope के बाहर का अधिकारी न देख पाए।
- demo bot का `/api/photo` वही pipeline चलाए।
- CSV v2: नया header, पुराने दोनों format, हर नया stage, `remark` की अनिवार्यता, हर flag, अज्ञात `head`, दशमलव या नकारात्मक `units`, दोहराई पंक्ति।
- मौजूदा सारे tests पास (≥ 677 passed)।

**पूरा तब:** सेक्शन 8 की स्क्रिप्ट demo bot पर offline चलती है, flag बंद होने पर पुराना व्यवहार नहीं बदलता, सब कुछ fail-closed है, और README और `docs/project/DEMO_WALKTHROUGH_HI.md` में सच-सच लिखा है कि क्या बना, क्या mock-tested है और क्या बाकी है।

## 10. ईमानदार सीमाएँ (README में भी लिखो)
- असली WhatsApp नंबर और असली ASHA के साथ पूरा test अभी नहीं हुआ।
- हाथ की हिंदी लिखावट पर OCR की सटीकता परखी नहीं गई। इसीलिए ASHA की पुष्टि और MOIC की जाँच दोनों हैं।
- असली दरें सत्यापित नहीं हैं। demo की दरें काल्पनिक हैं।
- Gemini सिर्फ़ वैकल्पिक backup है, default बंद।

## 11. अंत में मुझे हिंदी में बताओ (छोटा)
क्या बना, क्या सिर्फ़ mock से test हुआ, कौन सी env चाहिए (`ASHA_PHOTO_CLAIMS_ENABLED`, `ASHA_DEMO_MODE`, `ASHA_DOC_READER`, `ASHA_SARVAM_API_KEY`), Render पर deploy से पहले क्या करना है, audit के खुले सवाल और उनके चुने हुए default।

---

## परिशिष्ट A: फ़ॉर्म के कॉलम
(फ़ोटो `docs/samples/incentive_form_page1.jpg` और `incentive_form_page2.jpg` से; शीर्षक छोटे अक्षरों से पढ़े गए हैं, असली फ़ॉर्म से मिलाओ।) क्रम संख्या | कार्यक्रम | गतिविधि | प्रोत्साहन राशि (प्रति इकाई) | माह में किया गया कार्य (संख्या) | माह में कुल अनुमन्य राशि (आशा द्वारा) | माह में कुल अनुमन्य राशि (BCPM द्वारा)। ऊपर गाँव, उपकेंद्र, माह, जमा करने की तिथि जैसे खाने हैं, और नीचे हस्ताक्षर/सत्यापन। फ़ोटो में क्रम संख्या 1 से 74 दिखी हैं।

## परिशिष्ट B: डेमो दरें और नमूना CSV
डेमो दरें (काल्पनिक): A5 = 100, A12 = 200, A40 = 50 प्रति इकाई।
```
asha_id,month,head,units,claimed_amount,approved_amount,stage,stage_date,remark
DEMO-ASHA-001,november,A12,5,1000,1000,paid,2026-11-28,
DEMO-ASHA-001,november,A5,3,300,300,bam_pending,2026-11-25,
DEMO-ASHA-002,november,A5,3,350,300,moic_pending,2026-11-22,
DEMO-ASHA-003,november,A40,10,500,500,bcpm_pending,2026-11-20,
DEMO-ASHA-003,november,vaccination,,300,300,paid,2026-11-27,
DEMO-ASHA-004,november,A12,6,1200,0,returned,2026-11-24,रजिस्टर में संख्या 4 दिखती है इसलिए फ़ोटो दोबारा भेजें
DEMO-ASHA-005,november,A5,2,200,0,rejected,2026-11-26,यह गतिविधि इस महीने पहले ही शामिल है
```
तीसरी पंक्ति पर ⚠ (3 × 100 = 300, पर claimed 350)। पाँचवीं पंक्ति पुराने नाम वाली है, इसलिए `units` खाली और गणना-जाँच नहीं।
