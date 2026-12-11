"""HTML for the apartment price pages: /dzivoklu-cenas and /dzivoklu-cenas/<area>.

Static server-rendered pages (no JavaScript) so search engines read the figures directly.
Every number comes from areas.py (medians of registered VZD sales).
"""
import json
from html import escape

BASE = "https://pacik.lv"
MONTHS = ["janvāris", "februāris", "marts", "aprīlis", "maijs", "jūnijs", "jūlijs", "augusts",
          "septembris", "oktobris", "novembris", "decembris"]
UNTIL = ["janvārim", "februārim", "martam", "aprīlim", "maijam", "jūnijam", "jūlijam", "augustam",
         "septembrim", "oktobrim", "novembrim", "decembrim"]

CSS = """:root{--navy:#071b2c;--teal:#45d7c2;--teal2:#13ad9d;--ink:#081426;--muted:#687386;--soft:#effbf8}
*{box-sizing:border-box}body{margin:0;font-family:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:var(--ink);background:#f6f9f9;line-height:1.5}
a{color:var(--teal2)}header{background:var(--navy);color:#fff;padding:18px 20px}header .in{max-width:900px;margin:0 auto;display:flex;justify-content:space-between;align-items:center;gap:12px}
.logo{font-weight:900;font-size:22px;color:#fff;text-decoration:none}.logo b{color:var(--teal)}header nav a{color:#d8e2e7;text-decoration:none;font-size:14px;margin-left:16px}
main{max-width:900px;margin:0 auto;padding:22px 20px 40px}.crumbs{font-size:13px;color:var(--muted)}.crumbs a{color:var(--muted)}
h1{font-size:34px;line-height:1.15;margin:10px 0 8px;letter-spacing:-.02em}h2{font-size:21px;margin:30px 0 10px}.lead{color:var(--muted);font-size:16px;margin:0 0 18px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin:18px 0}.card{background:#fff;border-radius:14px;padding:16px;box-shadow:0 6px 20px rgba(6,30,43,.06)}
.card span{display:block;font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}.card strong{display:block;font-size:26px;margin-top:4px}
table{width:100%;border-collapse:collapse;background:#fff;border-radius:12px;overflow:hidden;box-shadow:0 6px 20px rgba(6,30,43,.05)}th,td{padding:10px 12px;text-align:left;border-bottom:1px solid #edf0f2;font-size:15px}
th{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em;background:#fbfcfc}td.num,th.num{text-align:right;white-space:nowrap}.bar{display:inline-block;height:8px;border-radius:4px;background:var(--teal2);vertical-align:middle;margin-left:8px}
.cta{background:var(--navy);color:#fff;border-radius:16px;padding:22px;margin:30px 0}.cta h2{margin:0 0 6px;color:#fff}.cta p{color:#c9d6dc;margin:0 0 14px}
.btn{display:inline-block;background:linear-gradient(135deg,var(--teal2),#37c9b8);color:#fff;text-decoration:none;font-weight:800;border-radius:10px;padding:13px 22px}
.note{font-size:13px;color:var(--muted)}.list{columns:3 200px;padding:0;list-style:none}.list li{margin:0 0 6px;break-inside:avoid}.list small{color:var(--muted)}
footer{background:var(--navy);color:#d8e2e7;padding:26px 20px;font-size:14px;text-align:center}footer a{color:#d8e2e7}
@media(max-width:600px){h1{font-size:27px}header nav a:not(:last-child){display:none}td,th{padding:9px 8px;font-size:14px}}"""


def eur(value):
    return f"{int(round(value)):,}".replace(",", " ") + " €"


def ppm2(value):
    return f"{int(round(value)):,}".replace(",", " ") + " €/m²"


def period(end):
    return f"{end.year}. gada {MONTHS[end.month - 1]}"


def title_of(area):
    return area["name"] + (", Rīga" if area["kind"] == "riga" else "")


