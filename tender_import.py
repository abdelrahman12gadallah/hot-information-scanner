import re
from datetime import date
from math import isfinite
from urllib.parse import unquote, urlsplit

from applicant_eligibility import APPLICANT_CATEGORY_COLUMN, APPLICANT_COMBINATIONS, canonical_applicant_category
from organization_links import LINK_COLUMN, enrich_organization
from organization_reference import ORGANIZATION_TYPES, reference_organization_type
from tender_sectors import SECTOR_COLUMN, SECTORS, normalize_sectors

REQUIRED_TITLE = "Tender Title(required)"
ORGANIZATION_TYPE_COLUMN = "Organization Type"
APPLICATION_METHOD_COLUMN = "Application Method"
DOCUMENTS_COLUMN = "Official Documents"
SOURCE_COLUMN = "Source File (invisible)"
AGGREGATOR_COLUMN = "Aggregator Link (invisible)"
DOCUMENT_NAMES_COLUMN = "Official Document Names"
SOURCE_COLUMNS = {DOCUMENTS_COLUMN, SOURCE_COLUMN, AGGREGATOR_COLUMN, DOCUMENT_NAMES_COLUMN}
ORGANIZATION_TYPE_BY_NAME = {
    **{choice.casefold(): choice for choice in ORGANIZATION_TYPES},
    "private sector": "Private",
    "non-governmental organization": "Ngo",
}
DEADLINE_TYPES = ("Fixed Date", "Upcoming", "Date Not Announced")
BID_BOND_CURRENCIES = ("EGP", "USD", "EUR")
APPLICATION_METHODS = ("Offline", "Online", "Hybrid")
APPLICATION_METHOD_BY_NAME = {**{choice.casefold(): choice for choice in APPLICATION_METHODS}, "email": "Online"}
WESTERN_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
URL_COLUMNS = {LINK_COLUMN, "Tender URL", "Application URL (if exists)"}

COLUMN_DESCRIPTIONS = {
    REQUIRED_TITLE: "Concise English title including the stated tender or practice type.",
    "Title (Arabic)": "عنوان العملية العربي كما يُفهم من الإعلان.",
    "Description": "Full, accurate English translation of the Arabic description.",
    "Description (Arabic)": "وصف عربي كامل ومنقح يضم تفاصيل العملية والجهة والشروط المشتركة.",
    "Organization": "Official English name or faithful translation. If the notice identifies an organizational hierarchy, list the stated parent bodies first and the issuing unit last, separated by ' - '.",
    "Organization (Arabic)": "الاسم العربي للجهة المعلنة. لو الإعلان موضح التسلسل الإداري، اكتب الجهات المذكورة من الجهة الأم لحد الوحدة المعلنة، وافصل بينها باستخدام ' - '.",
    LINK_COLUMN: "Official website URL only if printed in the notice. Otherwise empty.",
    ORGANIZATION_TYPE_COLUMN: (
        "Classify the issuing organization. Use Government for a government body or public entity, "
        "Ngo for a non-governmental nonprofit, Institutional Donor for an institutional funding organization, "
        "or Private for a private-sector organization. Use the organization's known legal or institutional status. "
        "A club, university, or company name alone does not establish its status. Leave empty if unclear."
    ),
    APPLICANT_CATEGORY_COLUMN: (
        "Classify the applicant's expected contractual capacity. Use exact approved values separated by semicolons without spaces. "
        "Leave empty for review if the announcement does not support a classification."
    ),
    "Deadline Type": "Fixed Date for a stated submission or opening date; Upcoming for an explicitly forthcoming date; otherwise Date Not Announced.",
    "Deadline": "Submission deadline, or published bid opening date if no submission deadline is listed. Format YYYY-MM-DD. Leave empty if absent or illegible. Do not use the publication or inquiry date.",
    "Official Contacts": "Published phone numbers, emails, or other official contact details.",
    "Tender URL": "Direct URL to this tender only if printed in the notice. Otherwise empty.",
    "Bid Bond Amount": "The primary bid bond (التأمين الابتدائي) as a JSON number without formatting. Do not use the booklet fee or the final bond. Null if absent.",
    "Bid Bond Currency": "The stated currency for the primary bond, if EGP, USD, or EUR. Default to EGP for an Egyptian tender with a bond amount and no stated currency. Empty when no amount is present.",
    "Application URL (if exists)": "URL expressly used to submit the bid or application if printed in the notice. Otherwise empty.",
    APPLICATION_METHOD_COLUMN: (
        "Use Offline for physical submission, Online for submission via a portal or email, and Hybrid "
        "when both physical and electronic submission are required or offered. Classify how bidders submit their bids. "
        "Electronic document purchase, a contact email, or an informational website alone is not online submission. "
        "Leave empty if unclear."
    ),
    "Application Language": "Language required for the application, in English. Default to Arabic when unspecified.",
    "Country/Countries": "ISO 3166-1 alpha-2 code, e.g. EG for an Egyptian entity. Separate multiple codes with a comma. Leave empty if unknown.",
    SECTOR_COLUMN: "Approved sectors supported by actual deliverables, most relevant first. Return an empty array for manual review when the procurement scope is unclear.",
    DOCUMENTS_COLUMN: "Image URL from the scraper.",
    "Application Address": "English translation of the stated submission address. Otherwise empty.",
    "Application Address (Arabic)": "عنوان تقديم العطاء كما ورد في الإعلان. اتركه فارغًا لو غير مذكور.",
    SOURCE_COLUMN: "Filename of the image from the scraper.",
    AGGREGATOR_COLUMN: "Original article URL from the scraper.",
    DOCUMENT_NAMES_COLUMN: "Generated display name for the advertisement image.",
    "Custom Fields": "Published extra details such as the tender/reference number, booklet price and taxes, or session time. Use labeled plain text.",
}

