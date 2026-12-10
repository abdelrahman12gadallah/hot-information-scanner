import re
from datetime import date

from tender_import import WESTERN_DIGITS

DESCRIPTION_FIELDS_KEY = "export_description_fields"
SHARED_DESCRIPTION_FIELDS_KEY = "shared_export_description_fields"
DESCRIPTION_LABELS = {
    "النوع": "Type",
    "رقم المناقصة أو العملية": "Tender or Operation Reference",
    "الجهة المعلنة": "Announcing Entity",
    "العنوان": "Address",
    "الموضوع": "Subject",
    "مدة العملية": "Contract Duration",
    "التصنيف المطلوب": "Required Classification",
    "ثمن كراسة الشروط": "Tender Documents Fee",
    "التأمين الابتدائي (المؤقت)": "Initial (Provisional) Bid Bond",
    "التأمين النهائي": "Final Guarantee",
    "موعد جلسة الاستفسارات": "Inquiry Session",
    "موعد فتح المظاريف الفنية (أو الجلسة)": "Technical Bid Opening (or Session)",
    "مدة سريان العطاء": "Bid Validity",
    "مكان الجلسة وشراء الكراسة": "Session Venue and Document Purchase",
    "طريقة التقديم والشروط والمستندات المطلوبة": "Submission Method, Conditions and Required Documents",
    "للاستفسار": "Inquiries",
    "الإطار القانوني": "Legal Framework",
}
MONEY_FIELDS = {"ثمن كراسة الشروط", "التأمين الابتدائي (المؤقت)", "التأمين النهائي"}
LITERAL_FIELDS = {"رقم المناقصة أو العملية", "الجهة المعلنة", "العنوان", "للاستفسار"}
CONTACT_TOKEN = re.compile(r"((?:https?://|www\.)[^\s|]+|[^\s|]+@[^\s|]+)", re.I)
DATE_TOKEN = re.compile(
    r"(?<![\w./-])(?:([0-9]{4})\s*[-/]\s*([0-9]{1,2})\s*[-/]\s*([0-9]{1,2})"
    r"|([0-9]{1,2})\s*[-/]\s*([0-9]{1,2})\s*[-/]\s*([0-9]{4}))(?![\w/-])"
)
MONEY_NUMBER = r"(?:[0-9]{1,3}(?:[,٬][0-9]{3})+|[0-9]+)(?:[.,٫][0-9]+)?"
CURRENCY = (
    r"(?:جنيه(?:ا|ًا)?|ج\.م\.?|جم|EGP|دولار|USD|يورو|EUR|ريال|درهم|"
    r"(?:Egyptian\s+)?pounds?|dollars?|euros?|riyals?|dirhams?)"
)
MONEY_WITH_UNIT = re.compile(
    rf"(?<![\w./])(?:(?P<amount>{MONEY_NUMBER})(?P<suffix>\s*{CURRENCY})"
    rf"|(?P<prefix>{CURRENCY}\s*)(?P<other_amount>{MONEY_NUMBER}))(?![\w/])",
    re.I,
)

DESCRIPTION_FIELDS_SCHEMA = {
    "type": "array",
    "description": "Present bilingual fields for this operation's single-line export descriptions.",
    "minItems": 1,
    "items": {
        "type": "object",
        "properties": {
            "label": {"type": "string", "enum": list(DESCRIPTION_LABELS)},
            "value": {"type": "string", "description": "Full Arabic details for this field, without the field label."},
            "value_en": {"type": "string", "description": "Complete English translation of the same details, without the field label."},
        },
        "required": ["label", "value", "value_en"],
        "additionalProperties": False,
    },
}