def _page(title, description, canonical, body, ld):
    return f"""<!DOCTYPE html>
<html lang="lv"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{escape(title)}</title><meta name="description" content="{escape(description)}">
<link rel="canonical" href="{canonical}"><meta name="theme-color" content="#071b2c">
<meta property="og:type" content="article"><meta property="og:locale" content="lv_LV"><meta property="og:site_name" content="PACIK.LV">
<meta property="og:title" content="{escape(title)}"><meta property="og:description" content="{escape(description)}">
<meta property="og:url" content="{canonical}"><meta property="og:image" content="{BASE}/pacik-share.jpg">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Crect width='64' height='64' rx='14' fill='%23071b2c'/%3E%3Cpath d='M14 34 32 18l18 16v14H14z' fill='none' stroke='%2345d7c2' stroke-width='5' stroke-linejoin='round'/%3E%3C/svg%3E">
<style>{CSS}</style>
<script src="/consent.js" defer></script>
<script type="application/ld+json">{json.dumps(ld, ensure_ascii=False, separators=(",", ":"))}</script>
</head><body>
<header><div class="in"><a class="logo" href="/">PACIK<b>.LV</b></a><nav><a href="/dzivoklu-cenas">Dzīvokļu cenas</a><a href="/maju-cenas">Māju cenas</a><a href="/zemes-cenas">Zemes cenas</a><a href="/">Novērtēt īpašumu</a></nav></div></header>
<main>{body}</main>
<footer><strong>PACIK.LV</strong> — bezmaksas īpašuma tirgus vērtības aprēķins.<br><br>
Dati: Valsts zemes dienests (VZD) atvērtie dati, CC BY 4.0. Rīgas apkaimju robežas: Rīgas valstspilsētas pašvaldība, CC BY 4.0.<br><br>
<a href="mailto:infoparcik@gmail.com">infoparcik@gmail.com</a> · <a href="/privatums">Privātuma politika</a> · <a href="#" onclick="window.pacikCookieSettings && pacikCookieSettings(event)">Sīkdatņu iestatījumi</a></footer>
</body></html>"""


def _breadcrumbs(items):
    return {"@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": i + 1, "name": name, "item": BASE + path} for i, (name, path) in enumerate(items)]}


