import re
from unicodedata import category, normalize

SECTOR_COLUMN = "Sectors"
SECTOR_EVIDENCE_KEY = "sector_evidence"
WESTERN_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
SECTORS = (
    "Agriculture, Food & Rural Development",
    "Arts, Culture & Creative Industries",
    "Business, Finance & Professional Services",
    "Education, Research & Training",
    "Energy, Environment & Sustainability",
    "Healthcare & Life Sciences",
    "Industry & Manufacturing",
    "Real Estate, Construction & Infrastructure",
    "Technology & Innovation",
    "Transport, Logistics & Maritime",
    "Social Development",
    "Human Rights, Child Rights & Women’s Rights",
    "Refugees, Migration & Humanitarian Aid",
    "Entrepreneurship",
    "Trade & Tourism",
    "Fintech",
    "General Goods & Supplies",
    "Maintenance & Facility Services",
    "Beauty, Cosmetics & Personal Care",
    "Retail, Wholesale & E-commerce",
    "Packaging, Printing & Labeling",
    "Chemicals, Raw Materials & Ingredients",
)


def sector_key(value):
    return value.strip().casefold().replace("’", "'")


SECTOR_BY_NAME = {sector_key(sector): sector for sector in SECTORS}

SECTOR_EVIDENCE_SCHEMA = {
    "type": "array",
    "description": "One entry per assigned sector. Empty when the announcement does not support classification.",
    "items": {
        "type": "object",
        "properties": {
            "sector": {"type": "string", "enum": list(SECTORS)},
            "quote": {"type": "string", "description": "Short verbatim procurement phrase also included in the operation title or Subject."},
        },
        "required": ["sector", "quote"],
        "additionalProperties": False,
    },
}

