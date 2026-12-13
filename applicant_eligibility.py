import re
from itertools import combinations

from tender_scope import scope_text

APPLICANT_CATEGORY_COLUMN = "Eligible Applicant Category"
APPLICANT_EVIDENCE_KEY = "applicant_evidence"
APPLICANT_CATEGORIES = ("Company", "Individual", "Ngo", "Institute")
APPLICANT_COMBINATIONS = tuple(
    ";".join(group)
    for size in range(1, len(APPLICANT_CATEGORIES) + 1)
    for group in combinations(APPLICANT_CATEGORIES, size)
)
CATEGORY_LABELS = {category.casefold(): category for category in APPLICANT_CATEGORIES}
CATEGORY_LABELS.update({"companies": "Company", "individuals": "Individual", "ngos": "Ngo", "institutes": "Institute"})
INFERRED_APPLICANT = {
    "commercial_scope": "Company",
    "personal_capacity": "Individual",
    "nonprofit_partnership": "Ngo",
    "institutional_scope": "Institute",
}
APPLICANT_EVIDENCE_SCHEMA = {
    "type": "array",
    "description": "One source quote and basis per supported applicant category. Empty when unresolved.",
    "items": {
        "type": "object",
        "properties": {
            "category": {"type": "string", "enum": list(APPLICANT_CATEGORIES)},
            "basis": {"type": "string", "enum": ["explicit", *INFERRED_APPLICANT]},
            "quote": {"type": "string", "description": "A short source quote that also appears in the title, Subject or submission conditions."},
        },
        "required": ["category", "basis", "quote"],
        "additionalProperties": False,
    },
}


def canonical_applicant_category(value):
    if not isinstance(value, str):
        return ""
    categories = set()
    for label in re.split(r"[;؛,،]", value):
        category = CATEGORY_LABELS.get(label.strip().casefold())
        if not category:
            return ""
        categories.add(category)
    return ";".join(category for category in APPLICANT_CATEGORIES if category in categories)


def evidence_text(value):
    return " ".join(re.findall(r"[^\W_]+", scope_text(value)))


def has_applicant_evidence(categories, evidence, titles, fields):
    if not categories or not isinstance(evidence, list):
        return False
    relevant_labels = {"الموضوع", "التصنيف المطلوب", "طريقة التقديم والشروط والمستندات المطلوبة"}
    relevant = [field.get(key) for field in fields if isinstance(field, dict) and field.get("label") in relevant_labels
                for key in ("value", "value_en")]
    sources = [f" {evidence_text(value)} " for value in (*titles, *relevant) if isinstance(value, str)]
    supported = set()
    inferred_quotes = set()
    for entry in evidence:
        if not isinstance(entry, dict):
            return False
        category = entry.get("category")
        basis = entry.get("basis")
        quote = entry.get("quote")
        if (category not in APPLICANT_CATEGORIES or category in supported
                or not isinstance(basis, str) or not isinstance(quote, str)):
            return False
        phrase = evidence_text(quote)
        if not phrase or not any(f" {phrase} " in source for source in sources):
            return False
        if basis != "explicit":
            if INFERRED_APPLICANT.get(basis) != category or phrase in inferred_quotes:
                return False
            inferred_quotes.add(phrase)
        supported.add(category)
    return supported == set(categories.split(";"))


APPLICANT_ELIGIBILITY_PROMPT = """
BDI Eligible Applicant Category for each individual operation
Use only Company, Individual, Ngo, Institute. Output them in that order when applicable, separated by an English semicolon with no spaces. Evaluate actual expected applicant capacity. Ignore the issuer, its type, industry or mission, donor, beneficiaries, recipient, and sector when deciding who can bid.

Read all available conditions, documents, qualifications and OCR footnotes for this operation before using its title. Explicit eligible or excluded applicants and required qualifications override inferences. If the conditions are silent, infer narrowly from the activity, object and contractual scope. A classification inferred from the scope is not a claim about legal eligibility. Do not invent a license, registration, capitalization requirement, or legal exclusion.

- Company: commercial businesses of any size, registered commercial establishments and sole proprietorships acting in that capacity, manufacturers, suppliers, dealers, contractors and commercial service providers. The normal inference for ordinary supply, construction, installation, manufacturing, maintenance, repairs, commercial rental or transport, cleaning, guarding, catering, printing, software, logistics and commercial outsourcing is Company. Low quantity, low budget, a low bond, SME eligibility, or a person being physically able to perform the work does not justify Individual.
- Individual: natural persons applying personally, including independent consultants, translators, researchers, evaluators, trainers or other professionals when the source targets that personal capacity. Include when the source explicitly accepts personal bids. A registered sole proprietor bidding commercially is Company.
- Ngo: nonprofit or civil-society bidders, charities and nonprofit implementing partners. Humanitarian goods, refugees, aid, community goals or an NGO buyer are not evidence for Ngo. A cooperative is not automatically Ngo; use the contractual capacity explicitly supported by the notice or flag it for review.
- Institute: university, educational, academic, research, scientific or specialized institutional applicants applying in an institutional capacity. Purchasing scientific equipment, serving a lab or university, and mentioning teaching or research alone do not justify Institute.

Consultancy, research and training require checking specific provider requirements. Firms or commercial market research/corporate training map to Company. Independent experts map to Individual. An academic research institution or university partnership maps to Institute. NGO implementing partners map to Ngo. Generic consulting, studies, training, technical support or project implementation with no defensible provider profile should go to review.

Examples: توريد أخشاب، توريد أدوات مكتبية، توريد مستلزمات معامل، توريد مساعدات إنسانية، إنشاء مستشفى خيري، صيانة أجهزة مركز أبحاث، تأجير سيارات → Company unless the published eligibility says otherwise. التعاقد مع استشاري فردي → Individual. اختيار جمعية أهلية لتنفيذ مشروع → Ngo. اختيار مؤسسة بحثية لتنفيذ دراسة → Institute. Firms and individual consultants expressly accepted → Company;Individual. Firms and research institutes accepted → Company;Institute. NGOs and universities accepted → Ngo;Institute.

Evaluate each lot separately. Multiple categories require separate support for each distinct applicant profile; never add all four to cover missing information. Use applicant_evidence with one short procurement or eligibility quote per category. Include the quote in the corresponding extracted title, Subject or submission conditions, using the same language and preserving the statement's meaning. The basis is explicit for a published eligibility statement, or commercial_scope, personal_capacity, nonprofit_partnership or institutional_scope for a supported inference of that specific capacity. Do not quote a negated or excluded applicant as positive evidence. A single generic quote cannot justify multiple inferred profiles. Shared conditions apply only to the operations they cover. If the qualifying text is illegible, the eligibility is unresolved, or no approved category is supported, return an empty category string and empty evidence array. Keep internal notes out of public fields.
""".strip()
