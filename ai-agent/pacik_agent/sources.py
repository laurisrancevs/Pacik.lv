"""Data-source connectors.

Each source declares its legal status. Only sources with `enabled=True` can run;
the others are listed in the dashboard with the reason, so it is visible what is
missing and why. Adding a source = one class with `fetch()` returning ListingRecords.

Rules (owner + CLAUDE.md): no CAPTCHA/login/rate-limit bypassing, no scraping
against a site's terms, contact data only
when the source allows passing it on.
"""
import csv
import io
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from .models import INTENT_BY_LABEL, ListingRecord
from .normalize import normalize_type, parse_bool, parse_date, parse_int, parse_number


@dataclass(frozen=True)
class SourceInfo:
    key: str
    name: str
    enabled: bool
    full_snapshot: bool  # True: missing listings are marked "removed"
    legal_basis: str
    status_note: str


class Source:
    info: SourceInfo

    def fetch(self):  # -> iterable[ListingRecord]
        raise NotImplementedError


# ---------------------------------------------------------------- CSV export

CSV_COLUMNS = [
    "source", "source_id", "property_type", "address", "city", "price", "area", "rooms", "floor",
    "land_area", "land_type", "condition", "title", "description", "url", "photo_url", "photo_allowed",
    "seller_type", "published_at", "observed_at", "contact_name", "contact_phone", "contact_email",
    "contact_allowed", "authorized_source", "is_demo",
]


class CsvExportSource(Source):
    """Authorised exports or partner feeds in a fixed CSV layout (see CSV_COLUMNS).

    Rows without `authorized_source=true` are rejected: whoever prepares the file
    confirms the data may be used (own CRM export, a partner feed, a licensed dataset).
    """

    info = SourceInfo(
        key="csv_export", name="Atļauts CSV eksports / partneru datu plūsma", enabled=True, full_snapshot=False,
        legal_basis="Datu sniedzējs apliecina tiesības (authorized_source=true katrā rindā).",
        status_note="Darbojas: augšupielāde vadības panelī vai CLI.")

    def __init__(self, text: str, default_source: str = "csv_export"):
        self.text = text
        self.default_source = default_source
        self.rejected: list[dict] = []

    def fetch(self):
        reader = csv.DictReader(io.StringIO(self.text.lstrip("﻿")))
        missing = {"source_id", "property_type", "authorized_source"} - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"CSV trūkst kolonnu: {', '.join(sorted(missing))}")
        for line, row in enumerate(reader, start=2):
            if not parse_bool(row.get("authorized_source")):
                self.rejected.append({"line": line, "reason": "authorized_source nav true"})
                continue
            seller = (row.get("seller_type") or "").strip().casefold()
            yield ListingRecord(
                source=(row.get("source") or self.default_source).strip(),
                source_id=(row.get("source_id") or "").strip(),
                property_type=normalize_type(row.get("property_type")) or (row.get("property_type") or ""),
                address=(row.get("address") or "").strip(),
                city=(row.get("city") or "").strip(),
                price=parse_number(row.get("price")),
                area=parse_number(row.get("area")),
                rooms=parse_int(row.get("rooms")),
                floor=parse_int(row.get("floor")),
                land_area=parse_number(row.get("land_area")),
                land_type=(row.get("land_type") or None),
                condition=(row.get("condition") or None),
                title=row.get("title") or "",
                description=row.get("description") or "",
                url=row.get("url") or None,
                photo_url=row.get("photo_url") or None,
                photo_allowed=parse_bool(row.get("photo_allowed")),
                seller_type_declared=seller if seller in {"owner", "agent"} else None,
                published_at=parse_date(row.get("published_at")),
                observed_at=parse_date(row.get("observed_at")),
                contact_name=row.get("contact_name") or None,
                contact_phone=row.get("contact_phone") or None,
                contact_email=row.get("contact_email") or None,
                contact_allowed=parse_bool(row.get("contact_allowed")),
                is_demo=parse_bool(row.get("is_demo")),
            )


# ---------------------------------------------------- PACIK.LV submissions

_TYPE_FROM_SITE = {"Dzīvoklis": "apartment", "Privātmāja": "house", "Zeme": "land"}


