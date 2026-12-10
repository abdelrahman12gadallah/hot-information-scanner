import re

SECTOR_COLUMN = "Sectors"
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
    "Human Rights, Child Rights & Women's Rights",
    "Refugees, Migration & Humanitarian Aid",
    "Entrepreneurship",
    "Trade & Tourism",
    "Fintech",
)
SECTOR_BY_NAME = {sector.casefold(): sector for sector in SECTORS}
LEGACY_SECTOR_FALLBACKS = {
    "general goods & supplies": "Trade & Tourism",
    "maintenance & facility services": "Business, Finance & Professional Services",
    "language and localization services": "Business, Finance & Professional Services",
}

SECTOR_PROMPT = """
Sector mapping — required for each operation
Select one or more exact Sectors values from the schema. Classify the actual deliverable, its specialized nature, and its economic purpose. The issuer, buyer, address, and generic words like supply or procurement do not establish a sector. Use the smallest accurate set and return at least one sector.
- Specialized supplies, maintenance, repair, and servicing: choose the appropriate sector for the products, equipment, infrastructure, or systems involved.
- Generic goods without a specialized purpose (for example, ordinary stationery and unspecialized supplies): choose Trade & Tourism for general trade.
- General cleaning, facilities operation, and maintenance with no specialized asset or construction scope: choose Business, Finance & Professional Services.
- Construction, renovation, rehabilitation, or building maintenance: choose Real Estate, Construction & Infrastructure.
- Translation, interpretation, localization, subtitling, dubbing, and comparable professional language work: choose Business, Finance & Professional Services. Choose a second sector only for a distinct additional deliverable.
""".strip()


def normalize_sectors(value):
    if isinstance(value, str):
        value = re.split(r"[;؛]", value)
    if not isinstance(value, list):
        return ""
    sectors, fallbacks = {}, {}
    for item in value:
        name = item.strip().casefold() if isinstance(item, str) else ""
        if name in SECTOR_BY_NAME:
            sectors[SECTOR_BY_NAME[name]] = None
        elif name in LEGACY_SECTOR_FALLBACKS:
            fallbacks[LEGACY_SECTOR_FALLBACKS[name]] = None
        else:
            return ""
    return "; ".join(sectors or fallbacks)
