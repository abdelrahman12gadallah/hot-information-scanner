from datetime import date
from math import isfinite

REQUIRED_TITLE = "Tender Title(required)"
SOURCE_COLUMN = "Source File (invisible)"
AGGREGATOR_COLUMN = "Aggregator Link (invisible)"
DEADLINE_TYPES = ("Fixed Date", "Upcoming", "Date Not Announced")
BID_BOND_CURRENCIES = ("EGP", "USD", "EUR")

COLUMN_DESCRIPTIONS = {
    REQUIRED_TITLE: "Complete opportunity title in English. Translate the Arabic title faithfully.",
    "Title (Arabic)": "عنوان العملية باللغة العربية بصيغة نوع الإجراء — اسم العملية.",
    "Description": "One complete English paragraph, faithfully translated from the complete Arabic description.",
    "Description (Arabic)": "فقرة عربية واحدة متكاملة تضم تفاصيل العملية والجهة والعنوان والشروط المشتركة.",
    "Organization": "Official English name, or a faithful English translation of the organization.",
    "Organization (Arabic)": "الاسم العربي للجهة المعلنة كما ورد في الإعلان.",
    "Organization Link (if exists)": "The organization's official website listed in the notice.",
    "Organization Type": "The organization's type if stated or unambiguous from its official name.",
    "Eligible Applicant Category": "Eligible applicants, required licenses, classifications, or grades.",
    "Deadline Type": "Fixed Date for a clear deadline, Upcoming for an expressly forthcoming opening, or Date Not Announced if the notice gives no date.",
    "Deadline": "The last date to submit applications or bids, not the publication or inquiry date. Use YYYY-MM-DD. If submission closes at the opening session according to the notice, use that date. Return null if uncertain.",
    "Official Contacts": "Published contact details, such as named contacts, phone numbers, and email addresses.",
    "Tender URL": "The official URL for this particular tender, only if printed or visible.",
    "Bid Bond Amount": "Only the initial bid bond or temporary deposit amount, as a JSON number without thousands separators. Never substitute a booklet price or the final performance bond.",
    "Bid Bond Currency": "The stated bid bond currency, limited to EGP, USD, or EUR.",
    "Application URL (if exists)": "The URL expressly used to submit applications or bids.",
    "Application Method": "The published submission process and channel.",
    "Application Language": "The language required for submission, only when stated.",
    "Country/Countries": "Country names supported by the notice.",
    "Sectors": "Sectors apparent from the opportunity's subject.",
    "Official Documents": "Official document links visible in the notice. Use a single text cell, with separate entries on new lines.",
    "Application Address": "English version of the stated submission address.",
    "Application Address (Arabic)": "عنوان تقديم العطاءات أو الطلبات كما ورد في الإعلان.",
    SOURCE_COLUMN: "URL of the image used to extract the opportunity.",
    AGGREGATOR_COLUMN: "URL of the aggregator's article.",
    "Official Document Names": "Titles of official documents mentioned, in the same order as their corresponding links when available.",
    "Custom Fields": "Only explicitly published details without another column, such as booklet price, inquiry session, or final performance bond. Use labeled text in a single cell.",
}

IMPORT_COLUMNS = tuple(COLUMN_DESCRIPTIONS)


def import_schema():
    properties = {}
    for column, description in COLUMN_DESCRIPTIONS.items():
        if column in (SOURCE_COLUMN, AGGREGATOR_COLUMN):
            continue
        value_type = "number" if column == "Bid Bond Amount" else "string"
        field = {"description": description, "type": value_type if column == REQUIRED_TITLE else [value_type, "null"]}
        choices = {"Deadline Type": DEADLINE_TYPES, "Bid Bond Currency": BID_BOND_CURRENCIES}.get(column)
        if choices:
            field = {"description": description, "anyOf": [
                {"type": "string", "enum": list(choices)}, {"type": "null"},
            ]}
        properties[column] = field
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def normalize_import_row(values):
    row = {}
    for column in IMPORT_COLUMNS:
        value = values.get(column)
        if isinstance(value, str):
            value = value.strip() or None
        if column == "Bid Bond Amount":
            if type(value) not in (int, float) or value < 0 or (type(value) is float and not isfinite(value)):
                value = None
        elif not isinstance(value, str):
            value = None
        row[column] = value

    if row["Deadline"]:
        try:
            row["Deadline"] = date.fromisoformat(row["Deadline"].replace("/", "-")).isoformat()
        except ValueError:
            row["Deadline"] = None
    if row["Deadline"]:
        row["Deadline Type"] = "Fixed Date"
    elif row["Deadline Type"] not in DEADLINE_TYPES or row["Deadline Type"] == "Fixed Date":
        row["Deadline Type"] = None
    if row["Bid Bond Currency"] not in BID_BOND_CURRENCIES:
        row["Bid Bond Currency"] = None
    return row
