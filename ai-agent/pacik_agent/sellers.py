"""Owner or agency? Five-level seller classification for ss.com adverts (owner's spec of 2026-12-08).

Classes (stored in listings.seller_class, with every reason in listings.seller_reasons):
  OWNER_CONFIRMED  the seller writes as the owner (or asks brokers not to call) and ss.com shows no company
  OWNER_LIKELY     no company signs on the page and nothing in text/photos points to a broker
  AGENT_CONFIRMED  ss.com's own contact block shows a company (row "Uzņēmums:" or a company logo),
                   or a known agency is named together with broker wording, or a photo watermark names one
  AGENT_LIKELY     weaker signs: a company website / PDF catalogue next to the contacts, broker wording,
                   a known agency name alone, AI reads the text as an agent's
  UNKNOWN          the advert page has not been read yet and the RSS text says nothing

Evidence, strongest first:
1. ss.com contact block, read on the owner's PC before the block is removed. Only yes/no signals and the
   company's name leave the PC (`seller_signals`); phones, e-mails and people's names never do.
2. Known agencies (`KNOWN_AGENCIES`, extended automatically with every company name ss.com shows, and by hand
   via settings `agency_names`). A portal's name alone (City24, ss.com, kp.lv …) is not a broker sign.
3. Broker wording in the text (classify.AGENT_PHRASES), owner wording (classify.OWNER_PHRASES).
4. Gemini: seller.looks_like and agency watermarks/logos seen on the photos.
No logo is a positive sign, never proof of an owner.

AGENT_CONFIRMED adverts are excluded from lead lists and Telegram; AGENT_LIKELY go to a review list (/parbaude);
UNKNOWN are announced with a warning. The owner can correct any advert (manual class wins).
"""
import json
import re

from . import classify
from .normalize import strip_accents

CLASSES = ("OWNER_CONFIRMED", "OWNER_LIKELY", "AGENT_CONFIRMED", "AGENT_LIKELY", "UNKNOWN")
SELLER_TYPE = {"OWNER_CONFIRMED": "owner", "OWNER_LIKELY": "owner", "AGENT_CONFIRMED": "agent",
               "AGENT_LIKELY": "agent", "UNKNOWN": "unknown"}
CONFIDENCE = {"OWNER_CONFIRMED": 0.95, "OWNER_LIKELY": 0.7, "AGENT_CONFIRMED": 0.97, "AGENT_LIKELY": 0.7,
              "UNKNOWN": 0.0}
LABEL_LV = {"OWNER_CONFIRMED": "Īpašnieks (apstiprināts)", "OWNER_LIKELY": "Iespējams īpašnieks",
            "AGENT_CONFIRMED": "Mākleris / aģentūra (apstiprināts)", "AGENT_LIKELY": "Iespējams mākleris",
            "UNKNOWN": "Pārdevējs nav noteikts"}

# Latvian real estate agencies (owner's list + common ones). Extended at run time from ss.com company rows.
KNOWN_AGENCIES = [
    "manor&co", "manor & co", "manor and co", "latio", "arco real estate", "arco", "ober-haus", "ober haus",
    "kivi real estate", "kivi", "balsts", "vestabalt", "realat", "starlex", "rent in riga", "rentinriga",
    "baltic sotheby", "sotheby's", "colliers", "newsec", "re/max", "remax", "century 21", "domuss",
    "property in riga", "riga real estate", "inreal", "baltic real estate", "nekustamo ipasumu agentura",
    "home estate", "lvm real estate", "eiroprojekts", "properta", "domum",
]
# Advert portals: naming one is not a broker sign ("also on City24").
PORTALS = ["city24", "ss.com", "ss.lv", "kp.lv", "reklama.lv", "mm.lv", "zip.lv", "varianti.lv", "inch.lv",
           "aruodas", "kv.ee", "facebook"]
_SHORT_NAMES = {"arco", "kivi", "latio", "balsts", "domum"}  # only as whole words

