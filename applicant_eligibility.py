import re
from itertools import combinations

APPLICANT_CATEGORY_COLUMN = "Eligible Applicant Category"
APPLICANT_CATEGORIES = ("Company", "Individual", "Ngo")
APPLICANT_COMBINATIONS = tuple(
    "; ".join(group)
    for size in range(1, len(APPLICANT_CATEGORIES) + 1)
    for group in combinations(APPLICANT_CATEGORIES, size)
)
CATEGORY_LABELS = {category.casefold(): category for category in APPLICANT_CATEGORIES}
CATEGORY_LABELS.update({
    "ngos": "Ngo", "companies": "Company", "individuals": "Individual",
})


def canonical_applicant_category(value):
    if not isinstance(value, str):
        return ""
    categories = set()
    for label in re.split(r"[;؛,،]", value):
        label = label.strip().casefold()
        if label in {"institute", "institutes"}:
            continue
        category = CATEGORY_LABELS.get(label)
        if not category:
            return ""
        categories.add(category)
    return "; ".join(category for category in APPLICANT_CATEGORIES if category in categories)


APPLICANT_ELIGIBILITY_PROMPT = """
Eligible Applicant Category — mandatory semantic classification
First translate the opportunity's complete scope and bidder conditions into English. For every row independently, read its English title, description, sector, bid bond, application method, and relevant conditions visible in the notice. Use issuing organization information for context only. Classify who may submit a legally compliant bid. Never copy the buyer's legal type or another row's classification. The same buyer can issue opportunities with different eligibility.

Evaluate every category against explicit bidder restrictions, commercial and tax registration, e-invoicing, corporate authorization, contractor grades, regulatory licenses, nonprofit or cooperative registration, academic accreditation, staffing, technical risk, and bond amount in its currency. Classify all categories genuinely eligible together.
- Ngo: registered NGOs, charities, nonprofit foundations, civil/community organizations, and cooperative societies as bidders. Include Ngo when eligible cooperatives must name their executing contractor.
- Company: commercial firms, corporations, SMEs, specialized companies, classified contractors, and authorized commercial dealers or distributors. Private/public sector contractors map to Company.
- Individual: natural persons, freelance experts, individual consultants, and unincorporated suppliers who can legally and operationally perform the work. Exclude individuals when corporate documentation or licensing is mandatory, or for heavy works, armed/manned security, institutional labor outsourcing, or specialized high-value work.

Explicit exclusive eligibility takes precedence. Specialized/qualified companies only, authorized corporate dealers only, and a mandatory company authorization letter require Company alone. An explicit restriction solely to NGOs/cooperatives or natural persons yields Ngo or Individual alone respectively. Do not assign Company or Ngo just because a university or research institution is eligible. When the notice explicitly limits applicants to institutions outside the approved categories, leave this field empty so the application can flag the operation. Ordinary commercial, construction and automotive work does not include Ngo without applicable eligibility. Do not infer all three categories merely because an advertisement says Public Tender or RFP. A bond amount is a scale signal and never replaces legal eligibility. High-value specialized work (such as a bond of EGP 50,000 or more for industrial systems, clinical equipment, security, or major facility cleaning) requires corporate capacity and excludes individuals when conditions do not say otherwise.

When eligibility clauses are brief, infer from the actual deliverable, licensing, financial and operational scope, not a universal Company default:
- Company: classified construction and road works, medical gas distribution, large institutional labor/security, industrial installation/maintenance, and comparable standard corporate procurement.
- Company; Individual: ordinary low-bond supplies, stationery, local transport/rental, routine repairs or simple services that lawful individual bidders can deliver alongside firms.
- Company; Ngo: community, environmental, municipal waste, or social services open to cooperatives/nonprofits and commercial firms, without unaffiliated individuals.
- Company: scientific and laboratory procurement, research/feasibility, technical evaluation, consulting or training when qualified firms can apply and no other approved category is eligible.
- Company; Individual; Ngo: broad opportunities genuinely open to all three approved categories.

Use the specification's example mappings for equivalent eligibility contexts:
- Specialized antivirus firms only, hospital tender for 70 uniformed guards, high-bond annual hospital cleaning, maintenance of 262 specialized medical devices, mandatory company authorization letter, EGP 1.8M railway brake spares, public/private contractors for roads and water networks, industrial ATS/pipes and oxygen cylinders or industrial gases: Company.
- School renovation expressly open to companies, SMEs, individuals and cooperatives: Company; Individual; Ngo.
- Uniforms open to SMEs/companies/individuals, local stationery and cleaning supplies with EGP 4,500 bond, local vehicle rental with EGP 2,000 bond, and routine repair of one passenger car or office computers: Company; Individual.
- University laboratory chemicals/scientific equipment open to both commercial suppliers and research institutes: Company.
- Rural municipal solid waste collection open to cooperatives/NGOs and firms: Company; Ngo.
- Community awareness/development open to NGOs, firms and institutes: Company; Ngo.
- Natural-person-only legal consultant: Individual. Registered civil-society-only call: Ngo.

Before output, check that the selected parties are bidders rather than buyers, each could submit a compliant bid, and the scale and licenses support the choices. Return at least one unique label except for the explicit restriction described above. Use only the exact spellings Company, Individual, Ngo, in that order and separated by semicolon plus one space. Do not include explanations, alternate category names, or duplicates in Eligible Applicant Category.
""".strip()
