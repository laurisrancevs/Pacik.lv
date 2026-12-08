"""FastAPI app: JSON API under /api/v1 and the dashboard at /.

Access: the service is meant to run on Cloud Run *without* public access (IAM).
In addition every /api call needs `X-Agent-Token: <AGENT_API_TOKEN>` (or `Authorization: Bearer`) when
that variable is set; the dashboard asks for the token once per browser session.
With AGENT_REQUIRE_AUTH=1 (set in the Cloud Run deployment) the API refuses to
run without a token, so a misconfigured deployment fails closed.
"""
import hmac
import logging
import os
import threading
from pathlib import Path

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import __version__
from . import alerts, commands, crm, daily_plan, enrich, extsources, gemini, monitor, outcomes, retention, scoring, segments, telegram
from .models import CONTACT_OUTCOMES
from .sources import CsvExportSource, PacikSubmissionsSource, all_sources_info
from .sscom import SsComRssSource
from .service import AgentService
from .storage_sync import open_store, persist
from .valuation import PacikValuationClient

logging.basicConfig(level=logging.INFO)
STATIC = Path(__file__).parent / "static"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024

app = FastAPI(title="PACIK AI Agent", version=__version__, docs_url="/api/docs", openapi_url="/api/openapi.json")
_state: dict = {}
_init_lock = threading.Lock()


def _relevel(store) -> int:
    """Recompute value levels from stored deals when the rule changes (pure: no API calls)."""
    import json as _json
    from .valuation import value_levels
    changed = []
    for r in store.query("SELECT id, property_type, area, land_area, valuation_json FROM properties "
                         "WHERE valuation_json LIKE '%\"levels\"%'"):
        v = _json.loads(r["valuation_json"])
        area = r["land_area"] if r["property_type"] == "land" else r["area"]
        new = value_levels(v["estimated_value"], area, v.get("comparables") or [], v.get("estimated_min"),
                           v.get("estimated_max"), r["property_type"])
        if new != v.get("levels"):
            v["levels"] = new
            changed.append((_json.dumps(v, ensure_ascii=False), r["id"]))
    if changed:
        with store.tx() as conn:
            conn.executemany("UPDATE properties SET valuation_json=? WHERE id=?", changed)
    return len(changed)


def service() -> AgentService:
    if "service" in _state:
        return _state["service"]
    with _init_lock:  # two first requests must not open and migrate the store twice
        if "service" in _state:
            return _state["service"]
        store = open_store()
        valuer = None if os.environ.get("AGENT_DISABLE_VALUATION") == "1" else PacikValuationClient()
        svc = AgentService(store, valuer)
        if telegram.get_setting(store, svc.tenant, "segments_version") != segments.VERSION:
            segments.assign(store, svc.tenant, [r["id"] for r in store.query(
                "SELECT id FROM listings WHERE tenant_id=?", (svc.tenant,))])  # tiers changed
            active = [r["id"] for r in store.query(  # the Lead Score reads the same rules (building era)
                "SELECT id FROM listings WHERE tenant_id=? AND status='active'", (svc.tenant,))]
            if active:
                svc.rescore(active, value=False)
            telegram.set_setting(store, svc.tenant, "segments_version", segments.VERSION)
        segments.assign(store, svc.tenant)  # listings stored before segments existed
        from . import sellers
        tenant = svc.tenant
        rules_changed = telegram.get_setting(store, tenant, "seller_rules_version") != sellers.RULES_VERSION
        for row in store.query("SELECT id FROM listings WHERE source='ss_com' AND status='active'"
                               + ("" if rules_changed else " AND seller_class IS NULL")):
            sellers.apply(store, tenant, row["id"])  # new listings, or all of them after a rules change
        if rules_changed:
            telegram.set_setting(store, tenant, "seller_rules_version", sellers.RULES_VERSION)
            svc.rescore(None, value=False)
        _relevel(store)
        from . import cadastre
        if telegram.get_setting(store, tenant, "cadastre_version") != cadastre.VERSION:
            with store.tx() as conn:  # linking improved: try the unmatched properties once more
                conn.execute("UPDATE properties SET cadastre_at=NULL WHERE cadastre_json LIKE '%no_match%'")
            telegram.set_setting(store, tenant, "cadastre_version", cadastre.VERSION)
        _state["service"] = svc  # published only when fully ready
        return svc


