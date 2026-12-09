r"""Read ss.com from this computer and send it to PACIK AI Agent.

Why it runs here: ss.com does not answer requests from Google Cloud, but does from
a normal connection. The owner chose this route on 2026-12-08, knowing ss.com may
see it as working around that block, and on 2026-12-08 asked for full advert pages
and photo analysis as well.

What it does (Windows task every 10 minutes; each run loops for up to 9.5 minutes,
so the monitor is continuous while the computer is on — owner's 24/7 spec, 2026-12-08):
1. every 2 minutes fetches the 5 priority RSS feeds (central Riga flats, houses in
   Riga and Pierīga), every 10 minutes all 11 (3 s apart, honest User-Agent), and
   POSTs the XML;
2. in between asks the agent which advert pages to read (new priority adverts first,
   then re-checks at 7/14/30/60/90 days), reads one at a time 5 s apart, removes the
   contact block (phone, e-mail) and scripts, and POSTs the page;
3. when the agent asks for photos of an advert, downloads them (1 s apart, at most 15,
   800 px versions) and POSTs them for analysis. Photos are not saved anywhere.
4. when there is time left, reads the advert's history page on tirgusdati.lv and the
   building card on kadastrakarte.lv (owner's decision 2026-12-08: "the same way as
   ss.com"), at most one page every 20 s, only for adverts the agent analyses. Only the
   public pages a visitor opens (never /api/, /data/ or anything behind a login); scripts
   and styles are removed before sending. On HTTP 403/429 that site is left alone for 6 h.
Only https://www.ss.com/msg/... pages, https://i.ss.com/gallery/....800.jpg photos,
https://tirgusdati.lv/vesture?q=<ss.com advert> and https://kadastrakarte.lv/ipasums/...
pages are ever fetched, whatever the agent answers. On errors it waits and carries on.

Identity token and agent key come from the local `gcloud` login (nothing on disk).
Standard library only. Log: sscom.log next to this script (C:\Users\noteb\PACIK).
Run by hand:  python sscom_uploader.py
"""
import base64
import html
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

AGENT_URL = os.environ.get("PACIK_AGENT_URL", "https://pacik-ai-agent-581028202745.europe-west1.run.app")
BASE = "https://www.ss.com/lv/real-estate/"
FAST_FEEDS = [  # owner's priority segments: read every 2 minutes
    "flats/riga/centre/sell", "flats/riga/vecriga/sell", "flats/riga/grizinkalns/sell",
    "homes-summer-residences/riga/all/sell", "homes-summer-residences/riga-region/all/sell",
]
FEEDS = FAST_FEEDS + [  # everything else: every 10 minutes
    "flats/riga/all/sell", "flats/riga-region/all/sell", "flats/jurmala/all/sell",
    "homes-summer-residences/jurmala/all/sell",
    "plots-and-lands/riga/all/sell", "plots-and-lands/riga-region/all/sell",
]
FAST_EVERY_S, ALL_EVERY_S = 120, 600
USER_AGENT = "PACIK-AI-Agent/0.2 (+https://pacik.lv; listing reader)"
# Next to this script: %LOCALAPPDATA% is virtualised for some packaged apps, so a log there may not be the one the task writes.
LOG_DIR = Path(__file__).resolve().parent
PAGE_URL = re.compile(r"^https://www\.ss\.com/msg/lv/real-estate/[a-z0-9_\-/]+\.html$")
PHOTO_URL = re.compile(r"^https://i\.ss\.com/gallery/[0-9/]+/[a-z0-9_\-]+\.800\.jpg$")
PAGE_PAUSE_S, PHOTO_PAUSE_S = 5, 1
MAX_RUN_S = int(9.5 * 60)
MAX_PHOTOS = 15
EXT_URL = {
    "tirgusdati": re.compile(r"^https://tirgusdati\.lv/vesture\?q=https%3A%2F%2Fwww\.ss\.com%2Fmsg%2Flv%2F"
                             r"real-estate%2F[a-zA-Z0-9_\-%]+\.html$"),
    "kadastrakarte": re.compile(r"^https://kadastrakarte\.lv/ipasums/[a-z0-9\-]+/[a-z0-9\-]+/\d{11,14}$"),
}
EXT_PAUSE_S = 20
EXT_BACKOFF_S = 6 * 3600
ext_blocked: dict[str, float] = {}  # site -> time until which it is left alone
last_ext = 0.0


def gcloud(*args: str) -> str:
    exe = shutil.which("gcloud") or shutil.which("gcloud.cmd")
    if not exe:
        raise RuntimeError("gcloud nav atrasts")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    out = subprocess.run([exe, *args], capture_output=True, text=True, timeout=120, creationflags=flags)
    if out.returncode != 0:
        raise RuntimeError(f"gcloud {args[0]} kļūda: {out.stderr.strip()[:200]}")
    return out.stdout.strip()


