"""Parse one ss.com listing page (HTML read by the owner's PC).

Taken: the advert text, the parameter table, the price, the date, the view counter
and the photo links (800 px versions). Not taken: personal data from the contact block
(phone, e-mail, the contact person's name and photo); ss.com rules 6.2.1 / 7.5 forbid
obtaining user data, and the agent opens the advert himself to see the phone. The only
thing taken from that block is whether ss.com shows a *company* there (row
"Uzņēmums:", company logo, website, PDF catalogue) and the company's name: the PC
reduces the block to these yes/no signals before the page leaves the computer.
"""
import html
import json
import re

from .normalize import parse_int, parse_number

PAGE_URL = re.compile(r"^https://www\.ss\.com/msg/lv/real-estate/[a-z0-9_\-/]+\.html$")
PHOTO_URL = re.compile(r"^https://i\.ss\.com/gallery/[0-9/]+/[a-z0-9_\-]+\.800\.jpg$")
MAX_PHOTOS = 40


def _text(fragment: str) -> str:
    fragment = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.I)
    fragment = re.sub(r"<[^>]+>", " ", fragment)
    lines = [re.sub(r"[ \t\xa0]+", " ", line).strip() for line in html.unescape(fragment).split("\n")]
    out, blank = [], False
    for line in lines:
        if line:
            out.append(line)
            blank = False
        elif not blank and out:
            out.append("")
            blank = True
    return "\n".join(out).strip()


PHONE = re.compile(r"(?<!\d)(?:\+?371[\s\-]?)?[2-6]\d(?:[\s\-]?\d){6}(?!\d)")
EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+\.[\w.\-]+")


def redact(text: str) -> str:
    """Phone numbers and e-mails written into the advert text are not kept (user data)."""
    return EMAIL.sub("[e-pasts]", PHONE.sub("[tālrunis]", text or ""))


def is_removed(page: str) -> bool:
    """ss.com shows a notice instead of the advert once it is deleted or expired."""
    if 'id="msg_div_msg"' in page:
        return False
    body = re.sub(r"<script.*?</script>", " ", page, flags=re.S | re.I).lower()  # the JS text table holds the notice too
    return any(m in body for m in ("publicēšanas termiņš ir beidzies", "sludinājums ir dzēsts",
                                   "sludinājums nav atrasts", "nepareiza norāde", "объявление удалено"))


def deal_type(page: str) -> str | None:
    """Breadcrumb 'Dzīvokļi / Rīga / Imanta / Pārdod' -> 'Pārdod'."""
    match = re.search(r"/\s*(Pārdod|Izīrē|Pērk|Īrē|Maiņa)\s*<", page)
    return match.group(1) if match else None


SIGNAL_KEYS = {"company", "company_logo", "website", "pdf", "profile_photo"}


def seller_signals(page: str) -> dict | None:
    """The yes/no company signs the owner's PC read from ss.com's contact block before removing it."""
    match = re.search(r'<div id="pacik-seller-signals" data-signals="([^"]*)"', page)
    if not match:
        return None
    try:
        raw = json.loads(html.unescape(match.group(1)))
    except ValueError:
        return None
    out = {k: bool(raw.get(k)) for k in SIGNAL_KEYS}
    name = re.sub(r"\s+", " ", str(raw.get("company_name") or "")).strip()[:80]
    out["company_name"] = redact(name) if name else None
    return out


def parse_page(page: str) -> dict:
    if is_removed(page):
        return {"status": "removed"}
    match = re.search(r'id="msg_div_msg"[^>]*>(.*?)<table', page, re.S)
    if not match:
        return {"status": "unparsed"}
    deal = deal_type(page)
    if deal and deal != "Pārdod":  # ss.com resolves unknown links to some other advert
        return {"status": "mismatch", "deal": deal}
    description = redact(_text(match.group(1)))[:8000]

    options = {}
    for name, value in re.findall(
            r'class="ads_opt_name[^"]*"[^>]*>(.*?)</td>\s*<td[^>]*class="ads_opt"[^>]*>(.*?)</td>', page, re.S):
        key = _text(name).rstrip(":").strip()
        val = re.sub(r"\s*\[\s*Karte\s*\]\s*$", "", _text(value)).strip()
        if key and val and key not in options:
            options[key[:60]] = val[:200]

    price_match = re.search(r'class="ads_price"[^>]*>(.*?)</td>', page, re.S)
    price_text = _text(price_match.group(1)) if price_match else ""
    price = parse_number(price_text.split("€")[0]) if "€" in price_text else None
    per_m2 = re.search(r"\(([\d\s.,]+)\s*€/m", price_text)

    date_match = re.search(r"Datums:\s*(\d{2})\.(\d{2})\.(\d{4})(?:\s+(\d{2}:\d{2}))?", page)
    views = re.search(r'id="show_cnt_stat"[^>]*>(\d+)<', page)

    photos, seen = [], set()
    for url in re.findall(r"https://i\.ss\.com/gallery/[0-9/]+/[a-z0-9_\-]+\.800\.jpg", page):
        if url not in seen and PHOTO_URL.match(url):
            seen.add(url)
            photos.append(url)
    return {
        "status": "ok",
        "seller_signals": seller_signals(page),
        "description": description,
        "options": options,
        "price": price,
        "price_per_m2": parse_number(per_m2.group(1)) if per_m2 else None,
        "date": f"{date_match.group(3)}-{date_match.group(2)}-{date_match.group(1)}" if date_match else None,
        "views": parse_int(views.group(1)) if views else None,
        "photos": photos[:MAX_PHOTOS],
    }


def option(options: dict, *names: str):
    for name in names:
        if options.get(name):
            return options[name]
    return None


def numbers_from(options: dict) -> dict:
    """Area/rooms/floor/land area from the parameter table, for filling gaps in the property."""
    area = parse_number((option(options, "Platība") or "").split("m")[0])
    land = parse_number((option(options, "Zemes platība") or "").split("m")[0])
    floor_text = option(options, "Stāvs") or ""
    return {
        "area": area, "land_area": land,
        "rooms": parse_int(option(options, "Istabas") or ""),
        "floor": parse_int(floor_text.split("/")[0]) if floor_text else None,
        "floors_total": parse_int(floor_text.split("/")[1]) if "/" in floor_text else None,
    }
