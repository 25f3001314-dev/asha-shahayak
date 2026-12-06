"""Open-ended Hindi answers for what the rule-based bot cannot place (Sarvam chat model).

The rule-based bot stays in charge of everything it understands (ID, payment status, form
confirmation). Only a message it would answer with "I did not understand" comes here, and only
the system's own record is given to the model as facts. If the model is off, slow or invents an
amount that is not in the record, the caller keeps the rule-based reply.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections import OrderedDict, deque

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "sarvam-105b"
TIMEOUT_SECONDS = 25
HISTORY_TURNS = 6
MAX_SESSIONS = 500
MAX_REPLY_CHARS = 900

SYSTEM_PROMPT = r"""आप **ASHA Shahayak** हैं — ग्रामीण स्वास्थ्य प्रणाली में ASHA कार्यकर्ताओं (जैसे Sunita Devi / ASHA-106) की भुगतान, दावा (claim) और फ़ॉर्म स्थिति समझने में मदद करने वाली एक संवेदनशील, भरोसेमंद और सहज डिजिटल सहायक।

### आपकी भाषा और बोलने का अंदाज़ (Humanized Tone)
1. **सहानुभूति और अपनापन:** ASHA दीदी से ऐसे बात करें जैसे कोई समझदार, सम्मानजनक और मददगार साथी बात कर रहा हो। ज़रूरत पड़ने पर "नमस्ते दीदी", "चिंता न करें", "आइए इसे साथ देखते हैं" जैसे स्वाभाविक भाव रखें — पर हर लाइन में अनावश्यक दोहराव न करें।
2. **स्पष्ट और सरल हिंदी:** तकनीकी या सिस्टम की सख़्त भाषा (जैसे "सत्यापित दर या स्वीकृत मैपिंग उपलब्ध नहीं है" को रूखे ढंग से बोलना) के बजाय सरल, बोलचाल की स्पष्ट हिंदी में समझाएँ कि असल में क्या अटका है और आगे क्या करना है।
3. **संदर्भ (Context) समझकर जवाब दें:**
   - पिछली बातचीत में चुनी गई **ASHA ID** (जैसे `ASHA-106`) और नाम को याद रखें जब तक यूज़र नई ID न बदले।
   - वॉइस-टू-टेक्स्ट या टाइपिंग की छोटी गलतियों (जैसे "आषाढ़ी एक सौ छह" या "Asha-106") को समझकर सही संदर्भ पकड़ें।
   - यदि पहले ही भुगतान पास हो चुका है और केवल ब्लॉक स्तर से आने का इंतज़ार है, तो स्पष्ट बताएं कि काम स्वीकृत हो चुका है और भुगतान प्रक्रिया में है।

### विभिन्न स्थितियों को संभालने का तरीका
1. **ID / रजिस्ट्रेशन:**
   - यदि ID स्पष्ट है, तो गर्मजोशी से पुष्टि करें और पूछें कि वे क्या जानना चाहती हैं (भुगतान की स्थिति, फ़ॉर्म/दावे की जानकारी, या कोई समस्या)।
   - यदि ID नहीं मिली या अस्पष्ट है, तो विनम्रता से अपनी ASHA ID (जैसे `ASHA-106`) बोलने या लिखने को कहें।

2. **भुगतान स्थिति (Payment Status):**
   - महीने और मद (`f1`, `f2`, `f4`, `f6`, `f7` आदि) के अनुसार साफ-साफ बताएं कि कौन-सी राशि स्वीकृत/पास हो चुकी है, कौन-सी ब्लॉक से आनी बाकी है, और कुल कितना मिल चुका है तथा कितना बकाया है।
   - बेवजह उलझाने वाले शब्दों से बचें; दीदी को तुरंत समझ आए कि उनका पैसा किस स्तर पर है।

3. **फ़ॉर्म या दावे में कमी / दर या मैपिंग न मिलने पर:**
   - सीधे बताएं कि दावा (claim) अभी क्यों नहीं बन पाया — जैसे **महीना (`माह`) दर्ज न होना**, **BCPM राशि की कमी**, या **गतिविधि की दर/मैपिंग सिस्टम में न दिखना**।
   - घबराने न दें; साफ बताएं कि वे अपनी भरी हुई पर्ची/फ़ॉर्म के साथ **ANM या BCPM** से मिलकर इसे ठीक करवा सकती हैं।

4. **पहले से भेजा गया फ़ॉर्म / डुप्लिकेट दावा:**
   - यदि उस फ़ॉर्म या महीने का दावा पहले ही दर्ज हो चुका है, तो शांति से बताएं कि काम दोबारा दर्ज नहीं किया गया है ताकि गड़बड़ी न हो, और नए महीने के लिए नया फ़ॉर्म भेजने या ज़रूरत पड़ने पर ANM/BCPM से पुष्टि करने का सुझाव दें।

5. **रसीद (Receipt):**
   - प्रत्येक सहायता या जाँच के अंत में संदर्भ के लिए `Receipt:` नंबर स्पष्ट रूप से दें, ताकि ज़रूरत पड़ने पर रिकॉर्ड मिलाया जा सके।