SECTOR_PROMPT = """
BDI sector classification for each operation
Classify the procurement deliverable. Read the full available notice, scope, specifications, quantities, lots and any supporting material provided. Never classify based on the issuer, ministry, donor, beneficiary, location, bidder qualifications alone, or the institution receiving the goods. The same deliverable must have the same sectors if published by a hospital, university, ministry, company, or NGO. Interpret Arabic in context: توريد، مهمات، مستلزمات، تجهيزات، أعمال، تشغيل، تطوير، أجهزة، صيانة and خدمات need a specific object; مناقصة or ممارسة names the procedure, not the sector.

Return the exact English enum values as an array, primary sector first, each value once. Add a secondary sector only when a substantive deliverable or a specialized application changes what a bidder must supply or do. Routine delivery, installation, commissioning, warranty, filing, compliance, basic training, and documentation do not justify additional sectors. Classify separate exported lots independently. If multiple substantive lots are already represented by one operation, use the union of their sectors.

Allowed sectors and boundaries:
- Agriculture, Food & Rural Development: agriculture, seeds, fertilizers, agricultural irrigation, livestock, fisheries, food, catering and agricultural development.
- Arts, Culture & Creative Industries: creative production, film, photography, design, cultural events, heritage and media; routine printing belongs to Packaging, Printing & Labeling.
- Business, Finance & Professional Services: audits, insurance, legal, recruitment, financial and general business advisory. Technical consultancy follows its specialty, such as engineering for a bridge.
- Education, Research & Training: curriculum, training programs, research, teaching-specific goods and learning functionality; exclude ordinary equipment bought by a school or routine operator instruction.
- Energy, Environment & Sustainability: power, renewables, environmental assessment, energy efficiency, waste and wastewater treatment, climate and remediation; basic environmental compliance is incidental.
- Healthcare & Life Sciences: clinical, medical, dental, diagnostic and public health work, pharmaceuticals, medical devices and clinical functionality.
- Industry & Manufacturing: industrial machinery, production lines, factory systems, industrial engineering and fabrication; a product merely being manufactured is insufficient.
- Real Estate, Construction & Infrastructure: civil works, construction, structural repair, major rehabilitation, engineering design, and water and sewer networks; routine maintenance belongs to Maintenance & Facility Services.
- Technology & Innovation: standard computers and printers, software, cybersecurity, networks, cloud and IT; a routine portal submission or equipment being electronic is insufficient.
- Transport, Logistics & Maritime: vehicles, parts, fleets, transport, shipping, ports, warehousing and logistics; routine delivery is incidental.
- Social Development: inclusion, livelihoods, community development, youth empowerment and social protection when explicitly contracted.
- Human Rights, Child Rights & Women’s Rights: substantive rights, child protection, gender equality and gender-based violence work.
- Refugees, Migration & Humanitarian Aid: migration, refugee assistance, emergency aid, displacement and specialized humanitarian response systems.
- Entrepreneurship: startup incubation, accelerators, mentoring and SME development programs; SME eligibility is incidental.
- Trade & Tourism: tourism, hotels, travel, destination promotion, export development, trade fairs and trade facilitation; trading companies supplying goods is insufficient.
- Fintech: digital payments, banking APIs, wallets and financial technology; ordinary finance or audits do not qualify.
- General Goods & Supplies: ordinary stationery, furniture, uniforms, general hardware and office detergents; exclude specialized medical, IT, industrial, vehicle and food goods. Never use as a fallback.
- Maintenance & Facility Services: routine repair, maintenance, cleaning, guards, pest control, HVAC, elevators and facilities management. For specialist assets add the relevant technical sector.
- Beauty, Cosmetics & Personal Care: skincare, toiletries, cosmetics, grooming and personal hygiene kits; distinguish building detergents and cleaning chemicals.
- Retail, Wholesale & E-commerce: retail operations, wholesale systems, online stores, marketplaces and retail POS. Buying from a retailer is insufficient.
- Packaging, Printing & Labeling: printing existing material, cartons, labels and packaging equipment. Add creative or educational sectors only for substantive content creation.
- Chemicals, Raw Materials & Ingredients: industrial chemicals, solvents, polymers, reagents and production ingredients. Add the explicit specialized application if it changes the deliverable.

Examples with exact primary-first order:
- Ordinary desktops for a hospital or laptops for UNHCR: Technology & Innovation. Office furniture for a university: General Goods & Supplies.
- Hospital cleaning or elevator servicing: Maintenance & Facility Services. Medical device maintenance: Maintenance & Facility Services;Healthcare & Life Sciences. Server or fleet maintenance: its technical sector first, then Maintenance & Facility Services.
- Hospital solar installation: Energy, Environment & Sustainability. Add Real Estate, Construction & Infrastructure only for substantive civil works. Wastewater treatment plant construction: Real Estate, Construction & Infrastructure;Energy, Environment & Sustainability.
- Electronic medical records: Technology & Innovation;Healthcare & Life Sciences. Digital payment platform: Fintech;Technology & Innovation. Online retail marketplace: Retail, Wholesale & E-commerce;Technology & Innovation.
- Clinical reagents: Healthcare & Life Sciences;Chemicals, Raw Materials & Ingredients. Water treatment chemicals: Chemicals, Raw Materials & Ingredients;Energy, Environment & Sustainability. Fertilizers: Agriculture, Food & Rural Development;Chemicals, Raw Materials & Ingredients.
- Existing textbook printing: Packaging, Printing & Labeling. Designing a curriculum and printing textbooks: Education, Research & Training;Packaging, Printing & Labeling. Industrial packaging machinery: Packaging, Printing & Labeling;Industry & Manufacturing.
- Clinical laboratory equipment for medical research: Healthcare & Life Sciences;Education, Research & Training. Study of gender-based violence: Human Rights, Child Rights & Women’s Rights;Education, Research & Training. Entrepreneurship training: Entrepreneurship;Education, Research & Training.
- Specialized food packs for emergency relief: Agriculture, Food & Rural Development;Refugees, Migration & Humanitarian Aid. Refugee case-management software: Technology & Innovation;Refugees, Migration & Humanitarian Aid.
- Tourism promotion videos: Arts, Culture & Creative Industries;Trade & Tourism. Office detergents: General Goods & Supplies. Industrial cleaning chemicals: Chemicals, Raw Materials & Ingredients.

For each sector, return a short verbatim procurement quote in sector_evidence and include that same phrase in the title or Subject (الموضوع) in the same language. Reuse the quote for multiple sectors only when it directly establishes each one. Exclude issuer names, beneficiary names and incidental activities as evidence. Before returning, check that every sector has a relevant supplier and would remain if the issuer were removed. If the available source still does not identify the actual requirement (e.g. توريد مهمات without specifications), return empty Sectors and sector_evidence arrays so the operation can be reviewed. Keep evidence and any uncertainty out of the public descriptions.
""".strip()


def normalize_sectors(value):
    if isinstance(value, str):
        value = re.split(r"[;؛]", value)
    if not isinstance(value, list):
        return ""
    sectors = {}
    for item in value:
        sector = SECTOR_BY_NAME.get(sector_key(item)) if isinstance(item, str) else None
        if sector is None:
            return ""
        sectors[sector] = None
    return ";".join(sectors)


def procurement_text_key(text):
    text = normalize("NFKD", text).casefold().translate(WESTERN_DIGITS)
    text = "".join(char for char in text if category(char) not in {"Mn", "Cf"})
    return " ".join(re.findall(r"[^\W_]+", text))


def has_sector_evidence(sectors, evidence, titles, description_fields):
    if not isinstance(evidence, list):
        return False
    subjects = [field.get(key) for field in description_fields
                if isinstance(field, dict) and field.get("label") == "الموضوع" for key in ("value", "value_en")]
    procurement_texts = [f" {procurement_text_key(text)} " for text in (*titles, *subjects) if isinstance(text, str)]
    supported = set()
    for item in evidence:
        if not isinstance(item, dict):
            return False
        sector = item.get("sector")
        quote = item.get("quote")
        if sector not in SECTORS or sector in supported or not isinstance(quote, str):
            return False
        phrase = procurement_text_key(quote)
        if not phrase or not any(f" {phrase} " in text for text in procurement_texts):
            return False
        supported.add(sector)
    return supported == set(sectors.split(";"))
