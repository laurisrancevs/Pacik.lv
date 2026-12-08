"""SS.COM listings via the site's own public RSS feeds.

Legal basis (checked 2026-12-08, owner decision the same day):
- ss.com publishes RSS feeds per category; robots.txt does not disallow them or
  the listing pages.
- The rules (in force 11.07.2026) forbid obtaining *user data* (6.2.1, 5.16, 7.5).
  So this connector reads listing facts only: address, area, rooms, floor, price,
  date, the opening words of the text, the link and the link to the main photo
  (shown in the owner's Telegram card; the image itself is not stored). No phone
  numbers, no names. The agent opens the link and sees the phone on ss.com himself.
- Polite access: one request per feed, a pause between feeds, an honest
  User-Agent. FAST_FEEDS (the owner's priority segments) are read every 2 minutes,
  the rest every 10 (owner's 24/7 spec, 2026-12-08). Each feed holds the 20 newest
  listings; Riga flats can fill that in under an hour at midday, which is why the
  central districts have their own feeds. A feed whose oldest item is newer than the
  previous read is reported as a possible gap.

Limits: RSS only shows new or re-bumped listings, so price changes are seen only
when a listing reappears, and "removed" cannot be detected (not a full snapshot).
"""
import html
import logging
import os
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import parsedate_to_datetime

from .models import ListingRecord
from .normalize import parse_int, parse_number
from .sources import Source, SourceInfo

logger = logging.getLogger("pacik_agent.sscom")

BASE = "https://www.ss.com/lv/real-estate/"
USER_AGENT = "PACIK-AI-Agent/0.1 (+https://pacik.lv; RSS reader)"
FAST_FEEDS = [
    "flats/riga/centre/sell", "flats/riga/vecriga/sell", "flats/riga/grizinkalns/sell",
    "homes-summer-residences/riga/all/sell", "homes-summer-residences/riga-region/all/sell",
]
DEFAULT_FEEDS = FAST_FEEDS + [
    "flats/riga/all/sell", "flats/riga-region/all/sell", "flats/jurmala/all/sell",
    "homes-summer-residences/jurmala/all/sell",
    "plots-and-lands/riga/all/sell", "plots-and-lands/riga-region/all/sell",
]
TYPE_BY_SECTION = {"flats": "apartment", "homes-summer-residences": "house", "plots-and-lands": "land"}
CITY_BY_REGION = {"riga": "Rīga", "jurmala": "Jūrmala"}
PAUSE_S = 3.0


def _fields(description: str) -> dict[str, list[str]]:
    """'Iela: <b>Rotas 12<br>Lielupe</b><br/>' -> {'Iela': ['Rotas 12', 'Lielupe']}."""
    body = description.split("</a>", 1)[-1]
    out = {}
    for label, value in re.findall(r"([^<>:]*):\s*<b>(.*?)</b>\s*<br\s*/?>", body, flags=re.S):
        lines = [html.unescape(re.sub(r"<[^>]+>", "", part)).strip()
                 for part in re.split(r"<br\s*/?>", value)]
        out[label.strip()] = [line for line in lines if line]
    return out


def _street(fields: dict) -> str:
    lines = fields.get("Iela") or []
    street = lines[0] if lines else ""
    if street.endswith(".."):  # truncated by ss.com; the area block repeats it in full
        area_block = fields.get("Pagasts") or fields.get("Pilsēta") or []
        street = area_block[1] if len(area_block) > 1 else street.rstrip(".")
    tokens = street.split()
    if len(tokens) >= 3 and tokens[-1] == tokens[-2]:  # "Valdemāra 39 39"
        tokens = tokens[:-1]
    return " ".join(tokens)


def _locality(region: str, fields: dict) -> str:
    if region in CITY_BY_REGION:
        return CITY_BY_REGION[region]
    for label in ("Ciems", "Pilsēta", "Pagasts"):
        if fields.get(label):
            return fields[label][0]
    return ""


_LAND_HINTS = [  # (accent-free stem, land_type) — first match wins; no match = not valued
    ("mezs", "forest"), ("meza zeme", "forest"), ("mezsaimniec", "forest"),
    ("lauksaimniec", "agricultural"), ("lauku zeme", "agricultural"), ("ganib", "agricultural"),
    ("apbuv", "building"), ("buvniecib", "building"), ("privatmaj", "building"),
    ("dzivojam", "building"), ("buvgabal", "building"), ("buvprojekt", "building"),
]