def area_page(area, end, nearby=()):
    name = title_of(area)
    url = f"{BASE}/dzivoklu-cenas/{area['path']}"
    year = end.year
    title = f"Dzīvokļu cenas — {name} ({year}) | PACIK.LV"
    description = (f"{name}: pēdējos 12 mēnešos pārdoti {area['count_12m']} dzīvokļi, mediānā "
                   f"{ppm2(area['median_ppm2_12m'])}. Cenas pa gadiem, ēku vecuma un platības grupām no VZD darījumiem.")
    change = ""
    if area["change_pct"] is not None:
        word = "pieaugusi" if area["change_pct"] > 0 else "samazinājusies" if area["change_pct"] < 0 else "nav mainījusies"
        amount = f" par {abs(area['change_pct'])}%" if area["change_pct"] else ""
        change = (f'<div class="card"><span>Pret iepriekšējiem 12 mēn.</span><strong>{"+" if area["change_pct"] > 0 else ""}'
                  f'{area["change_pct"]}%</strong></div>')
        change_text = f" Salīdzinot ar iepriekšējiem 12 mēnešiem, kvadrātmetra mediāna ir {word}{amount}."
    else:
        change_text = ""
    body = [f'<div class="crumbs"><a href="/">PACIK.LV</a> › <a href="/dzivoklu-cenas">Dzīvokļu cenas</a> › {escape(name)}</div>',
            f"<h1>Dzīvokļu cenas — {escape(name)}</h1>",
            f'<p class="lead">Reālie dzīvokļu pārdošanas darījumi ({escape(name)}) pēc VZD datiem. '
            f"Pēdējie dati: {period(end)}.{change_text}</p>",
            '<div class="cards">',
            f'<div class="card"><span>Kvadrātmetra mediāna</span><strong>{ppm2(area["median_ppm2_12m"])}</strong></div>',
            f'<div class="card"><span>Dzīvokļa cenas mediāna</span><strong>{eur(area["median_price_12m"])}</strong></div>',
            f'<div class="card"><span>Darījumi 12 mēnešos</span><strong>{area["count_12m"]}</strong></div>',
            change, "</div>"]
    if area["sizes"]:
        body.append("<h2>Cik maksā dzīvoklis pēc platības</h2><p class=\"note\">Pēdējie 24 mēneši, mediānas.</p>"
                    "<table><tr><th>Platība</th><th class=\"num\">Cena</th><th class=\"num\">€/m²</th><th class=\"num\">Darījumi</th></tr>")
        body += [f'<tr><td>{s["label"]}</td><td class="num">{eur(s["median_price"])}</td><td class="num">{ppm2(s["median_ppm2"])}</td>'
                 f'<td class="num">{s["count"]}</td></tr>' for s in area["sizes"]]
        body.append("</table>")
    if area["eras"]:
        body.append("<h2>Cenas pēc ēkas vecuma</h2><p class=\"note\">Pēdējie 24 mēneši, mediānas. Ēkas gads — ekspluatācijas sākums pēc VZD.</p>"
                    "<table><tr><th>Ēkas</th><th class=\"num\">€/m²</th><th class=\"num\">Cena</th><th class=\"num\">Darījumi</th></tr>")
        body += [f'<tr><td>{e["label"]}</td><td class="num">{ppm2(e["median_ppm2"])}</td><td class="num">{eur(e["median_price"])}</td>'
                 f'<td class="num">{e["count"]}</td></tr>' for e in area["eras"]]
        body.append("</table>")
    if area["years"]:
        top = max(y["median_ppm2"] for y in area["years"])
        body.append("<h2>Kvadrātmetra cena pa gadiem</h2>"
                    "<table><tr><th>Gads</th><th class=\"num\">€/m² (mediāna)</th><th class=\"num\">Darījumi</th></tr>")
        for y in area["years"]:
            width = max(4, round(120 * y["median_ppm2"] / top))
            partial = " (līdz " + UNTIL[end.month - 1] + ")" if y["year"] == end.year and end.month < 12 else ""
            body.append(f'<tr><td>{y["year"]}{partial}</td><td class="num">{ppm2(y["median_ppm2"])}<span class="bar" style="width:{width}px"></span></td>'
                        f'<td class="num">{y["count"]}</td></tr>')
        body.append("</table>")
    body.append('<div class="cta"><h2>Par cik var pārdot tieši tavu dzīvokli?</h2>'
                "<p>Vidējā cena neņem vērā tavu stāvu, platību un ēku. Bezmaksas aprēķins salīdzina tavu dzīvokli ar "
                "līdzīgiem darījumiem tajā pašā ēkā un tuvumā.</p>"
                '<a class="btn" href="/">Uzzināt īpašuma vērtību →</a></div>')
    if nearby:
        body.append("<h2>Citas apkaimes un pilsētas</h2><ul class=\"list\">")
        body += [f'<li><a href="/dzivoklu-cenas/{a["path"]}">{escape(title_of(a))}</a> <small>{ppm2(a["median_ppm2_12m"])}</small></li>'
                 for a in nearby]
        body.append("</ul>")
    body.append('<p class="note">Avots: VZD Nekustamā īpašuma valsts kadastra informācijas sistēmas atvērtie dati par darījumiem ar '
                "dzīvokļiem. Ņemti vērā tikai viena dzīvokļa darījumi ar visu īpašumu (bez domājamām daļām un vairāku objektu "
                "darījumiem) un cenām 300–10 000 €/m². Mediāna ir vidējā vērtība, kas nav jutīga pret atsevišķiem ļoti dārgiem vai "
                "lētiem darījumiem. Izmaiņas laika gaitā var ietekmēt arī tas, kādi dzīvokļi tika pārdoti (piemēram, vairāk jauno "
                "projektu). Tā nav sertificēta vērtētāja atzinuma aizstājēja.</p>")
    ld = {"@context": "https://schema.org", "@graph": [
        _breadcrumbs([("PACIK.LV", "/"), ("Dzīvokļu cenas", "/dzivoklu-cenas"), (name, f"/dzivoklu-cenas/{area['path']}")]),
        {"@type": "WebPage", "name": title, "url": url, "inLanguage": "lv", "description": description,
         "dateModified": end.isoformat(), "isPartOf": {"@id": BASE + "/#website"}}]}
    return _page(title, description, url, "".join(body), ld)


