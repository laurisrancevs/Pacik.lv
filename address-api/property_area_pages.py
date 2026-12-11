"""HTML for the house and land price pages: /maju-cenas, /zemes-cenas and their area pages.

Same layout as the apartment pages (area_pages.py); every figure comes from property_areas.py.
"""
from html import escape

from area_pages import BASE, UNTIL, _breadcrumbs, _page, eur, period, ppm2
from property_areas import title_of

KIND_LABEL = {"riga": "Rīgas apkaimes", "novads": "Novadi", "city": "Valstspilsētas"}
CTA_HOUSE = ('<div class="cta"><h2>Par cik var pārdot tieši tavu māju?</h2>'
             "<p>Vidējā cena neņem vērā tavas mājas platību, zemi, gadu un stāvokli. Bezmaksas aprēķins salīdzina tavu "
             "māju ar līdzīgiem darījumiem tuvumā.</p><a class=\"btn\" href=\"/?tips=maja\">Uzzināt mājas vērtību →</a></div>")
CTA_LAND = ('<div class="cta"><h2>Par cik var pārdot tieši tavu zemi?</h2>'
            "<p>Bezmaksas aprēķins salīdzina tavu zemes gabalu ar līdzīgiem darījumiem tuvumā — atsevišķi apbūves, "
            "lauksaimniecības un meža zemei.</p><a class=\"btn\" href=\"/?tips=zeme\">Uzzināt zemes vērtību →</a></div>")
NOTE_HOUSE = ("Avots: VZD Nekustamā īpašuma valsts kadastra informācijas sistēmas atvērtie dati par darījumiem ar "
              "zemi un ēkām. Ņemti vērā tikai darījumi ar visu īpašumu — viena zemes vienība ar vienu dzīvojamo māju "
              "(bez domājamām daļām, vairāku īpašumu darījumiem un pašvaldības vai valsts pārdošanas). Cena par m² "
              "rēķināta pret mājas kopplatību, un tajā ir arī zemes vērtība. Tā nav sertificēta vērtētāja atzinuma aizstājēja.")
NOTE_LAND = ("Avots: VZD atvērtie dati par darījumiem ar zemi. Ņemti vērā tikai darījumi ar vienu neapbūvētu zemes "
             "vienību un visu īpašumu (bez domājamām daļām, vairāku īpašumu darījumiem un pašvaldības vai valsts "
             "pārdošanas). Zemes veids — pēc galvenā nekustamā īpašuma lietošanas mērķa. Tā nav sertificēta vērtētāja "
             "atzinuma aizstājēja.")


def _ha(value):
    return f"{int(round(value)):,}".replace(",", " ") + " €/ha"


def _unit(t):
    if t["unit"] == "ha":
        return _ha(t["median_unit"])
    return (f"{t['median_unit']:.2f}".replace(".", ",") + " €/m²") if t["median_unit"] < 10 else ppm2(t["median_unit"])


def _area_text(t):
    if t["unit"] == "ha":
        return f"{t['median_area'] / 10000:.2f}".replace(".", ",") + " ha"
    return f"{int(round(t['median_area'])):,}".replace(",", " ") + " m²"


def _change_card(pct):
    if pct is None:
        return "", ""
    word = "pieaugusi" if pct > 0 else "samazinājusies" if pct < 0 else "nav mainījusies"
    amount = f" par {abs(pct)}%" if pct else ""
    card = (f'<div class="card"><span>Pret iepriekšējiem 12 mēn.</span><strong>{"+" if pct > 0 else ""}{pct}%</strong></div>')
    return card, f" Salīdzinot ar iepriekšējiem 12 mēnešiem, kvadrātmetra mediāna ir {word}{amount}."


def _years_table(years, end, heading, fmt):
    if not years:
        return ""
    top = max(y["median"] for y in years)
    rows = [f"<h2>{heading}</h2><table><tr><th>Gads</th><th class=\"num\">Mediāna</th><th class=\"num\">Darījumi</th></tr>"]
    for y in years:
        width = max(4, round(120 * y["median"] / top))
        partial = " (līdz " + UNTIL[end.month - 1] + ")" if y["year"] == end.year and end.month < 12 else ""
        rows.append(f'<tr><td>{y["year"]}{partial}</td><td class="num">{fmt(y["median"])}<span class="bar" style="width:{width}px"></span></td>'
                    f'<td class="num">{y["count"]}</td></tr>')
    rows.append("</table>")
    return "".join(rows)


def _nearby(area, areas, base, metric, limit=12):
    same = [a for a in areas.values() if a["kind"] == area["kind"] and a["path"] != area["path"]]
    other = [a for a in areas.values() if a["kind"] != area["kind"]]
    pick = sorted(same, key=lambda a: -a["count_12m"])[:limit - 4] + sorted(other, key=lambda a: -a["count_12m"])[:4]
    if not pick:
        return ""
    items = [f'<li><a href="/{base}/{a["path"]}">{escape(title_of(a))}</a> <small>{metric(a)}</small></li>' for a in pick]
    return "<h2>Citas vietas</h2><ul class=\"list\">" + "".join(items) + "</ul>"


