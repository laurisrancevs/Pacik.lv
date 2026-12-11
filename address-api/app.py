import csv
import html
import io
import re
import logging
import os
import sqlite3
import json
import time
from collections import deque
from datetime import datetime, date
from contextlib import asynccontextmanager

from fastapi import FastAPI, Query, HTTPException, Request, Path
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse, Response
from fastapi.middleware.cors import CORSMiddleware
from google.cloud import storage

import address_search
import crm
import data_refresh
import market
import retention
import property_models
import property_profile
import flats
import areas
import area_pages
import property_areas
import property_area_pages


# --------------------------------------------------
# CONFIG
# --------------------------------------------------

BUCKET = "pacik-lv-address-data"
FILE = "aw_eka.csv"
BUILDINGS_DB_FILE = "buildings.db"
BUILDINGS_DB_PATH = "/tmp/buildings.db"
TRANSACTIONS_FILE = "transactions/TG.csv"
SS_MARKET_FILE = "market/ss_listings.csv"
CADASTRE_FEATURES_FILE = "cadastre/property_features.csv"
CADASTRE_DB_FILE = "cadastre/cadastre.db"
CADASTRE_DB_PATH = "/tmp/cadastre.db"

addresses = []
address_index = address_search.AddressSearch([])
transactions = []
ss_listings = []
price_index = {}
house_model = None
land_model = None
address_locator = None
apartment_sales_geo = None
area_stats = {"end": None, "areas": {}}
house_area_stats = {"end": None, "areas": {}}
land_area_stats = {"end": None, "areas": {}}
cadastre_features = {}



def parse_float(value):
    try:
        return float(str(value).strip().replace(" ", "").replace(",", "."))
    except (TypeError, ValueError):
        return None
address_coordinates = {}
address_coordinates_without_postcode = {}

# Without this, INFO lines (startup counts, CRM and retention reports) never reach Cloud Logging.
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)


# --------------------------------------------------
# MARKET PRICE INDEX (time adjustment)
# --------------------------------------------------
# Comparable sales span 2016-2026. Without a time adjustment, older sales pull
# estimates down (backtest: median bias -15%). The index is the median price/m2
# of eligible apartment sales per region and calendar quarter. Valuations only
# read quarters that ended before the valuation date's quarter, so the index
# never uses information from the future.

PRICE_INDEX_MIN_DEALS = 30
TIME_FACTOR_BOUNDS = (0.6, 2.0)


def market_region(address):
    return "riga" if ", rīga," in (address or "").casefold() else "other"


