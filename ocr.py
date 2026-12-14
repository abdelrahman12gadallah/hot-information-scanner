import base64
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from time import monotonic, sleep

import requests
from urllib3.exceptions import ReadTimeoutError

from applicant_eligibility import (
    APPLICANT_CATEGORY_COLUMN, APPLICANT_ELIGIBILITY_PROMPT, APPLICANT_EVIDENCE_KEY, APPLICANT_EVIDENCE_SCHEMA,
    has_applicant_evidence,
)
from tender_description import (
    DESCRIPTION_FIELDS_KEY, DESCRIPTION_FIELDS_SCHEMA, DESCRIPTION_PROMPT, SHARED_DESCRIPTION_FIELDS_KEY,
    format_export_descriptions,
)
from tender_import import REQUIRED_TITLE, import_schema, normalize_import_row
from tender_scope import AUCTION, INCLUDED_TYPES, is_amendment_row, is_in_scope_row, scope_text
from tender_sectors import SECTOR_COLUMN, SECTOR_EVIDENCE_KEY, SECTOR_EVIDENCE_SCHEMA, SECTOR_PROMPT, has_sector_evidence

DEFAULT_PROVIDER = "gemini"
GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_STRUCTURED_MODEL = "gemini-3.6-flash"
OPENROUTER_MODEL = "nvidia/nemotron-3.5-super-vl:free"
STRUCTURED_PROVIDERS = {"gemini", "openrouter"}
IMAGE_PAUSE_SECONDS = 1
MAX_PROVIDER_RETRY_SECONDS = 8
OCR_CONNECT_TIMEOUT_SECONDS = 5
OCR_READ_TIMEOUT_SECONDS = 55
GEMINI_READ_TIMEOUT_SECONDS = 120
logger = logging.getLogger(__name__)
NO_TEXT = "[NO_TEXT]"
TRANSCRIPTION_PROMPT = (
    "Transcribe only tender and public/general/limited practice processes in this notice. "
    "Omit every auction process, including its conditions, even in a mixed notice. "
    "Follow the reading order of the eligible columns "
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

EXTRACTION_PROMPT = """أنت خبير متخصص في تحليل واستخراج بيانات المناقصات والممارسات من صور إعلانات الصحف المصرية.

مهمتك: اقرأ الصورة بدقة واستخرج فقط المناقصات العامة والمحدودة والمحلية والممارسات العامة أو المحدودة، بما فيها التأجيلات والاستدراكات الخاصة بالعمليات المؤهلة. تجاهل تماماً المزادات والمزايدات بكل أنواعها وأي عملية لا يثبت أنها مناقصة أو ممارسة. لو الإعلان مختلط استخرج كل عملية مؤهلة لوحدها واستبعد عنوان المزايدة ووصفها وشروطها ومبالغها. أعد فرصاً فارغة لو مفيش عمليات مؤهلة. ضمّن البيانات المشتركة التي تسري بالفعل على كل عملية مؤهلة.

افحص كل أجزاء الصورة من أولها لآخرها، بما فيها الأعمدة والصفوف والإعلانات المتجاورة. عنوان مزايدة في أول الصورة لا يحدد نوع باقي العمليات. استخدم needs_review في image_status لو الصورة أو جزء منها غير مقروء لدرجة تمنع التأكد من وجود عمليات مؤهلة أو تحديد نوعها. رجّع العمليات الواضحة حتى لو جزء آخر محتاج مراجعة. استخدم readable مع قائمة فارغة فقط إذا أمكن التأكد من عدم وجود عمليات مؤهلة.

إذا كانت العملية إعلان تأجيل أو استدراك أو تصويب أو إعادة طرح لمناقصة أو ممارسة، ابدأ عنواني العملية بالإجراء المنشور، وأدرجه في حقل «النوع» مع نوع الفرصة الأصلية. اذكر المرجع والتغيير المنشورين. ضع في Tender URL الرابط المباشر للفرصة الأصلية إذا طُبع، واتركه فارغًا إذا لم يُذكر رابط مباشر. ضع تاريخ نشر الإعلان الأصلي في original_publication_date فقط إذا ذُكر صراحة، وميّزه عن تاريخ الجلسة. في Deadline وباقي أعمدة التصدير استخدم القيم الجديدة المعلنة. في إعلان التعديل، اترك Application Language فارغًا إذا لم تُذكر لغة تقديم جديدة، حتى لو كانت العربية هي القيمة الافتراضية في الإعلانات العادية. يجوز أن تكون الأهلية أو القطاعات فارغة إذا الإعلان لا يوضحها.

قواعد الاستخراج والصياغة الصارمة:
1. الفصل التام: إذا احتوت الصورة على أكثر من عملية مؤهلة (سواء في قائمة مرقمة أو جدول)، استخرج كل عملية كعنصر منفصل. انسخ نوع العملية المثبت في الإعلان في العنوان وحدد opportunity_type بقيمة tender أو practice.
2. صيغة العنوان (title): ابدأ بنوع الإجراء ثم شرطة ثم اسم العملية، مثال:
   - "تأجيل مناقصة عامة — مشروع تنفيذ محطة..."
   - "المناقصة العامة رقم (...) — توريد..."
   - "الممارسة العامة رقم (...) — توريد..."
3. صيغة الوصف (description): اكتب فقرة واحدة مترابطة باللغة العربية الفصحى السليمة (بدون أسطر فارغة أو نقاط متفرقة) تبدأ بـ "تعلن [اسم الجهة بالكامل مع بياناتها وعنوانها وروابطها] عن..." وتضم كل تفاصيل العملية المذكورة في الصورة دون حذف أي معلومة (تاريخ الجلسة، الساعة، جلسة الاستفسارات، ثمن الكراسة والضرائب/الطوابع إن وجدت، التأمين الابتدائي والنهائي، مكان شراء الكراسة وتقديم العطاءات، الفئة/التصنيف المطلوب، الفاتورة الإلكترونية، والقانون الحاكم).
4. دقة الأرقام والتواريخ:
   - حوّل جميع الأرقام الهندية (١٢٣) إلى أرقام إنجليزية قياسية (123) مع فواصل الآلاف للمبالغ (مثل: 34,200 جنيه، 1,500,000 جنيه).
   - وحّد التواريخ بصيغة YYYY/MM/DD (مثل: 2026/12/16).
   - راجع تطابق الرقم مع التفقيط (المكتوب بالحروف) إن وجد، وإذا وجدت رقماً عشرياً مقلوباً بسبب طباعة الجريدة (مثل "٨٦ ٣٥٧") صححه إلى (357.86).
   - انتبه للفرق بين الرقمين ٢ و ٣ في الخطوط الصغيرة.
5. عدم التأليف: لا تضف أي معلومة غير موجودة في الصورة، ولا تحذف أي شرط مذكور في التذييل أو الجداول.

املأ حقول قالب الاستيراد حسب وصف JSON Schema في نفس الطلب. ضع العنوان والوصف العربيين في Title (Arabic) وDescription (Arabic)، وترجم الحقول الإنجليزية بأمانة. استنتج نوع الجهة وطريقة التقديم من الإعلان إذا كانت واضحة. اكتب Deadline كتاريخ YYYY-MM-DD، وميّز بين Fixed Date وUpcoming وDate Not Announced. اكتب التأمين الابتدائي للعملية المؤهلة كرقم مستقل عن العملة، وسجّل ثمن الكراسة في Custom Fields. العملة الافتراضية EGP للمناقصات المصرية عند وجود مبلغ تأمين لم تُذكر عملته. اكتب Arabic كلغة افتراضية وEG كرمز الدولة للجهة المصرية. اترك الحقول النصية المجهولة نصًا فارغًا، واتبع قواعد الأهلية والقطاعات أدناه، ومبلغ التأمين غير المذكور null. لا تستنتج روابط أو مبالغ أو تواريخ غائبة أو غير مقروءة. أسماء وروابط ملفات المصدر يضيفها التطبيق."""

EXTRACTION_PROMPT += "\n\n" + "\n\n".join((APPLICANT_ELIGIBILITY_PROMPT, SECTOR_PROMPT, DESCRIPTION_PROMPT))

OPPORTUNITY_SCHEMA = import_schema()
OPPORTUNITY_SCHEMA["properties"][SECTOR_COLUMN]["minItems"] = 0
OPPORTUNITY_SCHEMA["properties"]["opportunity_type"] = {
    "type": "string",
    "enum": list(INCLUDED_TYPES),
    "description": "Internal classification based on the stated type of this eligible process.",
}
OPPORTUNITY_SCHEMA["properties"][DESCRIPTION_FIELDS_KEY] = DESCRIPTION_FIELDS_SCHEMA
OPPORTUNITY_SCHEMA["properties"][SECTOR_EVIDENCE_KEY] = SECTOR_EVIDENCE_SCHEMA
OPPORTUNITY_SCHEMA["properties"][APPLICANT_EVIDENCE_KEY] = APPLICANT_EVIDENCE_SCHEMA
OPPORTUNITY_SCHEMA["properties"]["original_publication_date"] = {
    "type": "string",
    "description": "Explicit publication date of the original notice referenced by this update, YYYY-MM-DD; otherwise empty.",
}
OPPORTUNITY_SCHEMA["required"].extend((
    "opportunity_type", DESCRIPTION_FIELDS_KEY, SECTOR_EVIDENCE_KEY, APPLICANT_EVIDENCE_KEY, "original_publication_date",
))

EXTRACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "image_status": {
            "type": "string",
            "enum": ["readable", "needs_review"],
            "description": "Whether the image can be reviewed fully for eligible processes.",
        },
        "entity_name": {
            "type": "string",
            "description": "اسم الجهة المعلنة المشتركة بالعربية، أو سلسلة فارغة إذا لم تظهر جهة مشتركة مقروءة.",
        },
        SHARED_DESCRIPTION_FIELDS_KEY: {
            **DESCRIPTION_FIELDS_SCHEMA,
            "description": "Bilingual description fields proven to apply to all eligible operations. Use an empty list if none.",
            "minItems": 0,
        },
        "opportunities": {
            "type": "array",
            "description": "المناقصات والممارسات المقروءة فقط بالترتيب. اترك المصفوفة فارغة إذا لم تظهر عملية مؤهلة.",
            "items": OPPORTUNITY_SCHEMA,
        },
    },
    "required": ["image_status", "entity_name", SHARED_DESCRIPTION_FIELDS_KEY, "opportunities"],
    "additionalProperties": False,
}