def _ld(title, url, description, end, crumbs, kind="WebPage"):
    return {"@context": "https://schema.org", "@graph": [
        _breadcrumbs(crumbs),
        {"@type": kind, "name": title, "url": url, "inLanguage": "lv", "description": description,
         "dateModified": end.isoformat(), "isPartOf": {"@id": BASE + "/#website"}}]}


def house_page(area, areas, end):
    name = title_of(area)
    url = f"{BASE}/maju-cenas/{area['path']}"
    title = f"Māju cenas — {name} ({end.year}) | PACIK.LV"
    description = (f"{name}: pēdējos 12 mēnešos pārdotas {area['count_12m']} privātmājas, cenas mediāna "
                   f"{eur(area['median_price_12m'])}. Cenas pa gadiem, platības un būvniecības gada grupām no VZD darījumiem.")
    card, change_text = _change_card(area["change_pct"])
    body = [f'<div class="crumbs"><a href="/">PACIK.LV</a> › <a href="/maju-cenas">Māju cenas</a> › {escape(name)}</div>',
            f"<h1>Māju cenas — {escape(name)}</h1>",
            f'<p class="lead">Reālie privātmāju pārdošanas darījumi ({escape(name)}) pēc VZD datiem. '
            f"Pēdējie dati: {period(end)}.{change_text}</p>",
            '<div class="cards">',
            f'<div class="card"><span>Mājas cenas mediāna</span><strong>{eur(area["median_price_12m"])}</strong></div>',
            f'<div class="card"><span>Cena par mājas m²</span><strong>{ppm2(area["median_ppm2_12m"])}</strong></div>',
            f'<div class="card"><span>Darījumi 12 mēnešos</span><strong>{area["count_12m"]}</strong></div>',
            card, "</div>",
            f'<p class="note">Tipiska pārdotā māja: {int(round(area["median_area_12m"]))} m², zeme '
            f'{format(int(round(area["median_land_12m"])), ",").replace(",", " ")} m² (mediānas).</p>']
    if area["sizes"]:
        body.append("<h2>Cik maksā māja pēc platības</h2><p class=\"note\">Pēdējie 24 mēneši, mediānas.</p>"
                    "<table><tr><th>Mājas platība</th><th class=\"num\">Cena</th><th class=\"num\">€/m²</th><th class=\"num\">Darījumi</th></tr>")
        body += [f'<tr><td>{s["label"]}</td><td class="num">{eur(s["median_price"])}</td><td class="num">{ppm2(s["median_ppm2"])}</td>'
                 f'<td class="num">{s["count"]}</td></tr>' for s in area["sizes"]]
        body.append("</table>")
    if area["eras"]:
        body.append("<h2>Cenas pēc būvniecības gada</h2><p class=\"note\">Pēdējie 24 mēneši, mediānas. Gads — ekspluatācijas sākums pēc VZD.</p>"
                    "<table><tr><th>Mājas</th><th class=\"num\">Cena</th><th class=\"num\">€/m²</th><th class=\"num\">Darījumi</th></tr>")
        body += [f'<tr><td>{e["label"]}</td><td class="num">{eur(e["median_price"])}</td><td class="num">{ppm2(e["median_ppm2"])}</td>'
                 f'<td class="num">{e["count"]}</td></tr>' for e in area["eras"]]
        body.append("</table>")
    body.append(_years_table(area["years"], end, "Cena par mājas m² pa gadiem", ppm2))
    body.append(CTA_HOUSE)
    body.append(_nearby(area, areas, "maju-cenas", lambda a: eur(a["median_price_12m"])))
    body.append(f'<p class="note">{NOTE_HOUSE}</p>')
    ld = _ld(title, url, description, end, [("PACIK.LV", "/"), ("Māju cenas", "/maju-cenas"), (name, f"/maju-cenas/{area['path']}")])
    return _page(title, description, url, "".join(body), ld)


