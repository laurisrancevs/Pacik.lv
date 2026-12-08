"""Deeper look at ss.com adverts: full page, photo + text review (Gemini), call plan.

Flow (the owner's PC does all ss.com requests; ss.com does not answer Google Cloud):
1. PC asks GET /api/v1/sscom/work -> listing pages to read (new adverts first, then
   re-checks when an advert reaches 7/14/30/60/90 days on market).
2. PC reads each page and POSTs the HTML -> ingest_page(): text, parameters, price,
   photo links; confirmed changes (text, photos, removal) are stored as events;
   rule-based text analysis and the "no agents, please" check run here.
   The answer says which photos (if any) the agent wants for analysis.
3. PC downloads those photos and POSTs them -> analyse(): Gemini reviews photos +
   text (cached by a hash of exactly what is analysed, so the same advert is never
   paid for twice), then the lead is re-scored; high-priority adverts also get a
   call plan (strategy()).

Cost control: per-day listing cap, per-day call-plan cap and a monthly USD budget
(env below), all counted from the token usage Vertex reports. Photos are never stored.
"""
import base64
import hashlib
import json
import logging
import os
from datetime import date, datetime, timedelta, timezone

from . import cadastre, classify, gemini, pipeline, sscom_page
from .valuation import ensure_valuation
from .models import ListingRecord
from .service import AgentService

logger = logging.getLogger("pacik_agent.enrich")

MILESTONES = (7, 14, 30, 60, 90)
PAGES_PER_RUN = int(os.environ.get("AGENT_SSCOM_PAGES_PER_RUN", "20"))
MAX_PHOTOS = int(os.environ.get("AGENT_AI_MAX_PHOTOS", "15"))
MAX_PHOTO_BYTES = 1_500_000
AI_DAILY_LISTINGS = int(os.environ.get("AGENT_AI_DAILY_LISTINGS", "80"))
AI_DAILY_STRATEGIES = int(os.environ.get("AGENT_AI_DAILY_STRATEGIES", "25"))
AI_MONTHLY_USD = float(os.environ.get("AGENT_AI_MONTHLY_USD", "25"))
STRATEGY_MIN_SCORE = int(os.environ.get("AGENT_STRATEGY_MIN_SCORE", "50"))  # = the call-list threshold
# AI only where it pays: the owner's priority segments 1-4, elsewhere only adverts that look like the owner's.
# Pages read before the agency filter (ss.com company block) existed are read once more.
FILTER_SINCE = "2026-12-08T11:00:00+00:00"
AI_MAX_SEGMENT = int(os.environ.get("AGENT_AI_MAX_SEGMENT", "4"))
AGENT_CONFIDENCE_SKIP = 0.6  # adverts this surely from agents are not analysed


def _sha(*parts) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(part if isinstance(part, bytes) else str(part).encode())
        h.update(b"\x00")
    return h.hexdigest()[:32]


# ------------------------------------------------------------------ work queue

