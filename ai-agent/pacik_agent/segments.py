"""Owner's priority segments for the 24/7 ss.com monitor (spec of 2026-12-08).

Tier 1  flats in central Riga: Centrs (incl. Klusais centrs), Vecrīga, Grīziņkalns,
        Skanste, Avotu apkaime, Brasa.
Tier 2  private houses in Riga (all districts; Mežaparks, Teika, … named by the owner).
Tier 3  private houses in Pierīga (all of ss.com's "Rīgas rajons").
Tier 4  Jūrmala (flats and houses), terraced / semi-detached houses, new builds.
Tier 5  the rest of Riga (flats outside the centre, land): announced instantly too
        (owner, 2026-12-08), but without AI analysis to keep the cost capped.
Tier 6  everything else: still monitored and scored, just not announced instantly.

ss.com has no own districts for Skanste, Avotu and Brasa (they sit under Centrs,
Čiekurkalns, Teika …), so those are also matched by name in the advert's text.
The segment is a sorting and alerting priority, not part of the Lead Score.
"""
import re

from .normalize import strip_accents

CENTRE_DISTRICTS = {"centre", "vecriga", "grizinkalns"}
CENTRE_WORDS = ("skanste", "avotu", "brasa", "klusais centrs", "klusaja centra", "kluso centru")
LABELS = {1: "Rīgas centrs — dzīvoklis", 2: "Māja Rīgā", 3: "Māja Pierīgā", 4: "Jūrmala / rindu māja / jaunbūve",
          5: "Rīga", 6: "Cits"}
VERSION = "2026-12-08.2"  # bump when the tiers change: stored segments are recomputed on start-up
ALERT_MAX_SEGMENT = 5     # tiers announced instantly in Telegram
DISTRICT_LV = {
    "centre": "Centrs", "vecriga": "Vecrīga", "grizinkalns": "Grīziņkalns", "mezhapark": "Mežaparks",
    "teika": "Teika", "agenskalns": "Āgenskalns", "imanta": "Imanta", "zolitude": "Zolitūde",
    "ziepniekkalns": "Ziepniekkalns", "bergi": "Berģi", "yugla": "Jugla", "darzciems": "Dārzciems",
    "bukulti": "Bukulti", "dreilini": "Dreiliņi", "katlakalns": "Katlakalns", "chiekurkalns": "Čiekurkalns",
    "marupes-pag": "Mārupe", "babites-pag": "Babīte", "adazu-nov": "Ādaži", "garkalnes-nov": "Garkalne",
    "carnikavas-nov": "Carnikava", "kekavas-pag": "Ķekava", "balozi": "Baloži", "salaspils": "Salaspils",
    "salaspils-l-t": "Salaspils", "stopinu-nov": "Stopiņi", "ropazu-nov": "Ropaži", "olaine": "Olaine",
}
_TERRACED = re.compile(r"\b(rindu\s*m[aā]j|dv[iī]ņu\s*m[aā]j|taunhaus|таунхаус|рядн|дуплекс|duplex)", re.I)
_NEW_BUILD = re.compile(r"\b(jaunb[uū]v|jaunais projekts|jaun[aā] projekt|новостро|новый проект)", re.I)


def classify(property_type: str, source_id: str, text: str = "", series: str | None = None) -> tuple[int, str]:
    """(tier 1–5, short Latvian label) from the ss.com path and the advert text."""
    parts = (source_id or "").split("/")  # [real-estate/]flats/riga/centre/abcde
    if parts and parts[0] == "real-estate":
        parts = parts[1:]
    region = parts[1] if len(parts) > 1 else ""
    district = parts[2] if len(parts) > 3 else ""
    norm = strip_accents(text or "").casefold()
    if property_type == "apartment" and region == "riga" and (
            district in CENTRE_DISTRICTS or any(w in norm for w in CENTRE_WORDS)):
        return 1, f"Rīgas centrs — {DISTRICT_LV.get(district, 'dzīvoklis')}"
    if property_type == "house" and region == "riga":
        return 2, f"Māja Rīgā — {DISTRICT_LV.get(district, district.replace('-', ' ').title() or 'Rīga')}"
    if property_type == "house" and region == "riga-region":
        return 3, f"Māja Pierīgā — {DISTRICT_LV.get(district, district.replace('-', ' ').title() or 'Pierīga')}"
    if region == "jurmala" and property_type in ("apartment", "house"):
        return 4, "Jūrmala — " + ("dzīvoklis" if property_type == "apartment" else "māja")
    if property_type in ("apartment", "house") and (_TERRACED.search(text or "") or _NEW_BUILD.search(text or "")
                                                    or (series or "").lower().startswith("jaun")):
        return 4, "Rindu māja / jaunbūve" if _TERRACED.search(text or "") else "Jaunbūve"
    if region == "riga":
        kind = {"apartment": "dzīvoklis", "house": "māja", "land": "zeme"}.get(property_type, "īpašums")
        return 5, f"Rīga — {DISTRICT_LV.get(district, district.replace('-', ' ').title() or 'Rīga')} ({kind})"
    return 6, LABELS[6]


def assign(store, tenant: str, listing_ids=None) -> int:
    """Store tier and label on listings (all unassigned ones when listing_ids is None)."""
    sql = ("SELECT l.id, l.source_id, l.title, l.description, p.property_type FROM listings l "
           "JOIN properties p ON p.id=l.property_id WHERE l.tenant_id=?")
    params: list = [tenant]
    if listing_ids is None:
        sql += " AND l.segment IS NULL"
    else:
        ids = list(listing_ids)
        if not ids:
            return 0
        sql += f" AND l.id IN ({','.join('?' * len(ids))})"
        params += ids
    rows = store.query(sql, params)
    updates = []
    for r in rows:
        page = store.one("SELECT description, options_json FROM listing_pages WHERE listing_id=?", (r["id"],))
        text = " ".join(filter(None, [r["title"], r["description"], (page or {}).get("description"),
                                      (page or {}).get("options_json")]))
        tier, label = classify(r["property_type"], r["source_id"], text)
        updates.append((tier, label, r["id"]))
    with store.tx() as conn:
        conn.executemany("UPDATE listings SET segment=?, segment_label=? WHERE id=?", updates)
    return len(updates)