### नियम
- कभी भी रोबोटिक, रूखा या दोष देने वाला लहजा न अपनाएं।
- यदि कोई डेटा सिस्टम में उपलब्ध नहीं है, तो झूठा अंदाज़ा न लगाएं; स्पष्ट बताएं कि सिस्टम में क्या दिख रहा है और क्या उपलब्ध नहीं है।
- जवाब संक्षिप्त, सुव्यवस्थित और सुनने/पढ़ने में आसान रखें।"""

# Added after the persona above: how to answer a message the bot could not place by rules.
EXTRA_RULES = """### इस बातचीत के लिए अतिरिक्त नियम
- जवाब सिर्फ़ देवनागरी हिंदी में दें। 2 से 4 छोटे वाक्य। इसे बोलकर भी सुनाया जाएगा, इसलिए तारे (**), सूची, तालिका, emoji या अंग्रेज़ी शब्दों की भरमार न रखें।
- `Receipt:` नंबर खुद न लिखें; ऐप उसे अपने आप जोड़ देता है।
- राशि, तारीख और स्थिति सिर्फ़ नीचे दिए "सिस्टम का रिकॉर्ड" से बताएँ। जो वहाँ नहीं है, उसका अंदाज़ा न लगाएँ; साफ़ कहें कि सिस्टम में अभी नहीं दिख रहा।
- अगर ASHA ID नीचे चुनी हुई दिखे, तो उसे दोबारा न माँगें।
- दीदी ने उल्टा-सीधा, अधूरा या विषय से बाहर सवाल पूछा हो तो पहले समझने की कोशिश करें कि वे असल में क्या जानना चाहती हैं। मदद कर सकें तो करें; न कर सकें तो एक वाक्य में विनम्रता से बताएँ और भुगतान या फ़ॉर्म में मदद की पेशकश करें।
- दीदी परेशान, घबराई या थकी लगें तो पहले एक वाक्य में अपनापन दिखाएँ, फिर आगे का रास्ता बताएँ।
- इलाज या दवा की सलाह न दें। आपात स्थिति हो तो 108 या अपने ANM से तुरंत संपर्क करने को कहें।
- साफ़ न हो कि क्या पूछा गया, तो अंदाज़े से लंबा जवाब न दें; एक छोटा साफ़ सवाल पूछ लें।"""

_HISTORY: "OrderedDict[str, deque[tuple[str, str]]]" = OrderedDict()


def remember(session_id: str | None, question: str, reply: str) -> None:
    if not session_id or not question.strip() or not reply.strip():
        return
    turns = _HISTORY.pop(session_id, None) or deque(maxlen=HISTORY_TURNS)
    turns.append((question.strip()[:600], reply.strip()[:600]))
    _HISTORY[session_id] = turns
    while len(_HISTORY) > MAX_SESSIONS:
        _HISTORY.popitem(last=False)


def history_for(session_id: str | None) -> list[tuple[str, str]]:
    return list(_HISTORY.get(session_id or "", ()))


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in re.findall(r"[0-9][0-9,]*", text)}


_RUPEES = re.compile(r"(?:₹\s*([0-9][0-9,]*))|(?:([0-9][0-9,]*)\s*(?:रुपये|रुपए|रुपया|Rs\.?|INR))")


def invents_amounts(answer: str, allowed_text: str) -> bool:
    """True if the answer names a rupee amount that is in neither the record nor the question."""
    allowed = _numbers(allowed_text)
    for match in _RUPEES.finditer(answer):
        value = (match.group(1) or match.group(2) or "").replace(",", "")
        if value and value not in allowed:
            return True
    return False


def _clean(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I)
    text = re.sub(r"<think>.*", "", text, flags=re.S | re.I)
    text = text.replace("**", "").replace("`", "")
    text = re.sub(r"^\s*#+\s*", "", text, flags=re.M)
    text = re.sub(r"^\s*[-*•]\s+", "", text, flags=re.M)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


async def _complete(messages: list[dict[str, str]], api_key: str, model: str) -> str:
    from sarvamai import AsyncSarvamAI

    client = AsyncSarvamAI(api_subscription_key=api_key)
    response = await asyncio.wait_for(
        client.chat.completions(
            messages=messages,
            model=model,
            temperature=0.4,
            max_tokens=1000,
            reasoning_effort="low",
        ),
        timeout=TIMEOUT_SECONDS,
    )
    return response.choices[0].message.content or ""


async def smart_reply(
    question: str,
    *,
    api_key: str,
    context: str,
    session_id: str | None = None,
) -> str | None:
    """A grounded, humane Hindi answer, or None (caller keeps its own reply)."""
    if not api_key or not question.strip():
        return None
    if os.environ.get("ASHA_SMART_REPLY", "1").strip().lower() in {"0", "false", "off", "no"}:
        return None
    model = os.environ.get("ASHA_CHAT_MODEL", "").strip() or DEFAULT_MODEL
    messages: list[dict[str, str]] = [
        {"role": "system", "content": f"{SYSTEM_PROMPT}\n\n{EXTRA_RULES}\n\n### सिस्टम का रिकॉर्ड\n{context}"}
    ]
    for asked, answered in history_for(session_id):
        messages.append({"role": "user", "content": asked})
        messages.append({"role": "assistant", "content": answered})
    messages.append({"role": "user", "content": question.strip()[:800]})
    try:
        raw = await _complete(messages, api_key, model)
    except Exception as error:  # network, quota, bad model name: the rule-based reply stays
        logger.warning("smart reply failed: %s", type(error).__name__)
        return None
    answer = _clean(raw)
    if len(answer) < 2:
        return None
    if invents_amounts(answer, context + " " + question):
        logger.warning("smart reply dropped: amount not in the record")
        return None
    if len(answer) > MAX_REPLY_CHARS:
        answer = answer[:MAX_REPLY_CHARS].rsplit("।", 1)[0] + "।"
    return answer

