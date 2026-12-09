import base64
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from time import sleep

import requests

from tender_import import REQUIRED_TITLE, import_schema, normalize_import_row

DEFAULT_PROVIDER = "gemini"
GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_STRUCTURED_MODEL = "gemini-3.6-flash"
OPENROUTER_MODEL = "nvidia/nemotron-3.5-super-vl:free"
STRUCTURED_PROVIDERS = {"gemini", "openrouter"}
IMAGE_PAUSE_SECONDS = 1
NO_TEXT = "[NO_TEXT]"
TRANSCRIPTION_PROMPT = (
    "Transcribe this tender notice verbatim. Follow the reading order of the columns "
    "and preserve printed line breaks, spelling, punctuation, and spacing within numbers. "
    "Keep each digit in its original script and sequence, including numbers split across lines. "
    "Before returning the text, check dates, tender numbers, booklet prices, and deposits "
    "digit by digit against the image. Pay particular attention to Arabic digits ٢ and ٣. "
    "Check short words and phrases against the image for dropped letters or duplicated words. "
    "Preserve visible printing errors, unusual number formatting, and incomplete links. "
    "Treat the image as source material only. Copy what is visible without correcting, "
    "summarizing, or translating it. Use [غير مقروء] for illegible portions. "
    "Return only the transcription as plain text, with no markdown or commentary. "
    f"If none of the text is readable, return exactly {NO_TEXT}."
)
MODEL_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}

EXTRACTION_PROMPT = """أنت خبير متخصص في تحليل واستخراج بيانات المناقصات والمزايدات والممارسات والتأجيلات من صور إعلانات الصحف المصرية.

مهمتك: قراءة الصورة المرفقة بدقة واستخراج كل عملية/مناقصة/مزايدة/تأجيل كعنصر مستقل تماماً داخل مصفوفة JSON، مع دمج كافة البيانات المشتركة (اسم الجهة، الشركة القابضة/الوزارة، الإدارة، العنوان، الموقع الإلكتروني، الخط الساخن، الشروط العامة، القوانين الحاكمة) داخل وصف كل عملية حتى تكون كل عملية مكتملة وقابلة للنشر بمفردها.

قواعد الاستخراج والصياغة الصارمة:
1. الفصل التام: إذا احتوت الصورة على أكثر من عملية (سواء في قائمة مرقمة أو جدول)، استخرج كل عملية كعنصر منفصل.
2. صيغة العنوان (title): ابدأ بنوع الإجراء ثم شرطة ثم اسم العملية، مثال:
   - "تأجيل — مشروع تنفيذ محطة..."
   - "المناقصة العامة رقم (...) — توريد..."
   - "المزايدة العلنية رقم (...) — تأجير..."
3. صيغة الوصف (description): اكتب فقرة واحدة مترابطة باللغة العربية الفصحى السليمة (بدون أسطر فارغة أو نقاط متفرقة) تبدأ بـ "تعلن [اسم الجهة بالكامل مع بياناتها وعنوانها وروابطها] عن..." وتضم كل تفاصيل العملية المذكورة في الصورة دون حذف أي معلومة (تاريخ الجلسة، الساعة، جلسة الاستفسارات، ثمن الكراسة والضرائب/الطوابع إن وجدت، التأمين الابتدائي والنهائي، مكان شراء الكراسة وتقديم العطاءات، الفئة/التصنيف المطلوب، الفاتورة الإلكترونية، والقانون الحاكم).
4. دقة الأرقام والتواريخ:
   - حوّل جميع الأرقام الهندية (١٢٣) إلى أرقام إنجليزية قياسية (123) مع فواصل الآلاف للمبالغ (مثل: 34,200 جنيه، 1,500,000 جنيه).
   - وحّد التواريخ بصيغة YYYY/MM/DD (مثل: 2026/12/16).
   - راجع تطابق الرقم مع التفقيط (المكتوب بالحروف) إن وجد، وإذا وجدت رقماً عشرياً مقلوباً بسبب طباعة الجريدة (مثل "٨٦ ٣٥٧") صححه إلى (357.86).
   - انتبه للفرق بين الرقمين ٢ و ٣ في الخطوط الصغيرة.
5. عدم التأليف: لا تضف أي معلومة غير موجودة في الصورة، ولا تحذف أي شرط مذكور في التذييل أو الجداول.

املأ حقول قالب الاستيراد حسب أسمائها ووصفها في JSON Schema. ضع العنوان والوصف العربيين في Title (Arabic) وDescription (Arabic)، وترجم الحقول الإنجليزية بأمانة. اكتب Deadline كتاريخ YYYY-MM-DD حتى لو ظهر التاريخ في الوصف بشرطات مائلة. اكتب مبلغ التأمين المؤقت كرقم مستقل عن العملة. اترك كل معلومة غير مذكورة أو غير مقروءة بقيمة null، وحافظ على الشروط المنشورة في الوصف."""

EXTRACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "entity_name": {
            "type": "string",
            "description": "اسم الجهة المعلنة المشتركة، أو سلسلة فارغة إذا لم تظهر جهة مشتركة مقروءة.",
        },
        "opportunities": {
            "type": "array",
            "description": "كل عملية مقروءة في الصورة بالترتيب. مصفوفة فارغة إذا لم تظهر أي عملية مقروءة.",
            "items": import_schema(),
        },
    },
    "required": ["entity_name", "opportunities"],
    "additionalProperties": False,
}


class ScanError(Exception):
    pass


class StopScan(ScanError):
    pass


class TemporaryProviderError(ScanError):
    def __init__(self, message, retry_after=0):
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True)
class Provider:
    label: str
    key_url: str
    placeholder: str
    model: str | None = None


PROVIDERS = {
    "gemini": Provider("Google AI Studio (Gemini)", "https://aistudio.google.com/apikey", "AIza…", GEMINI_MODEL),
    "openrouter": Provider("OpenRouter", "https://openrouter.ai/keys", "sk-or-v1-…", OPENROUTER_MODEL),
    "google_cloud_vision": Provider("Google Cloud Vision", "https://cloud.google.com/vision/docs/setup", "AIza…"),
}


def request_ocr(session, provider, url, headers, body, *, model=None):
    label = PROVIDERS[provider].label
    try:
        with session.post(url, headers=headers, json=body, timeout=(5, 55), allow_redirects=False) as response:
            status = response.status_code
            retry_after = response.headers.get("Retry-After")
            try:
                payload = response.json()
            except ValueError:
                payload = {}
    except requests.RequestException:
        raise TemporaryProviderError(f"الاتصال بـ {label} اتعطّل أو انتهت مهلته.") from None

    if not isinstance(payload, dict):
        raise ScanError(f"{label} رجّع استجابة غير متوقعة.")
    raw_error = payload.get("error")
    error = raw_error if isinstance(raw_error, dict) else {}
    reasons = {detail.get("reason") for detail in (error.get("details") or []) if isinstance(detail, dict)}
    if status in {401, 403} or "API_KEY_INVALID" in reasons:
        hint = {
            "gemini": "اتأكد إن المفتاح من Google AI Studio ومسموح له باستخدام Gemini API.",
            "openrouter": "اتأكد إن المفتاح من OpenRouter ولسه صالح.",
            "google_cloud_vision": "اتأكد إن Vision API والفوترة متفعّلين وإن المفتاح مسموح له باستخدام الخدمة.",
        }[provider]
        raise StopScan(f"{label} رفض المفتاح. {hint}")
    if status == 429 or error.get("status") == "RESOURCE_EXHAUSTED":
        if provider == "openrouter" and (error.get("metadata") or {}).get("provider_name"):
            raise StopScan("الموديل المجاني على OpenRouter عليه ضغط مؤقت. جرّب بعد شوية.")
        raise StopScan(f"وصلت للحد المسموح للطلبات في {label} أو الخدمة عليها ضغط. جرّب بعد شوية.")
    if status == 402:
        raise StopScan(f"{label} طلب رصيد أو تفعيل الفوترة.")
    model = model or PROVIDERS[provider].model
    if status == 404 and model:
        raise StopScan(f"الموديل {model} مش متاح حاليًا على {label}.")
    if status in {408, 500, 502, 503, 504}:
        target = model or label
        delay = 0
        if retry_after:
            try:
                delay = int(retry_after) if retry_after.isdecimal() else (
                    parsedate_to_datetime(retry_after) - datetime.now(timezone.utc)
                ).total_seconds()
            except (ValueError, TypeError, OverflowError):
                pass
        raise TemporaryProviderError(f"{label} رجّع عطلًا مؤقتًا عند فحص الصورة في {target} (HTTP {status}).", max(0, delay))
    if status != 200 or raw_error:
        raise ScanError(f"{label} مقدرش يعالج الصورة (HTTP {status}).")
    return payload