class ScanError(Exception):
    pass


class StopScan(ScanError):
    pass


class IncompleteResponse(ScanError):
    def __init__(self, message, *, truncated=False):
        super().__init__(message)
        self.truncated = truncated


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


def request_ocr(session, provider, url, headers, body, *, model=None, read_timeout=OCR_READ_TIMEOUT_SECONDS):
    label = PROVIDERS[provider].label
    model = model or PROVIDERS[provider].model
    target = f"{label} · {model}" if model else label
    started = monotonic()
    try:
        with session.post(
            url, headers=headers, json=body, timeout=(OCR_CONNECT_TIMEOUT_SECONDS, read_timeout), allow_redirects=False,
        ) as response:
            status = response.status_code
            retry_after = response.headers.get("Retry-After")
            try:
                payload = response.json()
            except ValueError:
                payload = {}
    except requests.RequestException as error:
        logger.warning("OCR transport failure provider=%s model=%s type=%s elapsed=%.1fs",
                       provider, model, type(error).__name__, monotonic() - started)
        if isinstance(error, requests.ConnectTimeout):
            message = f"اتصال السيرفر بـ {target} ما اتفتحش خلال {OCR_CONNECT_TIMEOUT_SECONDS} ثواني."
        elif isinstance(error, requests.ReadTimeout) or isinstance(error.__context__, ReadTimeoutError):
            message = f"{target} تأخر في الرد على فحص الصورة وانتهت مهلة الانتظار ({read_timeout} ثانية)."
        else:
            message = f"الاتصال بين السيرفر و{target} اتقطع أثناء طلب فحص الصورة."
        raise TemporaryProviderError(message) from None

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
            message = "الموديل المجاني على OpenRouter عليه ضغط مؤقت (HTTP 429)."
        else:
            message = f"وصلت للحد المسموح للطلبات في {label} (HTTP 429)."
        delay = provider_retry_delay(retry_after, error)
        if 0 < delay <= MAX_PROVIDER_RETRY_SECONDS:
            raise TemporaryProviderError(message, delay)
        raise StopScan(f"{message} جرّب بعد شوية أو استخدم مزوّد بديل.")
    if status == 402:
        raise StopScan(f"{label} طلب رصيد أو تفعيل الفوترة.")
    if status == 404 and model:
        raise StopScan(f"الموديل {model} مش متاح حاليًا على {label}.")
    if status in {408, 500, 502, 503, 504}:
        logger.warning("OCR upstream failure provider=%s model=%s status=%s elapsed=%.1fs",
                       provider, model, status, monotonic() - started)
        raise TemporaryProviderError(
            f"{target} رجّع عطلًا مؤقتًا عند فحص الصورة (HTTP {status}).",
            provider_retry_delay(retry_after, error),
        )
    if status != 200 or raw_error:
        raise ScanError(f"{label} مقدرش يعالج الصورة (HTTP {status}).")
    return payload


