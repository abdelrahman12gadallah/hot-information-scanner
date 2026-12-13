import re
from dataclasses import dataclass
from unicodedata import normalize

TENDER = "tender"
PRACTICE = "practice"
AUCTION = "auction"
MIXED = "mixed"
INCLUDED_TYPES = (TENDER, PRACTICE)
ARABIC_PREFIX = r"[وف]?(?:بال|كال|لل|ال|ب|ل)?"
PROCESS_WORD = re.compile(
    rf"\b(?:(?P<tender>{ARABIC_PREFIX}منا[قف]ص(?:ة|ه|ات)|tenders?)"
    rf"|(?P<practice>{ARABIC_PREFIX}ممارس(?:ة|ه|ات)|(?:general|public|limited)[\s-]+(?:procurement[\s-]+)?practices?|public[\s-]+negotiations?)"
    rf"|(?P<auction>{ARABIC_PREFIX}(?:مزايد(?:ة|ه|ات|تان|تين)|مزاد(?:ات)?)|auctions?))\b"
)
MARKS = re.compile("[\u0610-\u061a\u0640\u064b-\u065f\u0670\u06d6-\u06ed\u200c-\u200f\u202a-\u202e\u2066-\u2069]")
# A shared heading like "مناقصات ومزايدات" gives no evidence of separate processes.
PROCESS_DETAIL = re.compile(
    rf"\d|\b(?:{ARABIC_PREFIX}(?:عملية|رقم|توريد|شراء|تاجير|ايجار|بيع|تنفيذ|انشاء|صيانة|اعمال|"
    r"احلال|تشغيل|تطوير|تجديد|تعاقد|استغلال|قطعة|ادارة)|for|no|reference|ref|"
    r"supply|purchase|lease|rent|sale|construction|maintenance|works|operation)\b"
)


@dataclass(frozen=True)
class Listing:
    title: str
    scope: str
    published_at: str | None = None


def scope_text(text):
    return MARKS.sub("", normalize("NFKC", text).casefold()).translate(str.maketrans("أإآٱى", "ااااي"))


def has_auction(*texts):
    return any(
        match.lastgroup == AUCTION
        for text in texts
        if isinstance(text, str)
        for match in PROCESS_WORD.finditer(scope_text(text))
    )


def classify_listing(*texts):
    text = scope_text("\n".join(texts))
    matches = list(PROCESS_WORD.finditer(text))
    kinds = {match.lastgroup for match in matches}
    included = kinds.intersection(INCLUDED_TYPES)
    if not included:
        return None
    if AUCTION not in kinds:
        return next(kind for kind in INCLUDED_TYPES if kind in included)
    detailed_kinds = {
        match.lastgroup
        for index, match in enumerate(matches)
        if PROCESS_DETAIL.search(text[match.end():matches[index + 1].start() if index + 1 < len(matches) else len(text)])
    }
    if AUCTION in detailed_kinds and detailed_kinds.intersection(INCLUDED_TYPES):
        return MIXED
    return None


def is_in_scope_row(row):
    titles = (row.get("Tender Title(required)"), row.get("Title (Arabic)"))
    title_kinds = {
        match.lastgroup
        for title in titles if isinstance(title, str)
        for match in PROCESS_WORD.finditer(scope_text(title))
    }
    if title_kinds:
        return bool(title_kinds.intersection(INCLUDED_TYPES)) and AUCTION not in title_kinds
    fields = ("Description", "Description (Arabic)", "Custom Fields")
    texts = [row.get(field, "") for field in fields]
    return (
        not has_auction(*texts)
        and any(
            match.lastgroup in INCLUDED_TYPES
            for text in texts
            if isinstance(text, str)
            for match in PROCESS_WORD.finditer(scope_text(text))
        )
    )
