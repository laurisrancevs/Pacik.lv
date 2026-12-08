"""Listing history (tirgusdati.lv) and building card (kadastrakarte.lv), read from the owner's PC.

Owner's decision (2026-12-08): read both sites "the same way as ss.com" — from his own
computer, slowly, only for adverts the agent already analyses — instead of asking
Tirgus Dati for written permission. Both sites' terms forbid automated collection
without permission; the owner was told and accepted the risk. Limits kept here:
- only the public HTML pages a visitor opens (tirgusdati /vesture, kadastrakarte
  /ipasums); never /api/ or /data/ (robots.txt Disallow), never anything behind a login;
- one page per advert (history re-read weekly while it is listed, building card every
  90 days), at most a few per minute, from the PC (tools/sscom_uploader.py);
- only facts about the advert and the building are kept, never the raw page;
  utility-debt information on kadastrakarte is about the seller's finances and is
  dropped on parse (data-source spec: no conclusions about the seller's finances);
- the data stays inside this agent (separate category, source + time), never resold
  and never used in the B2B product.
Asking prices stay asking prices: history from tirgusdati.lv is an advert's price
path, not a deal price.
"""
import html as htmllib
import json
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

TIRGUSDATI, KADASTRAKARTE = "tirgusdati", "kadastrakarte"
SOURCE_LABEL = {TIRGUSDATI: "Tirgus Dati (tirgusdati.lv)", KADASTRAKARTE: "Kadastra Karte (kadastrakarte.lv)"}
MAX_SEGMENT = 5
HISTORY_REFRESH_DAYS = 7
CARD_REFRESH_DAYS = 90
CARD_PARSER = 2  # building cards parsed by an older parser are read again
PAUSE_S = 20  # the PC waits this long between pages of these two sites
SSCOM_URL = re.compile(r"^https://www\.ss\.com/msg/lv/real-estate/[a-z0-9_\-/]+\.html$")
TD_URL = re.compile(r"^https://tirgusdati\.lv/vesture\?q=https%3A%2F%2Fwww\.ss\.com%2Fmsg%2Flv%2Freal-estate%2F"
                    r"[a-zA-Z0-9_\-%]+\.html$")
KK_URL = re.compile(r"^https://kadastrakarte\.lv/ipasums/[a-z0-9\-]+/[a-z0-9\-]+/\d{11,14}$")
DEBT = re.compile(r"parād|debt|долг|задолж", re.I)


def tirgusdati_url(ss_url: str) -> str | None:
    url = f"https://tirgusdati.lv/vesture?q={quote(ss_url, safe='')}" if SSCOM_URL.match(ss_url or "") else None
    return url if url and TD_URL.match(url) else None


def slug(text: str | None) -> str:
    text = unicodedata.normalize("NFKD", (text or "").lower())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-") or "x"


def kadastrakarte_url(city: str | None, address: str | None, building_nr: str | None) -> str | None:
    if not building_nr or not re.fullmatch(r"\d{11,14}", str(building_nr)):
        return None
    street = (address or "").split(",")[0]
    url = f"https://kadastrakarte.lv/ipasums/{slug(city)}/{slug(street)}/{building_nr}"
    return url if KK_URL.match(url) else None


# ------------------------------------------------------------------ parsing

def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def _day(value: str) -> str | None:
    match = re.search(r"(\d{2})\.(\d{2})\.(\d{4})(?:\s+(\d{2}):(\d{2}))?", value or "")
    if not match:
        return None
    d, m, y, hh, mm = match.groups()
    return f"{y}-{m}-{d}" + (f"T{hh}:{mm}" if hh else "")


def _eur(value: str) -> float | None:
    digits = re.sub(r"[^\d]", "", (value or "").split("EUR")[0].split("€")[0])
    return float(digits) if digits else None