def provider_retry_delay(retry_after, error):
    if retry_after:
        try:
            delay = int(retry_after) if retry_after.isdecimal() else (
                parsedate_to_datetime(retry_after) - datetime.now(timezone.utc)
            ).total_seconds()
            return max(0, delay)
        except (ValueError, TypeError, OverflowError):
            pass
    for detail in error.get("details") or []:
        if isinstance(detail, dict) and detail.get("@type") == "type.googleapis.com/google.rpc.RetryInfo":
            duration = detail.get("retryDelay", "")
            if isinstance(duration, str) and duration.endswith("s"):
                try:
                    return max(0, float(duration[:-1]))
                except ValueError:
                    pass
    return 0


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
        {"X-Goog-Api-Key": api_key}, body, model=model, read_timeout=GEMINI_READ_TIMEOUT_SECONDS,
    )
    candidates = payload.get("candidates") or []
    if not candidates:
        if payload.get("promptFeedback", {}).get("blockReason"):
            raise ScanError("Gemini وقف معالجة الصورة.")
        raise ScanError("Gemini رجّع استجابة غير متوقعة.")
    result = candidates[0]
    if result.get("finishReason") == "MAX_TOKENS":
        raise IncompleteResponse("Gemini وقف قبل ما يكمل الرد بسبب حد طول الإخراج.", truncated=True)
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
    retry_tokens = 16384
    partial = None
    for attempt in range(2):
        try:
            if provider == "openrouter":
                text = openrouter_image_text(
                    session, api_key, encoded, mime_type, structured=True,
                    retry=bool(attempt), max_tokens=retry_tokens,
                )
                model = OPENROUTER_MODEL
            else:
                text = gemini_opportunities_text(
                    session, api_key, encoded, mime_type, model,
                    retry=bool(attempt), max_tokens=retry_tokens,
                )
            result = parse_opportunities(text, provider, model)
        except IncompleteResponse as error:
            if attempt:
                if partial:
                    return partial
                raise
            if error.truncated:
                retry_tokens = 24576
            sleep(IMAGE_PAUSE_SECONDS)
        except TemporaryProviderError as error:
            if partial:
                return partial
            if attempt or not model_fallback or error.retry_after > MAX_PROVIDER_RETRY_SECONDS:
                raise
            sleep(max(2, error.retry_after))
            if provider == "gemini" and model == GEMINI_STRUCTURED_MODEL:
                model = GEMINI_MODEL
        except ScanError:
            if partial:
                return partial
            raise
        else:
            if attempt:
                if partial:
                    previous = {scope_text(item["title"]) for item in partial["opportunities"]}
                    recovered = {scope_text(item["title"]) for item in result["opportunities"]}
                    missing_rows = sum(issue.startswith("العملية ") for issue in partial["issues"])
                    if (not previous.issubset(recovered)
                            or (not result["issues"] and len(result["opportunities"]) < len(partial["opportunities"]) + missing_rows)
                            or (result["issues"] and len(result["opportunities"]) <= len(partial["opportunities"]))):
                        return partial
                return result
            if not result["issues"]:
                return result
            partial = result
            sleep(IMAGE_PAUSE_SECONDS)


