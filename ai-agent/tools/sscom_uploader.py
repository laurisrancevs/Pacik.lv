r"""Read ss.com RSS feeds from this computer and send them to PACIK AI Agent.

Why it runs here: ss.com does not answer requests from Google Cloud, but does from
a normal connection. The owner chose this route on 2026-12-08, knowing ss.com may
see it as working around that block.

What it does, once per run:
- fetches the 8 RSS feeds (3 s apart, honest User-Agent, nothing else from ss.com:
  no listing pages, no phones);
- gets a Google identity token and the agent key from Secret Manager through the
  local `gcloud` login (nothing is stored on disk);
- POSTs the raw XML to the agent, which parses, values and scores it.

Standard library only. Log: %LOCALAPPDATA%\PACIK\sscom.log
Run by hand:  python sscom_uploader.py
"""
import json
import logging
import os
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
USER_AGENT = "PACIK-AI-Agent/0.1 (+https://pacik.lv; RSS reader)"
LOG_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "PACIK"


def gcloud(*args: str) -> str:
    exe = shutil.which("gcloud") or shutil.which("gcloud.cmd")
    if not exe:
        raise RuntimeError("gcloud nav atrasts")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    out = subprocess.run([exe, *args], capture_output=True, text=True, timeout=120, creationflags=flags)
    if out.returncode != 0:
        raise RuntimeError(f"gcloud {args[0]} kļūda: {out.stderr.strip()[:200]}")
    return out.stdout.strip()


def fetch_feeds() -> dict[str, str]:
    feeds = {}
    for index, feed in enumerate(FEEDS):
        if index:
            time.sleep(3)
        request = urllib.request.Request(f"{BASE}{feed}/rss/", headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=30) as resp:
                feeds[feed] = resp.read(2_000_000).decode("utf-8", "replace")
        except Exception as err:
            logging.warning("feed %s failed: %s", feed, err)
    return feeds


def main() -> int:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=LOG_DIR / "sscom.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8")
    try:
        feeds = fetch_feeds()
        if not feeds:
            logging.error("no feed could be read")
            return 1
        id_token = gcloud("auth", "print-identity-token")
        key = gcloud("secrets", "versions", "access", "latest", "--secret", "agent-api-token", "--project", "pacik-lv")
        request = urllib.request.Request(
            f"{AGENT_URL}/api/v1/import/sscom-feeds", data=json.dumps({"feeds": feeds}).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {id_token}",
                     "X-Agent-Token": key}, method="POST")
        with urllib.request.urlopen(request, timeout=3500) as resp:
            stats = json.load(resp)
        logging.info("sent %d feeds: %s", len(feeds),
                     {k: v for k, v in stats.items() if not isinstance(v, (list, dict))})
        return 0
    except Exception as err:
        logging.exception("run failed: %s", type(err).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())