class PacikSubmissionsSource(Source):
    """Owners who valued their property on pacik.lv and gave contacts + consent.

    Reads Firestore (`pacik-eu`): `submissions` and the sale answers in `leadEvents`.
    Only submissions with privacy consent are taken. Contact data is the owner's own,
    given for being contacted about the valuation (privacy policy /privatums).
    """

    info = SourceInfo(
        key="pacik_submissions", name="PACIK.LV vērtējumu pieteikumi", enabled=True, full_snapshot=False,
        legal_basis="Īpašnieka paša iesniegti dati ar piekrišanu (pacik.lv/privatums).",
        status_note="Darbojas, ja servisam ir lasīšanas tiesības Firestore datubāzē pacik-eu.")

    def __init__(self, db=None, days: int = 365):
        self.db = db
        self.days = days

    def _client(self):
        if self.db is None:
            import os
            from google.cloud import firestore
            self.db = firestore.Client(project=os.environ.get("GOOGLE_CLOUD_PROJECT", "pacik-lv"),
                                       database=os.environ.get("FIRESTORE_DATABASE", "pacik-eu"))
        return self.db

    def change_marker(self) -> str:
        """Newest createdAt in submissions and leadEvents: 2 document reads instead of a full scan."""
        db = self._client()
        from google.cloud.firestore import Query
        parts = []
        for name in ("submissions", "leadEvents"):
            docs = list(db.collection(name).order_by("createdAt", direction=Query.DESCENDING).limit(1).stream())
            parts.append(f"{docs[0].id}@{_ts((docs[0].to_dict() or {}).get('createdAt')).isoformat()}" if docs else "-")
        return "|".join(parts)

    def fetch(self):
        db = self._client()
        since = datetime.now(timezone.utc) - timedelta(days=self.days)
        intents: dict[str, tuple] = {}
        for doc in db.collection("leadEvents").stream():
            event = doc.to_dict() or {}
            if event.get("type") == "sale_intent" and event.get("sellingTime") in INTENT_BY_LABEL:
                key, at = event.get("submissionId"), event.get("createdAt") or since
                if key and (key not in intents or _ts(at) >= _ts(intents[key][1])):
                    intents[key] = (INTENT_BY_LABEL[event["sellingTime"]], at)
        for doc in db.collection("submissions").stream():
            sub = doc.to_dict() or {}
            created = sub.get("createdAt")
            if created is not None and _ts(created) < since:
                continue
            if not sub.get("privacyConsent") or sub.get("kind") == "consultation":
                continue
            kind = _TYPE_FROM_SITE.get(sub.get("propertyType") or "Dzīvoklis")
            if not kind:
                continue
            area = parse_number(sub.get("area"))
            yield ListingRecord(
                source="pacik_submissions", source_id=doc.id, property_type=kind,
                address=sub.get("address") or "", city=sub.get("city") or "",
                area=area if kind != "land" else None,
                land_area=parse_number(sub.get("landArea")) or (area if kind == "land" else None),
                land_type=sub.get("landType"), condition=sub.get("condition"),
                title="PACIK.LV vērtējuma pieprasījums",
                seller_type_declared="owner",
                published_at=_ts(created).date() if created is not None else None,
                observed_at=date.today(),
                contact_name=sub.get("name"), contact_phone=sub.get("phone"), contact_email=sub.get("email"),
                contact_allowed=True,
                declared_intent=intents.get(doc.id, (None,))[0],
            )


def _ts(value) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, tz=timezone.utc)
    parsed = parse_date(value)
    return datetime(parsed.year, parsed.month, parsed.day, tzinfo=timezone.utc) if parsed else \
        datetime(1970, 1, 1, tzinfo=timezone.utc)


# ------------------------------------------------- not connected (reasons)

PLANNED_SOURCES = [
    SourceInfo("facebook", "Facebook Marketplace un grupas", False, False,
               "Meta noteikumi aizliedz automātisku datu vākšanu; Marketplace nav publiska API.",
               "Nav pieslēgts. Iespējams tikai ar paša aģenta manuāli saglabātiem ierakstiem."),
    SourceInfo("city24", "City24 / cenubanka.lv", False, True,
               "Noteikumi aizliedz skrāpēšanu; komerciālai lietošanai vajadzīgs rakstisks līgums.",
               "Nav pieslēgts. Vajag līgumu ar SIA City24."),
    SourceInfo("pipedrive", "Pipedrive klientu bāze", False, False,
               "Savi CRM dati.",
               "Plānots 2. posmā (lasīšana, dublikātu pārbaude) — esošā sinhronizācija jau sūta PACIK.LV leadus."),
    SourceInfo("manual", "Manuāli pievienoti īpašumi", False, False,
               "Aģenta paša ievadīti dati.",
               "Plānots: forma vadības panelī. Šobrīd — caur CSV."),
]


def all_sources_info() -> list[SourceInfo]:
    from .sscom import SsComRssSource
    return [SsComRssSource.info, CsvExportSource.info, PacikSubmissionsSource.info, *PLANNED_SOURCES]