def parse_opportunities(text, provider, model):
    label = PROVIDERS[provider].label
    try:
        result = json.loads(text)
        entity = result["entity_name"]
        operations = result["opportunities"]
        image_status = result["image_status"]
        shared_description_fields = result.get(SHARED_DESCRIPTION_FIELDS_KEY, [])
        if (image_status not in ("readable", "needs_review") or not isinstance(entity, str)
                or not isinstance(operations, list) or not isinstance(shared_description_fields, list)):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise IncompleteResponse(f"{label} مرجّعش JSON صالح للصورة دي.") from None

    opportunities = []
    issues = ["الصورة أو جزء منها غير مقروء ومحتاج مراجعة يدوية."] if image_status == "needs_review" else []
    for index, operation in enumerate(operations, 1):
        try:
            item = prepare_opportunity(operation, entity.strip(), shared_description_fields, len(opportunities) + 1)
        except IncompleteResponse as error:
            issues.append(f"العملية {index}: {error}")
        else:
            if item:
                opportunities.append(item)
    if issues and not opportunities:
        raise IncompleteResponse(f"{label} مرجّعش عمليات كاملة. {' '.join(issues)}")
    return {"entity_name": entity.strip(), "opportunities": opportunities, "ocr_model": model, "issues": issues}


def prepare_opportunity(operation, entity, shared_description_fields, index):
    if not isinstance(operation, dict):
        raise IncompleteResponse("البيانات مش بصيغة عملية منظّمة.")
    kind = operation.get("opportunity_type")
    if kind == AUCTION:
        return None
    if kind not in INCLUDED_TYPES or not is_in_scope_row(operation):
        raise IncompleteResponse("نوع العملية المؤهلة مش واضح في البيانات المستخرجة.")
    if entity and not operation.get("Organization (Arabic)"):
        operation = {**operation, "Organization (Arabic)": entity}
    row = normalize_import_row(operation)
    if not row[REQUIRED_TITLE]:
        raise IncompleteResponse("العنوان المطلوب للتصدير ناقص.")
    title = " ".join((row["Title (Arabic)"] or row[REQUIRED_TITLE]).split())
    description_fields = operation.get(DESCRIPTION_FIELDS_KEY)
    if not isinstance(description_fields, list) or not description_fields:
        raise IncompleteResponse("حقول الوصف المطلوبة للتصدير ناقصة.")
    titles = (row[REQUIRED_TITLE], row["Title (Arabic)"])
    all_description_fields = [*shared_description_fields, *description_fields]
    export_ar, export_en = format_export_descriptions(all_description_fields)
    if not export_ar or not export_en:
        raise IncompleteResponse("الوصف المنظّم بالعربي والإنجليزي ناقص.")
    description = " ".join((row["Description (Arabic)"] or row["Description"] or "").split())
    row["Description (Arabic)"] = export_ar
    row["Description"] = export_en
    if not is_in_scope_row(row):
        raise IncompleteResponse("نوع العملية المؤهلة مش واضح بعد تنسيق البيانات.")
    amendment = is_amendment_row(row)
    applicant_supported = has_applicant_evidence(row[APPLICANT_CATEGORY_COLUMN], operation.get(APPLICANT_EVIDENCE_KEY),
                                                 titles, all_description_fields)
    sector_supported = has_sector_evidence(row[SECTOR_COLUMN], operation.get(SECTOR_EVIDENCE_KEY),
                                           titles, description_fields)
    if not applicant_supported:
        if not amendment:
            raise IncompleteResponse(f"فئة المتقدمين محتاجة مراجعة لأن تصنيفها مش مسنود بنطاق العملية أو شروطها: {title}")
        row[APPLICANT_CATEGORY_COLUMN] = ""
    if not sector_supported:
        if not amendment:
            raise IncompleteResponse(f"القطاع محتاج مراجعة لأن دليله مش موجود في عنوان العملية أو موضوعها: {title}")
        row[SECTOR_COLUMN] = ""
    return {
        "title": title,
        "description": description,
        "cell_text": f"{index}. {title}:\n{description}" if description else f"{index}. {title}",
        "import_row": row,
        "amendment": amendment,
        "original_publication_date": operation.get("original_publication_date", "") if amendment else "",
        "amendment_language_stated": amendment and bool(str(operation.get("Application Language") or "").strip()),
        "import_ready": applicant_supported and sector_supported,
    }


