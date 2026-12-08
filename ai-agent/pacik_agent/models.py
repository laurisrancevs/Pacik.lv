"""Data shapes passed between sources, the pipeline and the store."""
from dataclasses import dataclass, field
from datetime import date


@dataclass
class ListingRecord:
    """One observation of a listing (or a lead) as delivered by a source.

    Sources fill what they know; everything else stays None. `contact_*` fields may
    only be filled when the source is allowed to pass contact data on
    (`contact_allowed=True`), and photos only when `photo_allowed=True`.
    """

    source: str
    source_id: str
    property_type: str
    address: str = ""
    city: str = ""
    price: float | None = None
    area: float | None = None
    rooms: int | None = None
    floor: int | None = None
    land_area: float | None = None
    land_type: str | None = None
    condition: str | None = None
    title: str = ""
    description: str = ""
    url: str | None = None
    photo_url: str | None = None
    photo_allowed: bool = False
    seller_type_declared: str | None = None  # "owner" | "agent" | None, as the source states it
    published_at: date | None = None  # date the source says the listing went up
    published_ts: str | None = None  # the same with time (ISO, UTC), when the source gives it
    observed_at: date | None = None  # date of this observation (defaults to today)
    contact_name: str | None = None
    contact_phone: str | None = None
    contact_email: str | None = None
    contact_allowed: bool = False
    declared_intent: str | None = None  # "sell_soon" | "sell_3_6m" | "just_curious" (owner's own words)
    is_demo: bool = False
    extra: dict = field(default_factory=dict)


INTENT_LABELS = {
    "sell_soon": "Vēlos pārdot tuvākajā laikā",
    "sell_3_6m": "Apsveru pārdošanu tuvāko 3–6 mēnešu laikā",
    "just_curious": "Tikai interesējos",
}
INTENT_BY_LABEL = {label: key for key, label in INTENT_LABELS.items()}

CONTACT_OUTCOMES = {
    "called": "Zvanīju (rezultāts vēl nav atzīmēts)",
    "no_answer": "Neatbildēja",
    "callback": "Lūdza piezvanīt vēlāk",
    "interested": "Ieinteresēts sadarbībā",
    "meeting": "Vienojāmies par tikšanos",
    "not_interested": "Nav ieinteresēts",
    "has_agent": "Jau sadarbojas ar aģentu",
    "signed": "Līgums noslēgts",
    "ignored": "Ignorēts (nezvanīt)",
}