def work(svc: AgentService, limit: int = PAGES_PER_RUN, today: date | None = None) -> list[dict]:
    """Pages the PC should read now: never-read adverts (newest first), then milestone re-checks."""
    today = today or date.today()
    store, tenant = svc.store, svc.tenant
    items = [{"listing_id": r["id"], "url": r["url"], "reason": "new"} for r in store.query(
        "SELECT l.id, l.url FROM listings l LEFT JOIN listing_pages p ON p.listing_id=l.id "
        "WHERE l.tenant_id=? AND l.source='ss_com' AND l.status='active' AND p.listing_id IS NULL "
        "AND l.url IS NOT NULL AND NOT (COALESCE(l.seller_type,'')='agent' AND l.seller_confidence>=?) "
        "ORDER BY CASE WHEN l.first_seen >= date('now','-2 days') THEN 0 ELSE 1 END, COALESCE(l.segment,6), "
        "l.first_seen DESC, l.id DESC LIMIT ?", (tenant, AGENT_CONFIDENCE_SKIP, limit))]
    # read lately but never analysed (e.g. the photo upload failed): retry while the budget allows
    if len(items) < limit and not budget(store, tenant, "listing", today):
        since = (today - timedelta(days=3)).isoformat()
        items += [{"listing_id": r["id"], "url": r["url"], "reason": "retry_analysis"} for r in store.query(
            "SELECT l.id, l.url FROM listings l JOIN listing_pages p ON p.listing_id=l.id "
            "WHERE l.tenant_id=? AND l.source='ss_com' AND l.status='active' AND p.page_status='ok' "
            "AND p.do_not_contact=0 AND p.fetched_at>=? "
            f"AND (COALESCE(l.segment,6)<={AI_MAX_SEGMENT} OR l.seller_type='owner') "
            "AND COALESCE(l.segment_label,'') NOT LIKE 'Izslēgts%' "
            "AND NOT (COALESCE(l.seller_type,'')='agent' AND l.seller_confidence>=?) "
            "AND NOT EXISTS (SELECT 1 FROM ai_analyses a WHERE a.listing_id=l.id AND a.tenant_id=l.tenant_id "
            "AND a.kind='listing') ORDER BY p.fetched_at DESC LIMIT ?",
            (tenant, since, AGENT_CONFIDENCE_SKIP, limit - len(items)))]
    if len(items) < limit:  # read before the agency filter existed: read again for the company check
        have = {i["listing_id"] for i in items}
        items += [{"listing_id": r["id"], "url": r["url"], "reason": "seller_check"} for r in store.query(
            "SELECT l.id, l.url FROM listings l JOIN listing_pages p ON p.listing_id=l.id "
            "WHERE l.tenant_id=? AND l.source='ss_com' AND l.status='active' AND p.page_status='ok' "
            "AND p.seller_signals_json IS NULL AND l.seller_class_manual=0 AND p.fetched_at<? "
            "ORDER BY COALESCE(l.segment,6), l.first_seen DESC LIMIT ?", (tenant, FILTER_SINCE, limit - len(items)))
            if r["id"] not in have]
    if len(items) < limit:
        for r in store.query(
                "SELECT l.id, l.url, l.first_seen, p.fetched_at FROM listings l JOIN listing_pages p "
                "ON p.listing_id=l.id WHERE l.tenant_id=? AND l.source='ss_com' AND l.status='active' "
                "AND p.page_status='ok' AND p.do_not_contact=0 "
                "AND NOT (COALESCE(l.seller_type,'')='agent' AND l.seller_confidence>=?) "
                "ORDER BY COALESCE(l.score,0) DESC", (tenant, AGENT_CONFIDENCE_SKIP)):
            first = date.fromisoformat(r["first_seen"])
            fetched = date.fromisoformat(r["fetched_at"][:10])
            age, age_at_fetch = (today - first).days, (fetched - first).days
            due = [m for m in MILESTONES if age_at_fetch < m <= age]
            if due:
                items.append({"listing_id": r["id"], "url": r["url"], "reason": f"recheck_{max(due)}d"})
                if len(items) >= limit:
                    break
    return [i for i in items if sscom_page.PAGE_URL.match(i["url"] or "")]


# ------------------------------------------------------------------ page

def page_row(store, listing_id: int) -> dict | None:
    return store.one("SELECT * FROM listing_pages WHERE listing_id=?", (listing_id,))