def get(url: str, limit: int = 5_000_000) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as resp:
        return resp.read(limit)


class Agent:
    def __init__(self):
        self.headers = {"Authorization": f"Bearer {gcloud('auth', 'print-identity-token')}",
                        "X-Agent-Token": gcloud("secrets", "versions", "access", "latest", "--secret",
                                                "agent-api-token", "--project", "pacik-lv")}

    def call(self, method: str, path: str, body=None, timeout: int = 600):
        data = json.dumps(body).encode() if body is not None else None
        headers = dict(self.headers, **({"Content-Type": "application/json"} if data else {"Content-Length": "0"}))
        request = urllib.request.Request(f"{AGENT_URL}{path}", data=data if data else (b"" if method == "POST" else None),
                                         headers=headers, method=method)
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return json.load(resp)


def fetch_feeds(names: list[str] | None = None) -> dict[str, str]:
    feeds = {}
    for index, feed in enumerate(names or FEEDS):
        if index:
            time.sleep(3)
        try:
            feeds[feed] = get(f"{BASE}{feed}/rss/", 2_000_000).decode("utf-8", "replace")
        except Exception as err:
            logging.warning("feed %s failed: %s", feed, err)
    return feeds


def _contact_block(page: str) -> tuple[int, int]:
    """Start and end of ss.com's seller block (contacts, company row, logo) — up to the advert footer."""
    start = page.find('<div id="tr_cont"')
    if start < 0:
        match = re.search(r'<table[^>]*class="contacts_table"', page)
        start = match.start() if match else -1
    if start < 0:
        return -1, -1
    end = page.find('<td class="msg_footer"', start)
    return start, (end if end > start else start)


def seller_signals(block: str) -> dict:
    """Company signs only: is a company shown, its name, logo, website, catalogue, a profile photo (yes/no).
    No phone, e-mail or person's name is taken."""
    name = ""
    match = re.search(r"Uzņēmums:\s*</td>\s*<td[^>]*>(.*?)</td>", block, flags=re.S | re.I)
    if match:
        name = re.sub(r"<[^>]+>", " ", match.group(1))
        name = re.sub(r"\(\+371\)[\s\d\-*]+|[\w.+-]+@[\w-]+\.[\w.]+|\d{6,}", " ", name)
        name = re.sub(r"\s+", " ", html.unescape(name)).strip()[:80]
    if not name:
        logo = re.search(r'<img[^>]*src="https://i\.ss\.com/images/logo/[^"]*"[^>]*(?:alt|title)="([^"]{2,80})"', block)
        name = html.unescape(logo.group(1)).strip() if logo else ""
    return {
        "company": "Uzņēmums:" in block,
        "company_name": name or None,
        "company_logo": bool(re.search(r"i\.ss\.com/images/logo/", block)),
        "website": "WWW:" in block,
        "pdf": "PDF:" in block or "i.ss.com/pdf/" in block,
        "profile_photo": bool(re.search(r"i\.ss\.com/images/profile/", block)),
    }


def clean_page(page: str) -> str:
    """Drop scripts, styles and the whole seller block before anything leaves this computer.
    In its place goes one marker with the company signs (owner's agency filter, 2026-12-08)."""
    page = re.sub(r"<script.*?</script>", "", page, flags=re.S | re.I)
    page = re.sub(r"<style.*?</style>", "", page, flags=re.S | re.I)
    start, end = _contact_block(page)
    if start >= 0:
        signals = seller_signals(page[start:end])
        marker = f'<div id="pacik-seller-signals" data-signals="{html.escape(json.dumps(signals), quote=True)}"></div>'
        page = page[:start] + marker + page[end:]
    page = re.sub(r'<table[^>]*class="contacts_table".*?</table>', "", page, flags=re.S | re.I)
    page = re.sub(r"\(\+371\)[\s\d\-*]+", "", page)
    return page