def require_token(authorization: str | None = Header(default=None),
                  x_agent_token: str | None = Header(default=None)) -> str:
    expected = os.environ.get("AGENT_API_TOKEN", "")
    if not expected:
        if os.environ.get("AGENT_REQUIRE_AUTH") == "1":
            raise HTTPException(503, "Servisam nav konfigurēta piekļuves atslēga.")
        return "local"
    # X-Agent-Token is preferred: `gcloud run services proxy` uses Authorization for its IAM token.
    given = (x_agent_token or (authorization or "").removeprefix("Bearer ")).strip()
    if not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(401, "Nepareiza piekļuves atslēga.")
    return "agent"


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers.update({
        "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow",
    })
    return response


@app.get("/health")
def health():
    return {"status": "ok", "version": __version__}


@app.get("/", include_in_schema=False)
def dashboard_page():
    return FileResponse(STATIC / "dashboard.html", media_type="text/html")


@app.get("/api/v1/dashboard")
def dashboard(actor: str = Depends(require_token)):
    return service().dashboard()


@app.get("/api/v1/leads")
def leads(
    actor: str = Depends(require_token),
    min_score: int = Query(0, ge=0, le=100),
    limit: int = Query(50, ge=1, le=500),
    property_type: str | None = Query(None, pattern="^(apartment|house|land)$"),
    include_agents: bool = False,
    price_drops: bool = False,
    source: str | None = Query(None, max_length=40),
    since: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    status: str = Query("active", pattern="^(active|removed|)$"),
    callable_only: bool = False,
):
    return service().leads(min_score=min_score, limit=limit, property_type=property_type,
                           include_agents=include_agents, only_price_drops=price_drops, source=source,
                           since=since, status=status, callable_only=callable_only)


@app.get("/api/v1/leads/{listing_id}")
def lead(listing_id: int, actor: str = Depends(require_token)):
    card = service().card(listing_id)
    if card is None:
        raise HTTPException(404, "Nav atrasts")
    return card


class OutcomeIn(BaseModel):
    outcome: str = Field(pattern="^(" + "|".join(CONTACT_OUTCOMES) + ")$")
    notes: str | None = Field(default=None, max_length=2000)


@app.post("/api/v1/leads/{listing_id}/outcome")
def outcome(listing_id: int, body: OutcomeIn, actor: str = Depends(require_token)):
    try:
        card = service().record_outcome(listing_id, body.outcome, body.notes, actor)
    except KeyError:
        raise HTTPException(404, "Nav atrasts")
    persist(service().store)
    return card


@app.get("/api/v1/sources")
def sources(actor: str = Depends(require_token)):
    return [vars(info) for info in all_sources_info()]


@app.post("/api/v1/import/csv")
async def import_csv(file: UploadFile = File(...), value: bool = True, actor: str = Depends(require_token)):
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Fails ir par lielu (maks. 10 MB).")
    try:
        text = raw.decode("utf-8-sig")
        stats = service().run_import(CsvExportSource(text), value=value)
    except (UnicodeDecodeError, ValueError) as err:
        raise HTTPException(422, f"CSV nav derīgs: {err}")
    service().store.audit(service().tenant, actor, "import_csv", None, {"file": file.filename})
    persist(service().store)
    return stats


def _alert() -> dict:
    """Instant alerts after an import. Never lets a Telegram problem fail the import."""
    svc = service()
    try:
        chat_id = telegram.get_setting(svc.store, svc.tenant, "telegram_chat_id")
        token = telegram.bot_token() if chat_id is not None else None
        return alerts.notify(svc, telegram.Telegram(token) if token else None, chat_id)
    except Exception as err:
        logging.getLogger("pacik_agent").warning("alerts failed: %s", type(err).__name__)
        return {"error": type(err).__name__}


@app.post("/api/v1/import/pacik-submissions")
def import_submissions(value: bool = True, actor: str = Depends(require_token)):
    try:
        stats = service().run_import(PacikSubmissionsSource(), value=value)
    except Exception as err:
        logging.getLogger("pacik_agent").exception("submissions import failed")
        raise HTTPException(502, f"PACIK.LV pieteikumus neizdevās nolasīt: {type(err).__name__}")
    stats["alerts"] = _alert()
    persist(service().store)
    return stats


