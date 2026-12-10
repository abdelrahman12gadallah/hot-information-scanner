import json
import re
from pathlib import Path
from unicodedata import category, normalize

ORGANIZATION_TYPES = ("Government", "Ngo", "Institutional Donor", "Private")
ARABIC_NAME_LETTERS = str.maketrans("أإآٱى", "ااااي", "ـ")
NAME_WORDS = re.compile(r"[^\W_]+")


def organization_name_key(name):
    text = normalize("NFKC", name).casefold().translate(ARABIC_NAME_LETTERS)
    text = "".join(char for char in text if category(char) not in {"Cf", "Mn"})
    return " ".join(NAME_WORDS.findall(text.replace("&", " and ")))


def load_organization_types():
    path = Path(__file__).with_suffix(".json")
    groups = json.loads(path.read_text(encoding="utf-8"))
    index = {}
    for organization_type, organizations in groups.items():
        if organization_type not in ORGANIZATION_TYPES:
            raise ValueError(f"Invalid organization type in reference: {organization_type}")
        for organization in organizations:
            for name in (organization["name"], *organization.get("aliases", ())):
                key = organization_name_key(name)
                if not key or index.setdefault(key, organization_type) != organization_type:
                    raise ValueError(f"Invalid or conflicting organization name in reference: {name!r}")
    return index


ORGANIZATION_TYPES_BY_NAME = load_organization_types()


def reference_organization_type(arabic_name, english_name):
    """Prefer the issuer name extracted in Arabic when both names match."""
    return (
        ORGANIZATION_TYPES_BY_NAME.get(organization_name_key(arabic_name))
        or ORGANIZATION_TYPES_BY_NAME.get(organization_name_key(english_name), "")
    )