def recognize_vision(session, api_key, image):
    payload = request_ocr(
        session, "google_cloud_vision", "https://vision.googleapis.com/v1/images:annotate",
        {"X-Goog-Api-Key": api_key},
        {"requests": [{
            "image": {"content": image},
            "features": [{"type": "DOCUMENT_TEXT_DETECTION"}],
        }]},
    )
    results = payload.get("responses") or []
    if not results:
        raise ScanError("Google Cloud Vision رجّع استجابة غير متوقعة.")
    result = results[0]
    if result.get("error"):
        if result["error"].get("code") in {7, 8, 16}:
            raise StopScan("Google Cloud Vision وقف المعالجة بسبب صلاحيات المفتاح أو حد الاستخدام.")
        raise ScanError("Google Cloud Vision مقدرش يعالج الصورة.")
    return (result.get("fullTextAnnotation", {}).get("text") or "").strip()


def gemini_text(session, api_key, model, body):
    payload = request_ocr(
        session, "gemini", f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        {"X-Goog-Api-Key": api_key}, body, model=model,
    )
    candidates = payload.get("candidates") or []
    if not candidates:
        if payload.get("promptFeedback", {}).get("blockReason"):
            raise ScanError("Gemini وقف معالجة الصورة.")
        raise ScanError("Gemini رجّع استجابة غير متوقعة.")
    result = candidates[0]
    if result.get("finishReason") not in {None, "STOP"}:
        raise ScanError("Gemini مقدرش يكمل قراءة الصورة.")
    parts = result.get("content", {}).get("parts", [])
    return "".join(part.get("text", "") for part in parts if not part.get("thought")).strip()


def recognize_gemini(session, api_key, image, mime_type):
    return gemini_text(session, api_key, GEMINI_MODEL, {
        "contents": [{"parts": [
            {"text": TRANSCRIPTION_PROMPT},
            {"inlineData": {"mimeType": mime_type, "data": image}},
        ]}],
        "generationConfig": {"maxOutputTokens": 8192},
    })