@app.post("/internal/import/pacik-submissions", include_in_schema=False)
def scheduled_import_submissions(request: Request, force: bool = False):
    """Every 15 minutes (Cloud Scheduler). Skips the full Firestore scan when nothing new arrived."""
    verify_scheduler(request)
    svc = service()
    source = PacikSubmissionsSource()
    marker = source.change_marker()
    if not force and marker == telegram.get_setting(svc.store, svc.tenant, "pacik_import_marker"):
        return {"skipped": "no_changes"}
    stats = svc.run_import(source)
    telegram.set_setting(svc.store, svc.tenant, "pacik_import_marker", marker)
    stats["alerts"] = _alert()
    persist(svc.store)
    logging.getLogger("pacik_agent").info("pacik import: %s",
                                          {k: v for k, v in stats.items() if not isinstance(v, list)})
    return {k: v for k, v in stats.items() if k != "problems"}


@app.post("/api/v1/rescore")
def rescore(value: bool = False, actor: str = Depends(require_token)):
    count = service().rescore(value=value)
    persist(service().store)
    return {"rescored": count}


def verify_scheduler(request: Request):
    """Only the configured Cloud Scheduler service account may call /internal/* (Google-signed OIDC)."""
    invoker = os.environ.get("SCHEDULER_INVOKER") or os.environ.get("RETENTION_INVOKER")
    service_url = os.environ.get("SERVICE_URL", "").rstrip("/")
    if not invoker or not service_url:
        raise HTTPException(404, "Not Found")
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        raise HTTPException(401, "Missing token")
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token
    try:
        claims = id_token.verify_oauth2_token(header[7:], google_requests.Request(),
                                              audience=service_url + request.url.path)
    except Exception:
        raise HTTPException(401, "Invalid token")
    if claims.get("email") != invoker or not claims.get("email_verified"):
        raise HTTPException(403, "Forbidden")


@app.post("/internal/retention", include_in_schema=False)
def run_retention(request: Request, dry_run: bool = False):
    verify_scheduler(request)
    report = retention.run(service().store, dry_run=dry_run)
    if not dry_run and report["deleted"]:
        persist(service().store)
    return report


def _import_sscom() -> dict:
    stats = service().run_import(SsComRssSource())
    stats["alerts"] = _alert()
    persist(service().store)
    return stats


@app.post("/api/v1/import/sscom")
def import_sscom(actor: str = Depends(require_token)):
    return _import_sscom()


@app.post("/internal/import/sscom", include_in_schema=False)
def scheduled_import_sscom(request: Request):
    verify_scheduler(request)
    stats = _import_sscom()
    logging.getLogger("pacik_agent").info("ss.com import: %s",
                                          {k: v for k, v in stats.items() if not isinstance(v, list)})
    return stats


MAX_FEED_BYTES = 2_000_000


class FeedsIn(BaseModel):
    feeds: dict[str, str] = Field(max_length=20)


@app.post("/api/v1/import/sscom-feeds")
def import_sscom_feeds(body: FeedsIn, actor: str = Depends(require_token)):
    """RSS XML fetched by the agent's own computer (ss.com does not answer Cloud Run).

    Only known feed paths are accepted, and the XML is parsed here with the same code
    as a direct fetch, so the uploader stays a dumb pipe.
    """
    from .sscom import DEFAULT_FEEDS
    unknown = [name for name in body.feeds if name not in DEFAULT_FEEDS]
    if unknown:
        raise HTTPException(422, f"Nezināmas plūsmas: {unknown[:3]}")
    for name, xml in body.feeds.items():
        if len(xml.encode()) > MAX_FEED_BYTES or "<!DOCTYPE" in xml[:2000].upper() or "<!ENTITY" in xml.upper():
            raise HTTPException(422, f"Plūsma {name} nav derīga.")
    feeds = dict(body.feeds)
    source = SsComRssSource(feeds=list(feeds), fetch=lambda url: feeds[_feed_of(url)].encode(), pause_s=0)
    stats = service().run_import(source)
    stats["gaps"] = monitor.record_feeds(service().store, service().tenant, feeds)
    service().store.audit(service().tenant, actor, "import_sscom_push", None, {"feeds": len(feeds)})
    stats["alerts"] = _alert()
    persist(service().store)
    return {k: v for k, v in stats.items() if k != "problems"} | {"problems": len(stats["problems"])}