def read_pages(agent: Agent, started: float, deadline: float | None = None, limit: int = 20) -> dict:
    """Read advert pages until `deadline` (epoch seconds) or the work list is empty."""
    stats = {"pages": 0, "photo_sets": 0, "errors": 0}
    work = agent.call("GET", f"/api/v1/sscom/work?limit={limit}")
    for item in work.get("items", []):
        if time.time() - started > MAX_RUN_S or (deadline and time.time() > deadline):
            break
        url = item.get("url") or ""
        if not PAGE_URL.match(url):
            continue
        time.sleep(PAGE_PAUSE_S)
        try:
            page = clean_page(get(url).decode("utf-8", "replace"))
            result = agent.call("POST", "/api/v1/sscom/page",
                                {"listing_id": item["listing_id"], "url": url, "html": page})
            stats["pages"] += 1
            wanted = result.get("photos_wanted") or []
            if not wanted:
                continue
            photos = []
            for photo_url in wanted[:MAX_PHOTOS]:
                if not PHOTO_URL.match(photo_url):
                    continue  # "none" = analyse the text alone
                time.sleep(PHOTO_PAUSE_S)
                try:
                    data = get(photo_url, 1_500_001)
                except Exception as err:
                    logging.warning("photo failed: %s", type(err).__name__)
                    continue
                if len(data) <= 1_500_000 and data[:2] == b"\xff\xd8":
                    photos.append({"url": photo_url, "data": base64.b64encode(data).decode()})
            agent.call("POST", "/api/v1/sscom/photos", {"listing_id": item["listing_id"], "photos": photos})
            stats["photo_sets"] += 1
        except Exception as err:
            stats["errors"] += 1
            logging.warning("listing %s failed: %s", item.get("listing_id"), err)
    return stats


def read_external(agent: Agent, deadline: float) -> int:
    """At most a couple of tirgusdati.lv / kadastrakarte.lv pages, 20 s apart."""
    global last_ext
    done = 0
    work = agent.call("GET", "/api/v1/ext/work?limit=2")
    for item in work.get("items", []):
        source, url = item.get("source"), item.get("url") or ""
        if source not in EXT_URL or not EXT_URL[source].match(url) or ext_blocked.get(source, 0) > time.time():
            continue
        wait = last_ext + EXT_PAUSE_S - time.time()
        if time.time() + max(0.0, wait) > deadline:
            break
        if wait > 0:
            time.sleep(wait)
        last_ext = time.time()
        try:
            page = get(url, 3_000_000).decode("utf-8", "replace")
        except urllib.error.HTTPError as err:
            if err.code in (403, 429):
                ext_blocked[source] = time.time() + EXT_BACKOFF_S
                logging.warning("%s answered %s: leaving it alone for 6 h", source, err.code)
            else:
                logging.warning("%s page failed: %s", source, err.code)
            continue
        except Exception as err:
            logging.warning("%s page failed: %s", source, type(err).__name__)
            continue
        page = re.sub(r"<script.*?</script>", "", page, flags=re.S | re.I)
        page = re.sub(r"<style.*?</style>", "", page, flags=re.S | re.I)
        page = re.sub(r"<svg.*?</svg>", "", page, flags=re.S | re.I)
        agent.call("POST", "/api/v1/ext/page", {"listing_id": item["listing_id"], "source": source,
                                                 "url": url, "html": page})
        done += 1
    return done


def main() -> int:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=LOG_DIR / "sscom.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8")
    started = time.time()
    try:
        agent = Agent()
    except Exception as err:
        logging.exception("no gcloud login: %s", type(err).__name__)
        return 1
    last_fast = last_all = 0.0
    totals = {"feed_posts": 0, "pages": 0, "photo_sets": 0, "ext_pages": 0, "errors": 0}
    while time.time() - started < MAX_RUN_S:
        now = time.time()
        try:
            if now - last_fast >= FAST_EVERY_S:
                names = FEEDS if now - last_all >= ALL_EVERY_S else FAST_FEEDS
                feeds = fetch_feeds(names)
                last_fast = now
                if names is FEEDS:
                    last_all = now
                if feeds:
                    stats = agent.call("POST", "/api/v1/import/sscom-feeds", {"feeds": feeds}, timeout=600)
                    totals["feed_posts"] += 1
                    logging.info("sent %d feeds: %s", len(feeds),
                                 {k: v for k, v in stats.items() if not isinstance(v, (list, dict))})
                else:
                    logging.error("no feed could be read")
            # pages until the next feed round is due
            pages = read_pages(agent, started, deadline=last_fast + FAST_EVERY_S - 10, limit=5)
            for key in ("pages", "photo_sets", "errors"):
                totals[key] += pages[key]
            if not pages["pages"]:  # ss.com work done: history / building pages in the spare time
                try:
                    totals["ext_pages"] += read_external(agent, min(started + MAX_RUN_S, last_fast + FAST_EVERY_S - 10))
                except Exception as err:
                    logging.warning("external pages failed: %s", err)
                time.sleep(max(1.0, min(30.0, last_fast + FAST_EVERY_S - time.time())))
        except Exception as err:  # ss.com or the agent briefly away: wait and carry on
            totals["errors"] += 1
            logging.warning("cycle failed: %s", err)
            time.sleep(30)
    try:
        done = agent.call("POST", "/api/v1/sscom/done")
        logging.info("run: %s, alerts: %s", totals, done.get("alerts"))
    except Exception as err:
        logging.warning("done failed: %s", err)
    return 0


if __name__ == "__main__":
    sys.exit(main())