def infer_land_type(text: str) -> str | None:
    from .normalize import strip_accents
    norm = strip_accents(text or "").casefold()
    return next((kind for stem, kind in _LAND_HINTS if stem in norm), None)


def parse_item(item: ET.Element, feed: str) -> ListingRecord | None:
    section, region = feed.split("/")[:2]
    kind = TYPE_BY_SECTION.get(section)
    link = (item.findtext("link") or "").strip()
    match = re.search(r"/msg/lv/(.+?)\.html", link)
    if not kind or not match:
        return None
    fields = _fields(item.findtext("description") or "")
    first = lambda label: (fields.get(label) or [None])[0]  # noqa: E731
    price = parse_number(first("Cena"))
    area = parse_number(first("m²"))
    floor_text = first("Stāvs") or ""
    title = re.sub(r"\s+", " ", item.findtext("title") or "").strip()
    try:
        stamp = parsedate_to_datetime(item.findtext("pubDate"))
        published = stamp.date()
        published_ts = stamp.astimezone(timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError):
        published, published_ts = None, None
    thumb = re.search(r'src="(https://i\.ss\.com/gallery/[0-9/]+/[a-z0-9_\-]+)\.t\.jpg"',
                      item.findtext("description") or "")
    street = _street(fields)
    city = _locality(region, fields)
    district = (fields.get("Pagasts") or fields.get("Pilsēta") or [""])[0] if region in CITY_BY_REGION else ""
    return ListingRecord(
        source="ss_com",
        source_id=match.group(1),
        property_type=kind,
        address=f"{street}, {city}" if street and city else (street or city),
        city=city,
        price=price,
        area=area if kind != "land" else None,
        land_area=area if kind == "land" else parse_number(first("Zem. pl.")),
        rooms=parse_int(first("Ist.")),
        floor=parse_int(floor_text.split("/")[0]) if floor_text else None,
        land_type=infer_land_type(title) if kind == "land" else None,
        condition=None,
        title=title[:200],
        description=title + (f" [{district}]" if district else "") + (
            f" Sērija: {first('Sērija')}." if first("Sērija") else ""),
        url=link,
        photo_url=f"{thumb.group(1)}.800.jpg" if thumb else None,
        photo_allowed=bool(thumb),
        published_at=published,
        published_ts=published_ts,
        extra={"feed": feed, "series": first("Sērija"), "district": district},
    )


class SsComRssSource(Source):
    info = SourceInfo(
        key="ss_com", name="SS.COM (RSS)", enabled=True, full_snapshot=False,
        legal_basis="Publiskas RSS plūsmas; robots.txt neaizliedz. Noteikumi aizliedz lietotāju datu iegūšanu "
                    "(6.2.1, 7.5) — tāpēc netiek ņemti tālruņi, vārdi un foto.",
        status_note="ss.com neatbild Google Cloud serveriem, tāpēc plūsmas ik pēc 2–10 minūtēm nolasa īpašnieka dators "
                    "(ai-agent/tools/sscom_uploader.py) un nosūta aģentam. Tālruni skaties pašā sludinājumā.")

    def __init__(self, feeds: list[str] | None = None, fetch=None, pause_s: float = PAUSE_S):
        env = os.environ.get("SSCOM_FEEDS", "")
        self.feeds = feeds or ([f.strip() for f in env.split(",") if f.strip()] or DEFAULT_FEEDS)
        self._fetch = fetch or self._http_get
        self.pause_s = pause_s
        self.rejected: list[dict] = []

    @staticmethod
    def _http_get(url: str) -> bytes:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=30) as resp:
            return resp.read(5_000_000)

    def fetch(self):
        for index, feed in enumerate(self.feeds):
            if index and self.pause_s:
                time.sleep(self.pause_s)
            try:
                root = ET.fromstring(self._fetch(f"{BASE}{feed}/rss/"))
            except Exception as err:  # one bad feed must not stop the others
                reason = f"{type(err).__name__}: {getattr(err, 'reason', err)}"[:200]
                logger.warning("ss.com feed %s failed: %s", feed, reason)
                self.rejected.append({"feed": feed, "reason": reason})
                continue
            for item in root.iter("item"):
                record = parse_item(item, feed)
                if record is not None:
                    yield record