# Text signs, checked by hand on 59 real adverts (2026-12-08). Words like "ekskluzīvs" (a quality word),
# "bez bankas starpniecības" (no bank) or a lone "SIA" were false alarms, so they no longer count alone.
RULES_VERSION = "2026-12-08.2"
BROKER_STRONG = [  # a broker or agency speaking
    "agentura", "nekustamo ipasumu kompanija", "komisijas maksa", "komisija", "musu birojs", "musu kompanija",
    "objekta nr", "objekta numurs", "brokeris", "nekustama ipasuma agents", "nekustamo ipasumu agents",
    "nekustamo ipasumu konsultants", "starpniecibas pakalpojum", "агентство", "наша компания", "агент по недвижимости",
    "комиссия",
]
DEVELOPER = [  # a developer selling a project: not a private owner
    "attistitajs", "attistitaja", "no attistitaja", "застройщик", "bezprocentu nomaksa", "bez procentu nomaksa",
    "pardosana uzsakta", "rezervacijas maksa",
]
BROKER_WEAK = [  # only together with another sign
    "piedavajam", "предлагаем", "real estate", "realty", "jaunais projekts", "rezerve", " sia ", "eksluzivi",
]
_PHASE = re.compile(r"\b\d+\.?\s*karta\b")  # "8. kārta" — a development phase


def _norm(text: str) -> str:
    return " " + re.sub(r"\s+", " ", strip_accents(text or "").casefold()) + " "


def agency_names(store, tenant: str) -> list[str]:
    from .telegram import get_setting
    learned = get_setting(store, tenant, "agency_names") or []
    return sorted({*KNOWN_AGENCIES, *[n.casefold() for n in learned]}, key=len, reverse=True)


def learn_agency(store, tenant: str, name: str | None):
    """Remember a company name ss.com showed in a contact block, to spot it in other adverts' text."""
    from .telegram import get_setting, set_setting
    clean = re.sub(r"\s+", " ", (name or "")).strip(" .,\"'").casefold()
    clean = re.sub(r"^(sia|as|ik)\s+|\s+(sia|as)$", "", clean).strip(" .,\"'")
    if len(clean) < 4 or clean in PORTALS:
        return
    learned = get_setting(store, tenant, "agency_names") or []
    if clean not in learned and clean not in KNOWN_AGENCIES:
        set_setting(store, tenant, "agency_names", (learned + [clean])[-500:])


def _named_agencies(norm: str, names: list[str]) -> list[str]:
    found = []
    for name in names:
        key = strip_accents(name)
        if key in _SHORT_NAMES or len(key) <= 5:
            if re.search(rf"(?<![a-z0-9]){re.escape(key)}(?![a-z0-9])", norm):
                found.append(name)
        elif key in norm:
            found.append(name)
    portal_only = [p for p in PORTALS if p in norm]
    return [n for n in found if n not in portal_only]


def decide(signals: dict | None, text: str, ai: dict | None, names: list[str], page_read: bool,
           no_agents: bool = False) -> tuple[str, list[str]]:
    """(class, reasons in Latvian). Pure function: easy to test and to audit."""
    reasons: list[str] = []
    signals = signals or {}
    norm = _norm(text)
    owner_hits = [h for h in classify.OWNER_PHRASES if strip_accents(h) in norm]
    remaining = norm
    for hit in owner_hits:
        remaining = remaining.replace(strip_accents(hit), " ")
    strong = [h for h in BROKER_STRONG if strip_accents(h) in remaining]
    developer = [h for h in DEVELOPER if strip_accents(h) in remaining] + (
        ["… kārta"] if _PHASE.search(remaining) else [])
    weak_words = [h for h in BROKER_WEAK if strip_accents(h) in remaining]
    broker_hits = strong + (weak_words if (strong or developer or len(weak_words) >= 2) else [])
    agencies = _named_agencies(norm, names)
    ai_seller = ((ai or {}).get("seller") or {}).get("looks_like")
    watermark = ((ai or {}).get("agency_watermark") or "").strip()

    # 1. ss.com's own company block
    if signals.get("company"):
        reasons.append(f"ss.com kontaktos norādīts uzņēmums: {signals.get('company_name') or 'nosaukums nav'}")
    if signals.get("company_logo"):
        reasons.append("ss.com kontaktos uzņēmuma logotips")
    if signals.get("company") or signals.get("company_logo"):
        return "AGENT_CONFIRMED", reasons
    if watermark:
        return "AGENT_CONFIRMED", [f"Fotogrāfijās aģentūras ūdenszīme/logotips: {watermark[:60]}"]
    if agencies and (strong or weak_words):  # the agency is the one speaking, not just mentioned
        word = (strong or weak_words)[0].strip()
        return "AGENT_CONFIRMED", [f"Tekstā aģentūra “{agencies[0]}” un starpnieka vārdi: “{word}”"]

    # 2. weaker broker signs
    weak = []
    if signals.get("website"):
        weak.append("ss.com kontaktos uzņēmuma/mājaslapas saite (WWW)")
    if signals.get("pdf"):
        weak.append("ss.com kontaktos PDF katalogs")
    if agencies:
        weak.append(f"Tekstā minēta aģentūra: “{agencies[0]}”")
    if developer:
        weak.append("Attīstītājs / projekts: " + ", ".join(f"“{h.strip()}”" for h in developer[:2]))
    if strong or len(weak_words) >= 2:
        weak.append("Teksts kā starpniekam: " + ", ".join(f"“{h.strip()}”" for h in broker_hits[:3]))
    elif weak_words and (ai_seller in ("agent", "developer") or signals.get("website")):
        weak.append(f"Teksts: “{weak_words[0].strip()}”")
    if ai_seller in ("agent", "developer"):
        weak.append("AI: teksts izskatās pēc " + ("aģenta" if ai_seller == "agent" else "attīstītāja"))
    if signals.get("profile_photo") and weak:
        weak.append("ss.com kontaktos profila foto")

    if owner_hits or no_agents:
        owner_reasons = [f"Teksts: “{h}”" for h in owner_hits[:2]]
        if no_agents:
            owner_reasons.append("Lūdz mākleriem nezvanīt (raksta īpašnieki)")
        if not weak and page_read:
            return "OWNER_CONFIRMED", owner_reasons + ["ss.com kontaktos nav uzņēmuma"]
        if len(weak) <= 1 and not agencies:
            return "OWNER_LIKELY", owner_reasons + weak
        return "AGENT_LIKELY", weak + owner_reasons
    if weak:
        return "AGENT_LIKELY", weak
    if page_read:
        why = ["ss.com kontaktos nav uzņēmuma, logotipa vai mājaslapas", "Tekstā nav starpnieka pazīmju"]
        if ai_seller == "owner":
            why.append("AI: raksta kā īpašnieks")
        return "OWNER_LIKELY", why
    return "UNKNOWN", ["Sludinājuma lapa vēl nav nolasīta"]