IMPORT_COLUMNS = tuple(COLUMN_DESCRIPTIONS)


def import_schema():
    enums = {
        ORGANIZATION_TYPE_COLUMN: (*ORGANIZATION_TYPES, ""),
        APPLICANT_CATEGORY_COLUMN: (*APPLICANT_COMBINATIONS, ""),
        "Deadline Type": DEADLINE_TYPES,
        "Bid Bond Currency": (*BID_BOND_CURRENCIES, ""),
        APPLICATION_METHOD_COLUMN: (*APPLICATION_METHODS, ""),
    }
    properties = {}
    for column, description in COLUMN_DESCRIPTIONS.items():
        if column in SOURCE_COLUMNS:
            continue
        if column == SECTOR_COLUMN:
            properties[column] = {
                "description": description,
                "type": "array",
                "items": {"type": "string", "enum": list(SECTORS)},
                "minItems": 1,
            }
            continue
        field = {
            "description": description,
            "type": ["number", "null"] if column == "Bid Bond Amount" else "string",
        }
        if column in enums:
            field["enum"] = list(enums[column])
        properties[column] = field
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def read_bid_bond(value):
    if isinstance(value, str):
        number = value.translate(WESTERN_DIGITS).strip().replace("٬", ",").replace("٫", ".")
        if re.fullmatch(r"[0-9]+,[0-9]{1,2}", number):
            number = number.replace(",", ".")
        if len(number) <= 40 and re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", number):
            number = number.replace(",", "")
            value = float(number) if "." in number else int(number)
    if type(value) not in (int, float) or value < 0 or (type(value) is float and not isfinite(value)):
        return ""
    return value


def normalize_import_row(values, *, default_bond_currency=True):
    row = {}
    for column in IMPORT_COLUMNS:
        value = values.get(column)
        if column == "Bid Bond Amount":
            row[column] = read_bid_bond(value)
        elif column == SECTOR_COLUMN:
            row[column] = normalize_sectors(value)
        elif isinstance(value, str):
            row[column] = value.strip() if column in SOURCE_COLUMNS | URL_COLUMNS else value.translate(WESTERN_DIGITS).strip()
        else:
            row[column] = ""

    organization_type = " ".join(row[ORGANIZATION_TYPE_COLUMN].casefold().split())
    row[ORGANIZATION_TYPE_COLUMN] = reference_organization_type(row["Organization (Arabic)"], row["Organization"])
    if not row[ORGANIZATION_TYPE_COLUMN]:
        row[ORGANIZATION_TYPE_COLUMN] = ORGANIZATION_TYPE_BY_NAME.get(organization_type, "")
    row[APPLICANT_CATEGORY_COLUMN] = canonical_applicant_category(row[APPLICANT_CATEGORY_COLUMN])

    if row["Deadline"]:
        try:
            row["Deadline"] = date.fromisoformat(row["Deadline"].replace("/", "-")).isoformat()
        except ValueError:
            row["Deadline"] = ""
    if row["Deadline"]:
        row["Deadline Type"] = "Fixed Date"
    elif row["Deadline Type"].casefold() == "upcoming":
        row["Deadline Type"] = "Upcoming"
    else:
        row["Deadline Type"] = "Date Not Announced"

    method = row[APPLICATION_METHOD_COLUMN].casefold()
    row[APPLICATION_METHOD_COLUMN] = APPLICATION_METHOD_BY_NAME.get(method, "")
    row["Application Language"] = row["Application Language"] or "Arabic"

    country = row["Country/Countries"]
    currency = row["Bid Bond Currency"].upper()
    location = " ".join(row[column] for column in (
        "Organization", "Organization (Arabic)", "Application Address", "Application Address (Arabic)",
    ))
    codes = [code.strip().upper() for code in re.split(r"[,،]", country)]
    if all(re.fullmatch(r"[A-Z]{2}", code) for code in codes):
        row["Country/Countries"] = ", ".join(dict.fromkeys(codes))
    elif country.casefold() in {"egypt", "مصر", "مصر العربية"} or currency == "EGP" or re.search(
        r"\b(?:Egypt|Egyptian|Cairo|Giza|Alexandria)\b|مصري|\b(?:مصر|القاهرة|الجيزة|الإسكندرية)\b", location, re.I,
    ):
        row["Country/Countries"] = "EG"
    else:
        row["Country/Countries"] = ""

    if row["Bid Bond Amount"] == "":
        row["Bid Bond Currency"] = ""
    elif currency in BID_BOND_CURRENCIES:
        row["Bid Bond Currency"] = currency
    else:
        row["Bid Bond Currency"] = "EGP" if default_bond_currency and not currency and row["Country/Countries"] == "EG" else ""
    enrich_organization(row)
    return row


def with_image_source(row, image_url, article_url):
    filename = unquote(urlsplit(image_url).path.rsplit("/", 1)[-1])
    organization = row["Organization (Arabic)"]
    return {
        **row,
        DOCUMENTS_COLUMN: image_url,
        SOURCE_COLUMN: filename,
        AGGREGATOR_COLUMN: article_url,
        DOCUMENT_NAMES_COLUMN: f"إعلان {organization}" if organization else filename,
    }


def with_upload_source(row, filename, page):
    return {
        **row,
        DOCUMENTS_COLUMN: "",
        SOURCE_COLUMN: filename,
        AGGREGATOR_COLUMN: "",
        DOCUMENT_NAMES_COLUMN: f"{filename} · صفحة {page}" if page else filename,
    }