def ingest_page(svc: AgentService, listing_id: int, url: str, page_html: str, today: date | None = None) -> dict:
    today = today or date.today()
    store, tenant = svc.store, svc.tenant
    listing = store.one("SELECT * FROM listings WHERE id=? AND tenant_id=? AND source='ss_com'", (listing_id, tenant))
    if not listing or listing["url"] != url:
        raise KeyError(listing_id)
    parsed = sscom_page.parse_page(page_html)
    previous = page_row(store, listing_id)
    clock = datetime.now(timezone.utc)
    if clock.date() != today:  # back-dated runs (tests, replays) keep the milestone arithmetic right
        clock = datetime(today.year, today.month, today.day, 12, tzinfo=timezone.utc)
    now = clock.isoformat(timespec="seconds")

    if parsed["status"] == "removed":
        with store.tx() as conn:
            conn.execute("UPDATE listings SET status='removed' WHERE id=?", (listing_id,))
            conn.execute("INSERT INTO listing_events (listing_id, at, kind, details_json) VALUES (?,?,?,?)",
                         (listing_id, now, "removed_confirmed", json.dumps({"url": url})))
            _upsert_page(conn, listing_id, now, previous, {"page_status": "removed"})
        svc.rescore([listing_id], value=False, today=today)
        return {"status": "removed", "photos_wanted": []}
    if parsed["status"] != "ok":
        logger.warning("listing %s page not usable: %s", listing_id, parsed["status"])
        return {"status": parsed["status"], "photos_wanted": []}

    prop = store.one("SELECT * FROM properties WHERE id=?", (listing["property_id"],))
    numbers = sscom_page.numbers_from(parsed["options"])
    known_area = prop["area"] if prop["property_type"] != "land" else (prop["land_area"] or prop["area"])
    page_area = numbers["area"] if prop["property_type"] != "land" else (numbers["land_area"] or numbers["area"])
    if known_area and page_area and abs(known_area - page_area) / max(known_area, page_area) > 0.15:
        logger.warning("listing %s page area %s vs %s: not the same advert", listing_id, page_area, known_area)
        return {"status": "mismatch", "photos_wanted": []}

    description = parsed["description"]
    desc_hash, photos_hash = _sha(description), _sha(*parsed["photos"])
    changes = []
    if previous and previous["page_status"] == "ok":
        if previous["desc_hash"] != desc_hash:
            changes.append("description_changed")
        if previous["photos_hash"] != photos_hash:
            changes.append("photos_changed")
    no_agents = classify.no_agents_request(description)
    text_rules = classify.text_quality(description, prop["property_type"])
    with store.tx() as conn:
        for kind in changes:
            conn.execute("INSERT INTO listing_events (listing_id, at, kind, details_json) VALUES (?,?,?,?)",
                         (listing_id, now, kind, "{}"))
        _upsert_page(conn, listing_id, now, previous, {
            "page_status": "ok", "description": description,
            "options_json": json.dumps(parsed["options"], ensure_ascii=False),
            "page_price": parsed["price"], "page_date": parsed["date"], "views": parsed["views"],
            "photo_urls_json": json.dumps(parsed["photos"]), "photo_count": len(parsed["photos"]),
            "desc_hash": desc_hash, "photos_hash": photos_hash,
            "text_json": json.dumps(text_rules, ensure_ascii=False),
            "seller_signals_json": json.dumps(parsed["seller_signals"], ensure_ascii=False)
            if parsed.get("seller_signals") is not None else (previous or {}).get("seller_signals_json"),
            "do_not_contact": int(bool(no_agents)), "do_not_contact_reason": no_agents})

    # The page is a fresh observation of the same advert: price history, property gaps, seller type.
    record = ListingRecord(
        source="ss_com", source_id=listing["source_id"], property_type=prop["property_type"],
        address=prop["address"], city=prop["city"], price=parsed["price"],
        area=numbers["area"] if prop["property_type"] != "land" else None,
        land_area=numbers["land_area"] if prop["property_type"] != "land" else (numbers["land_area"] or numbers["area"]),
        rooms=numbers["rooms"], floor=numbers["floor"], url=url, observed_at=today)
    pipeline.ingest(store, tenant, record, today)
    from . import segments
    segments.assign(store, tenant, [listing_id])  # the full text may name Skanste, a new build, …
    from . import sellers
    sellers.apply(store, tenant, listing_id)  # ss.com company block + text: owner or agency
    svc.rescore([listing_id], value=True, today=today)
    return {"status": "ok", "changes": changes, "do_not_contact": bool(no_agents),
            "photos_wanted": photos_wanted(svc, listing_id, today)}