def index_page(areas, end):
    riga = sorted((a for a in areas.values() if a["kind"] == "riga"), key=lambda a: a["name"])
    towns = sorted((a for a in areas.values() if a["kind"] == "town"), key=lambda a: -a["count_12m"])
    title = f"Dzīvokļu cenas Rīgā un Latvijā {end.year} — pa apkaimēm un pilsētām | PACIK.LV"
    description = ("Dzīvokļu kvadrātmetra cenas visās Rīgas apkaimēs un Latvijas pilsētās pēc reāliem VZD darījumiem: "
                   "mediānas, darījumu skaits, cenas pa gadiem un ēku vecuma grupām.")
    body = ['<div class="crumbs"><a href="/">PACIK.LV</a> › Dzīvokļu cenas</div>',
            "<h1>Dzīvokļu cenas Rīgā un Latvijā</h1>",
            f'<p class="lead">Kvadrātmetra cenas mediāna pēdējos 12 mēnešos pēc VZD reģistrētajiem darījumiem. Pēdējie dati: {period(end)}.</p>',
            "<h2>Rīgas apkaimes</h2><table><tr><th>Apkaime</th><th class=\"num\">€/m²</th><th class=\"num\">Darījumi 12 mēn.</th></tr>"]
    body += [f'<tr><td><a href="/dzivoklu-cenas/{a["path"]}">{escape(a["name"])}</a></td><td class="num">{ppm2(a["median_ppm2_12m"])}</td>'
             f'<td class="num">{a["count_12m"]}</td></tr>' for a in riga]
    body.append("</table><h2>Pilsētas un ciemi</h2><table><tr><th>Vieta</th><th class=\"num\">€/m²</th><th class=\"num\">Darījumi 12 mēn.</th></tr>")
    body += [f'<tr><td><a href="/dzivoklu-cenas/{a["path"]}">{escape(a["name"])}</a>{" <small class=note>(" + escape(a["county"]) + ")</small>" if a["county"] else ""}</td>'
             f'<td class="num">{ppm2(a["median_ppm2_12m"])}</td><td class="num">{a["count_12m"]}</td></tr>' for a in towns]
    body.append("</table>")
    body.append('<div class="cta"><h2>Uzzini sava dzīvokļa vērtību</h2><p>Bezmaksas aprēķins pēc tavas adreses, platības un '
                'līdzīgiem darījumiem tuvumā.</p><a class="btn" href="/">Uzzināt īpašuma vērtību →</a></div>')
    body.append('<p class="note">Lapa rāda tikai vietas, kur pēdējos 24 mēnešos bija vismaz 15 dzīvokļu darījumi. '
                "Avots: VZD atvērtie dati par darījumiem ar dzīvokļiem.</p>")
    ld = {"@context": "https://schema.org", "@graph": [
        _breadcrumbs([("PACIK.LV", "/"), ("Dzīvokļu cenas", "/dzivoklu-cenas")]),
        {"@type": "CollectionPage", "name": title, "url": BASE + "/dzivoklu-cenas", "inLanguage": "lv",
         "description": description, "dateModified": end.isoformat()}]}
    return _page(title, description, BASE + "/dzivoklu-cenas", "".join(body), ld)


def nearby_for(area, areas, limit=12):
    """Other pages to link: the busiest neighbourhoods (Rīga) or towns, the area itself excluded."""
    same = [a for a in areas.values() if a["kind"] == area["kind"] and a["path"] != area["path"]]
    other = [a for a in areas.values() if a["kind"] != area["kind"]]
    pick = sorted(same, key=lambda a: -a["count_12m"])[:limit - 4] + sorted(other, key=lambda a: -a["count_12m"])[:4]
    return pick