def quarter_of(day):
    return (day.year, (day.month - 1) // 3)


def previous_quarter(quarter):
    year, q = quarter
    return (year - 1, 3) if q == 0 else (year, q - 1)


def _parse_iso_date(value):
    try:
        return datetime.strptime((value or "").strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def build_price_index(rows):
    buckets = {}
    for row in rows:
        day = _parse_iso_date(row.get("Darījuma datums_DTG", ""))
        try:
            price = float(str(row.get("Darījuma summa_DTG", "")).replace(" ", "").replace(",", "."))
            area = float(str(row.get("Dzīvokļa platība_DTG", "")).replace(" ", "").replace(",", "."))
        except ValueError:
            continue
        if day is None or price <= 0 or area <= 0:
            continue
        ppm2 = price / area
        if not 300 <= ppm2 <= 10000:
            continue
        key = (market_region(row.get("Adreses standartpieraksts_DTG", "")), quarter_of(day))
        buckets.setdefault(key, []).append(ppm2)
    index = {}
    for key, values in buckets.items():
        if len(values) >= PRICE_INDEX_MIN_DEALS:
            values.sort()
            mid = len(values) // 2
            index[key] = values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2
    return index


def time_adjustment_factor(address, sale_date, as_of):
    """Multiplier that brings a past sale's price to the as-of date's market level."""
    if sale_date is None or not price_index:
        return 1.0
    region = market_region(address)
    # Reference level: up to two indexed quarters among the four quarters
    # before the as-of quarter. Never reach further back, or an old quarter
    # would silently become "today's" market level.
    reference_quarters = []
    quarter = previous_quarter(quarter_of(as_of))
    for _ in range(4):
        if (region, quarter) in price_index:
            reference_quarters.append(quarter)
            if len(reference_quarters) == 2:
                break
        quarter = previous_quarter(quarter)
    if not reference_quarters:
        return 1.0
    reference_level = sum(price_index[(region, q)] for q in reference_quarters) / len(reference_quarters)
    sale_quarter = quarter_of(sale_date)
    if sale_quarter >= reference_quarters[-1]:
        return 1.0
    sale_level = price_index.get((region, sale_quarter))
    if not sale_level:
        return 1.0
    low, high = TIME_FACTOR_BOUNDS
    return max(low, min(high, reference_level / sale_level))


# --------------------------------------------------
# LOAD DATA
# --------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    global area_stats, house_area_stats, land_area_stats, addresses, address_index, transactions, ss_listings, cadastre_features, address_coordinates, address_coordinates_without_postcode, price_index, house_model, land_model, address_locator, apartment_sales_geo

    try:
        client = storage.Client()
        bucket = client.bucket(BUCKET)

        # BUILDINGS DATABASE
        buildings_blob = bucket.blob(BUILDINGS_DB_FILE)
        buildings_blob.download_to_filename(BUILDINGS_DB_PATH)

        logger.info("Buildings DB lejupielādēta")

        # ADDRESS DATA
        address_blob = bucket.blob(FILE)
        address_raw = address_blob.download_as_bytes()
        address_decoded = address_raw.decode("utf-8-sig")

        address_reader = csv.DictReader(
            io.StringIO(address_decoded),
            delimiter=","
        )

        if not address_reader.fieldnames:
            raise ValueError(
                "Adrešu CSV failā nav atrastas kolonnas"
            )

        addresses = list(address_reader)
        address_index = address_search.AddressSearch(addresses)

        logger.info(
            "Ielādēti %s adrešu ieraksti",
            len(addresses)
        )

        # Build coordinate indexes once at startup. Valuation requests must not
        # rebuild or linearly scan all ~611k addresses for every comparable.
        address_coordinates = {}
        address_coordinates_without_postcode = {}

        for row in addresses:
            std = (row.get("STD", "") or "").casefold().strip()
            if not std:
                continue

            try:
                x_raw = str(row.get("KOORD_X", "") or "").strip().replace(" ", "").replace(",", ".")
                y_raw = str(row.get("KOORD_Y", "") or "").strip().replace(" ", "").replace(",", ".")
                if not x_raw or not y_raw:
                    continue
                coords = (float(x_raw), float(y_raw))
            except (ValueError, TypeError):
                continue

            address_coordinates[std] = coords
            address_coordinates_without_postcode[std.split(", lv-")[0]] = coords

        logger.info(
            "Izveidots koordinātu indekss %s adresēm",
            len(address_coordinates)
        )

        # TRANSACTION DATA
        # Prefer the historical VZD apartment dataset; never merge overlapping snapshots.
        # Deal files are refreshed weekly from data.gov.lv; the manifest names the current ones.
        data_manifest = data_refresh.load_manifest(bucket)
        logger.info("Data files: %s", {k: data_refresh.blob_name(data_manifest, k) for k in data_refresh.SOURCES})
        historical_blob = bucket.blob(data_refresh.blob_name(data_manifest, "apartment_deals"))
        transactions = []
        if historical_blob.exists(client):
            try:
                # Stream twice to exclude multi-row deals without retaining the raw CSV.
                from collections import Counter
                with historical_blob.open("rt", encoding="utf-8-sig", newline="") as stream:
                    reader = csv.DictReader(stream)
                    required = {"DeaId", "ObjType", "Std", "DeaAmount", "FlatTotalArea", "PregShareParts", "PregNrOfShares", "FlatCount"}
                    if not required.issubset(reader.fieldnames or []):
                        raise ValueError("Unexpected VZD historical schema")
                    counts = Counter(row["DeaId"] for row in reader)
                with historical_blob.open("rt", encoding="utf-8-sig", newline="") as stream:
                    for row in csv.DictReader(stream):
                        if (row["ObjType"] != "Dz" or not row["DeaId"]
                                or counts[row["DeaId"]] != 1
                                or row["FlatCount"] != "1"
                                or row["PregShareParts"] != "1"
                                or row["PregNrOfShares"] != "1"):
                            continue
                        transactions.append({
                            "Adreses standartpieraksts_DTG": row["Std"],
                            "Darījuma summa_DTG": row["DeaAmount"],
                            "Dzīvokļa platība_DTG": row["FlatTotalArea"],
                            "Darījuma datums_DTG": row.get("DeaDate", ""),
                            "Dzīvojamo telpu skaits_DTG": "",
                            "Zemākais stāvs_DTG": row.get("PregFloorMin", ""),
                            "(B) Ekspluatācijas uzsākšanas gads(saraksts)_DTG_Z_E": row.get("BuiExploitYear", ""),
                            "(B) Ārsienu un karkasu materiāls(saraksts)_DTG_Z_E": row.get("MaterialKind", ""),
                        })
                if not transactions:
                    raise ValueError("No eligible historical apartment sales")
                logger.info("Historical VZD apartment sales loaded: %s", len(transactions))
            except Exception:
                logger.exception("Historical VZD import failed; falling back to legacy data")
                transactions = []
        if not transactions:
            with bucket.blob(TRANSACTIONS_FILE).open("rt", encoding="utf-16", newline="") as stream:
                transactions = list(csv.DictReader(stream))
        logger.info("Ielādēti %s darījumu ieraksti", len(transactions))
        price_index = build_price_index(transactions)
        logger.info("Market price index: %s region-quarters", len(price_index))

        # Map and local price trend on the result page. Optional: valuation works without it.
        try:
            address_locator = market.AddressLocator(addresses, parse_float)
            apartment_sales_geo = market.apartment_sales_index(transactions, address_locator)
            logger.info("Located apartment sales for the market trend: %s",
                        sum(len(v) for v in apartment_sales_geo.cells.values()))
        except Exception:
            logger.exception("Market context could not be built; result page shows no map")
            address_locator = apartment_sales_geo = None

        # Apartment price pages per Rīga neighbourhood and town (/dzivoklu-cenas). Optional.
        try:
            area_stats = areas.build(transactions, address_locator)
            logger.info("Apartment price pages: %s areas, data to %s", len(area_stats["areas"]), area_stats["end"])
        except Exception:
            logger.exception("Area price pages could not be built")
            area_stats = {"end": None, "areas": {}}

        # House and land models. A failure here must not stop apartment valuation.
        try:
            address_latlon = address_locator.full if address_locator else {}
            with bucket.blob(data_refresh.blob_name(data_manifest, "house_deals")).open("rt", encoding="utf-8-sig", newline="") as deals_stream, \
                    bucket.blob(data_refresh.blob_name(data_manifest, "house_coords")).open("rt", encoding="utf-8-sig", newline="") as coords_stream:
                house_sales = property_models.load_house_sales(deals_stream, coords_stream, address_latlon)
                house_model = property_models.HouseModel(house_sales)
            with bucket.blob(data_refresh.blob_name(data_manifest, "land_deals")).open("rt", encoding="utf-8-sig", newline="") as deals_stream, \
                    bucket.blob(data_refresh.blob_name(data_manifest, "land_coords")).open("rt", encoding="utf-8-sig", newline="") as coords_stream:
                land_sales = property_models.load_land_sales(deals_stream, coords_stream)
                land_model = property_models.LandModel(land_sales)
            logger.info("House sales: %s; land sales: %s", house_model.engine.count,
                        sum(e.count for e in land_model.engines.values()))
            # House and land price pages (/maju-cenas, /zemes-cenas). Optional.
            try:
                neighbourhoods = areas.load_neighbourhoods()
                house_area_stats = property_areas.build_houses(house_sales, neighbourhoods)
                land_area_stats = property_areas.build_land(land_sales, neighbourhoods)
                logger.info("House price pages: %s; land price pages: %s",
                            len(house_area_stats["areas"]), len(land_area_stats["areas"]))
            except Exception:
                logger.exception("House/land price pages could not be built")
        except Exception:
            logger.exception("House/land models could not be loaded; apartments keep working")
            house_model = None
            land_model = None

        # SS.COM market layer is deliberately loaded from a cached canonical CSV.
        # We do not scrape SS.COM on every valuation request: this keeps PACIK fast,
        # auditable and resilient to third-party layout/rate-limit changes.
        ss_listings = []
        try:
            ss_blob = bucket.blob(SS_MARKET_FILE)
            if ss_blob.exists(client):
                ss_raw = ss_blob.download_as_bytes().decode("utf-8-sig")
                ss_reader = csv.DictReader(io.StringIO(ss_raw), delimiter=",")
                ss_listings = [row for row in ss_reader if row]
                logger.info("Ielādēti %s SS.COM tirgus ieraksti", len(ss_listings))
            else:
                logger.warning("SS.COM tirgus kešs vēl nav pieejams: %s", SS_MARKET_FILE)
        except Exception:
            logger.exception("Neizdevās ielādēt SS.COM tirgus kešu; VZD modelis turpina strādāt")
            ss_listings = []

        # Canonical VZD cadastral index built from the four official XML ZIPs (8.6 GB).
        # Valuations only report how many records it holds, so it is off by default:
        # downloading it added ~2 minutes to every cold start and ~9 GB of memory.
        # Set LOAD_CADASTRE_DB=1 to load it again.
        try:
            cad_db_blob = bucket.blob(CADASTRE_DB_FILE)
            if os.environ.get("LOAD_CADASTRE_DB") != "1":
                logger.info("Kadastra SQLite indekss netiek ielādēts (LOAD_CADASTRE_DB nav 1)")
            elif cad_db_blob.exists(client):
                cad_db_blob.download_to_filename(CADASTRE_DB_PATH)
                logger.info("Kadastra SQLite indekss ielādēts")
            elif os.path.exists(CADASTRE_DB_PATH):
                os.remove(CADASTRE_DB_PATH)
        except Exception:
            logger.exception("Neizdevās ielādēt Kadastra SQLite indeksu")

        # Enriched cadastral layer. A preprocessing job can join VZD Property,
        # Parcel, PremiseGroup, Encumbrance and Valuation datasets into this
        # compact address-keyed CSV. Missing enrichment must never stop valuation.
        cadastre_features = {}
        try:
            cad_blob = bucket.blob(CADASTRE_FEATURES_FILE)
            if cad_blob.exists(client):
                cad_raw = cad_blob.download_as_bytes().decode("utf-8-sig")
                cad_reader = csv.DictReader(io.StringIO(cad_raw), delimiter=",")
                for row in cad_reader:
                    key = (row.get("address", "") or "").casefold().strip()
                    if key:
                        cadastre_features[key] = row
                logger.info("Ielādēti %s bagātināti Kadastra ieraksti", len(cadastre_features))
            else:
                logger.warning("Kadastra bagātinājuma fails vēl nav pieejams: %s", CADASTRE_FEATURES_FILE)
        except Exception:
            logger.exception("Neizdevās ielādēt Kadastra bagātinājumu; pamatmodelis turpina strādāt")
            cadastre_features = {}

    except Exception:
        logger.exception(
            "Neizdevās ielādēt adrešu vai darījumu datus"
        )

        addresses = []
        transactions = []
        ss_listings = []
        cadastre_features = {}
        address_coordinates = {}
        address_coordinates_without_postcode = {}

    yield


# --------------------------------------------------
# FASTAPI
# --------------------------------------------------

app = FastAPI(
    title="PACIK.LV Address API",
    lifespan=lifespan
)


# --------------------------------------------------
# CORS
# --------------------------------------------------

app.add_middleware(
    CORSMiddleware,
    # The site on pacik.lv (and its redirects / Firebase default URL) calls this API from the browser.
    allow_origins=[
        "https://pacik.lv", "https://www.pacik.lv", "https://pacik-lv.web.app", "https://pacik-lv.firebaseapp.com",
        "https://pacik-address-api-581028202745.europe-west1.run.app",
        "http://localhost:8765", "http://127.0.0.1:8765",
    ],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# --------------------------------------------------
# DEBUG ENDPOINTS AND RATE LIMITING
# --------------------------------------------------
# Diagnostic endpoints expose raw data structure and allow bulk scraping of
# the transaction set; the public site only uses /search and /valuation.
# They answer 404 unless PACIK_DEBUG_ENDPOINTS=1 is set on the service.
DEBUG_PATHS = {
    "/sample", "/transaction-sample", "/transaction-columns", "/transactions/search",
    "/building-sample", "/building-info", "/address-coordinate-debug", "/address-debug",
    "/building-by-code", "/building-by-address", "/building-db-columns",
    "/building-material-stats",
}

# Per-instance sliding window per client IP. Not a global limit across Cloud
# Run instances, but enough to stop a single client from hammering the API.
RATE_LIMITS = {"/search": (120, 60.0), "/flats": (60, 60.0), "/valuation": (30, 60.0), "/api/v1/leads": (10, 60.0)}
_rate_buckets = {}


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


SECURITY_HEADERS = {
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "geolocation=(), camera=(), microphone=(), payment=()",
}


@app.middleware("http")
async def guard_requests(request: Request, call_next):
    path = request.url.path
    if path in DEBUG_PATHS and os.getenv("PACIK_DEBUG_ENDPOINTS") != "1":
        return JSONResponse(status_code=404, content={"detail": "Not Found"})

    limit_path = "/api/v1/leads" if path.startswith("/api/v1/leads/") else path
    limit = RATE_LIMITS.get(limit_path)
    if limit:
        max_requests, window = limit
        now = time.monotonic()
        key = (limit_path, _client_ip(request))
        bucket = _rate_buckets.setdefault(key, deque())
        while bucket and now - bucket[0] > window:
            bucket.popleft()
        if len(bucket) >= max_requests:
            return JSONResponse(
                status_code=429,
                content={"detail": {"code": "rate_limited", "message": "Pārāk daudz pieprasījumu. Lūdzu, mēģini pēc brīža."}},
                headers={"Retry-After": str(int(window))},
            )
        bucket.append(now)
        if len(_rate_buckets) > 50000:
            for stale_key in [k for k, v in _rate_buckets.items() if not v or now - v[-1] > window]:
                _rate_buckets.pop(stale_key, None)

    response = await call_next(request)
    for header, value in SECURITY_HEADERS.items():
        response.headers.setdefault(header, value)
    return response


STATIC_CACHE_HEADERS = {"Cache-Control": "public, max-age=604800"}


@app.get("/pacik-riga-hero.png", include_in_schema=False)
def pacik_riga_hero():
    # Kept for pages cached before the WebP switch.
    return FileResponse("/app/pacik-riga-hero.png", media_type="image/png", headers=STATIC_CACHE_HEADERS)


@app.get("/pacik-riga-hero.webp", include_in_schema=False)
def pacik_riga_hero_webp():
    return FileResponse("/app/pacik-riga-hero.webp", media_type="image/webp", headers=STATIC_CACHE_HEADERS)

@app.get("/privatums", response_class=HTMLResponse, include_in_schema=False)
def privacy_policy():
    return FileResponse("/app/privatums.html", media_type="text/html; charset=utf-8",
                        headers={"Cache-Control": "public, max-age=600"})


ROBOTS_TXT = """User-agent: *
Allow: /
Disallow: /api/
Disallow: /search
Disallow: /flats
Disallow: /valuation
Sitemap: https://pacik.lv/sitemap.xml
"""

SITEMAP_HEAD = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://pacik.lv/</loc><lastmod>2026-12-11</lastmod><changefreq>weekly</changefreq><priority>1.0</priority></url>
  <url><loc>https://pacik.lv/ru</loc><lastmod>2026-12-11</lastmod><changefreq>weekly</changefreq><priority>0.8</priority></url>
  <url><loc>https://pacik.lv/en</loc><lastmod>2026-12-11</lastmod><changefreq>weekly</changefreq><priority>0.6</priority></url>
  <url><loc>https://pacik.lv/privatums</loc><changefreq>yearly</changefreq><priority>0.3</priority></url>
"""


def sitemap_text():
    lines = [SITEMAP_HEAD]
    end = area_stats.get("end")
    if area_stats.get("areas") and end:
        lastmod = end.isoformat()
        lines.append(f"  <url><loc>https://pacik.lv/dzivoklu-cenas</loc><lastmod>{lastmod}</lastmod><changefreq>monthly</changefreq><priority>0.8</priority></url>\n")
        for path in sorted(area_stats["areas"]):
            lines.append(f"  <url><loc>https://pacik.lv/dzivoklu-cenas/{path}</loc><lastmod>{lastmod}</lastmod><changefreq>monthly</changefreq><priority>0.6</priority></url>\n")
    for base, stats in (("maju-cenas", house_area_stats), ("zemes-cenas", land_area_stats)):
        if stats.get("areas") and stats.get("end"):
            lastmod = stats["end"].isoformat()
            lines.append(f"  <url><loc>https://pacik.lv/{base}</loc><lastmod>{lastmod}</lastmod><changefreq>monthly</changefreq><priority>0.8</priority></url>\n")
            for path in sorted(stats["areas"]):
                lines.append(f"  <url><loc>https://pacik.lv/{base}/{path}</loc><lastmod>{lastmod}</lastmod><changefreq>monthly</changefreq><priority>0.6</priority></url>\n")
    lines.append("</urlset>\n")
    return "".join(lines)


# Google Search Console ownership file for https://pacik.lv/ (owner's account, 2026-12-11). Keep it:
# removing it un-verifies the property.
@app.get("/google276c4f9c3e9dd68d.html", include_in_schema=False)
def google_site_verification():
    return Response("google-site-verification: google276c4f9c3e9dd68d.html", media_type="text/html")


@app.get("/robots.txt", include_in_schema=False)
def robots_txt():
    return Response(ROBOTS_TXT, media_type="text/plain; charset=utf-8", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/sitemap.xml", include_in_schema=False)
def sitemap_xml():
    # Until the price pages are loaded (cold start) the sitemap is incomplete: never let the CDN keep that copy.
    complete = bool(area_stats.get("areas")) and bool(house_area_stats.get("areas")) and bool(land_area_stats.get("areas"))
    cache = "public, max-age=3600" if complete else "no-store"
    return Response(sitemap_text(), media_type="application/xml", headers={"Cache-Control": cache})


PAGE_CACHE = {"Cache-Control": "public, max-age=3600"}


@app.get("/dzivoklu-cenas", response_class=HTMLResponse, include_in_schema=False)
def area_index_page():
    if not area_stats.get("areas"):
        raise HTTPException(status_code=503, detail="Dati vēl tiek ielādēti")
    return HTMLResponse(area_pages.index_page(area_stats["areas"], area_stats["end"]), headers=PAGE_CACHE)


@app.get("/dzivoklu-cenas/{path:path}", response_class=HTMLResponse, include_in_schema=False)
def area_page(path: str):
    area = area_stats.get("areas", {}).get(path.strip("/"))
    if area is None:
        raise HTTPException(status_code=404, detail="Lapa nav atrasta")
    return HTMLResponse(area_pages.area_page(area, area_stats["end"], area_pages.nearby_for(area, area_stats["areas"])),
                        headers=PAGE_CACHE)


def _property_page(stats, path, index_fn, page_fn):
    if not stats.get("areas"):
        raise HTTPException(status_code=503, detail="Dati vēl tiek ielādēti")
    if not path:
        return HTMLResponse(index_fn(stats["areas"], stats["end"]), headers=PAGE_CACHE)
    area = stats["areas"].get(path.strip("/"))
    if area is None:
        raise HTTPException(status_code=404, detail="Lapa nav atrasta")
    return HTMLResponse(page_fn(area, stats["areas"], stats["end"]), headers=PAGE_CACHE)


@app.get("/maju-cenas", response_class=HTMLResponse, include_in_schema=False)
@app.get("/maju-cenas/{path:path}", response_class=HTMLResponse, include_in_schema=False)
def house_price_page(path: str = ""):
    return _property_page(house_area_stats, path, property_area_pages.house_index, property_area_pages.house_page)


@app.get("/zemes-cenas", response_class=HTMLResponse, include_in_schema=False)
@app.get("/zemes-cenas/{path:path}", response_class=HTMLResponse, include_in_schema=False)
def land_price_page(path: str = ""):
    return _property_page(land_area_stats, path, property_area_pages.land_index, property_area_pages.land_page)


@app.get("/consent.js", include_in_schema=False)
def consent_script():
    return FileResponse("/app/consent.js", media_type="text/javascript; charset=utf-8",
                        headers={"Cache-Control": "public, max-age=3600"})


@app.get("/pacik-share.jpg", include_in_schema=False)
def pacik_share_image():
    # 1200x630 link preview for Facebook, WhatsApp and others.
    return FileResponse("/app/pacik-share.jpg", media_type="image/jpeg", headers=STATIC_CACHE_HEADERS)

@app.get("/lauris.webp", include_in_schema=False)
def owner_photo():
    # The owner's photo on the contact and result steps (his own picture, 2026-12-11).
    return FileResponse("/app/lauris.webp", media_type="image/webp", headers=STATIC_CACHE_HEADERS)


# Valuation-flow A/B test (owner's request 2026-12-11). FLOW_VARIANT on the Cloud Run service:
# "A" = contacts before any price, "B" = rough price range before contacts, "split" = half and half.
# The page picks a variant per visit (kept in memory only, no cookie) and stores it with the lead.
@app.get("/api/v1/flow", include_in_schema=False)
def flow_config():
    mode = (os.environ.get("FLOW_VARIANT") or "A").strip().lower()
    mode = {"a": "A", "b": "B", "split": "split", "50": "split"}.get(mode, "A")
    return JSONResponse({"mode": mode}, headers={"Cache-Control": "public, max-age=300"})


# --------------------------------------------------
# HOME
# --------------------------------------------------
def short_restriction(name: str) -> str:
    """VZD encumbrance names are long legal texts; the result page shows a short phrase."""
    text = (name or "").casefold()
    zone = "aizsargjosl" in text or "aizsardzības zon" in text
    if "unesco" in text:
        return "UNESCO pasaules mantojuma " + ("aizsardzības zonā" if zone else "teritorijā")
    if "kultūras pieminek" in text:
        return "Kultūras pieminekļa aizsardzības zonā" if zone else "Kultūras piemineklis"
    if "applūst" in text or "plūdu" in text:
        return "Applūstošā teritorijā"
    if "servitūt" in text:
        return "Zemei noteikts servitūts (piemēram, ceļa)"
    if "kilovolt" in text or "augstspiediena" in text:
        return "Augstsprieguma līnijas vai cauruļvada aizsargjoslā"
    if "dzelzceļ" in text:
        return "Dzelzceļa aizsargjoslā"
    if "aerodrom" in text or "lidlauk" in text:
        return "Lidlauka aizsargjoslā"
    if "liegum" in text or "meža aizsargjosl" in text:
        return "Dabas aizsardzības teritorijā"
    if "ūdensobjekt" in text or "krasta kāp" in text:
        return "Ūdens vai krasta aizsargjoslā"
    if "piesārņot" in text:
        return "Piesārņotas vietas tuvumā"
    return name[:1].upper() + name[1:90]


def flat_premise(flat_code, building_code):
    """Cadastre premise group nr of the flat the user picked, only if it belongs to this building."""
    if not flat_code:
        return None
    try:
        f = flats.flat(flat_code)
    except Exception:
        logger.exception("flat lookup failed")
        return None
    if not f or (building_code and f["building"] != str(building_code)):
        return None
    return f.get("premise")


def public_profile(varis_code, kind: str, area=None, land_area=None, premise_nr=None) -> dict | None:
    """Building / flat / land facts from VZD cadastre for the result page, or None.

    Only register facts are shown; cadastral value is labelled as not a market value.
    Never raises: the valuation must not fail because of this block.
    """
    try:
        p = property_profile.profile(varis_code, kind, area=area, land_area=land_area, premise_nr=premise_nr)
    except Exception:
        logger.exception("property profile failed")
        return None
    if p.get("status") != "ok":
        return None
    b, flat, parcel = p.get("building") or {}, p.get("flat") or {}, p.get("parcel") or {}
    out = {"data_date": (p.get("data_built") or "")[:10] or None}
    if b and kind != "land":
        out["building"] = {k: b.get(k) for k in ("year", "floors", "area", "walls", "flats") if b.get(k)}
        if kind == "apartment":
            out["building"].pop("area", None)  # the whole building's area would confuse a flat owner
    if flat:
        out["flat"] = {k: flat.get(k) for k in ("area", "floor", "rooms") if flat.get(k)}
    if parcel and kind in ("house", "land"):
        out["parcel"] = {"area": parcel.get("area"),
                         "purpose": (parcel.get("purpose") or "").split(" (")[0] or None}
    cv = p.get("cadastral_value")
    if cv:
        out["cadastral_value"] = {"value": cv["value"], "of": cv["of"], "date": cv["date"]}
    notes = list(dict.fromkeys(short_restriction(r) for r in p.get("risks") or []))[:4]
    if kind == "house" and b.get("area") and area and abs(float(area) - b["area"]) / b["area"] > 0.15:
        notes.append(f"Norādītā mājas platība {float(area):g} m², kadastrā {b['area']:g} m²".replace(".", ","))
    if kind in ("house", "land") and parcel.get("area") and land_area and \
            abs(float(land_area) - parcel["area"]) / parcel["area"] > 0.10:
        notes.append(f"Norādītā zemes platība {float(land_area):g} m², kadastrā {parcel['area']:g} m²".replace(".", ","))
    out["notes"] = notes
    return out if len(out) > 2 else None


def get_building_by_varis_code(varis_code: str):
    con = sqlite3.connect(BUILDINGS_DB_PATH)
    con.row_factory = sqlite3.Row

    try:
        row = con.execute(
            "SELECT * FROM buildings WHERE varis_code = ?",
            (varis_code,)
        ).fetchone()

        if row is None:
            return None

        return dict(row)
    finally:
        con.close()


def get_cadastre_records(varis_code=None, cadastral_id=None, limit=30):
    if not os.path.exists(CADASTRE_DB_PATH):
        return []
    con = sqlite3.connect(CADASTRE_DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        if varis_code:
            rows = con.execute(
                "SELECT dataset,cadastral_id,varis_code,record_type,data_json FROM records WHERE varis_code=? LIMIT ?",
                (str(varis_code).strip(), limit),
            ).fetchall()
        elif cadastral_id:
            rows = con.execute(
                "SELECT dataset,cadastral_id,varis_code,record_type,data_json FROM records WHERE cadastral_id=? LIMIT ?",
                (str(cadastral_id).replace(" ","").replace("-",""), limit),
            ).fetchall()
        else:
            return []
        out = []
        for row in rows:
            item = dict(row)
            try:
                item["data"] = json.loads(item.pop("data_json"))
            except Exception:
                item["data"] = {}
                item.pop("data_json", None)
            out.append(item)
        return out
    finally:
        con.close()


def cadastre_index_stats():
    if not os.path.exists(CADASTRE_DB_PATH):
        return {"available": False, "records": 0}
    con = sqlite3.connect(CADASTRE_DB_PATH)
    try:
        total = con.execute("SELECT COUNT(*) FROM records").fetchone()[0]
        grouped = dict(con.execute("SELECT dataset,COUNT(*) FROM records GROUP BY dataset").fetchall())
        return {"available": True, "records": total, "datasets": grouped}
    finally:
        con.close()


INDEX_PATH = os.environ.get("PACIK_INDEX_PATH", "/app/index.html")

# Russian and English versions of the home page (owner's request 2026-12-11). Same page and same data;
# the server swaps the <head> texts and <html lang>, i18n.js translates the visible texts in the browser.
PAGE_LANGS = {
    "ru": {
        "locale": "ru_RU",
        "title": "Бесплатная оценка квартиры, дома и земли в Латвии | PACIK.LV",
        "description": "Бесплатный расчёт рыночной стоимости квартиры, дома или земли в Латвии по более чем 400 000 сделок, зарегистрированных VZD. Результат за 1 минуту.",
        "og_title": "Узнайте, за сколько можно продать вашу недвижимость!",
        "og_description": "Бесплатная оценка квартиры, дома или земли за 1 минуту — по реальным сделкам VZD.",
    },
    "en": {
        "locale": "en_GB",
        "title": "Free apartment, house and land valuation in Latvia | PACIK.LV",
        "description": "Free market value estimate for an apartment, house or land in Latvia, based on over 400,000 transactions registered by VZD. Result in 1 minute.",
        "og_title": "Find out how much you can sell your property for!",
        "og_description": "Free apartment, house or land valuation in 1 minute — based on real VZD transactions.",
    },
}


def localized_index(page, lang):
    """Swap <html lang>, title, description, canonical and Open Graph texts for /ru or /en."""
    meta = PAGE_LANGS[lang]
    url = f"https://pacik.lv/{lang}"
    page = page.replace('<html lang="lv">', f'<html lang="{lang}">', 1)
    page = re.sub(r"<title>[^<]*</title>", lambda m: f"<title>{html.escape(meta['title'])}</title>", page, count=1)
    page = re.sub(r'<meta name="description" content="[^"]*">',
                  lambda m: f'<meta name="description" content="{html.escape(meta["description"])}">', page, count=1)
    page = page.replace('<link rel="canonical" href="https://pacik.lv/">', f'<link rel="canonical" href="{url}">', 1)
    page = page.replace('<meta property="og:locale" content="lv_LV">', f'<meta property="og:locale" content="{meta["locale"]}">', 1)
    page = re.sub(r'<meta property="og:title" content="[^"]*">',
                  lambda m: f'<meta property="og:title" content="{html.escape(meta["og_title"])}">', page, count=1)
    page = re.sub(r'<meta property="og:description" content="[^"]*">',
                  lambda m: f'<meta property="og:description" content="{html.escape(meta["og_description"])}">', page, count=1)
    page = page.replace('<meta property="og:url" content="https://pacik.lv/">', f'<meta property="og:url" content="{url}">', 1)
    return page


def _serve_index(lang=None):
    try:
        with open(INDEX_PATH, "r", encoding="utf-8") as page:
            content = page.read()
    except Exception:
        logger.exception("PACIK frontend index.html could not be served")
        raise HTTPException(status_code=503, detail="PACIK.LV frontend is temporarily unavailable")
    return HTMLResponse(content=localized_index(content, lang) if lang else content, status_code=200)


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def home():
    return _serve_index()


@app.get("/ru", response_class=HTMLResponse, include_in_schema=False)
def home_ru():
    return _serve_index("ru")


@app.get("/en", response_class=HTMLResponse, include_in_schema=False)
def home_en():
    return _serve_index("en")


@app.get("/i18n.js", include_in_schema=False)
def i18n_script():
    return FileResponse(os.environ.get("PACIK_I18N_PATH", "/app/i18n.js"), media_type="text/javascript; charset=utf-8",
                        headers={"Cache-Control": "public, max-age=3600"})

@app.get("/api")
def api_status():
    return {
        "status": "ok",
        "service": "PACIK.LV Address API",
        "loaded_records": len(addresses),
        "transaction_records": len(transactions),
        "ss_market_records": len(ss_listings),
        "cadastre_feature_records": len(cadastre_features),
        "cadastre_index": cadastre_index_stats()
    }


# --------------------------------------------------
# HEALTH
# --------------------------------------------------

@app.get("/health")
def health():
    return {
        "status": "ok",
        "loaded_records": len(addresses),
        "columns": (
            list(addresses[0].keys())
            if addresses
            else []
        ),
        "transaction_records": len(transactions),
        "transaction_columns": (
            list(transactions[0].keys())
            if transactions
            else []
        )
    }


# --------------------------------------------------
# ADDRESS SEARCH
# --------------------------------------------------

@app.get("/search")
def search_address(
    q: str = Query(min_length=3)
):
    if not addresses:
        raise HTTPException(
            status_code=503,
            detail="Adrešu dati nav ielādēti"
        )

    results = address_index.search(q[:200])
    typed_flat = address_search.flat_part(q[:200])
    if typed_flat is not None and results:
        # "Brīvības iela 40-13": the flats of the best matching building first, then the buildings.
        try:
            results = (flats.suggestions(results[0], typed_flat) + results)[:10]
        except Exception:
            logger.exception("flat suggestions failed")
    return {
        "query": q,
        "results": results
    }


@app.get("/flats")
def list_flats(building: str = Query(min_length=6, max_length=12, pattern=r"^\d+$")):
    """Flat numbers of one building (`object_code` from /search), with register area and floor."""
    try:
        items = flats.flats_in_building(building)
    except Exception:
        logger.exception("flat lookup failed")
        items = None
    if items is None:
        return JSONResponse({"building": building, "available": False, "flats": []})
    return JSONResponse({"building": building, "available": True, "flats": items},
                        headers={"Cache-Control": "public, max-age=86400"})


# --------------------------------------------------
# ADDRESS SAMPLE
# --------------------------------------------------

@app.get("/sample")
def sample():
    if not addresses:
        raise HTTPException(
            status_code=503,
            detail="Adrešu dati nav ielādēti"
        )

    return {
        "columns": list(addresses[0].keys())
    }


# --------------------------------------------------
# TRANSACTION SAMPLE
# --------------------------------------------------

@app.get("/transaction-sample")
def transaction_sample():
    if not transactions:
        raise HTTPException(
            status_code=503,
            detail="Darījumu dati nav ielādēti"
        )

    return {
        "count": len(transactions),
        "first": transactions[0]
    }


# --------------------------------------------------
# TRANSACTION COLUMNS
# --------------------------------------------------

@app.get("/transaction-columns")
def transaction_columns():
    if not transactions:
        raise HTTPException(
            status_code=503,
            detail="Darījumu dati nav ielādēti"
        )

    return {
        "column_count": len(transactions[0].keys()),
        "columns": list(transactions[0].keys())
    }


# --------------------------------------------------
# TRANSACTION SEARCH
# --------------------------------------------------

@app.get("/transactions/search")
def search_transactions(
    q: str = Query(min_length=3)
):
    if not transactions:
        raise HTTPException(
            status_code=503,
            detail="Darījumu dati nav ielādēti"
        )

    query = q.casefold().strip()
    results = []

    for row in transactions:
        address = (
            row.get(
                "Adreses standartpieraksts_DTG",
                ""
            )
            or ""
        )

        if query in address.casefold():
            results.append({
                "address": address,
                "date": row.get(
                    "Darījuma datums_DTG",
                    ""
                ),
                "price": row.get(
                    "Darījuma summa_DTG",
                    ""
                ),
                "apartment_area": row.get(
                    "Dzīvokļa platība_DTG",
                    ""
                ),
                "total_area": row.get(
                    "Telpu grupas kopplatība_DTG",
                    ""
                ),
                "rooms": row.get(
                    "Dzīvojamo telpu skaits_DTG",
                    ""
                ),
                "floor": row.get(
                    "Zemākais stāvs_DTG",
                    ""
                ),
                "building_year": row.get(
                    "(B) Ekspluatācijas uzsākšanas gads(saraksts)_DTG_Z_E",
                    ""
                )
            })

            if len(results) >= 20:
                break

    return {
        "query": q,
        "count": len(results),
        "results": results
    }


# --------------------------------------------------
# BUILDING SAMPLE
# --------------------------------------------------

@app.get("/building-sample")
def building_sample():
    if not transactions:
        raise HTTPException(
            status_code=503,
            detail="Darījumu dati nav ielādēti"
        )

    results = []

    for row in transactions[:100]:
        results.append({
            "address": row.get(
                "Adreses standartpieraksts_DTG",
                ""
            ),
            "building_year": row.get(
                "(B) Ekspluatācijas uzsākšanas gads(saraksts)_DTG_Z_E",
                ""
            ),
            "wall_material": row.get(
                "(B) Ārsienu un karkasu materiāls(saraksts)_DTG_Z_E",
                ""
            ),
            "floors": row.get(
                "(B) Virszemes stāvu skaits_DTG_Z_E",
                ""
            )
        })

    return {
        "results": results
    }


# --------------------------------------------------
# BUILDING INFO
# --------------------------------------------------

@app.get("/building-info")
def building_info(
    q: str = Query(min_length=3)
):
    if not transactions:
        raise HTTPException(
            status_code=503,
            detail="Darījumu dati nav ielādēti"
        )

    query = q.casefold().strip().rstrip(",")
    results = []

    for row in transactions:
        address = (
            row.get(
                "Adreses standartpieraksts_DTG",
                ""
            )
            or ""
        )

        address_normalized = address.casefold().strip()

        # Adresei jāsākas precīzi ar meklēto ielu + mājas numuru.
        if not address_normalized.startswith(query):
            continue

        # Neļaujam "100" sakrist ar "100A", "100B", "1000" utt.
        remaining = address_normalized[len(query):]

        if remaining:
            first_char = remaining[0]

            # Pēc precīza mājas numura sagaidām komatu.
            # Piemēram: "Brīvības iela 100, Rīga..."
            if first_char != ",":
                continue

        results.append({
            "address": address,
            "building_year": row.get(
                "(B) Ekspluatācijas uzsākšanas gads(saraksts)_DTG_Z_E",
                ""
            ),
            "wall_material": row.get(
                "(B) Ārsienu un karkasu materiāls(saraksts)_DTG_Z_E",
                ""
            ),
            "floors": row.get(
                "(B) Virszemes stāvu skaits_DTG_Z_E",
                ""
            )
        })

        if len(results) >= 20:
            break

    return {
        "query": q,
        "count": len(results),
        "results": results
    }

# --------------------------------------------------
# VALUATION
# --------------------------------------------------

HOUSE_TYPES = {"privātmāja", "privatmaja", "house"}
LAND_TYPES = {"zeme", "land"}


def resolve_address_row(q, city):
    """City-aware lookup of the address register row for 'street number' + city/parish."""
    query_address = q.casefold().strip()
    city_key = city.casefold().strip()
    for address_row in addresses:
        std_address = (address_row.get("STD", "") or "").casefold().strip()
        if not std_address.startswith(query_address + ","):
            continue
        parts = [part.strip() for part in std_address.split(",")]
        if city_key in parts[1:]:
            return address_row
    return None


def round_value(value):
    step = 100 if value < 20000 else 500 if value < 200000 else 1000
    return int(round(value / step) * step)


def market_context(lat, lon, comparables, trend_index, show_address):
    """Map points and local price trend for the result page; never breaks a valuation."""
    if not (lat and lon):
        return None
    try:
        locate = address_locator.locate if address_locator else (lambda _address: None)
        return {
            "target": {"lat": round(lat, 5), "lon": round(lon, 5)},
            "comparables": market.map_points(comparables, locate, show_address),
            "trend": market.local_trend(trend_index, lat, lon, date.today()) if trend_index else None,
        }
    except Exception:
        logger.exception("Market context failed")
        return None


def value_house_or_land(q, area, city, is_house, land_area, land_type):
    model = house_model if is_house else land_model
    if model is None:
        raise HTTPException(status_code=503, detail={"code": "model_unavailable",
                                                     "message": "Māju un zemes dati nav ielādēti"})
    if not is_house:
        land_type = (land_type or "").strip().lower()
        if land_type not in property_models.LAND_GROUPS:
            raise HTTPException(status_code=422, detail={"code": "land_type_required",
                                                         "message": "Norādi zemes veidu."})

    row = resolve_address_row(q, city)
    lat = parse_float(row.get("DD_N")) if row else None
    lon = parse_float(row.get("DD_E")) if row else None
    if not (lat and lon):
        raise HTTPException(status_code=404, detail={"code": "address_not_found",
                                                     "message": "Adrese nav atrasta adrešu reģistrā."})

    today = date.today()
    building = None
    if is_house:
        year = wear = None
        varis_code = (row.get("KODS", "") or "").strip()
        building = get_building_by_varis_code(varis_code) if varis_code else None
        if building and "dzīvoj" in f"{building.get('building_name') or ''} {building.get('use_kind') or ''}".casefold():
            year = parse_float(building.get("exploit_year"))
            wear = property_models.wear_percent(str(building.get("depreciation") or ""))
        else:
            building = None
        result = model.value(lat, lon, area, land_area, today, year=year, wear=wear)
        method = "house_comparables_v1"
    else:
        result = model.value(lat, lon, land_type, area, today)
        method = "land_comparables_v1"

    if not result:
        raise HTTPException(status_code=422, detail={
            "code": "insufficient_comparables",
            "message": "Nav pietiekami daudz salīdzināmo darījumu tuvumā."})

    estimate = result["estimated_value"]
    spread = result["range_percent"]
    response = {
        "_varis_code": (row.get("KODS", "") or "").strip() or None,  # for the profile; removed before sending
        "address": row.get("STD"),
        "property_type": "Privātmāja" if is_house else "Zeme",
        "estimated_value": round_value(estimate),
        "estimated_min": round_value(estimate * (1 - spread)),
        "estimated_max": round_value(estimate * (1 + spread)),
        "average_price_per_m2": round(result["unit_price"], 2),
        "comparable_count": result["comparable_count"],
        "confidence": result["confidence"],
        "range_percent": spread,
        "search_radius_m": result["search_radius_m"],
        "median_distance_m": result["median_distance_m"],
        "size_elasticity": result["size_elasticity"],
        "selection_method": method,
        "valuation_date": today.isoformat(),
        "comparables": result["comparables"],
        "market": market_context(lat, lon, result["comparables"],
                                 (model.engine if is_house else model.engines[land_type]).index,
                                 show_address=False),
        "disclaimer": "Automātisks informatīvs aprēķins, nav sertificēts vērtējums.",
    }
    if is_house:
        response["land_area"] = land_area
        response["target_building"] = building and {
            "exploit_year": building.get("exploit_year"), "depreciation": building.get("depreciation"),
            "material": building.get("material"), "area": building.get("area")}
    else:
        response["land_type"] = land_type
        response["average_price_per_ha"] = round(result["unit_price"] * 10000)
        if land_type == "forest":
            response["note"] = "Meža vērtību būtiski nosaka koksnes krāja, kuras darījumu datos nav."
    return response


@app.get("/valuation")
def valuation(
    q: str = Query(min_length=3),
    area: float = Query(gt=0),
    city: str = Query(min_length=2),
    property_type: str = Query(default="Dzīvoklis"),
    land_area: float | None = Query(default=None, gt=0, le=10_000_000),
    land_type: str | None = Query(default=None, max_length=20),
    flat_code: str | None = Query(default=None, max_length=12, pattern=r"^\d+$"),
):
    kind = property_type.casefold().strip()
    if kind in HOUSE_TYPES or kind in LAND_TYPES:
        response = value_house_or_land(q, area, city, kind in HOUSE_TYPES, land_area, land_type)
        response["property_profile"] = public_profile(
            response.pop("_varis_code", None), "house" if kind in HOUSE_TYPES else "land", area, land_area)
        return response

    if not transactions:
        raise HTTPException(
            status_code=503,
            detail="Darījumu dati nav ielādēti"
        )

    # Pašreizējais modelis ir trenēts/veidots no dzīvokļu darījumu laukiem.
    # Neļaujam māju, zemes vai komercīpašumu ievadi kļūdaini novērtēt kā dzīvokli.
    if property_type.casefold().strip() not in {"dzīvoklis", "dzivoklis", "apartment"}:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "unsupported_property_type",
                "message": "Automātiskais modelis šobrīd droši atbalsta dzīvokļus."
            }
        )

    # Atrodam ēku pēc ievadītās adreses
    target_building = None
    target_varis_code = ""

    query_address = q.casefold().strip()

    # The same street and number exists in many towns ("Rīgas iela 50" is in
    # 29 settlements), so the address must also match the requested city or
    # parish. Without a city match we leave the target unresolved rather than
    # valuing a property in another town.
    target_address_row = None
    city_key = city.casefold().strip()
    for address_row in addresses:
        std_address = (address_row.get("STD", "") or "").casefold().strip()
        if not std_address.startswith(query_address + ","):
            continue
        parts = [part.strip() for part in std_address.split(",")]
        if city_key in parts[1:]:
            target_address_row = address_row
            break

    if target_address_row is None and addresses:
        # An address that is not in the VZD register must not get a street-name-only estimate.
        raise HTTPException(status_code=404, detail={
            "code": "address_not_found", "message": "Adrese nav atrasta adrešu reģistrā."})

    if target_address_row is not None:
        target_varis_code = (target_address_row.get("KODS", "") or "").strip()

    if target_varis_code:
        target_building = get_building_by_varis_code(target_varis_code)

    # Safety guard: an address code can sometimes resolve to a non-residential
    # building (for example a school) even though the user is valuing an
    # apartment. Never return a confident apartment valuation from such a
    # mismatch.
    if target_building:
        building_name = (
            target_building.get("building_name", "") or ""
        ).casefold()
        use_kind = (
            target_building.get("use_kind", "") or ""
        ).casefold()

        residential_markers = (
            "dzīvojam",
            "dzīvok",
        )
        is_residential = any(
            marker in building_name or marker in use_kind
            for marker in residential_markers
        )

        if not is_residential:
            # buildings.db keeps one building per address code, and for ~22% of
            # apartment sales that is an ancillary building on the same parcel
            # (shed, garage, cellar). If VZD has registered apartment sales at
            # this exact address, the address is evidently residential: use the
            # apartment building's attributes from the latest such sale instead
            # of the ancillary building's.
            address_prefixes = (query_address + " -", query_address + ",")
            city_needle = city.casefold().strip()
            address_sales = []
            for row in transactions:
                sale_address = (row.get("Adreses standartpieraksts_DTG", "") or "").casefold().strip()
                if sale_address.startswith(address_prefixes) and city_needle in sale_address:
                    address_sales.append(row)
            if address_sales:
                latest_sale = max(
                    address_sales,
                    key=lambda row: row.get("Darījuma datums_DTG", "") or "",
                )
                target_building = {
                    "varis_code": target_varis_code,
                    "building_name": "Dzīvojamā māja (no VZD dzīvokļu darījumiem)",
                    "use_kind": "Dzīvokļu māja",
                    "exploit_year": latest_sale.get("(B) Ekspluatācijas uzsākšanas gads(saraksts)_DTG_Z_E", ""),
                    "material": latest_sale.get("(B) Ārsienu un karkasu materiāls(saraksts)_DTG_Z_E", ""),
                    "source": "apartment_transactions",
                    "ancillary_building_name": target_building.get("building_name"),
                }
                is_residential = True

        if not is_residential:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "building_type_mismatch",
                    "message": (
                        "Adrese ir atrasta, bet VZD piesaistītā ēka nav "
                        "dzīvojamā ēka. Automātisks dzīvokļa vērtējums "
                        "netiek veikts, lai nerādītu maldinošu cenu."
                    ),
                    "target_varis_code": target_varis_code,
                    "building_name": target_building.get("building_name"),
                    "use_kind": target_building.get("use_kind"),
                },
            )

    city_query = city.casefold().strip()

    query_parts = q.strip().rsplit(" ", 1)

    street_query = query_parts[0].casefold().strip()

    house_number = ""

    if len(query_parts) == 2:
        house_number = query_parts[1].casefold().strip()

    # --------------------------------------------------
    # PALĪGFUNKCIJAS
    # --------------------------------------------------

    def parse_number(value):
        if value is None:
            return None

        try:
            value = str(value).strip()

            if not value:
                return None

            return float(
                value
                .replace(" ", "")
                .replace(",", ".")
            )

        except (ValueError, TypeError):
            return None

    def collect_ss_market_signal():
        """Return asking-price signal from cached SS.COM listings, never a sold-price substitute."""
        if not ss_listings:
            return None

        candidates = []
        target_coords = address_coordinates_without_postcode.get(query_address)
        for row in ss_listings:
            listing_city = (row.get("city", "") or "").casefold().strip()
            if listing_city and city_query not in listing_city:
                continue

            listing_area = parse_number(row.get("area"))
            listing_price = parse_number(row.get("price"))
            listing_ppm2 = parse_number(row.get("price_per_m2"))
            if listing_area is None:
                continue
            if listing_area < area * 0.70 or listing_area > area * 1.30:
                continue
            if listing_ppm2 is None and listing_price and listing_area > 0:
                listing_ppm2 = listing_price / listing_area
            if listing_ppm2 is None or listing_ppm2 < 300 or listing_ppm2 > 10000:
                continue

            # Prefer same street/building. Otherwise require coordinates within 2 km.
            listing_address = (row.get("address", "") or "").casefold().strip()
            same_building = bool(house_number and listing_address.startswith(f"{street_query} {house_number}"))
            same_street = listing_address.startswith(street_query + " ")
            distance_m = None
            if not same_street and target_coords is not None:
                try:
                    lx = parse_number(row.get("x"))
                    ly = parse_number(row.get("y"))
                    if lx is not None and ly is not None:
                        distance_m = ((lx-target_coords[0])**2 + (ly-target_coords[1])**2)**0.5
                except Exception:
                    distance_m = None
                if distance_m is None or distance_m > 2000:
                    continue

            quality = 3 if same_building else (2 if same_street else 1)
            candidates.append((quality, float(listing_ppm2)))

        if len(candidates) < 3:
            return None
        candidates.sort(key=lambda x: x[0], reverse=True)
        values = sorted(v for _, v in candidates[:20])
        mid = len(values)//2
        median = values[mid] if len(values)%2 else (values[mid-1]+values[mid])/2
        return {"median_price_per_m2": round(median,2), "count": len(values)}

    def make_comparable(row, area_tolerance=0.20):
        address = (
            row.get(
                "Adreses standartpieraksts_DTG",
                ""
            )
            or ""
        )

        price = parse_number(
            row.get(
                "Darījuma summa_DTG",
                ""
            )
        )

        apartment_area = parse_number(
            row.get(
                "Dzīvokļa platība_DTG",
                ""
            )
        )

        if price is None or apartment_area is None:
            return None

        if price <= 0 or apartment_area <= 0:
            return None

        if (
            apartment_area < area * (1.0 - area_tolerance)
            or apartment_area > area * (1.0 + area_tolerance)
        ):
            return None

        price_per_m2 = price / apartment_area

        if price_per_m2 < 300 or price_per_m2 > 10000:
            return None

        time_factor = time_adjustment_factor(
            address,
            _parse_iso_date(row.get("Darījuma datums_DTG", "")),
            date.today(),
        )

        return {
            "address": address,
            "price": price,
            "area": apartment_area,
            "price_per_m2": round(
                price_per_m2 * time_factor,
                2
            ),
            "price_per_m2_at_sale": round(price_per_m2, 2),
            "time_factor": round(time_factor, 4),
            "date": row.get(
                "Darījuma datums_DTG",
                ""
            ),
            "rooms": row.get(
                "Dzīvojamo telpu skaits_DTG",
                ""
            ),
            "floor": row.get(
                "Zemākais stāvs_DTG",
                ""
            ),
            "building_year": row.get(
                "(B) Ekspluatācijas uzsākšanas gads(saraksts)_DTG_Z_E",
                ""
            ),
            "building_material": row.get(
                "(B) Ārsienu un karkasu materiāls(saraksts)_DTG_Z_E",
                ""
            )
        }

    def normalize_material(value):
        """Map VZD and transaction material labels to broad comparable groups."""
        material = (value or "").casefold().strip()

        if not material:
            return ""

        if "vieglbeton" in material:
            return "lightweight_concrete"
        if "dzelzsbeton" in material or "beton" in material:
            return "concrete"
        if "ķieģe" in material or "mūr" in material or "akmens" in material:
            return "masonry"
        if "koka" in material or material == "koks":
            return "wood"

        return material

    def is_duplicate(item, items):
        return any(
            existing["address"] == item["address"]
            and existing["price"] == item["price"]
            and existing["area"] == item["area"]
            and existing["date"] == item["date"]
            for existing in items
        )


    def parse_transaction_date(value):
        """Parse known TG transaction date formats without guessing ambiguous dates."""
        raw = (value or "").strip()
        if not raw:
            return None

        for fmt in ("%Y-%m-%d", "%Y.%m.%d", "%d.%m.%Y", "%d/%m/%Y"):
            try:
                return datetime.strptime(raw[:10], fmt).date()
            except ValueError:
                pass
        return None

    def recency_weight(item):
        """Give recent registered sales more influence while retaining older evidence."""
        transaction_date = parse_transaction_date(item.get("date"))
        if transaction_date is None:
            return 0.70

        age_days = max(0, (date.today() - transaction_date).days)
        age_months = age_days / 30.4375

        if age_months <= 6:
            return 1.00
        if age_months <= 12:
            return 0.90
        if age_months <= 24:
            return 0.75
        if age_months <= 36:
            return 0.60
        return 0.45

    # --------------------------------------------------
    # 1. MEKLĒJAM KONKRĒTAJĀ MĀJĀ
    # --------------------------------------------------

    building_comparables = []

    if house_number:
        target_address_start = (
            f"{street_query} {house_number}"
        )

        for row in transactions:
            address = (
                row.get(
                    "Adreses standartpieraksts_DTG",
                    ""
                )
                or ""
            )

            address_normalized = (
                address.casefold().strip()
            )

            if city_query not in address_normalized:
                continue

            if not address_normalized.startswith(
                target_address_start
            ):
                continue

            remaining = address_normalized[
                len(target_address_start):
            ]

            if remaining and not (
                remaining.startswith(",")
                or remaining.startswith(" -")
            ):
                continue

            item = make_comparable(row)

            if item is None:
                continue

            if not is_duplicate(
                item,
                building_comparables
            ):
                building_comparables.append(item)

    # --------------------------------------------------
    # 2. PAKĀPENISKA SALĪDZINĀMO ATLASE TAJĀ PAŠĀ IELĀ
    # --------------------------------------------------

    # Hierarhija:
    #   A) tā pati ēka;
    #   B) tā pati iela, tas pats materiāls, ēkas vecums ±5 gadi;
    #   C) ja datu vēl par maz, tā pati iela, tas pats materiāls,
    #      ēkas vecums ±20 gadi.
    #
    # Plašāku apkaimes līmeni nepievienojam, kamēr datos nav drošas
    # apkaimes/ģeogrāfiskās sasaistes. Tas ir apzināti konservatīvi.

    for item in building_comparables:
        item["selection_tier"] = "same_building"

    street_comparables = []

    def collect_street_comparables(max_year_difference):
        for row in transactions:
            address = (
                row.get(
                    "Adreses standartpieraksts_DTG",
                    ""
                )
                or ""
            )
            address_normalized = address.casefold().strip()

            # Require the actual street name at the beginning of the address,
            # rather than accepting an arbitrary substring match.
            if not address_normalized.startswith(street_query + " "):
                continue

            if city_query not in address_normalized:
                continue

            item = make_comparable(row)
            if item is None:
                continue

            if target_building:
                target_year_local = parse_number(
                    target_building.get("exploit_year")
                )
                comparable_year = parse_number(
                    item.get("building_year")
                )

                if target_year_local and comparable_year:
                    if abs(target_year_local - comparable_year) > max_year_difference:
                        continue

                target_material = normalize_material(
                    target_building.get("material", "")
                )
                comparable_material = normalize_material(
                    item.get("building_material", "")
                )

                if target_material and comparable_material:
                    if target_material != comparable_material:
                        continue

            if is_duplicate(item, building_comparables):
                continue
            if is_duplicate(item, street_comparables):
                continue

            item["selection_tier"] = (
                "same_street_strict"
                if max_year_difference <= 5
                else "same_street_relaxed"
            )
            street_comparables.append(item)

    if len(building_comparables) < 5:
        collect_street_comparables(5)

    if len(building_comparables) + len(street_comparables) < 5:
        collect_street_comparables(20)

    # --------------------------------------------------
    # 3. ĢEOGRĀFISKĀ TUVUMA SAGATAVOŠANA
    # --------------------------------------------------

    # Coordinate indexes are built once during application startup.
    # Lookup is O(1) instead of rebuilding/scanning ~611k addresses per request.
    target_coordinates = None
    if target_address_row is not None:
        target_coordinates = address_coordinates.get(
            (target_address_row.get("STD", "") or "").casefold().strip()
        )

    def distance_to_target(address):
        if target_coordinates is None:
            return None

        normalized = (address or "").casefold().strip()
        # VZD transaction addresses may contain an apartment suffix before the city.
        import re
        normalized = re.sub(r" - [^,]+(?=,)", "", normalized, count=1)
        coords = address_coordinates.get(normalized)

        if coords is None:
            coords = address_coordinates_without_postcode.get(
                normalized.split(", lv-")[0]
            )

        if coords is None:
            return None

        dx = coords[0] - target_coordinates[0]
        dy = coords[1] - target_coordinates[1]
        return round((dx * dx + dy * dy) ** 0.5)

    # --------------------------------------------------
    # 4. TUVUMĀ ESOŠU LĪDZĪGU ĒKU DARĪJUMI
    # --------------------------------------------------

    nearby_comparables = []

    def collect_nearby_comparables(max_distance_m, max_year_difference=10, require_material=True, tier_name=None, area_tolerance=0.20):
        """Pakāpeniski paplašina ģeogrāfisko loku, saglabājot ēkas līdzību."""
        if target_coordinates is None:
            return

        for row in transactions:
            address = row.get("Adreses standartpieraksts_DTG", "") or ""
            address_normalized = address.casefold().strip()

            if city_query not in address_normalized:
                continue

            item = make_comparable(row, area_tolerance=area_tolerance)
            if item is None:
                continue

            distance_m = distance_to_target(address)
            if distance_m is None or distance_m > max_distance_m:
                continue

            if is_duplicate(item, building_comparables):
                continue
            if is_duplicate(item, street_comparables):
                continue
            if is_duplicate(item, nearby_comparables):
                continue

            if target_building:
                target_year_local = parse_number(target_building.get("exploit_year"))
                comparable_year = parse_number(item.get("building_year"))
                if target_year_local and comparable_year:
                    if abs(target_year_local - comparable_year) > max_year_difference:
                        continue

                if require_material:
                    target_material = normalize_material(target_building.get("material", ""))
                    comparable_material = normalize_material(item.get("building_material", ""))
                    if target_material and comparable_material and target_material != comparable_material:
                        continue

            item["distance_m"] = distance_m
            item["selection_tier"] = tier_name or f"nearby_{max_distance_m}m"
            nearby_comparables.append(item)

    def evidence_count():
        return len(building_comparables) + len(street_comparables) + len(nearby_comparables)

    # A) ļoti līdzīgas ēkas 500 m rādiusā
    if evidence_count() < 5:
        collect_nearby_comparables(500, 10, True, "nearby_500m_strict", 0.20)

    # B) ļoti līdzīgas ēkas 1 km rādiusā
    if evidence_count() < 5:
        collect_nearby_comparables(1000, 15, True, "nearby_1000m_strict", 0.25)

    # C) plašāks apkaimes loks: līdz 2 km, līdzīgs vecums un materiāls
    if evidence_count() < 5:
        collect_nearby_comparables(2000, 25, True, "nearby_2000m_similar", 0.35)

    # D) pēdējais drošais fallback: līdz 3 km, līdzīga vecuma dzīvojamās ēkas.
    # Materiāls drīkst atšķirties, bet šiem darījumiem būs zemāks svars.
    if evidence_count() < 3:
        collect_nearby_comparables(3000, 35, False, "nearby_3000m_fallback", 0.45)

    # E) Sparse-data fallback for unusual/large apartments:
    # widen to 5 km and ±50% area, but keep only valid apartment transactions.
    # These receive a strong tier penalty and therefore cannot dominate stronger evidence.
    if evidence_count() < 3:
        collect_nearby_comparables(5000, 50, False, "nearby_5000m_sparse", 0.50)

    # --------------------------------------------------
    # SAKĀRTOJAM PĒC LĪDZĪBAS
    # --------------------------------------------------
    # Darījumi konkrētajā mājā vienmēr paliek ar augstāko prioritāti.
    # Citu tās pašas ielas māju darījumus kārtojam pēc ēkas vecuma
    # un dzīvokļa platības līdzības, nevis CSV faila nejaušās secības.

    target_year = None
    if target_building:
        target_year = parse_number(
            target_building.get("exploit_year")
        )

    def similarity_score(item, same_building=False):
        comparable_year = parse_number(
            item.get("building_year")
        )

        area_difference = abs(item["area"] - area) / area
        area_score = max(0.0, 1.0 - area_difference / 0.20)

        if target_year is not None and comparable_year is not None:
            year_difference = abs(target_year - comparable_year)
            year_score = max(0.0, 1.0 - year_difference / 20.0)
        else:
            year_score = 0.25

        # Area is the strongest apartment-level signal in the data we have.
        # Building age adds context; an exact-building transaction gets a
        # substantial bonus because location/building quality match exactly.
        score = (
            area_score * 0.60
            + year_score * 0.40
            + (1.0 if same_building else 0.0)
        )

        return round(score, 4)

    for item in building_comparables:
        item["similarity_score"] = similarity_score(
            item,
            same_building=True
        )

    for item in street_comparables:
        item["similarity_score"] = similarity_score(item)

    for item in nearby_comparables:
        base_score = similarity_score(item)
        distance_m = item.get("distance_m") or 3000
        distance_score = max(0.0, 1.0 - distance_m / 3000.0)

        tier_penalty = {
            "nearby_500m_strict": 1.00,
            "nearby_1000m_strict": 0.92,
            "nearby_2000m_similar": 0.82,
            "nearby_3000m_fallback": 0.68,
            "nearby_5000m_sparse": 0.52,
        }.get(item.get("selection_tier"), 0.75)

        item["similarity_score"] = round(
            (base_score * 0.82 + distance_score * 0.18) * tier_penalty,
            4
        )

    building_comparables.sort(
        key=lambda item: item["similarity_score"],
        reverse=True
    )
    street_comparables.sort(
        key=lambda item: item["similarity_score"],
        reverse=True
    )
    nearby_comparables.sort(
        key=lambda item: item["similarity_score"],
        reverse=True
    )

    # --------------------------------------------------
    # APVIENOJAM SALĪDZINĀMOS
    # --------------------------------------------------

    comparable = (
        building_comparables
        + street_comparables
        + nearby_comparables
    )

    if len(comparable) < 3:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "insufficient_comparables",
                "message": "Drošam automātiskam vērtējumam nav vismaz 3 piemērotu salīdzināmo darījumu.",
                "comparable_count": len(comparable)
            }
        )

    # --------------------------------------------------
    # IZMETAM CENU EKSTRĒMUS
    # --------------------------------------------------

    prices_per_m2 = sorted(
        item["price_per_m2"]
        for item in comparable
    )

    median_index = len(prices_per_m2) // 2

    if len(prices_per_m2) % 2 == 0:
        median_price_per_m2 = (
            prices_per_m2[median_index - 1]
            + prices_per_m2[median_index]
        ) / 2
    else:
        median_price_per_m2 = (
            prices_per_m2[median_index]
        )

    filtered_comparable = []

    for item in comparable:
        if (
            item["price_per_m2"]
            >= median_price_per_m2 * 0.65
            and item["price_per_m2"]
            <= median_price_per_m2 * 1.35
        ):
            filtered_comparable.append(item)

    if len(filtered_comparable) >= 3:
        comparable = filtered_comparable

    # --------------------------------------------------
    # IEROBEŽOJAM SALĪDZINĀMO SKAITU
    # --------------------------------------------------

    comparable = comparable[:20]

    # --------------------------------------------------
    # APRĒĶINS
    # --------------------------------------------------

    # Weighted estimate: the most similar transactions influence the
    # valuation more than weaker comparables. Keep a small minimum weight so
    # valid filtered transactions still contribute without dominating.
    for item in comparable:
        item["recency_weight"] = recency_weight(item)

    # Exact-building transactions are the strongest evidence. A transaction in
    # the same building also captures micro-location, construction and common-area
    # quality better than a merely nearby sale. Very close area matches get an
    # additional anchor bonus; nearby/fallback sales stabilize rather than override it.
    weights = []
    for item in comparable:
        base_weight = max(item.get("similarity_score", 0.0), 0.10) * item.get("recency_weight", 0.70)
        if item.get("selection_tier") == "same_building":
            area_gap = abs(item["area"] - area) / area
            exact_area_bonus = 1.75 if area_gap <= 0.05 else (1.35 if area_gap <= 0.10 else 1.10)
            base_weight *= 2.25 * exact_area_bonus
        weights.append(base_weight)
    total_weight = sum(weights)

    average_price_per_m2 = sum(
        item["price_per_m2"] * weight
        for item, weight in zip(comparable, weights)
    ) / total_weight

    estimated_value = (
        average_price_per_m2 * area
    )

    # Current asking prices are a secondary market-temperature signal, not transactions.
    # When at least 3 cached comparable SS.COM listings exist, allow only a conservative
    # correction: 15% influence, capped to +/-8% of the VZD transaction-based estimate.
    ss_market = collect_ss_market_signal()
    transaction_estimated_value = estimated_value
    ss_adjustment_percent = 0.0
    if ss_market:
        asking_ppm2 = ss_market["median_price_per_m2"]
        raw_ratio = (asking_ppm2 / average_price_per_m2) - 1.0
        ss_adjustment_percent = max(-0.08, min(0.08, raw_ratio * 0.15))
        estimated_value = transaction_estimated_value * (1.0 + ss_adjustment_percent)

    # --------------------------------------------------
    # STATISTIKA + UZTICAMĪBA
    # --------------------------------------------------

    building_count = sum(
        1
        for item in comparable
        if item in building_comparables
    )

    nearby_count = sum(
        1
        for item in comparable
        if item in nearby_comparables
    )

    street_count = (
        len(comparable) - building_count - nearby_count
    )

    comparable_count = len(comparable)
    broad_fallback_count = sum(
        1 for item in comparable
        if item.get("selection_tier") in {"nearby_2000m_similar", "nearby_3000m_fallback", "nearby_5000m_sparse"}
    )
    average_similarity = (
        sum(item.get("similarity_score", 0.0) for item in comparable)
        / comparable_count
    )

    # Confidence reflects the evidence behind the estimate, not a guarantee
    # of the final sale price. Exact-building transactions are especially
    # valuable because location and building quality match directly.
    confidence_points = 0

    if comparable_count >= 10:
        confidence_points += 2
    elif comparable_count >= 5:
        confidence_points += 1

    if building_count >= 3:
        confidence_points += 2
    elif building_count >= 1:
        confidence_points += 1

    if average_similarity >= 1.20:
        confidence_points += 2
    elif average_similarity >= 0.70:
        confidence_points += 1

    if broad_fallback_count > 0:
        confidence_points = min(confidence_points, 4)

    # Kadastra enrichment improves evidence quality and transparency. We deliberately
    # do not turn cadastral value, encumbrances or parcel facts into an arbitrary
    # price multiplier before they are calibrated against actual sale transactions.
    cadastre_record = cadastre_features.get(query_address)
    indexed_cadastre = get_cadastre_records(varis_code=target_varis_code) if target_varis_code else []
    cadastre_evidence = {
        "available": bool(cadastre_record),
        "valuation": None,
        "encumbrances": None,
        "premise_group": None,
        "parcel": None,
        "indexed_records": len(indexed_cadastre),
        "datasets": sorted({item.get("dataset") for item in indexed_cadastre if item.get("dataset")}),
    }
    if cadastre_record:
        cadastre_evidence["valuation"] = parse_number(
            cadastre_record.get("universal_cadastral_value")
            or cadastre_record.get("cadastral_value")
        )
        cadastre_evidence["encumbrances"] = cadastre_record.get("encumbrances") or None
        cadastre_evidence["premise_group"] = cadastre_record.get("premise_group_code") or None
        cadastre_evidence["parcel"] = cadastre_record.get("parcel_code") or None

    # Range half-widths are the median absolute error per confidence level from
    # the 2026-12-05 backtest (2,000 sales, 2025-11..2026-10; docs/VALUATION_MODEL.md),
    # so about half of actual sale prices fall inside the shown range. The old
    # ±5/8/12% ranges contained the actual price in only ~20% of sales.
    if confidence_points >= 5:
        confidence = "high"
        confidence_label = "Augsta"
        range_percent = 0.15
    elif confidence_points >= 3:
        confidence = "medium"
        confidence_label = "Vidēja"
        range_percent = 0.20
    else:
        confidence = "low"
        confidence_label = "Zema"
        range_percent = 0.30

    estimated_min = estimated_value * (1.0 - range_percent)
    estimated_max = estimated_value * (1.0 + range_percent)

    # --------------------------------------------------
    # ATBILDE
    # --------------------------------------------------

    target_latlon = (None, None)
    if address_locator and target_address_row is not None:
        target_latlon = address_locator.locate(target_address_row.get("STD")) or (None, None)

    response = {
        "query": q,
        "city": city,
        "area": area,
        "target_building": target_building,
        "target_varis_code": target_varis_code or None,
        "selection_method": "hierarchical_geo_recency_v13_time_adjusted",
        "price_index_quarters": len(price_index),
        "transaction_estimated_value": round(transaction_estimated_value),
        "cadastre_features": cadastre_evidence,
        "ss_market": ss_market,
        "ss_adjustment_percent": round(ss_adjustment_percent * 100, 2),
        "comparable_count": comparable_count,
        "building_comparable_count": building_count,
        "street_comparable_count": street_count,
        "nearby_comparable_count": nearby_count,
        "target_coordinates": (
            {
                "x": target_coordinates[0],
                "y": target_coordinates[1],
            }
            if target_coordinates else None
        ),
        "selection_tier_counts": {
            "same_building": sum(
                1 for item in comparable
                if item.get("selection_tier") == "same_building"
            ),
            "same_street_strict": sum(
                1 for item in comparable
                if item.get("selection_tier") == "same_street_strict"
            ),
            "same_street_relaxed": sum(
                1 for item in comparable
                if item.get("selection_tier") == "same_street_relaxed"
            ),
            "nearby_500m": sum(
                1 for item in comparable
                if item.get("selection_tier") == "nearby_500m"
            ),
            "nearby_1000m": sum(
                1 for item in comparable
                if item.get("selection_tier") == "nearby_1000m"
            ),
        },
        "confidence": confidence,
        "confidence_label": confidence_label,
        "confidence_points": confidence_points,
        "average_similarity_score": round(average_similarity, 4),
        "recency_weighting": {
            "0_6_months": 1.00,
            "6_12_months": 0.90,
            "12_24_months": 0.75,
            "24_36_months": 0.60,
            "over_36_months": 0.45,
            "unknown_date": 0.70,
        },
        "range_percent": round(range_percent * 100),
        "median_price_per_m2": round(
            median_price_per_m2,
            2
        ),
        "average_price_per_m2": round(
            average_price_per_m2,
            2
        ),
        "estimated_value": round(
            estimated_value
        ),
        "estimated_min": round(
            estimated_min
        ),
        "estimated_max": round(
            estimated_max
        ),
        "comparables": comparable[:10],
        "market": market_context(*target_latlon, comparable[:10], apartment_sales_geo, show_address=True),
    }
    response["property_profile"] = public_profile(target_varis_code, "apartment", area,
                                                  premise_nr=flat_premise(flat_code, target_varis_code))
    return response
@app.get("/address-coordinate-debug")
def address_coordinate_debug(
    q: str = Query(min_length=3)
):
    """Inspect coordinate fields available for one exact address."""
    if not addresses:
        raise HTTPException(status_code=503, detail="Adrešu dati nav ielādēti")

    query = q.casefold().strip().rstrip(",")

    for row in addresses:
        address = (row.get("STD", "") or "").strip()
        normalized = address.casefold()
        without_postcode = normalized.split(", lv-")[0]

        if normalized == query or without_postcode == query:
            coordinate_fields = {
                key: value
                for key, value in row.items()
                if value and (
                    "koord" in key.casefold()
                    or key.casefold() in {"x", "y", "lat", "lon", "lng"}
                    or "latitude" in key.casefold()
                    or "longitude" in key.casefold()
                )
            }
            return {
                "address": address,
                "object_code": row.get("KODS", ""),
                "coordinate_fields": coordinate_fields,
                "available_columns": list(row.keys()),
            }

    raise HTTPException(status_code=404, detail="Adrese nav atrasta")


@app.get("/address-debug")
def address_debug(
    q: str = Query(min_length=3)
):
    """Diagnostic endpoint for address -> VZD building linkage."""
    if not addresses:
        raise HTTPException(
            status_code=503,
            detail="Adrešu dati nav ielādēti"
        )

    query = q.casefold().strip().rstrip(",")
    matches = []

    for row in addresses:
        address = (row.get("STD", "") or "").strip()
        normalized = address.casefold()

        without_postcode = normalized
        if ", lv-" in without_postcode:
            without_postcode = without_postcode.split(", lv-")[0]

        if normalized == query or without_postcode == query:
            varis_code = (row.get("KODS", "") or "").strip()
            matches.append({
                "address": address,
                "object_code": varis_code,
                "address_type": row.get("TIPS_CD", ""),
                "parent_code": row.get("VKUR_CD", ""),
                "parent_type": row.get("VKUR_TIPS", ""),
                "name": row.get("NOSAUKUMS", ""),
                "attributes": row.get("ATRIB", ""),
                "building": (
                    get_building_by_varis_code(varis_code)
                    if varis_code else None
                ),
            })

    return {
        "query": q,
        "match_count": len(matches),
        "matches": matches,
    }


@app.get("/building-by-code")
def building_by_code(
    varis_code: str = Query(min_length=1)
):
    building = get_building_by_varis_code(varis_code)

    if building is None:
        raise HTTPException(
            status_code=404,
            detail="Ēka nav atrasta"
        )

    return building
@app.get("/building-by-address")
def building_by_address(
    q: str = Query(min_length=3)
):
    if not addresses:
        raise HTTPException(
            status_code=503,
            detail="Adrešu dati nav ielādēti"
        )

    query = q.casefold().strip().rstrip(",")

    # Atrodam precīzu adresi
    for row in addresses:
        address = (row.get("STD", "") or "").strip()
        address_normalized = address.casefold()

        # Noņemam pasta indeksu salīdzināšanai
        address_without_postcode = address_normalized
        if ", lv-" in address_without_postcode:
            address_without_postcode = address_without_postcode.split(", lv-")[0]

        if (
            address_normalized == query
            or address_without_postcode == query
        ):
            varis_code = (row.get("KODS", "") or "").strip()

            building = get_building_by_varis_code(varis_code)

            if building is None:
                raise HTTPException(
                    status_code=404,
                    detail="Ēkas dati nav atrasti"
                )

            return {
                "address": address,
                "object_code": varis_code,
                "building": building
            }

    raise HTTPException(
        status_code=404,
        detail="Adrese nav atrasta"
    )
@app.get("/building-db-columns")
def building_db_columns():
    con = sqlite3.connect(BUILDINGS_DB_PATH)

    try:
        columns = con.execute(
            "PRAGMA table_info(buildings)"
        ).fetchall()

        sample = con.execute(
            "SELECT * FROM buildings LIMIT 5"
        ).fetchall()

        column_names = [column[1] for column in columns]

        return {
            "columns": column_names,
            "sample": [
                dict(zip(column_names, row))
                for row in sample
            ]
        }

    finally:
        con.close()
@app.get("/building-material-stats")
def building_material_stats():
    con = sqlite3.connect(BUILDINGS_DB_PATH)

    try:
        total = con.execute(
            "SELECT COUNT(*) FROM buildings"
        ).fetchone()[0]

        with_material = con.execute(
            """
            SELECT COUNT(*)
            FROM buildings
            WHERE material IS NOT NULL
              AND TRIM(material) != ''
            """
        ).fetchone()[0]

        samples = con.execute(
            """
            SELECT
                varis_code,
                cadastre_nr,
                building_name,
                exploit_year,
                material
            FROM buildings
            WHERE material IS NOT NULL
              AND TRIM(material) != ''
            LIMIT 20
            """
        ).fetchall()

        return {
            "total_buildings": total,
            "buildings_with_material": with_material,
            "buildings_without_material": total - with_material,
            "material_percent": round(
                with_material / total * 100, 2
            ) if total else 0,
            "samples": [
                {
                    "varis_code": row[0],
                    "cadastre_nr": row[1],
                    "building_name": row[2],
                    "exploit_year": row[3],
                    "material": row[4]
                }
                for row in samples
            ]
        }

    finally:
        con.close()


# --------------------------------------------------
# CRM (PIPEDRIVE)
# --------------------------------------------------

LAND_TYPE_CODES = {label.casefold(): code for code, label in property_models.LAND_GROUPS.items()}
_firestore_client = None


def firestore_client():
    global _firestore_client
    if _firestore_client is None:
        from google.cloud import firestore
        # Leads live in the EU database "pacik-eu" (europe-west1); "(default)" is the old US copy.
        _firestore_client = firestore.Client(project=os.environ.get("GOOGLE_CLOUD_PROJECT", "pacik-lv"),
                                             database=os.environ.get("FIRESTORE_DATABASE", "pacik-eu"))
    return _firestore_client


def split_address(address):
    """'Brīvības iela 100, Rīga, LV-1050' -> ('Brīvības iela 100', 'Rīga'); mirrors splitAddress() in index.html."""
    parts = [part.strip() for part in (address or "").split(",") if part.strip()]
    if parts and parts[-1].upper().startswith("LV-"):
        parts.pop()
    return (parts[0] if parts else (address or "").strip()), (parts[1] if len(parts) > 1 else "Rīga")


def value_submission(submission):
    """Server-side valuation of a stored lead; None when the model gives no estimate."""
    street, city = split_address(submission.get("address"))
    try:
        area = float(submission.get("area") or 0)
        if len(street) < 3 or area <= 0:
            return None
        land_area = submission.get("landArea")
        land_type = LAND_TYPE_CODES.get((submission.get("landType") or "").casefold())
        return valuation(q=street, area=area, city=city, property_type=submission.get("propertyType") or "Dzīvoklis",
                         land_area=float(land_area) if land_area else None, land_type=land_type)
    except HTTPException:
        return None
    except Exception:
        logger.exception("Server-side valuation for CRM failed")
        return None


@app.post("/api/v1/leads/{submission_id}/sync")
def sync_lead(submission_id: str = Path(pattern=r"^[A-Za-z0-9]{10,40}$")):
    """Push a stored website lead (and its sale answer / consultation request) to Pipedrive.

    Safe to call repeatedly: one Pipedrive lead per submission, new events become notes.
    """
    try:
        result = crm.sync_submission(firestore_client(), submission_id, value_submission)
    except crm.CrmError as error:
        logger.error("CRM sync failed for a submission: %s", error)
        return JSONResponse(status_code=502, content={"status": "crm_error"})
    status_code = 404 if result.get("status") == "not_found" else 200
    return JSONResponse(status_code=status_code, content=result)


# --------------------------------------------------
# DATA RETENTION (privacy policy: leads deleted 24 months after last contact)
# --------------------------------------------------

def _verify_scheduler(request: Request):
    """Only Cloud Scheduler's own service account may run the retention job (Google-signed OIDC token)."""
    invoker = os.environ.get("RETENTION_INVOKER")
    configured = os.environ.get("RETENTION_AUDIENCE")
    if not invoker or not configured:
        raise HTTPException(status_code=404, detail="Not Found")
    # Each scheduled job signs its token for its own URL: <service URL> + path.
    audience = configured.split("/internal/", 1)[0] + request.url.path
    if not audience:
        raise HTTPException(status_code=404, detail="Not Found")
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing token")
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token
    try:
        claims = id_token.verify_oauth2_token(header[7:], google_requests.Request(), audience=audience)
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid token")
    if claims.get("email") != invoker or not claims.get("email_verified"):
        raise HTTPException(status_code=403, detail="Forbidden")


@app.post("/internal/retention", include_in_schema=False)
def run_retention(request: Request, dry_run: bool = False):
    _verify_scheduler(request)
    token = crm.api_token()
    report = retention.run(firestore_client(), client=crm.Pipedrive(token) if token else None, dry_run=dry_run)
    logger.info("Retention run: %s", json.dumps(report))
    return report


@app.post("/internal/data-refresh", include_in_schema=False)
def run_data_refresh(request: Request, dry_run: bool = False):
    _verify_scheduler(request)
    report = data_refresh.run(storage.Client().bucket(BUCKET), dry_run=dry_run)
    logger.info("Data refresh run: %s", json.dumps(report, ensure_ascii=False))
    return report