DESCRIPTION_PROMPT = """
جهّز export_description_fields لكل عملية مؤهلة، بما فيها الاستدراك أو التأجيل المتعلق بمناقصة أو ممارسة.
استخدم مسميات الحقول المعتمدة في JSON Schema بالترتيب المذكور. أخرج كل حقل له بيانات في الإعلان فقط.
اكتب قيمة الحقل كاملة بالعربية في value وترجم نفس التفاصيل إلى الإنجليزية في value_en، من غير تكرار
اسم الحقل أو إضافة فواصل رأسية أو أسطر جديدة. هذه الحقول مخصصة للوصف في ملفات JSON وExcel.
اكتب Description وDescription (Arabic) كفقرتين عاديتين لاستخدامهما في العرض داخل الموقع.
النوع يحافظ على صيغة الإجراء المذكورة، مثل مناقصة عامة أو ممارسة عامة أو تأجيل مناقصة أو استدراك.
العنوان هو العنوان المنشور للجهة. ضَع مكان الجلسة ومكان شراء الكراسة في الحقل المخصص لهما.
انسخ كل التفاصيل المقروءة دون اختصار: الأرقام والمبالغ بالأرقام والتفقيط، الضرائب والرسوم الإضافية،
المواعيد وعناوين الشراء والجلسة، التليفونات والمواقع والإيميلات، والتصنيف، وشروط التقديم والاستبعاد
والجزاءات والمستندات المطلوبة، والقوانين واللوائح. ضع التفاصيل المختلفة تحت أقرب حقل معتمد لها.
استخدم الأرقام الغربية، وفواصل الآلاف للمبالغ مثل 50,000 جنيه، وYYYY/MM/DD للتواريخ الفعلية.
اترك مراجع المناقصات وأرقام القوانين كما طُبعت بعد تحويل الأرقام إلى الغربية.
في الإعلان متعدد العمليات، ضع البيانات التي تنطبق على جميع العمليات المستخرجة مرة واحدة في
shared_export_description_fields. التطبيق هيكرّرها داخل سطر كل عملية. أدرج أي بيانات تختلف حسب العملية
أو تنطبق على بعض العمليات فقط في export_description_fields للعملية المعنية. لا تنقل أي تفاصيل تخص المزايدات.
""".strip()


def format_date(match):
    year, month, day, reverse_day, reverse_month, reverse_year = match.groups()
    try:
        parsed = date(int(year or reverse_year), int(month or reverse_month), int(day or reverse_day))
    except ValueError:
        return match[0]
    return parsed.isoformat().replace("-", "/")


def format_amount(value):
    number = value.replace("٬", ",").replace("٫", ".")
    if re.fullmatch(r"[0-9]+,[0-9]{1,2}", number):
        number = number.replace(",", ".")
    integer, dot, fraction = number.partition(".")
    digits = integer.replace(",", "")
    return f"{int(digits):,}{dot}{fraction}" if len(digits) <= 30 else value


def format_money_with_unit(match):
    if match["amount"]:
        return format_amount(match["amount"]) + match["suffix"]
    return match["prefix"] + format_amount(match["other_amount"])


def format_value(label, text, punctuation):
    parts = CONTACT_TOKEN.split(text)
    for index in range(0, len(parts), 2):
        part = re.sub(r"\s*\|\s*", punctuation, parts[index].translate(WESTERN_DIGITS).replace("٪", "%"))
        if label not in LITERAL_FIELDS:
            part = DATE_TOKEN.sub(format_date, part)
            part = MONEY_WITH_UNIT.sub(format_money_with_unit, part)
        parts[index] = part
    value = " ".join("".join(parts).split())
    if label in MONEY_FIELDS and re.fullmatch(MONEY_NUMBER, value):
        return format_amount(value)
    return value


def format_export_descriptions(entries):
    arabic, english = {}, {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        label = entry.get("label")
        if not isinstance(label, str) or label not in DESCRIPTION_LABELS:
            continue
        ar, en = entry.get("value"), entry.get("value_en")
        ar = format_value(label, ar, "، ") if isinstance(ar, str) else ""
        en = format_value(label, en, ", ") if isinstance(en, str) else ""
        if not ar and not en:
            continue
        if not ar or not en:
            return "", ""
        arabic.setdefault(label, {})[ar] = None
        english.setdefault(label, {})[en] = None
    return (
        " | ".join(f"{label}: {'، '.join(arabic[label])}" for label in DESCRIPTION_LABELS if label in arabic),
        " | ".join(
            f"{translated}: {', '.join(english[label])}"
            for label, translated in DESCRIPTION_LABELS.items() if label in english
        ),
    )