# ------------------------------------------------------------ ss.com pages + Gemini (PC-driven)

MAX_PAGE_CHARS = 3_000_000
_ai: dict = {}


def _gemini() -> gemini.Gemini:
    if "client" not in _ai:
        _ai["client"] = gemini.Gemini()
    return _ai["client"]


@app.get("/api/v1/sscom/work")
def sscom_work(limit: int = Query(enrich.PAGES_PER_RUN, ge=1, le=50), actor: str = Depends(require_token)):
    """Which ss.com advert pages the owner's PC should read now."""
    return {"items": enrich.work(service(), limit), "pause_s": 5}


class PageIn(BaseModel):
    listing_id: int
    url: str = Field(max_length=300)
    html: str = Field(max_length=MAX_PAGE_CHARS)


@app.post("/api/v1/sscom/page")
def sscom_page_in(body: PageIn, actor: str = Depends(require_token)):
    try:
        result = enrich.ingest_page(service(), body.listing_id, body.url, body.html)
    except KeyError:
        raise HTTPException(404, "Nav atrasts")
    if not result.get("photos_wanted"):
        _alert()  # nothing more is coming for this advert: stage 2 can go now
    persist(service().store)
    return result


class PhotoIn(BaseModel):
    url: str = Field(max_length=300)
    data: str = Field(max_length=2_100_000)  # base64 of <= 1.5 MB


class PhotosIn(BaseModel):
    listing_id: int
    photos: list[PhotoIn] = Field(max_length=enrich.MAX_PHOTOS)


@app.post("/api/v1/sscom/photos")
def sscom_photos(body: PhotosIn, actor: str = Depends(require_token)):
    try:
        result = enrich.analyse(service(), body.listing_id, [p.model_dump() for p in body.photos], _gemini())
    except KeyError:
        raise HTTPException(404, "Nav atrasts")
    except ValueError as err:
        raise HTTPException(422, str(err))
    _alert()
    persist(service().store)
    return result


@app.get("/api/v1/ext/work")
def ext_work(limit: int = Query(3, ge=1, le=10), actor: str = Depends(require_token)):
    """tirgusdati.lv history / kadastrakarte.lv building pages the owner's PC should read now."""
    return {"items": extsources.work(service(), limit), "pause_s": extsources.PAUSE_S}


class ExtPageIn(BaseModel):
    listing_id: int
    source: str = Field(max_length=20)
    url: str = Field(max_length=400)
    html: str = Field(max_length=MAX_PAGE_CHARS)


@app.post("/api/v1/ext/page")
def ext_page(body: ExtPageIn, actor: str = Depends(require_token)):
    try:
        result = extsources.ingest(service(), body.listing_id, body.source, body.url, body.html)
    except KeyError:
        raise HTTPException(404, "Nav atrasts")
    except ValueError as err:
        raise HTTPException(422, str(err))
    persist(service().store)
    return result


@app.post("/api/v1/sscom/done")
def sscom_done(actor: str = Depends(require_token)):
    """End of a PC run: send alerts for what changed, save once more."""
    result = _alert()
    persist(service().store)
    return {"alerts": result}


@app.post("/api/v1/leads/{listing_id}/strategy")
def lead_strategy(listing_id: int, actor: str = Depends(require_token)):
    _card_or_404(listing_id)
    result = enrich.strategy(service(), listing_id, _gemini(), force=True)
    persist(service().store)
    if result["status"] == "error":
        raise HTTPException(502, "Zvana plānu neizdevās sagatavot. Mēģini vēlāk.")
    return result | {"card": service().card(listing_id)}


@app.get("/api/v1/ai/usage")
def ai_usage(actor: str = Depends(require_token)):
    return enrich.usage(service().store, service().tenant)


@app.get("/api/v1/scoring/weights")
def get_weights(actor: str = Depends(require_token)):
    svc = service()
    return {"weights": scoring.weights(svc.store, svc.tenant), "defaults": scoring.DEFAULT_WEIGHTS,
            "labels": scoring.CRITERIA_LV}


class WeightsIn(BaseModel):
    weights: dict[str, float]