def _upsert_page(conn, listing_id, now, previous, values: dict):
    if previous is None:
        cols = ["listing_id", "first_fetched_at", "fetched_at", *values]
        conn.execute(f"INSERT INTO listing_pages ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                     [listing_id, now, now, *values.values()])
    else:
        sets = ", ".join(f"{k}=?" for k in values)
        conn.execute(f"UPDATE listing_pages SET fetched_at=?, checks=checks+1, {sets} WHERE listing_id=?",
                     [now, *values.values(), listing_id])


# ------------------------------------------------------------------ AI

def _analysis_key(page: dict) -> str:
    return _sha(gemini.MODEL_ANALYSIS, gemini.PROMPT_VERSION, page["desc_hash"], page["photos_hash"])


def latest(store, listing_id: int, kind: str) -> dict | None:
    row = store.one("SELECT * FROM ai_analyses WHERE listing_id=? AND kind=? AND status='ok' ORDER BY id DESC LIMIT 1",
                    (listing_id, kind))
    if not row:
        return None
    return {**json.loads(row["result_json"]), "_meta": {"model": row["model"], "at": row["created_at"],
                                                        "input_hash": row["input_hash"], "cost_usd": row["cost_usd"]}}


def spend(store, tenant: str, since: str, kind: str | None = None) -> dict:
    sql = "SELECT COUNT(*) n, COALESCE(SUM(cost_usd),0) usd FROM ai_analyses WHERE tenant_id=? AND created_at>=?"
    params = [tenant, since]
    if kind:
        sql += " AND kind=?"
        params.append(kind)
    row = store.one(sql, params)
    return {"calls": row["n"], "usd": round(row["usd"], 4)}


def budget(store, tenant: str, kind: str, today: date | None = None) -> str | None:
    """None when allowed, otherwise the reason (Latvian) why the call is skipped."""
    today = today or date.today()
    month = spend(store, tenant, today.replace(day=1).isoformat())
    if month["usd"] >= AI_MONTHLY_USD:
        return f"Mēneša AI budžets ({AI_MONTHLY_USD:g} USD) izlietots"
    day = spend(store, tenant, today.isoformat(), kind)
    cap = AI_DAILY_LISTINGS if kind == "listing" else AI_DAILY_STRATEGIES
    if day["calls"] >= cap:
        return f"Dienas limits ({cap}) sasniegts"
    return None


def photos_wanted(svc: AgentService, listing_id: int, today: date | None = None) -> list[str]:
    """Photo links the PC should download for analysis; [] when not a candidate or already analysed."""
    store = svc.store
    page = page_row(store, listing_id)
    listing = store.one("SELECT * FROM listings WHERE id=?", (listing_id,))
    if not page or page["page_status"] != "ok" or page["do_not_contact"] or listing["status"] != "active":
        return []
    if listing["seller_type"] == "agent" and (listing["seller_confidence"] or 0) >= AGENT_CONFIDENCE_SKIP:
        return []
    if (listing["segment"] or 6) > AI_MAX_SEGMENT and listing["seller_type"] != "owner":
        return []
    if (listing["segment_label"] or "").startswith("Izslēgts"):  # 1st floor / Soviet series: owner does not want it
        return []
    if store.one("SELECT 1 FROM ai_analyses WHERE listing_id=? AND kind='listing' AND input_hash=? AND status='ok'",
                 (listing_id, _analysis_key(page))):
        return []
    if budget(store, svc.tenant, "listing", today):
        return []
    photos = json.loads(page["photo_urls_json"] or "[]")
    return photos[:MAX_PHOTOS] or ["none"]  # "none": analyse the text alone (no photos at all is itself a finding)


def facts_for(svc: AgentService, listing_id: int, today: date | None = None) -> dict:
    card = svc.card(listing_id, today)
    page = page_row(svc.store, listing_id) or {}
    valuation = card.get("valuation") or {}
    facts = {
        "type": card["property_type"], "address": card["address"], "city": card["city"],
        "area_m2": card["area"], "land_area_m2": card["land_area"], "rooms": card["rooms"], "floor": card["floor"],
        "asking_price_eur": card["price"], "price_per_m2": card["price_per_m2"],
        "parameters": json.loads(page.get("options_json") or "{}"),
        "photo_count": page.get("photo_count", 0),
        "days_on_market": card["days_on_market"],
        "price_history": [{"date": p["observed_at"], "eur": p["price"]} for p in card["price_history"]],
        "times_relisted": card["times_relisted"],
    }
    if valuation.get("status") == "ok":
        facts["pacik_estimate"] = {
            "value_eur": valuation["estimated_value"], "min_eur": valuation.get("estimated_min"),
            "max_eur": valuation.get("estimated_max"), "confidence": valuation.get("confidence"),
            "comparables": valuation.get("comparable_count"),
            "note": "automātisks informatīvs aprēķins, nav sertificēts vērtējums"}
        if card["price_vs_value"] is not None:
            facts["asking_vs_estimate"] = f"{card['price_vs_value']:+.0%}"
        if valuation.get("levels"):
            facts["value_levels_eur"] = valuation["levels"]
        facts["comparable_deals"] = [
            {k: c.get(k) for k in ("address", "date", "price", "area", "price_per_m2")}
            for c in (valuation.get("comparables") or [])[:5]]
        facts["deals_same_building"] = valuation.get("same_building_deals")
    if card.get("earlier_agency"):
        facts["earlier_advert_by_agency"] = True
    profile = card.get("cadastre") or {}
    if profile.get("status") == "ok":
        facts["cadastre"] = profile_facts(profile)
    ext = card.get("external_history") or {}
    if ext.get("first_seen"):
        facts["advert_history_tirgusdati"] = {
            "first_seen": ext["first_seen"], "initial_asking_eur": ext.get("initial_price"),
            "asking_price_cuts": ext.get("price_reductions"),
            "note": "sludinājuma prasītās cenas vēsture, nav darījuma cena"}
    bc = card.get("building_card") or {}
    if bc.get("status") == "ok":
        facts["building_card_kadastrakarte"] = {
            k: bc.get(k) for k in ("year_renovated", "risks", "risks_none") if bc.get(k) not in (None, [], False)}
    return facts


def profile_facts(p: dict) -> dict:
    """The cadastre profile as short facts for the call plan (source: VZD open data)."""
    out = {"source": cadastre.SOURCE, "matched": p.get("match")}
    b, parcel, flat = p.get("building"), p.get("parcel"), p.get("flat")
    if b:
        out["building"] = {k: b.get(k) for k in ("name", "year", "floors", "area", "walls", "flats") if b.get(k)}
    if flat:
        out["flat"] = {k: flat.get(k) for k in ("floor", "rooms", "area") if flat.get(k)}
    if parcel:
        out["land"] = {"area_m2": parcel.get("area"), "use": parcel.get("purpose")}
    if p.get("cadastral_value"):
        out["cadastral_value_eur"] = p["cadastral_value"]["value"]
        out["cadastral_value_note"] = "kadastrālā vērtība, nav tirgus vērtība"
    if p.get("encumbrances"):
        out["encumbrances"] = [e["name"] for e in p["encumbrances"]][:8]
    if p.get("mismatches"):
        out["advert_vs_register"] = p["mismatches"]
    return out


PROFILE_MAX_SEGMENT = 5
PROFILE_TIME_S = 40  # per Telegram poll: valuations are rate-limited, the poll must stay short


def _int(value):
    try:
        return int(str(value).split("/")[0])
    except (TypeError, ValueError):
        return None


def build_profile(svc: AgentService, listing_id: int) -> dict:
    """VZD cadastre profile for the listing's property, stored once per property."""
    store = svc.store
    listing = store.one("SELECT * FROM listings WHERE id=?", (listing_id,))
    prop = store.one("SELECT * FROM properties WHERE id=?", (listing["property_id"],))
    val = json.loads(prop["valuation_json"]) if prop["valuation_json"] else None
    if svc.valuer is not None and (val is None or "levels" not in val):  # old result, or address not resolved
        val = ensure_valuation(store, prop["id"], svc.valuer, force=True)  # older result: no levels/code
    code = (val or {}).get("address_code")
    if not code and svc.valuer is not None and hasattr(svc.valuer, "address_code"):
        code = svc.valuer.address_code(prop["address"], prop["city"])
    profile = cadastre.profile(code, prop["property_type"], prop["area"], prop["land_area"], _int(prop["floor"]),
                               prop["rooms"])
    if profile["status"] == "unavailable":
        return profile
    with store.tx() as conn:
        conn.execute("UPDATE properties SET cadastre_json=?, cadastre_at=? WHERE id=?",
                     (json.dumps(profile, ensure_ascii=False),
                      datetime.now(timezone.utc).isoformat(timespec="seconds"), prop["id"]))
    svc.rescore([listing_id], value=False)
    return profile


def refresh_profiles(svc: AgentService, limit: int = 5) -> int:
    """Newest ss.com adverts of the announced segments first; agencies skipped."""
    if not cadastre.available():
        return 0
    import time
    started, done = time.monotonic(), 0
    rows = svc.store.query(
        "SELECT l.id FROM listings l JOIN properties p ON p.id=l.property_id WHERE l.tenant_id=? "
        "AND l.source='ss_com' AND l.status='active' AND COALESCE(l.segment,6)<=? "
        "AND COALESCE(l.seller_type,'unknown')!='agent' AND p.cadastre_at IS NULL "
        "ORDER BY l.detected_at DESC LIMIT ?", (svc.tenant, PROFILE_MAX_SEGMENT, limit))
    for row in rows:
        if time.monotonic() - started > PROFILE_TIME_S:
            break
        try:
            build_profile(svc, row["id"])
            done += 1
        except Exception as err:  # one bad property must not stop the poll
            logger.warning("cadastre profile failed for listing %s: %s", row["id"], err)
    return done


def _store_ai(svc, listing_id, kind, key, model, status, result, tokens_in=0, tokens_out=0, today=None):
    usd = gemini.cost_usd(model, tokens_in, tokens_out, today) if status == "ok" else 0.0
    with svc.store.tx() as conn:
        conn.execute("INSERT INTO ai_analyses (tenant_id, listing_id, kind, input_hash, model, status, result_json, "
                     "tokens_in, tokens_out, cost_usd, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (svc.tenant, listing_id, kind, key, model, status,
                      json.dumps(result, ensure_ascii=False), tokens_in, tokens_out, usd,
                      datetime.now(timezone.utc).isoformat(timespec="seconds")))
    return usd


