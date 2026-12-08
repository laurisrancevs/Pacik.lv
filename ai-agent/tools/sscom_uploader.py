r"""Read ss.com from this computer and send it to PACIK AI Agent.

Why it runs here: ss.com does not answer requests from Google Cloud, but does from
a normal connection. The owner chose this route on 2026-12-08, knowing ss.com may
see it as working around that block, and on 2026-12-08 asked for full advert pages
and photo analysis as well.

What it does, once per run (Windows task every 30 minutes):
1. fetches the 8 RSS feeds (3 s apart, honest User-Agent) and POSTs the XML;
2. asks the agent which advert pages to read (new adverts, then re-checks at
   7/14/30/60/90 days; at most 20 per run), reads each one 5 s apart, removes the
   contact block (phone, e-mail) and scripts, and POSTs the page;
3. when the agent asks for photos of an advert, downloads them (1 s apart, at most 15,
   800 px versions) and POSTs them for analysis. Photos are not saved anywhere.
Only https://www.ss.com/msg/... pages and https://i.ss.com/gallery/....800.jpg photos
are ever fetched, whatever the agent answers. The run stops after 20 minutes.

Identity token and agent key come from the local `gcloud` login (nothing on disk).
Standard library only. Log: %LOCALAPPDATA%\PACIK\sscom.log
Run by hand:  python sscom_uploader.py
"""
import base64
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

AGENT_URL = os.environ.get("PACIK_AGENT_URL", "https://pacik-ai-agent-581028202745.europe-west1.run.app")
BASE = "https://www.ss.com/lv/real-estate/"
FEEDS = [
    "flats/riga/all/sell", "flats/riga-region/all/sell", "flats/jurmala/all/sell",
    "homes-summer-residences/riga/all/sell", "homes-summer-residences/riga-region/all/sell",
    "homes-summer-residences/jurmala/all/sell",
    "plots-and-lands/riga/all/sell", "plots-and-lands/riga-region/all/sell",
]
USER_AGENT = "PACIK-AI-Agent/0.2 (+https://pacik.lv; listing reader)"
LOG_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "PACIK"
PAGE_URL = re.compile(r"^https://www\.ss\.com/msg/lv/real-estate/[a-z0-9_\-/]+\.html$")
PHOTO_URL = re.compile(r"^https://i\.ss\.com/gallery/[0-9/]+/[a-z0-9_\-]+\.800\.jpg$")
PAGE_PAUSE_S, PHOTO_PAUSE_S = 5, 1
MAX_RUN_S = 20 * 60
MAX_PHOTOS = 15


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


def fetch_feeds() -> dict[str, str]:
    feeds = {}
    for index, feed in enumerate(FEEDS):
        if index:
            time.sleep(3)
        try:
            feeds[feed] = get(f"{BASE}{feed}/rss/", 2_000_000).decode("utf-8", "replace")
        except Exception as err:
            logging.warning("feed %s failed: %s", feed, err)
    return feeds


def clean_page(page: str) -> str:
    """Drop scripts, styles and the contact block before anything leaves this computer."""
    page = re.sub(r"<script.*?</script>", "", page, flags=re.S | re.I)
    page = re.sub(r"<style.*?</style>", "", page, flags=re.S | re.I)
    page = re.sub(r'<table[^>]*class="contacts_table".*?</table>', "", page, flags=re.S | re.I)
    page = re.sub(r"\(\+371\)[\s\d\-*]+", "", page)
    return page


def read_pages(agent: Agent, started: float) -> dict:
    stats = {"pages": 0, "photo_sets": 0, "errors": 0}
    work = agent.call("GET", "/api/v1/sscom/work")
    for item in work.get("items", []):
        if time.time() - started > MAX_RUN_S:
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


def main() -> int:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=LOG_DIR / "sscom.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8")
    started = time.time()
    try:
        agent = Agent()
        feeds = fetch_feeds()
        if feeds:
            stats = agent.call("POST", "/api/v1/import/sscom-feeds", {"feeds": feeds}, timeout=3500)
            logging.info("sent %d feeds: %s", len(feeds),
                         {k: v for k, v in stats.items() if not isinstance(v, (list, dict))})
        else:
            logging.error("no feed could be read")
        pages = read_pages(agent, started)
        done = agent.call("POST", "/api/v1/sscom/done")
        logging.info("pages: %s, alerts: %s", pages, done.get("alerts"))
        return 0
    except Exception as err:
        logging.exception("run failed: %s", type(err).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())