@app.put("/api/v1/scoring/weights")
def put_weights(body: WeightsIn, actor: str = Depends(require_token)):
    svc = service()
    unknown = set(body.weights) - set(scoring.DEFAULT_WEIGHTS)
    if unknown or any(not 0 <= v <= 50 for v in body.weights.values()):
        raise HTTPException(422, "Nederīgi svari (zināmi kritēriji, 0–50 punkti).")
    telegram.set_setting(svc.store, svc.tenant, "lead_score_weights", body.weights)
    svc.store.audit(svc.tenant, actor, "weights_changed", None, body.weights)
    count = svc.rescore(value=False)
    persist(svc.store)
    return {"weights": scoring.weights(svc.store, svc.tenant), "rescored": count}


@app.get("/api/v1/insights/outcomes")
def outcome_insights(actor: str = Depends(require_token)):
    svc = service()
    return outcomes.report(svc.store, svc.tenant, scoring.weights(svc.store, svc.tenant))


def _feed_of(url: str) -> str:
    from .sscom import BASE
    return url.removeprefix(BASE).removesuffix("/rss/")


# ------------------------------------------------------------ morning plan / Telegram

def _bot() -> telegram.Telegram:
    token = telegram.bot_token()
    if not token:
        raise HTTPException(409, "Telegram bots vēl nav pievienots (Secret Manager: telegram-bot-token).")
    return telegram.Telegram(token)


TOP_CARDS = 5


def _send_plan() -> dict:
    svc = service()
    chat_id = telegram.get_setting(svc.store, svc.tenant, "telegram_chat_id")
    if chat_id is None:
        return {"sent": 0, "reason": "Telegram nav savienots"}
    plan = daily_plan.build(svc)
    messages = daily_plan.render(plan)
    bot = _bot()
    for text in messages:
        bot.send(chat_id, text)
    # The best few as full cards with buttons; they count as alerted so they are not repeated today.
    top = [c for c in plan["priority"] if c["priority"] == "HOT"][:TOP_CARDS]
    for card in top:
        bot.send(chat_id, alerts.card_text(card), buttons=telegram.lead_buttons(card["id"]))
    with svc.store.tx() as conn:
        conn.executemany("INSERT OR IGNORE INTO alerts_sent (tenant_id, key, kind, listing_id, at, delivered) "
                         "VALUES (?,?, 'hot', ?, datetime('now'), 1)",
                         [(svc.tenant, f"hot:{c['id']}", c["id"]) for c in top])
    messages += [""] * len(top)
    svc.store.audit(svc.tenant, "daily_plan", "telegram_sent", None, {"messages": len(messages)})
    persist(svc.store)
    return {"sent": len(messages)}


@app.get("/api/v1/daily-plan")
def daily_plan_preview(actor: str = Depends(require_token)):
    messages = daily_plan.render(daily_plan.build(service()))
    return {"messages": messages}


@app.get("/api/v1/telegram/status")
def telegram_status(actor: str = Depends(require_token)):
    svc = service()
    return {"bot_configured": bool(telegram.bot_token()),
            "linked": telegram.get_setting(svc.store, svc.tenant, "telegram_chat_id") is not None}


@app.post("/api/v1/telegram/link")
def telegram_link(actor: str = Depends(require_token)):
    svc = service()
    result = telegram.start_link(svc.store, svc.tenant, _bot())
    persist(svc.store)
    return result


@app.post("/api/v1/telegram/link/confirm")
def telegram_link_confirm(actor: str = Depends(require_token)):
    svc = service()
    try:
        result = telegram.confirm_link(svc.store, svc.tenant, _bot())
    except telegram.TelegramError as err:
        raise HTTPException(502, str(err))
    if result["linked"]:
        svc.store.audit(svc.tenant, actor, "telegram_linked")
    persist(svc.store)
    return result


@app.post("/api/v1/telegram/unlink")
def telegram_unlink(actor: str = Depends(require_token)):
    svc = service()
    telegram.set_setting(svc.store, svc.tenant, "telegram_chat_id", None)
    svc.store.audit(svc.tenant, actor, "telegram_unlinked")
    persist(svc.store)
    return {"linked": False}


@app.post("/api/v1/telegram/send-plan")
def telegram_send_now(actor: str = Depends(require_token)):
    try:
        return _send_plan()
    except telegram.TelegramError as err:
        raise HTTPException(502, str(err))