def structured_instruction(retry):
    instruction = "استخرج المناقصات والممارسات المؤهلة فقط من صورة الإعلان المرفقة."
    if retry:
        instruction += (
            " أعد القراءة. تحقّق من دليل كل قطاع في العنوان أو الموضوع، وسيب القطاعات فاضية للمراجعة لو النطاق مش واضح."
            " رجّع JSON مكتملًا وقيمتين عربية وإنجليزية لكل حقل وصف موجود."
            " راجع دليل كل فئة من المتقدمين، وسيب التصنيف فارغًا لو مفيش فئة مدعومة بوضوح."
        )
    return instruction


def gemini_opportunities_text(session, api_key, image, mime_type, model, *, retry=False, max_tokens=16384):
    body = {
        "systemInstruction": {"parts": [{"text": EXTRACTION_PROMPT}]},
        "contents": [{"parts": [
            {"inlineData": {"mimeType": mime_type, "data": image}},
            {"text": structured_instruction(retry)},
        ]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseJsonSchema": EXTRACTION_SCHEMA,
            "temperature": 0.0,
            "maxOutputTokens": max_tokens,
        },
    }
    return gemini_text(session, api_key, model, body)


def openrouter_image_text(session, api_key, image, mime_type, *, structured=False, retry=False, max_tokens=None):
    messages = [{"role": "user", "content": [
        {"type": "text", "text": EXTRACTION_PROMPT + "\n\n" + structured_instruction(retry) if structured else TRANSCRIPTION_PROMPT},
        {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{image}"}},
    ]}]
    body = {
        "model": OPENROUTER_MODEL, "max_tokens": max_tokens or (16384 if structured else 8192),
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
    if result.get("finish_reason") == "length":
        raise IncompleteResponse("OpenRouter وقف قبل ما يكمل الرد بسبب حد طول الإخراج.", truncated=True)
    if result.get("error") or result.get("finish_reason") not in {None, "stop"}:
        raise ScanError("موديل OpenRouter مقدرش يكمل قراءة الصورة.")
    message = result.get("message") or {}
    if message.get("refusal"):
        raise ScanError("موديل OpenRouter وقف معالجة الصورة.")
    text = message.get("content") or ""
    if not isinstance(text, str):
        raise ScanError("OpenRouter رجّع استجابة غير متوقعة.")
    return text.strip()


def recognize(session, provider, api_key, image, mime_type, *, retry_transient=False):
    encoded = base64.b64encode(image).decode("ascii")
    if provider == "google_cloud_vision":
        return recognize_vision(session, api_key, encoded)
    if mime_type not in MODEL_IMAGE_TYPES:
        raise ScanError(f"صيغة الصورة مش مدعومة مع {PROVIDERS[provider].label}.")
    adapter = recognize_gemini if provider == "gemini" else openrouter_image_text
    try:
        text = adapter(session, api_key, encoded, mime_type)
    except TemporaryProviderError as error:
        if not retry_transient or error.retry_after > MAX_PROVIDER_RETRY_SECONDS:
            raise
        sleep(max(2, error.retry_after))
        text = adapter(session, api_key, encoded, mime_type)
    return "" if text == NO_TEXT else text