def apply(store, tenant: str, listing_id: int) -> str | None:
    """Classify one ss.com advert from everything stored and save class, reasons and the legacy seller_type."""
    listing = store.one("SELECT * FROM listings WHERE id=? AND tenant_id=?", (listing_id, tenant))
    if not listing or listing["source"] != "ss_com":
        return None
    if listing["seller_class_manual"]:
        return listing["seller_class"]
    page = store.one("SELECT * FROM listing_pages WHERE listing_id=?", (listing_id,))
    ai_row = store.one("SELECT result_json FROM ai_analyses WHERE listing_id=? AND kind='listing' AND status='ok' "
                       "ORDER BY id DESC LIMIT 1", (listing_id,))
    ai = json.loads(ai_row["result_json"]) if ai_row else None
    signals = json.loads(page["seller_signals_json"]) if page and page["seller_signals_json"] else None
    text = " ".join(filter(None, [listing["title"], (page or {}).get("description") or listing["description"]]))
    page_read = bool(page and page["page_status"] == "ok" and signals is not None)
    seller_class, reasons = decide(signals, text, ai, agency_names(store, tenant), page_read,
                                   bool(page and page["do_not_contact"]))
    if signals and signals.get("company"):
        learn_agency(store, tenant, signals.get("company_name"))
    with store.tx() as conn:
        conn.execute("UPDATE listings SET seller_class=?, seller_reasons=?, seller_type=?, seller_confidence=?, "
                     "seller_evidence=? WHERE id=?",
                     (seller_class, json.dumps(reasons, ensure_ascii=False), SELLER_TYPE[seller_class],
                      CONFIDENCE[seller_class], json.dumps(reasons, ensure_ascii=False), listing_id))
    return seller_class


def set_manual(store, tenant: str, listing_id: int, seller_class: str, actor: str):
    if seller_class not in CLASSES:
        raise ValueError("Nezināma klase")
    reasons = [f"Atzīmēja {actor} manuāli"]
    with store.tx() as conn:
        conn.execute("UPDATE listings SET seller_class=?, seller_class_manual=1, seller_reasons=?, seller_type=?, "
                     "seller_confidence=?, seller_evidence=? WHERE id=? AND tenant_id=?",
                     (seller_class, json.dumps(reasons, ensure_ascii=False), SELLER_TYPE[seller_class],
                      1.0 if seller_class != "UNKNOWN" else 0.0, json.dumps(reasons, ensure_ascii=False),
                      listing_id, tenant))