def parse_tirgusdati(page: str) -> dict:
    """History page of one ss.com advert: first seen, state, price path."""
    if "Par šo sludinājumu vēl nav vēstures datu" in page or 'class="history"' not in page:
        return {"status": "no_history"}
    rows = []
    table = page[page.find('class="history"'):]
    table = table[:table.find("</table>")]
    for tr in re.findall(r"<tr>(.*?)</tr>", table, flags=re.S):
        cells = [_text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, flags=re.S)]
        if len(cells) >= 2 and _day(cells[0]):
            rows.append({"at": _day(cells[0]), "price": _eur(cells[1]), "note": cells[3] if len(cells) > 3 else ""})
    rows.sort(key=lambda r: r["at"])
    status_block = re.search(r'<ul class="spec-status">(.*?)</ul>', page, flags=re.S)
    items = [_text(li) for li in re.findall(r"<li>(.*?)</li>", status_block.group(1), flags=re.S)] \
        if status_block else []
    first = next((_day(i) for i in items if i.startswith("Pirmoreiz fiksēts")), None)
    checked = next((i for i in items if "pārbaudīts" in i), "")
    prices = [r["price"] for r in rows if r["price"]]
    first = first or (rows[0]["at"][:10] if rows else None)
    if not first and not prices:
        return {"status": "no_history"}
    return {
        "status": "ok",
        "first_seen": first,
        "active": checked.startswith("Aktīvs") if checked else None,
        "checked_at": _day(checked),
        "initial_price": prices[0] if prices else None,
        "current_price": prices[-1] if prices else None,
        "peak_price": max(prices) if prices else None,
        "price_reductions": sum(1 for a, b in zip(prices, prices[1:]) if b < a),
        "price_increases": sum(1 for a, b in zip(prices, prices[1:]) if b > a),
        "rows": [r for r in rows if r["note"] != "bez izmaiņām" or r is rows[-1]][-12:],
    }