@app.post("/internal/daily-plan", include_in_schema=False)
def scheduled_daily_plan(request: Request):
    verify_scheduler(request)
    result = _send_plan()
    logging.getLogger("pacik_agent").info("daily plan: %s", result)
    return result


def _send_evening() -> dict:
    svc = service()
    chat_id = telegram.get_setting(svc.store, svc.tenant, "telegram_chat_id")
    if chat_id is None:
        return {"sent": 0, "reason": "Telegram nav savienots"}
    messages = daily_plan.evening(svc)
    bot = _bot()
    for text in messages:
        bot.send(chat_id, text)
    svc.store.audit(svc.tenant, "evening_report", "telegram_sent", None, {"messages": len(messages)})
    persist(svc.store)
    return {"sent": len(messages)}


@app.post("/internal/report/evening", include_in_schema=False)
def scheduled_evening(request: Request):
    verify_scheduler(request)
    result = _send_evening()
    logging.getLogger("pacik_agent").info("evening report: %s", result)
    return result


@app.get("/api/v1/report/evening")
def evening_preview(actor: str = Depends(require_token)):
    return {"messages": daily_plan.evening(service())}


@app.get("/api/v1/sellers/review")
def sellers_review(seller_class: str = Query("AGENT_LIKELY"), limit: int = Query(100, ge=1, le=500),
                   actor: str = Depends(require_token)):
    """Adverts per seller class with the reasons, to check the filter's mistakes."""
    from . import sellers
    if seller_class not in sellers.CLASSES:
        raise HTTPException(422, "Nezināma klase")
    cards = service().leads(source="ss_com", include_agents=True, seller_class=seller_class, order="newest",
                            limit=limit, status="")
    return [{"id": c["id"], "url": c["url"], "address": c["address"], "segment": c["segment_label"],
             "seller_class": c["seller_class"], "reasons": c["seller_reasons"]} for c in cards]


class SellerIn(BaseModel):
    seller_class: str = Field(pattern="^(OWNER_CONFIRMED|OWNER_LIKELY|AGENT_CONFIRMED|AGENT_LIKELY|UNKNOWN)$")


@app.post("/api/v1/leads/{listing_id}/seller")
def set_seller(listing_id: int, body: SellerIn, actor: str = Depends(require_token)):
    """The agent corrects the filter: the manual class always wins."""
    from . import sellers
    svc = service()
    _card_or_404(listing_id)
    sellers.set_manual(svc.store, svc.tenant, listing_id, body.seller_class, actor)
    svc.store.audit(svc.tenant, actor, "seller_class", listing_id, {"class": body.seller_class})
    svc.rescore([listing_id], value=False)
    persist(svc.store)
    return svc.card(listing_id)


@app.get("/api/v1/monitor/status")
def monitor_status(actor: str = Depends(require_token)):
    svc = service()
    return monitor.stats(svc.store, svc.tenant) | {
        "feeds": telegram.get_setting(svc.store, svc.tenant, "feed_state") or {}}


def _on_button(listing_id: int, action: str) -> str:
    """A press on a Telegram lead card. CRM: only a draft; Pipedrive still needs approval in the dashboard."""
    svc = service()
    card = svc.card(listing_id)
    if card is None:
        return "Īpašums vairs nav datubāzē."
    if action == "crm":
        if not (card.get("contact") or {}).get("phone"):
            return "Ievadi tālruni kartītē panelī (no ss.com sludinājuma), tad sagatavo CRM ierakstu."
        try:
            check = crm.lookup(svc.store, card, _crm_client())
            crm.create_draft(svc.store, svc.tenant, card, check, "telegram")
        except ValueError as err:
            return str(err)
        except crm.CrmError:
            return "Pipedrive nav sasniedzams — mēģini panelī."
        return "CRM melnraksts izveidots — apstiprini panelī sadaļā “CRM”."
    svc.record_outcome(listing_id, action, None, "telegram")
    return f"Atzīmēts: {CONTACT_OUTCOMES[action]}"


