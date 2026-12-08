"""Rule-based text classification: seller type and stated urgency.

Rules are transparent on purpose: every result carries the phrases that fired, so
the agent can see why. Phase 2 may add a Gemini classifier, but its output must be
stored next to these rules, not instead of them.

Privacy: we only look for what the seller wrote about the *sale* (urgency, price
negotiable, no agents). Phrases about health, death, divorce, debts or similar
personal circumstances are deliberately not used for scoring.
"""
import re

from .normalize import strip_accents

# Phrases are matched on accent-free, lower-case text.
OWNER_PHRASES = [
    "bez starpniekiem", "bez starpnieka", "no ipasnieka", "pardod ipasnieks", "ipasnieks pardod",
    "esmu ipasnieks", "aģentus ludzu netraucet", "agentus ludzu netraucet", "bez agentiem",
    "agentiem nezvanit", "starpniekus ludzu netraucet", "privatpersona", "bez komisijas",
    "bez starpniecibas", "makleriem nezvanit", "makleri ludzu netraucet", "makleriem ludzu nezvanit",
    "собственник", "от собственника", "без посредников", "агентам не беспокоить", "хозяин продает",
]
AGENT_PHRASES = [
    "agentura", "nekustamo ipasumu kompanija", "starpniecibas", "komisijas maksa", "komisija",
    "musu birojs", "musu kompanija", "objekta nr", "objekta numurs", "piedavajam", "ekskluzivi",
    "real estate", "realty", " sia ", "brokeris", "nekustama ipasuma aģents", "nekustama ipasuma agents",
    "attistitajs", "attistitaja", "no attistitaja", "rezerve ", "jaunais projekts",
    "агентство", "наша компания", "предлагаем", "застройщик", "эксклюзив",
]
URGENCY_PHRASES = [
    "steidzami", "steidzama", "atri pardod", "atri pardot", "atra pardosana", "jaapardod", "japardod",
    "cena runajama", "iespejama atlaide", "kaulesanas", "atlaide atri", "sakara ar parcelsanos",
    "sakara ar izbrauksanu", "parcelos", "izbraucu", "zem tirgus cenas", "pardod lēti", "pardod leti",
    "iespejama vienosanas", "varam vienoties", "izskatisu piedavajumus", "izskatisim piedavajumus",
    "izskatisu visus piedavajumus", "piedavajiet savu cenu", "atbrivots dzivoklis", "atbrivota maja",
    "brivs no ires", "nepieciesams atri pardot", "nepieciesams pardot",
    "срочно", "возможен торг", "торг уместен", "рассмотрю предложения", "квартира свободна",
]

# The seller asks agents not to call: such adverts are not offered our services (owner's rule).
NO_AGENTS = re.compile(
    r"(makler|agent|agentur|starpniek|nekustamo ipasumu agent|риелтор|риэлтор|агент|посредник)\w*[\s,]+"
    r"(ludzu\s+|ludzam\s+|прошу\s+|просьба\s+)?(ne\s?zvanit|ne\s?zvaniet|ne\s?traucet|ne\s?traucejiet|"
    r"ne\s?interese|nav vajadzig|не\s+звонить|не\s+беспокоить|не\s+звоните|не\s+беспокоиться)"
    r"|(ludzu\s+)?(nezvanit|netraucet)\s+(makler|agent|starpniek)"
    r"|(makleru|agentu|starpnieku) (pakalpojumi|zvani) (nav vajadzigi|netiek pienemti)"
    r"|без\s+(риелторов|риэлторов|агентов)")

# Topics a useful advert normally covers; missing ones are listed as gaps, never as a seller trait.
TEXT_TOPICS = {
    "apartment": {
        "stāvoklis/remonts": ["remont", "stavokl", "renov", "kapital", "eiroremont", "jauns", "atjaunot"],
        "plānojums": ["planojum", "izolet", "gulamistab", "virtuv", "istab", "caurstaigajam"],
        "ēka": ["maja ", "majas", "eka", "lift", "jumt", "fasad", "kapnu telp", "siltinat", "renovet"],
        "infrastruktūra": ["skol", "veikal", "transport", "bernudarz", "infrastruktur", "park", "pietur"],
        "izmaksas/apkure": ["apkur", "komunal", "maksajum", "rekin", "apsaimniek"],
    },
    "house": {
        "stāvoklis/remonts": ["remont", "stavokl", "renov", "kapital", "jauns", "atjaunot", "buvet"],
        "plānojums": ["planojum", "gulamistab", "virtuv", "istab", "stav"],
        "komunikācijas/apkure": ["apkur", "kanaliz", "uden", "elektr", "gaze", "akas", "komunikac", "siltumsuk"],
        "zeme/apkārtne": ["zeme", "gabal", "dars", "teritorij", "zemes", "apkartn"],
        "infrastruktūra": ["skol", "veikal", "transport", "bernudarz", "infrastruktur", "pietur", "brauc"],
    },
    "land": {
        "komunikācijas": ["elektr", "uden", "kanaliz", "gaze", "komunikac"],
        "piebraukšana": ["piebrauc", "cel", "asfalt", "brauc"],
        "izmantošana/zonējums": ["apbuv", "zonejum", "lauksaimniec", "mez", "buvniecib", "detalplanojum"],
        "apkārtne": ["apkartn", "kaimin", "ezer", "upe", "jur", "skol", "veikal"],
    },
}