def land_page(area, areas, end):
    name = title_of(area)
    url = f"{BASE}/zemes-cenas/{area['path']}"
    title = f"Zemes cenas — {name} ({end.year}) | PACIK.LV"
    first = area["types"][0]
    description = (f"{name}: zemes gabalu darījumi pēc VZD datiem — {first['label'].lower()} mediānā {_unit(first)}. "
                   "Apbūves, lauksaimniecības un meža zemes cenas, darījumu skaits un cenas pa gadiem.")
    card, change_text = _change_card(area["building_change_pct"])
    change_text = change_text.replace("kvadrātmetra mediāna", "apbūves zemes kvadrātmetra mediāna")
    body = [f'<div class="crumbs"><a href="/">PACIK.LV</a> › <a href="/zemes-cenas">Zemes cenas</a> › {escape(name)}</div>',
            f"<h1>Zemes cenas — {escape(name)}</h1>",
            f'<p class="lead">Reālie zemes gabalu pārdošanas darījumi ({escape(name)}) pēc VZD datiem. '
            f"Pēdējie dati: {period(end)}.{change_text}</p>",
            '<div class="cards">']
    body += [f'<div class="card"><span>{t["label"]}</span><strong>{_unit(t)}</strong></div>' for t in area["types"][:3]]
    body += [f'<div class="card"><span>Darījumi 12 mēnešos</span><strong>{area["count_12m"]}</strong></div>', card, "</div>",
             "<h2>Zemes cenas pēc veida</h2><p class=\"note\">Pēdējie 24 mēneši, mediānas.</p>"
             "<table><tr><th>Zemes veids</th><th class=\"num\">Cena par vienību</th><th class=\"num\">Gabala cena</th>"
             "<th class=\"num\">Platība</th><th class=\"num\">Darījumi</th></tr>"]
    body += [f'<tr><td>{t["label"]}</td><td class="num">{_unit(t)}</td><td class="num">{eur(t["median_price"])}</td>'
             f'<td class="num">{_area_text(t)}</td><td class="num">{t["count"]}</td></tr>' for t in area["types"]]
    body.append("</table>")
    body.append(_years_table(area["building_years"], end, "Apbūves zemes cena par m² pa gadiem",
                             lambda v: (f"{v:.2f}".replace(".", ",") + " €/m²") if v < 10 else ppm2(v)))
    body.append(CTA_LAND)
    body.append(_nearby(area, areas, "zemes-cenas", lambda a: _unit(a["types"][0])))
    body.append(f'<p class="note">{NOTE_LAND}</p>')
    ld = _ld(title, url, description, end, [("PACIK.LV", "/"), ("Zemes cenas", "/zemes-cenas"), (name, f"/zemes-cenas/{area['path']}")])
    return _page(title, description, url, "".join(body), ld)


def _index(areas, end, base, heading, title, description, intro, columns, row, cta, note):
    body = [f'<div class="crumbs"><a href="/">PACIK.LV</a> › {heading}</div>', f"<h1>{escape(title.split(' | ')[0])}</h1>",
            f'<p class="lead">{intro} Pēdējie dati: {period(end)}.</p>']
    for kind in ("novads", "city", "riga"):
        group = sorted((a for a in areas.values() if a["kind"] == kind), key=lambda a: -a["count_12m"])
        if not group:
            continue
        body.append(f"<h2>{KIND_LABEL[kind]}</h2><table><tr><th>Vieta</th>" +
                    "".join(f'<th class="num">{c}</th>' for c in columns) + "</tr>")
        body += [f'<tr><td><a href="/{base}/{a["path"]}">{escape(a["name"])}</a></td>' +
                 "".join(f'<td class="num">{v}</td>' for v in row(a)) + "</tr>" for a in group]
        body.append("</table>")
    body.append(cta)
    body.append(f'<p class="note">Lapa rāda tikai vietas, kur pēdējos 24 mēnešos bija vismaz 15 darījumi. {note}</p>')
    url = f"{BASE}/{base}"
    ld = _ld(title, url, description, end, [("PACIK.LV", "/"), (heading, f"/{base}")], kind="CollectionPage")
    return _page(title, description, url, "".join(body), ld)


def house_index(areas, end):
    title = f"Māju cenas Latvijā {end.year} — pa novadiem, pilsētām un Rīgas apkaimēm | PACIK.LV"
    description = ("Privātmāju cenas Latvijas novados, pilsētās un Rīgas apkaimēs pēc reāliem VZD darījumiem: "
                   "cenas mediāna, cena par m², darījumu skaits un cenas pa gadiem.")
    return _index(areas, end, "maju-cenas", "Māju cenas", title, description,
                  "Privātmāju cenu mediānas pēdējos 12 mēnešos pēc VZD reģistrētajiem darījumiem.",
                  ["Cena", "€/m²", "Darījumi 12 mēn."],
                  lambda a: [eur(a["median_price_12m"]), ppm2(a["median_ppm2_12m"]), a["count_12m"]],
                  CTA_HOUSE, "Avots: VZD atvērtie dati par darījumiem ar zemi un ēkām.")


def land_index(areas, end):
    title = f"Zemes cenas Latvijā {end.year} — apbūves, lauku un meža zeme pa novadiem | PACIK.LV"
    description = ("Zemes gabalu cenas Latvijas novados, pilsētās un Rīgas apkaimēs pēc reāliem VZD darījumiem: "
                   "apbūves zeme €/m², lauksaimniecības un meža zeme €/ha.")

    def cell(a, key):
        t = next((t for t in a["types"] if t["key"] == key), None)
        return _unit(t) if t else "—"
    return _index(areas, end, "zemes-cenas", "Zemes cenas", title, description,
                  "Zemes cenu mediānas pēdējos 24 mēnešos pēc VZD reģistrētajiem darījumiem.",
                  ["Apbūves zeme", "Lauksaimn. zeme", "Meža zeme", "Darījumi 12 mēn."],
                  lambda a: [cell(a, "building"), cell(a, "agricultural"), cell(a, "forest"), a["count_12m"]],
                  CTA_LAND, "Avots: VZD atvērtie dati par darījumiem ar zemi.")