def analyse(svc: AgentService, listing_id: int, photos: list[dict], client, today: date | None = None) -> dict:
    """photos: [{"url": ..., "data": base64 jpeg}] exactly as requested by photos_wanted()."""
    store = svc.store
    page = page_row(store, listing_id)
    if not page or page["page_status"] != "ok":
        raise KeyError(listing_id)
    allowed = set(json.loads(page["photo_urls_json"] or "[]"))
    images = []
    for photo in photos[:MAX_PHOTOS]:
        if photo.get("url") not in allowed:
            raise ValueError("Foto nav no šī sludinājuma.")
        data = base64.b64decode(photo.get("data") or "", validate=True)
        if not data.startswith(b"\xff\xd8") or len(data) > MAX_PHOTO_BYTES:
            raise ValueError("Foto nav derīgs JPEG.")
        images.append(data)
    key = _analysis_key(page)
    cached = store.one("SELECT id FROM ai_analyses WHERE listing_id=? AND kind='listing' AND input_hash=? "
                       "AND status='ok'", (listing_id, key))
    if cached:
        return {"status": "cached", "listing_id": listing_id}
    reason = budget(store, svc.tenant, "listing", today)
    if reason:
        return {"status": "skipped", "reason": reason}
    try:
        result, t_in, t_out = client.analyse_listing(facts_for(svc, listing_id, today), page["description"] or "",
                                                     images)
    except gemini.GeminiError as err:
        _store_ai(svc, listing_id, "listing", key, gemini.MODEL_ANALYSIS, "error", {"error": str(err)[:300]})
        logger.warning("analysis failed for %s: %s", listing_id, err)
        return {"status": "error", "error": str(err)[:200]}
    result = _clean_analysis(result, page)
    usd = _store_ai(svc, listing_id, "listing", key, gemini.MODEL_ANALYSIS, "ok", result, t_in, t_out, today)
    if result.get("no_agents_requested") and not page["do_not_contact"]:
        with store.tx() as conn:
            conn.execute("UPDATE listing_pages SET do_not_contact=1, do_not_contact_reason=? WHERE listing_id=?",
                         (f"AI: {result.get('no_agents_quote') or 'lūdz aģentiem nezvanīt'}"[:200], listing_id))
    from . import sellers
    sellers.apply(store, svc.tenant, listing_id)  # photo watermarks and AI reading of the text
    svc.rescore([listing_id], value=False, today=today)
    out = {"status": "ok", "listing_id": listing_id, "usd": usd, "tokens": [t_in, t_out]}
    card = svc.card(listing_id, today)
    if card["score"] is not None and card["score"] >= STRATEGY_MIN_SCORE:
        out["strategy"] = strategy(svc, listing_id, client, today)["status"]
    return out