def no_agents_request(text: str) -> str | None:
    """The phrase in which the seller asks agents not to call, or None."""
    match = NO_AGENTS.search(_norm(text))
    return match.group(0).strip() if match else None


def text_quality(text: str, property_type: str) -> dict:
    """Rule-based check of the advert text: 0-100 (100 = complete, well-presented), issues, gaps."""
    words = re.findall(r"\w+", text or "")
    norm = _norm(text)
    score, issues = 100, []
    if len(words) < 30:
        score -= 35
        issues.append(f"Ļoti īss apraksts ({len(words)} vārdi)")
    elif len(words) < 70:
        score -= 20
        issues.append(f"Īss apraksts ({len(words)} vārdi)")
    missing = [topic for topic, stems in TEXT_TOPICS.get(property_type, {}).items()
               if not any(stem in norm for stem in stems)]
    score -= 8 * len(missing)
    letters = [c for c in (text or "") if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.3:
        score -= 10
        issues.append("Daudz teksta ar lielajiem burtiem")
    if (text or "").count("!") >= 4:
        score -= 5
        issues.append("Daudz izsaukuma zīmju")
    if missing:
        issues.append("Nav informācijas: " + ", ".join(missing))
    return {"score": max(0, score), "words": len(words), "issues": issues, "missing": missing,
            "method": "rules-v1"}
# Never scored, listed so they are visibly excluded rather than silently missed.
SENSITIVE_PHRASES = [
    "skirsan", "nave", "miris", "mirusi", "slimib", "parad", "bankrot", "izsole", "mantojum",
]

# Negations such as "aģentus lūdzu netraucēt" contain the word "agent"; owner
# phrases are checked first and removed before agent words are searched.


def _norm(text: str) -> str:
    return " " + re.sub(r"\s+", " ", strip_accents(text or "").casefold()) + " "


def _hits(text: str, phrases) -> list[str]:
    return [p for p in phrases if strip_accents(p) in text]


def classify_seller(text: str, declared: str | None = None, phone_listing_count: int = 0) -> dict:
    """Return {"seller_type": owner|agent|unknown, "confidence": 0..1, "evidence": [...]}.

    `declared` is what the source says (e.g. a portal's "private"/"company" flag).
    `phone_listing_count` is how many distinct active listings share this phone in our
    store: one person selling 5+ properties at once is almost always an agent.
    """
    evidence = []
    if declared in {"owner", "agent"}:
        evidence.append(f"Avots norāda: {'privātpersona' if declared == 'owner' else 'aģents/uzņēmums'}")
        return {"seller_type": declared, "confidence": 0.95, "evidence": evidence}

    norm = _norm(text)
    owner_hits = _hits(norm, OWNER_PHRASES)
    remaining = norm
    for hit in owner_hits:
        remaining = remaining.replace(strip_accents(hit), " ")
    agent_hits = _hits(remaining, AGENT_PHRASES)

    owner_points = len(owner_hits) * 2
    agent_points = len(agent_hits)
    if phone_listing_count >= 5:
        agent_points += 3
        evidence.append(f"Tālrunis atrodams {phone_listing_count} aktīvos sludinājumos")
    elif phone_listing_count >= 3:
        agent_points += 1
        evidence.append(f"Tālrunis atrodams {phone_listing_count} aktīvos sludinājumos")

    evidence += [f"Teksts: “{h}”" for h in owner_hits + agent_hits]
    if owner_points == agent_points == 0:
        return {"seller_type": "unknown", "confidence": 0.0, "evidence": evidence}
    if owner_points > agent_points:
        confidence = min(0.9, 0.55 + 0.15 * (owner_points - agent_points))
        return {"seller_type": "owner", "confidence": round(confidence, 2), "evidence": evidence}
    if agent_points > owner_points:
        confidence = min(0.9, 0.5 + 0.1 * (agent_points - owner_points))
        return {"seller_type": "agent", "confidence": round(confidence, 2), "evidence": evidence}
    return {"seller_type": "unknown", "confidence": 0.3, "evidence": evidence}


def urgency_signals(text: str) -> list[str]:
    """Sale-urgency phrases the seller wrote themselves (never personal circumstances)."""
    norm = _norm(text)
    return _hits(norm, URGENCY_PHRASES)


def sensitive_mentions(text: str) -> list[str]:
    """For auditing only: phrases we found and deliberately ignored."""
    return _hits(_norm(text), SENSITIVE_PHRASES)
