"""Parsing and normalisation helpers shared by importers and deduplication."""
import re
import unicodedata
from datetime import date, datetime, timezone

PROPERTY_TYPES = {"apartment", "house", "land"}

_TYPE_ALIASES = {
    "apartment": "apartment", "dzivoklis": "apartment", "dzīvoklis": "apartment", "flat": "apartment",
    "house": "house", "maja": "house", "māja": "house", "privatmaja": "house", "privātmāja": "house",
    "land": "land", "zeme": "land", "zemes gabals": "land", "plot": "land",
}

# Words that carry no identity in a Latvian address.
_ADDRESS_NOISE = {
    "iela", "iel", "gatve", "bulvaris", "bulv", "prospekts", "pr", "laukums",
    "dz", "dzivoklis", "lv", "nov", "novads", "pag", "pagasts", "k", "korpuss",
}


def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def normalize_type(value) -> str | None:
    if value is None:
        return None
    return _TYPE_ALIASES.get(str(value).strip().casefold())


def parse_number(value) -> float | None:
    """Parse '125 000', '125,5', '€ 99 900' etc. Returns None for empty/invalid."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if value == value else None
    text = re.sub(r"[^\d,.\-]", "", str(value).replace(" ", " ").replace(" ", ""))
    if not text:
        return None
    if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", text):
        text = text.replace(",", "")  # "225,000" / "1,433.50": thousands separators
    elif "," in text and "." not in text:
        text = text.replace(",", ".")
    else:
        text = text.replace(",", "")
    try:
        return float(text)
    except ValueError:
        return None


def parse_int(value) -> int | None:
    number = parse_number(value)
    return int(number) if number is not None else None


def parse_bool(value) -> bool:
    return str(value or "").strip().casefold() in {"1", "true", "yes", "jā", "ja", "y"}


def parse_date(value) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text[:19], fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def normalize_phone(value) -> str | None:
    """Latvian numbers to +371XXXXXXXX; other numbers keep their digits with '+'."""
    if not value:
        return None
    digits = re.sub(r"\D", "", str(value))
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 8 and digits[0] in "26":
        digits = "371" + digits
    if len(digits) < 8:
        return None
    return "+" + digits


def normalize_address(value) -> str:
    """Key for comparing addresses across sources: no accents, no case, no noise words.

    'Brīvības iela 100 - 5, Rīga, LV-1001' -> 'brivibas 100 5 riga'
    Postal codes are removed because portals often omit them.
    """
    if not value:
        return ""
    text = strip_accents(str(value)).casefold()
    text = re.sub(r"lv-?\d{4}", " ", text)
    text = re.sub(r"[^\w]+", " ", text)
    words = [w for w in text.split() if w not in _ADDRESS_NOISE]
    return " ".join(words)


def street_and_number(address_norm: str) -> str:
    """The part of a normalised address up to and including the first house number."""
    words = address_norm.split()
    for index, word in enumerate(words):
        if any(ch.isdigit() for ch in word):
            return " ".join(words[: index + 1])
    return address_norm
