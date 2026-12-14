import re
from datetime import date
from difflib import SequenceMatcher

from tender_description import DESCRIPTION_LABELS
from tender_import import AGGREGATOR_COLUMN, DOCUMENTS_COLUMN, DOCUMENT_NAMES_COLUMN, REQUIRED_TITLE
from tender_scope import scope_text

SUBJECT_STOP_WORDS = {
    "اعلان", "استدراك", "تاجيل", "اعاده", "الطرح", "طرح", "توريد", "وتركيب", "تركيب", "اعمال",
    "مناقصه", "المناقصه", "مناقصة", "المناقصة", "ممارسه", "الممارسه", "ممارسة", "الممارسة",
    "عامه", "العامه", "عامة", "العامة", "tender", "public", "supply", "installation", "corrigendum",
    "postponement", "addendum", "of", "the", "and", "for", "to", "re", "issued",
}
UNCHANGED_CONDITIONS = re.compile(
    r"^(?:و?باقي\s+(?:الشروط|البنود).*كما\s+هي|(?:all\s+)?(?:other|remaining)\s+(?:terms|conditions).*unchanged)[.!،؛\s]*$",
    re.I,
)
DESCRIPTION_ORDER = {
    scope_text(label): index
    for index, labels in enumerate(DESCRIPTION_LABELS.items())
    for label in labels
}


def original_day(opportunity):
    value = opportunity.get("original_publication_date")
    try:
        return date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else None
    except ValueError:
        return None


def labeled_parts(text):
    pieces = {}
    for part in (text or "").split(" | "):
        if part:
            label, separator, _ = part.partition(":")
            pieces[scope_text(label).strip() if separator else scope_text(part)] = part
    return pieces


def labeled_value(text, label):
    return labeled_parts(text).get(scope_text(label), "").partition(":")[2].strip()


def row_reference(row):
    value = (labeled_value(row.get("Description (Arabic)"), "رقم المناقصة أو العملية")
             or labeled_value(row.get("Description"), "Tender or Operation Reference"))
    return "".join(re.findall(r"\d+|[/\-]", value))


def subject_score(update, original):
    subject_scores, title_scores = [], []
    for description, label, title in (("Description (Arabic)", "الموضوع", "Title (Arabic)"),
                                       ("Description", "Subject", REQUIRED_TITLE)):
        left_subject = labeled_value(update.get(description), label)
        right_subject = labeled_value(original.get(description), label)
        left = left_subject or update.get(title, "")
        right = right_subject or original.get(title, "")
        left_words, right_words = (
            [word for word in re.findall(r"\w+", scope_text(text)) if word not in SUBJECT_STOP_WORDS]
            for text in (left, right)
        )
        if len(left_words) >= 2 and len(right_words) >= 2:
            scores = subject_scores if left_subject and right_subject else title_scores
            scores.append(SequenceMatcher(None, left_words, right_words, autojunk=False).ratio())
    return max(subject_scores or title_scores, default=0)


def select_original(update, candidates, *, direct_link=False):
    reference = row_reference(update)
    ranked = []
    for original in candidates:
        original_reference = row_reference(original)
        if reference and original_reference and reference != original_reference:
            continue
        score = subject_score(update, original)
        if reference and reference == original_reference:
            ranked.append((2.0 + score, original))
            continue
        if score >= 0.65 or (direct_link and len(candidates) == 1):
            ranked.append((score, original))
    if not ranked:
        return None
    ranked.sort(key=lambda item: item[0], reverse=True)
    if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 0.15:
        return None
    return ranked[0][1]


def merge_labeled_text(original, update, *, ordered=False):
    parts = labeled_parts(original)
    for label, item in labeled_parts(update).items():
        value = item.partition(":")[2].strip() or item
        if not UNCHANGED_CONDITIONS.fullmatch(scope_text(value)):
            parts[label] = item
    if ordered:
        return " | ".join(parts[key] for key in sorted(parts, key=lambda key: DESCRIPTION_ORDER.get(key, len(DESCRIPTION_ORDER))))
    return " | ".join(parts.values())


def merge_amendment_row(original, update, *, language_stated=False):
    row = {
        column: value if value not in ("", None) else original.get(column, "")
        for column, value in update.items()
    }
    for column in ("Description", "Description (Arabic)", "Custom Fields"):
        row[column] = merge_labeled_text(original.get(column), update.get(column), ordered=column != "Custom Fields")
    if not update.get("Deadline") and update.get("Deadline Type") != "Upcoming":
        row["Deadline Type"] = original.get("Deadline Type") or update.get("Deadline Type", "")
    elif update.get("Deadline Type") == "Upcoming":
        row["Deadline"] = ""
    if not language_stated and update.get("Application Language") == "Arabic" and original.get("Application Language"):
        row["Application Language"] = original["Application Language"]
    row[AGGREGATOR_COLUMN] = update.get(AGGREGATOR_COLUMN, "")
    row["Tender URL"] = update.get("Tender URL") or original.get("Tender URL") or original.get(AGGREGATOR_COLUMN, "")
    for column in (DOCUMENTS_COLUMN, DOCUMENT_NAMES_COLUMN):
        values = (update.get(column, ""), original.get(column, ""))
        parts = (line.strip() for value in values for line in value.splitlines())
        row[column] = "\n".join(dict.fromkeys(part for part in parts if part))
    return row