def _clean_analysis(result: dict, page: dict) -> dict:
    """Clamp scores; drop motivation 'quotes' that are not in the advert text (no invented facts)."""
    for part in ("photo_quality", "text_quality"):
        block = result.get(part) or {}
        block["score"] = max(0, min(100, int(block.get("score") or 0)))
        result[part] = block
    if page["photo_count"] == 0:
        result["photo_quality"].update({"score": 0, "issue_codes": ["too_few_photos"],
                                        "issues": ["Sludinājumā nav fotogrāfiju"]})
    text = classify._norm(page["description"] or "")
    result["motivation_quotes"] = [q for q in result.get("motivation_quotes") or []
                                   if q and classify._norm(q).strip() in text]
    quote = result.get("no_agents_quote") or ""
    if result.get("no_agents_requested") and quote and classify._norm(quote).strip() not in text:
        result["no_agents_requested"] = False  # a claim not backed by the text is ignored
    from .sellers import PORTALS
    mark = str(result.get("agency_watermark") or "").strip()
    if not mark or mark.casefold() in {"null", "none", "nav", "-"} or any(p in mark.casefold() for p in PORTALS):
        result["agency_watermark"] = None  # a portal's own watermark (ss.com) is not an agency
    return result


def strategy(svc: AgentService, listing_id: int, client, today: date | None = None, force: bool = False) -> dict:
    store = svc.store
    page = page_row(store, listing_id) or {}
    if page.get("do_not_contact"):
        return {"status": "skipped", "reason": "Pārdevējs lūdz aģentiem nezvanīt"}
    analysis = latest(store, listing_id, "listing")
    facts = facts_for(svc, listing_id, today)
    key = _sha(gemini.MODEL_STRATEGY, gemini.STRATEGY_VERSION, (analysis or {}).get("_meta", {}).get("input_hash"),
               facts.get("asking_price_eur"), (facts.get("pacik_estimate") or {}).get("value_eur"))
    if not force and store.one("SELECT 1 FROM ai_analyses WHERE listing_id=? AND kind='strategy' AND input_hash=? "
                               "AND status='ok'", (listing_id, key)):
        return {"status": "cached"}
    reason = budget(store, svc.tenant, "strategy", today)
    if reason:
        return {"status": "skipped", "reason": reason}
    clean = {k: v for k, v in (analysis or {}).items() if k != "_meta"}
    try:
        result, t_in, t_out = client.call_strategy(facts, page.get("description") or "", clean)
    except gemini.GeminiError as err:
        _store_ai(svc, listing_id, "strategy", key, gemini.MODEL_STRATEGY, "error", {"error": str(err)[:300]})
        return {"status": "error", "error": str(err)[:200]}
    result["questions"] = (result.get("questions") or [])[:3]
    _store_ai(svc, listing_id, "strategy", key, gemini.MODEL_STRATEGY, "ok", result, t_in, t_out, today)
    return {"status": "ok"}


def usage(store, tenant: str, today: date | None = None) -> dict:
    today = today or date.today()
    return {
        "today": spend(store, tenant, today.isoformat()),
        "month": spend(store, tenant, today.replace(day=1).isoformat()),
        "last_7_days": spend(store, tenant, (today - timedelta(days=7)).isoformat()),
        "limits": {"monthly_usd": AI_MONTHLY_USD, "daily_listings": AI_DAILY_LISTINGS,
                   "daily_strategies": AI_DAILY_STRATEGIES, "strategy_min_score": STRATEGY_MIN_SCORE},
        "models": {"analysis": gemini.MODEL_ANALYSIS, "strategy": gemini.MODEL_STRATEGY},
    }