def _poll_telegram() -> dict:
    svc = service()
    token = telegram.bot_token()
    if not token:
        return {"skipped": "no_bot"}
    bot = telegram.Telegram(token)
    result = telegram.poll(svc.store, svc.tenant, bot, _on_button, lambda text: commands.handle(svc, text))
    chat_id = telegram.get_setting(svc.store, svc.tenant, "telegram_chat_id")
    warning = monitor.watchdog(svc.store, svc.tenant)
    if warning and chat_id is not None:
        bot.send(chat_id, warning)
    result["watchdog"] = bool(warning)
    try:
        result["profiles"] = enrich.refresh_profiles(svc)  # VZD cadastre profile before the stage-2 card
    except Exception as err:  # never let the profile step stop alerts
        logging.getLogger("pacik_agent").warning("profile refresh failed: %s", err)
    result["alerts"] = _alert()  # stage-2 follow-ups whose analysis will not come (timeouts)
    if result["updates"] or warning or (result["alerts"] or {}).get("new") or result.get("profiles"):
        persist(svc.store)
    return result


@app.post("/internal/telegram/poll", include_in_schema=False)
def scheduled_telegram_poll(request: Request):
    verify_scheduler(request)
    return _poll_telegram()


@app.post("/api/v1/telegram/poll")
def telegram_poll_now(actor: str = Depends(require_token)):
    try:
        return _poll_telegram()
    except telegram.TelegramError as err:
        raise HTTPException(502, str(err))


# ------------------------------------------------------------ Pipedrive (approval-based)

def _crm_client():
    token = crm.api_token()
    return crm.Pipedrive(token) if token else None


def _card_or_404(listing_id: int) -> dict:
    card = service().card(listing_id)
    if card is None:
        raise HTTPException(404, "Nav atrasts")
    return card


@app.get("/api/v1/crm/status")
def crm_status(actor: str = Depends(require_token)):
    return {"mode": crm.mode(), "token_configured": bool(crm.api_token()),
            "drafts": len(crm.actions(service().store, service().tenant, "draft"))}


@app.get("/api/v1/leads/{listing_id}/crm")
def crm_lookup(listing_id: int, actor: str = Depends(require_token)):
    try:
        return crm.lookup(service().store, _card_or_404(listing_id), _crm_client())
    except crm.CrmError as err:
        raise HTTPException(502, str(err))


class ContactIn(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    phone: str = Field(min_length=6, max_length=30)


@app.post("/api/v1/leads/{listing_id}/contact")
def set_contact(listing_id: int, body: ContactIn, actor: str = Depends(require_token)):
    try:
        card = service().set_contact(listing_id, body.name, body.phone, actor)
    except KeyError:
        raise HTTPException(404, "Nav atrasts")
    except ValueError as err:
        raise HTTPException(422, str(err))
    persist(service().store)
    return card


class DraftIn(BaseModel):
    due: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    note: str | None = Field(default=None, max_length=1000)


@app.post("/api/v1/leads/{listing_id}/crm/draft")
def crm_draft(listing_id: int, body: DraftIn, actor: str = Depends(require_token)):
    from datetime import date
    svc = service()
    card = _card_or_404(listing_id)
    try:
        check = crm.lookup(svc.store, card, _crm_client())
        draft = crm.create_draft(svc.store, svc.tenant, card, check, actor,
                                 date.fromisoformat(body.due) if body.due else None, body.note)
    except crm.CrmError as err:
        raise HTTPException(502, str(err))
    except ValueError as err:
        raise HTTPException(409, str(err))
    persist(svc.store)
    return draft


@app.get("/api/v1/crm/actions")
def crm_actions(status: str | None = Query(None, pattern="^(draft|simulated|sent|rejected)$"),
                actor: str = Depends(require_token)):
    return crm.actions(service().store, service().tenant, status)


@app.post("/api/v1/crm/actions/{action_id}/approve")
def crm_approve(action_id: int, actor: str = Depends(require_token)):
    svc = service()
    try:
        result = crm.execute(svc.store, svc.tenant, action_id, _crm_client(), actor)
    except KeyError:
        raise HTTPException(404, "Nav atrasts")
    except ValueError as err:
        raise HTTPException(409, str(err))
    except crm.CrmError as err:
        persist(svc.store)
        raise HTTPException(502, str(err))
    persist(svc.store)
    return result


@app.post("/api/v1/crm/actions/{action_id}/reject")
def crm_reject(action_id: int, actor: str = Depends(require_token)):
    try:
        result = crm.reject(service().store, service().tenant, action_id, actor)
    except KeyError:
        raise HTTPException(404, "Nav atrasts")
    persist(service().store)
    return result