def parse_kadastrakarte(page: str, building_nr: str) -> dict:
    """Server-rendered building card: facts list and the risk sentence (debts dropped)."""
    designation = re.search(r"kadastra apzīmējums ([\d ]{11,20})", page)
    if not designation or re.sub(r"\D", "", designation.group(1)) != str(building_nr):
        return {"status": "no_match"}  # another building: never attach its data
    facts = {}
    dl = re.search(r'<dl class="sc-facts">(.*?)</dl>', page, flags=re.S)
    for dt, dd in re.findall(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", dl.group(1) if dl else "", flags=re.S):
        facts[_text(dt)] = _text(dd)

    def year(key):
        match = re.search(r"(1[6-9]\d\d|20\d\d)", facts.get(key, ""))
        return int(match.group(1)) if match else None

    def section(title):
        match = re.search(rf"<h2>{title}</h2>\s*<p[^>]*>(.*?)</p>", page, flags=re.S)
        return _text(match.group(1)) if match else ""

    risk_text = section("Riski")
    risks_none = risk_text.startswith("Nav zināmu risku")
    chips = re.search(r"<h2>Riski</h2>\s*<ul[^>]*>(.*?)</ul>", page, flags=re.S)
    if chips:  # one <li> per risk
        parts = [_text(li) for li in re.findall(r"<li[^>]*>(.*?)</li>", chips.group(1), flags=re.S)]
    else:  # one sentence
        parts = [] if risks_none else re.split(r"[;.\n]|(?<=\w),\s(?=[A-ZĀČĒĢĪĶĻŅŠŪŽ])", risk_text)
    risks = [part.strip(" .") for part in parts if part.strip(" .") and not DEBT.search(part)]
    area = re.search(r"([\d\s]+(?:,\d+)?)\s*m²", facts.get("Platība", ""))
    return {
        "status": "ok",
        "parser": CARD_PARSER,
        "kind": facts.get("Veids"),
        "year_built": year("Būvēts"),
        "year_renovated": year("Renovēta"),
        "floors": int(facts["Stāvi"]) if facts.get("Stāvi", "").isdigit() else None,
        "area": float(area.group(1).replace(" ", "").replace(",", ".")) if area else None,
        "cadastral_value": _eur(facts.get("Kadastrālā vērtība", "")),
        "risks_none": risks_none,  # "no known flood / 65+ dB noise / pollution / degraded-building risk"
        "risks": risks[:5],
    }


# ------------------------------------------------------------------ work queue and storage

def _row(store, tenant, listing_id, source):
    return store.one("SELECT * FROM external_pages WHERE tenant_id=? AND listing_id=? AND source=?",
                     (tenant, listing_id, source))


def _building_nr(prop) -> str | None:
    if not prop or not prop.get("cadastre_json"):
        return None
    p = json.loads(prop["cadastre_json"])
    return (p.get("building") or {}).get("nr") if p.get("status") == "ok" else None


def work(svc, limit: int = 3, today: date | None = None) -> list[dict]:
    """Pages for the PC: history of analysed adverts (tiers 1-5, not agencies), then building cards."""
    today = today or date.today()
    store, tenant = svc.store, svc.tenant
    stale_history = (today - timedelta(days=HISTORY_REFRESH_DAYS)).isoformat()
    stale_card = (today - timedelta(days=CARD_REFRESH_DAYS)).isoformat()
    parsed = f'%"parser": {CARD_PARSER}%'  # a card read by an older parser counts as never read
    rows = store.query(
        "SELECT l.id, l.url, p.id AS pid, p.city, p.address, p.cadastre_json, td.fetched_at AS td_at, "
        "CASE WHEN kk.status!='ok' OR kk.data_json LIKE ? THEN kk.fetched_at END AS kk_at FROM listings l "
        "LEFT JOIN listing_pages lp ON lp.listing_id=l.id JOIN properties p ON p.id=l.property_id "
        "LEFT JOIN external_pages td ON td.tenant_id=l.tenant_id AND td.listing_id=l.id AND td.source=? "
        "LEFT JOIN external_pages kk ON kk.tenant_id=l.tenant_id AND kk.listing_id=l.id AND kk.source=? "
        "WHERE l.tenant_id=? AND l.source='ss_com' AND l.status='active' "
        "AND COALESCE(lp.page_status,'ok')='ok' AND COALESCE(lp.do_not_contact,0)=0 "
        "AND COALESCE(l.segment,6)<=? AND COALESCE(l.seller_type,'unknown')!='agent' "
        "AND ((td.fetched_at IS NULL OR td.fetched_at<?) OR (p.cadastre_at IS NOT NULL AND "
        "(kk.fetched_at IS NULL OR kk.fetched_at<? OR (kk.status='ok' AND kk.data_json NOT LIKE ?)))) "
        "ORDER BY CASE WHEN td.fetched_at IS NULL THEN 0 ELSE 1 END, COALESCE(l.segment,6), l.detected_at DESC",
        (parsed, TIRGUSDATI, KADASTRAKARTE, tenant, MAX_SEGMENT, stale_history, stale_card, parsed))
    history, cards, seen = [], [], set()
    for r in rows:
        if len(history) < limit and (r["td_at"] is None or r["td_at"] < stale_history):
            url = tirgusdati_url(r["url"])
            if url:
                history.append({"listing_id": r["id"], "source": TIRGUSDATI, "url": url})
        nr = _building_nr(r)
        if len(cards) < limit and nr and nr not in seen and (r["kk_at"] is None or r["kk_at"] < stale_card):
            url = kadastrakarte_url(r["city"], r["address"], nr)
            if url:
                seen.add(nr)
                cards.append({"listing_id": r["id"], "source": KADASTRAKARTE, "url": url})
        if len(history) >= limit and len(cards) >= limit:
            break
    mixed = [item for pair in zip(history, cards) for item in pair]  # one site, then the other
    longer = history if len(history) > len(cards) else cards
    return (mixed + longer[len(mixed) // 2:])[:limit]


def expected_url(svc, listing_id: int, source: str) -> str | None:
    listing = svc.store.one("SELECT * FROM listings WHERE id=? AND tenant_id=?", (listing_id, svc.tenant))
    if not listing:
        raise KeyError(listing_id)
    if source == TIRGUSDATI:
        return tirgusdati_url(listing["url"])
    prop = svc.store.one("SELECT * FROM properties WHERE id=?", (listing["property_id"],))
    return kadastrakarte_url(prop["city"], prop["address"], _building_nr(prop))


def ingest(svc, listing_id: int, source: str, url: str, page: str) -> dict:
    """Parse a page the PC read; keep only the parsed facts, then re-score the lead."""
    if source not in SOURCE_LABEL:
        raise ValueError("unknown source")
    if url != expected_url(svc, listing_id, source):
        raise ValueError("page does not belong to this advert")
    if source == TIRGUSDATI:
        data = parse_tirgusdati(page)
    else:
        data = parse_kadastrakarte(page, url.rsplit("/", 1)[1])
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with svc.store.tx() as conn:
        conn.execute(
            "INSERT INTO external_pages (tenant_id, listing_id, source, url, fetched_at, status, data_json) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(tenant_id, listing_id, source) DO UPDATE SET url=excluded.url, "
            "fetched_at=excluded.fetched_at, status=excluded.status, data_json=excluded.data_json",
            (svc.tenant, listing_id, source, url, now, data["status"], json.dumps(data, ensure_ascii=False)))
    if data["status"] == "ok":
        svc.rescore([listing_id], value=False)
    return {"status": data["status"]}


def for_listing(store, listing_ids: list[int]) -> dict:
    """Latest parsed facts per source for a listing chain ({} when none)."""
    if not listing_ids:
        return {}
    marks = ",".join("?" * len(listing_ids))
    out = {}
    for r in store.query(f"SELECT * FROM external_pages WHERE listing_id IN ({marks}) AND status='ok' "
                         "ORDER BY fetched_at", list(listing_ids)):
        out[r["source"]] = json.loads(r["data_json"]) | {"fetched_at": r["fetched_at"], "url": r["url"],
                                                         "source_label": SOURCE_LABEL[r["source"]]}
    return out