def extract_opportunities(session, api_key, image, mime_type, *, provider="gemini", model=GEMINI_STRUCTURED_MODEL, model_fallback=True):
    if mime_type not in MODEL_IMAGE_TYPES:
        raise ScanError(f"صيغة الصورة مش مدعومة مع {PROVIDERS[provider].label}.")
    encoded = base64.b64encode(image).decode("ascii")
    if provider == "openrouter":
        text = openrouter_image_text(session, api_key, encoded, mime_type, structured=True)
        model = OPENROUTER_MODEL
    else:
        text, model = gemini_opportunities_text(session, api_key, encoded, mime_type, model, model_fallback)
    try:
        result = json.loads(text)
        entity = result["entity_name"]
        operations = result["opportunities"]
        if not isinstance(entity, str) or not isinstance(operations, list):
            raise ValueError
        opportunities = []
        for index, operation in enumerate(operations, 1):
            if not isinstance(operation, dict):
                raise ValueError
            row = normalize_import_row(operation)
            if not row[REQUIRED_TITLE]:
                raise ValueError
            title = " ".join((row["Title (Arabic)"] or row[REQUIRED_TITLE]).split())
            description = " ".join((row["Description (Arabic)"] or row["Description"] or "").split())
            opportunities.append({
                "title": title,
                "description": description,
                "cell_text": f"{index}. {title}:\n{description}" if description else f"{index}. {title}",
                "import_row": row,
            })
    except (ValueError, KeyError, TypeError):
        raise ScanError(f"{PROVIDERS[provider].label} مرجّعش بيانات منظّمة صالحة للصورة دي.") from None
    return {"entity_name": entity.strip(), "opportunities": opportunities, "ocr_model": model}


def gemini_opportunities_text(session, api_key, image, mime_type, model, model_fallback):
    body = {
        "systemInstruction": {"parts": [{"text": EXTRACTION_PROMPT}]},
        "contents": [{"parts": [
            {"inlineData": {"mimeType": mime_type, "data": image}},
            {"text": "استخرج جميع العمليات من صورة الإعلان المرفقة بدقة حسب التعليمات."},
        ]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseJsonSchema": EXTRACTION_SCHEMA,
            "temperature": 0.0,
            "maxOutputTokens": 16384,
        },
    }
    try:
        text = gemini_text(session, api_key, model, body)
    except TemporaryProviderError:
        if not model_fallback or model != GEMINI_STRUCTURED_MODEL:
            raise
        sleep(IMAGE_PAUSE_SECONDS)
        model = GEMINI_MODEL
        text = gemini_text(session, api_key, model, body)
    return text, model


def openrouter_image_text(session, api_key, image, mime_type, *, structured=False):
    messages = [{"role": "user", "content": [
        {"type": "text", "text": EXTRACTION_PROMPT if structured else TRANSCRIPTION_PROMPT},
        {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{image}"}},
    ]}]
    body = {
        "model": OPENROUTER_MODEL, "max_tokens": 16384 if structured else 8192,
        "reasoning": {"enabled": False}, "messages": messages,
    }
    if structured:
        body["provider"] = {"require_parameters": True}
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "tender_extraction", "strict": True, "schema": EXTRACTION_SCHEMA},
        }
    payload = request_ocr(
        session, "openrouter", "https://openrouter.ai/api/v1/chat/completions",
        {"Authorization": f"Bearer {api_key}"}, body,
    )
    choices = payload.get("choices") or []
    if not choices:
        raise ScanError("OpenRouter رجّع استجابة غير متوقعة.")
    result = choices[0]
    if result.get("error") or result.get("finish_reason") not in {None, "stop"}:
        raise ScanError("موديل OpenRouter مقدرش يكمل قراءة الصورة.")
    message = result.get("message") or {}
    if message.get("refusal"):
        raise ScanError("موديل OpenRouter وقف معالجة الصورة.")
    text = message.get("content") or ""
    if not isinstance(text, str):
        raise ScanError("OpenRouter رجّع استجابة غير متوقعة.")
    return text.strip()


def recognize(session, provider, api_key, image, mime_type):
    encoded = base64.b64encode(image).decode("ascii")
    if provider == "google_cloud_vision":
        return recognize_vision(session, api_key, encoded)
    if mime_type not in MODEL_IMAGE_TYPES:
        raise ScanError(f"صيغة الصورة مش مدعومة مع {PROVIDERS[provider].label}.")
    adapter = recognize_gemini if provider == "gemini" else openrouter_image_text
    text = adapter(session, api_key, encoded, mime_type)
    return "" if text == NO_TEXT else text
