"""Unit and API tests. No network: the PACIK valuation API and Firestore are faked."""
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pacik_agent import classify, pipeline, scoring  # noqa: E402
from pacik_agent.models import ListingRecord  # noqa: E402
from pacik_agent.normalize import normalize_address, normalize_phone, parse_number  # noqa: E402
from pacik_agent.service import AgentService  # noqa: E402
from pacik_agent.sources import CsvExportSource, PacikSubmissionsSource  # noqa: E402
from pacik_agent.store import Store  # noqa: E402
from pacik_agent.valuation import PacikValuationClient, commission, split_address  # noqa: E402

DEMO_CSV = Path(__file__).resolve().parents[1] / "sample_data" / "DEMO_listings.csv"
TODAY = date(2026, 12, 8)


class FakeValuer:
    def __init__(self, value=120_000):
        self.value_eur = value
        self.calls = 0

    def value(self, prop):
        self.calls += 1
        if prop["property_type"] == "land":
            return {"status": "insufficient_data", "message": "Par maz darījumu"}
        return {"status": "ok", "estimated_value": self.value_eur, "estimated_min": self.value_eur * 0.9,
                "estimated_max": self.value_eur * 1.1, "price_per_m2": 2000, "comparable_count": 12,
                "confidence": "Vidēja", "comparables": []}


def rec(**kw):
    base = dict(source="t", source_id="1", property_type="apartment", address="Brīvības iela 1, Rīga",
                city="Rīga", price=100_000, area=50, rooms=2, floor=3)
    base.update(kw)
    return ListingRecord(**base)


@pytest.fixture
def svc():
    return AgentService(Store(), FakeValuer())


# ------------------------------------------------------------ normalise

def test_normalize_address_ignores_accents_noise_and_postcode():
    assert normalize_address("Brīvības iela 100, Rīga, LV-1001") == normalize_address("brivibas 100 riga")


def test_parse_number_formats():
    assert parse_number("125 000") == 125000
    assert parse_number("€ 99 900") == 99900
    assert parse_number("55,5") == 55.5
    assert parse_number("") is None


def test_phone_normalisation():
    assert normalize_phone("20 000 000") == "+37120000000"
    assert normalize_phone("+371 2000 0000") == "+37120000000"
    assert normalize_phone("123") is None


def test_split_address_like_site():
    assert split_address("Brīvības iela 100, Rīga, LV-1050") == ("Brīvības iela 100", "Rīga")


# ------------------------------------------------------------ classify

def test_owner_negation_beats_agent_word():
    result = classify.classify_seller("Pārdodu pats. Aģentus lūdzu netraucēt!")
    assert result["seller_type"] == "owner"


def test_agent_phrases():
    result = classify.classify_seller("Mūsu birojs piedāvā ekskluzīvi, objekta nr. 5")
    assert result["seller_type"] == "agent" and result["confidence"] >= 0.6


def test_declared_type_wins():
    assert classify.classify_seller("bez starpniekiem", declared="agent")["seller_type"] == "agent"


def test_many_listings_on_one_phone_means_agent():
    assert classify.classify_seller("", phone_listing_count=6)["seller_type"] == "agent"


def test_unknown_without_evidence():
    assert classify.classify_seller("Labs dzīvoklis")["seller_type"] == "unknown"


def test_sensitive_words_are_not_urgency():
    text = "Pārdodu šķiršanās dēļ"
    assert classify.urgency_signals(text) == []
    assert classify.sensitive_mentions(text)


# ------------------------------------------------------------ pipeline

def test_price_history_and_drop(svc):
    pipeline.ingest(svc.store, "default", rec(price=110_000, observed_at=date(2026, 10, 1)))
    result = pipeline.ingest(svc.store, "default", rec(price=99_000, observed_at=date(2026, 11, 1)))
    assert result["price_changed"]
    metrics = pipeline.listing_metrics(svc.store, result["listing_id"], TODAY)
    assert metrics["price_reductions"] == 1
    assert metrics["price_drop_pct"] == pytest.approx(0.1)
    assert metrics["days_on_market"] == (TODAY - date(2026, 10, 1)).days


def test_cross_source_duplicate_links_one_property(svc):
    a = pipeline.ingest(svc.store, "default", rec(source="a", address="Brīvības iela 1, Rīga, LV-1010"))
    b = pipeline.ingest(svc.store, "default", rec(source="b", address="Brivibas 1, Riga", area=50.8))
    assert a["property_id"] == b["property_id"]
    assert b["duplicate_of"] == [a["listing_id"]]


def test_different_flats_in_same_building_stay_separate(svc):
    a = pipeline.ingest(svc.store, "default", rec(source_id="1", area=50, rooms=2))
    b = pipeline.ingest(svc.store, "default", rec(source_id="2", area=80, rooms=3))
    assert a["property_id"] != b["property_id"]


def test_relisting_detected(svc):
    first = pipeline.ingest(svc.store, "default", rec(source_id="old", observed_at=date(2026, 9, 1)))
    pipeline.mark_missing_as_removed(svc.store, "default", "t", set(), date(2026, 9, 10))
    second = pipeline.ingest(svc.store, "default", rec(source_id="new", observed_at=date(2026, 11, 1)))
    assert second["relisted_from"] == first["listing_id"]
    metrics = pipeline.listing_metrics(svc.store, second["listing_id"], TODAY)
    assert metrics["times_relisted"] == 1
    assert metrics["days_on_market"] >= (TODAY - date(2026, 9, 1)).days


def test_invalid_records_skipped(svc):
    assert pipeline.ingest(svc.store, "default", rec(property_type="castle"))["action"] == "skipped"
    assert pipeline.ingest(svc.store, "default", rec(price=1))["action"] == "skipped"


def test_contact_dropped_when_not_allowed(svc):
    r = pipeline.ingest(svc.store, "default", rec(contact_phone="20000000", contact_allowed=False))
    assert svc.store.one("SELECT contact_phone FROM listings WHERE id=?", (r["listing_id"],))["contact_phone"] is None


def test_unsafe_urls_dropped(svc):
    r = pipeline.ingest(svc.store, "default", rec(url="javascript:alert(1)"))
    assert svc.store.one("SELECT url FROM listings WHERE id=?", (r["listing_id"],))["url"] is None


# ------------------------------------------------------------ scoring

def _score(svc, **kw):
    r = pipeline.ingest(svc.store, "default", rec(**kw))
    svc.rescore([r["listing_id"]], today=TODAY)
    return svc.card(r["listing_id"], TODAY)


def test_owner_scores_above_agent(svc):
    owner = _score(svc, source_id="o", description="bez starpniekiem")
    agent = _score(svc, source_id="a", area=70, description="mūsu birojs piedāvā, objekta nr. 9")
    assert owner["score"] > agent["score"]


def test_score_is_sum_of_reasons_and_bounded(svc):
    card = _score(svc, description="bez starpniekiem, steidzami", published_at=date(2026, 1, 1))
    assert 0 <= card["score"] <= 100
    assert card["score"] == max(0, min(100, sum(r["points"] for r in card["score_reasons"])))
    assert all(r["reason"] for r in card["score_reasons"])


def test_declared_intent_makes_hot(svc):
    card = _score(svc, source="pacik_submissions", source_id="s1", declared_intent="sell_soon",
                  contact_allowed=True, contact_phone="20000000", price=None)
    assert card["priority"] == "HOT"
    assert card["contact"]["phone"] == "+37120000000"


def test_outcome_lowers_score(svc):
    card = _score(svc, description="bez starpniekiem")
    after = svc.record_outcome(card["id"], "has_agent", "Jau sadarbojas", "test")
    assert after["score"] < card["score"]
    assert svc.store.one("SELECT COUNT(*) n FROM audit_log")["n"] == 1


def test_overpriced_vs_valuation(svc):
    card = _score(svc, price=150_000)  # FakeValuer says 120k
    assert any(r["signal"] == "price_vs_value" for r in card["score_reasons"])
    assert card["price_vs_value"] == pytest.approx(0.25)


def test_priority_bands():
    assert scoring.priority(80) == "HOT" and scoring.priority(50) == "WARM" and scoring.priority(10) == "COLD"


def test_commission():
    assert commission(100_000, 0.03) == 3000
    assert commission(20_000, 0.03, minimum=1500) == 1500
    assert commission(None, 0.03) is None


def test_valuation_cached(svc):
    _score(svc, source_id="1")
    _score(svc, source="other", source_id="2")  # same property
    assert svc.valuer.calls == 1


# ------------------------------------------------------------ sources

def test_demo_csv_import(svc):
    stats = svc.run_import(CsvExportSource(DEMO_CSV.read_text(encoding="utf-8")), today=TODAY)
    assert stats["created"] == 5 and stats["updated"] == 1
    assert stats["price_changes"] == 1 and stats["duplicates"] == 1
    assert len(stats["rejected"]) == 1
    leads = svc.leads(limit=50)
    assert all(c["is_demo"] for c in leads)
    assert not any(c["seller_type"] == "agent" for c in leads)
    assert len({c["property_id"] for c in leads}) == len(leads)  # duplicates collapsed
    drops = svc.leads(only_price_drops=True)
    assert [c["source_id"] for c in drops] == ["D-1001"]
    assert svc.dashboard()["totals"]["demo"] == 5


def test_csv_requires_columns():
    with pytest.raises(ValueError):
        list(CsvExportSource("a,b\n1,2\n").fetch())


class _Doc:
    def __init__(self, id_, data):
        self.id, self._d = id_, data

    def to_dict(self):
        return self._d


class _Coll:
    def __init__(self, docs):
        self.docs = docs

    def stream(self):
        return iter(self.docs)

    def document(self, doc_id):
        found = next((d for d in self.docs if d.id == doc_id), None)
        return type("Ref", (), {"get": lambda _self: type("Snap", (), {
            "exists": found is not None, "to_dict": lambda _s: found.to_dict() if found else None})()})()


class FakeFirestore:
    def __init__(self, cols):
        self.cols = cols

    def collection(self, name):
        return _Coll(self.cols.get(name, []))


def test_pacik_submissions_source():
    db = FakeFirestore({
        "submissions": [
            _Doc("abc1234567", {"propertyType": "Dzīvoklis", "address": "Brīvības iela 1, Rīga, LV-1010",
                                "city": "Rīga", "area": "50", "phone": "+37120000000", "name": "Tests",
                                "privacyConsent": True, "createdAt": "2026-12-01"}),
            _Doc("noconsent01", {"propertyType": "Dzīvoklis", "address": "X 1", "area": "40",
                                 "privacyConsent": False, "createdAt": "2026-12-01"}),
        ],
        "leadEvents": [_Doc("e1", {"type": "sale_intent", "submissionId": "abc1234567",
                                   "sellingTime": "Vēlos pārdot tuvākajā laikā", "createdAt": "2026-12-01"})],
    })
    records = list(PacikSubmissionsSource(db=db, days=3650).fetch())
    assert [r.source_id for r in records] == ["abc1234567"]
    assert records[0].declared_intent == "sell_soon" and records[0].contact_allowed


# ------------------------------------------------------------ valuation client

def test_valuation_client_maps_errors(monkeypatch):
    client = PacikValuationClient("http://x")
    monkeypatch.setattr(client, "_get", lambda path, params: (
        404, {"detail": {"code": "insufficient_comparables", "message": "maz"}}))
    prop = {"property_type": "apartment", "area": 50, "land_area": None, "land_type": None,
            "address": "Brīvības iela 1, Rīga, LV-1010", "city": "Rīga"}
    assert client.value(prop)["status"] == "insufficient_data"
    monkeypatch.setattr(client, "_get", lambda path, params: (422, {"detail": "nav dzīvojamā ēka"}))
    assert client.value(prop)["status"] == "not_valued"
    calls = []
    monkeypatch.setattr(client, "_get", lambda path, params: (calls.append(params) or (
        200, {"estimated_value": 100000, "estimated_min": 90000, "estimated_max": 110000,
              "comparable_count": 9, "confidence_label": "Augsta", "comparables": []})))
    result = client.value(prop)
    assert result["status"] == "ok" and result["price_per_m2"] == 2000
    assert calls[0]["q"] == "Brīvības iela 1" and calls[0]["property_type"] == "Dzīvoklis"


# ------------------------------------------------------------ API

@pytest.fixture
def client(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from pacik_agent import api
    monkeypatch.setenv("AGENT_API_TOKEN", "secret-test-token")
    monkeypatch.delenv("AGENT_DB_GCS", raising=False)
    api._state["service"] = AgentService(Store(), FakeValuer())
    yield TestClient(api.app)
    api._state.clear()


def test_api_requires_token(client):
    assert client.get("/api/v1/leads").status_code == 401
    assert client.get("/api/v1/leads", headers={"X-Agent-Token": "wrong"}).status_code == 401
    assert client.get("/api/v1/leads", headers={"X-Agent-Token": "secret-test-token"}).status_code == 200
    assert client.get("/health").status_code == 200


def test_api_flow(client):
    h = {"Authorization": "Bearer secret-test-token"}
    with DEMO_CSV.open("rb") as fh:
        r = client.post("/api/v1/import/csv", files={"file": ("demo.csv", fh, "text/csv")}, headers=h)
    assert r.status_code == 200, r.text
    leads = client.get("/api/v1/leads", headers=h).json()
    assert leads and leads[0]["score"] >= leads[-1]["score"]
    lid = leads[0]["id"]
    assert client.get(f"/api/v1/leads/{lid}", headers=h).json()["id"] == lid
    r = client.post(f"/api/v1/leads/{lid}/outcome", json={"outcome": "callback"}, headers=h)
    assert r.json()["contact_outcome"] == "callback"
    assert client.post(f"/api/v1/leads/{lid}/outcome", json={"outcome": "bad"}, headers=h).status_code == 422
    assert client.get("/api/v1/dashboard", headers=h).json()["totals"]["properties"] == 4
    assert any(s["key"] == "ss_com" and s["enabled"] for s in client.get("/api/v1/sources", headers=h).json())
    page = client.get("/")
    assert page.status_code == 200 and "PACIK AI Agent" in page.text


def test_api_fails_closed_without_token_in_production(monkeypatch):
    from fastapi.testclient import TestClient
    from pacik_agent import api
    monkeypatch.delenv("AGENT_API_TOKEN", raising=False)
    monkeypatch.setenv("AGENT_REQUIRE_AUTH", "1")
    api._state["service"] = AgentService(Store(), FakeValuer())
    try:
        assert TestClient(api.app).get("/api/v1/leads").status_code == 503
    finally:
        api._state.clear()


# ------------------------------------------------------------ retention

from datetime import datetime, timezone  # noqa: E402

from pacik_agent import retention  # noqa: E402


class _Snap:
    def __init__(self, exists):
        self.exists = exists


class _RetDB:
    def __init__(self, existing):
        self.existing = existing

    def collection(self, name):
        db = self

        class C:
            def document(self, doc_id):
                class D:
                    def get(self):
                        return _Snap(doc_id in db.existing)
                return D()
        return C()


NOW = datetime(2029, 1, 1, tzinfo=timezone.utc)


def test_retention_deletes_old_keeps_recent_and_clients(svc):
    old = pipeline.ingest(svc.store, "default", rec(source_id="old", observed_at=date(2026, 1, 1)))
    client = pipeline.ingest(svc.store, "default", rec(source_id="client", area=90, observed_at=date(2026, 1, 1)))
    recent = pipeline.ingest(svc.store, "default", rec(source_id="new", area=70, observed_at=date(2028, 6, 1)))
    with svc.store.tx() as conn:
        conn.execute("UPDATE listings SET contact_outcome='signed' WHERE id=?", (client["listing_id"],))
    dry = retention.run(svc.store, _RetDB(set()), now=NOW, dry_run=True)
    assert dry["expired"] == 1 and dry["deleted"] == 0 and dry["kept_clients"] == 1
    report = retention.run(svc.store, _RetDB(set()), now=NOW)
    assert report["deleted"] == 1
    ids = {r["id"] for r in svc.store.query("SELECT id FROM listings")}
    assert ids == {client["listing_id"], recent["listing_id"]}
    assert svc.store.one("SELECT COUNT(*) n FROM price_history WHERE listing_id=?", (old["listing_id"],))["n"] == 0
    assert svc.store.one("SELECT COUNT(*) n FROM properties")["n"] == 2


def test_retention_follows_website_deletion(svc):
    kept = pipeline.ingest(svc.store, "default", rec(source="pacik_submissions", source_id="keep1234567",
                                                    contact_allowed=True, contact_phone="20000000", price=None))
    gone = pipeline.ingest(svc.store, "default", rec(source="pacik_submissions", source_id="gone1234567",
                                                    area=80, contact_allowed=True, contact_phone="21111111",
                                                    price=None))
    report = retention.run(svc.store, _RetDB({"keep1234567"}), now=datetime.now(timezone.utc))
    assert report["removed_at_source"] == 1 and report["firestore_checked"]
    assert {r["id"] for r in svc.store.query("SELECT id FROM listings")} == {kept["listing_id"]}
    assert gone["listing_id"] not in {r["id"] for r in svc.store.query("SELECT id FROM listings")}


def test_retention_keeps_data_when_firestore_unreadable(svc):
    pipeline.ingest(svc.store, "default", rec(source="pacik_submissions", source_id="x123456789", price=None))

    class Broken:
        def collection(self, name):
            raise RuntimeError("down")
    report = retention.run(svc.store, Broken(), now=datetime.now(timezone.utc))
    assert report["deleted"] == 0 and report["firestore_error"] == "RuntimeError"


def test_internal_retention_closed_without_config(client):
    assert client.post("/internal/retention").status_code == 404


# ------------------------------------------------------------ ss.com RSS

from pacik_agent.sscom import SsComRssSource  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures"


def _ss_source(price_override=None):
    def fetch(url):
        name = "sscom_land_FAKE.xml" if "plots-and-lands" in url else "sscom_flats_FAKE.xml"
        data = (FIX / name).read_text(encoding="utf-8")
        if price_override:
            data = data.replace("135,000", price_override)
        return data.encode("utf-8")
    return SsComRssSource(feeds=["flats/riga/all/sell", "plots-and-lands/riga-region/all/sell"],
                          fetch=fetch, pause_s=0)


def test_sscom_parse_fields():
    recs = {r.source_id.split("/")[-1]: r for r in _ss_source().fetch()}
    a = recs["testaa"]
    assert (a.property_type, a.address, a.city) == ("apartment", "Testa 39, Rīga", "Rīga")
    assert (a.price, a.area, a.rooms, a.floor) == (135000, 72, 3, 4)
    assert a.published_at == date(2026, 9, 1)
    assert a.contact_phone is None and a.photo_url is None and not a.contact_allowed
    assert recs["testbb"].price == 99900 and recs["testbb"].address == "Parauga 1, Rīga"
    land = recs["testcc"]
    assert land.property_type == "land" and land.land_area == 1200 and land.city == "Mārupe"
    assert land.address == "Mārupe, Mārupe"  # truncated street falls back to the area block


def test_sscom_import_scores_and_price_drop(svc):
    stats = svc.run_import(_ss_source(), today=TODAY)
    assert stats["created"] == 3
    cards = {c["source_id"].split("/")[-1]: c for c in svc.leads(include_agents=True, limit=10)}
    assert cards["testaa"]["seller_type"] == "owner"
    assert cards["testbb"]["seller_type"] == "agent"  # developer
    assert "ss.com" in cards["testaa"]["next_action"] or cards["testaa"]["priority"] == "COLD"
    svc.run_import(_ss_source("125,000"), today=TODAY)
    card = svc.card(cards["testaa"]["id"], TODAY)
    assert card["price"] == 125000 and card["price_reductions"] == 1


def test_sscom_bad_feed_does_not_stop_others(svc):
    def fetch(url):
        if "plots" in url:
            raise OSError("down")
        return (FIX / "sscom_flats_FAKE.xml").read_bytes()
    source = SsComRssSource(feeds=["plots-and-lands/riga/all/sell", "flats/riga/all/sell"], fetch=fetch, pause_s=0)
    stats = svc.run_import(source, today=TODAY)
    assert stats["created"] == 2 and stats["rejected"] == [{"feed": "plots-and-lands/riga/all/sell",
                                                            "reason": "OSError: down"}]


def test_street_variants():
    client = PacikValuationClient("http://x")
    assert "Valdemāra iela 39" in client.street_variants("Valdemāra 39")
    assert client.street_variants("Brīvības iela 1") == ["Brīvības iela 1"]


def test_internal_sscom_closed_without_config(client):
    assert client.post("/internal/import/sscom").status_code == 404


def test_api_sscom_feed_push(client):
    h = {"Authorization": "Bearer secret-test-token"}
    xml = (FIX / "sscom_flats_FAKE.xml").read_text(encoding="utf-8")
    r = client.post("/api/v1/import/sscom-feeds", json={"feeds": {"flats/riga/all/sell": xml}}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["created"] == 2
    assert client.post("/api/v1/import/sscom-feeds", json={"feeds": {"evil/feed": xml}},
                       headers=h).status_code == 422
    bomb = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><rss></rss>'
    assert client.post("/api/v1/import/sscom-feeds", json={"feeds": {"flats/riga/all/sell": bomb}},
                       headers=h).status_code == 422
    assert client.post("/api/v1/import/sscom-feeds", json={"feeds": {}}).status_code == 401


def test_infer_land_type():
    from pacik_agent.sscom import infer_land_type
    assert infer_land_type("Pārdod zemi privātmājas būvniecībai") == "building"
    assert infer_land_type("Lauksaimniecības zeme 5 ha") == "agricultural"
    assert infer_land_type("Mežs ar jaunaudzi") == "forest"
    assert infer_land_type("Zemes gabals Mārupē") is None


def test_valuation_redone_when_inputs_change(svc):
    r = pipeline.ingest(svc.store, "default", rec(property_type="land", area=None, land_area=1200,
                                                  address="Testa 1, Mārupe", city="Mārupe"))
    svc.rescore([r["listing_id"]])
    calls = svc.valuer.calls
    svc.rescore([r["listing_id"]])
    assert svc.valuer.calls == calls  # cached
    pipeline.ingest(svc.store, "default", rec(property_type="land", area=None, land_area=1200,
                                              address="Testa 1, Mārupe", city="Mārupe", land_type="building"))
    svc.rescore([r["listing_id"]])
    assert svc.valuer.calls == calls + 1


# ------------------------------------------------------------ morning plan / Telegram

from pacik_agent import daily_plan, telegram  # noqa: E402


class FakeBot:
    def __init__(self, updates=None):
        self.sent, self.updates = [], updates or []

    def __call__(self, method, payload):
        if method == "getMe":
            return {"ok": True, "result": {"username": "pacik_test_bot"}}
        if method == "getUpdates":
            return {"ok": True, "result": self.updates if "offset" not in payload else []}
        if method == "sendMessage":
            self.sent.append(payload)
            return {"ok": True, "result": {}}
        return {"ok": False, "description": "unknown"}


def test_daily_plan_contents_and_privacy(svc):
    svc.run_import(CsvExportSource(DEMO_CSV.read_text(encoding="utf-8")), today=TODAY)
    pipeline.ingest(svc.store, "default", rec(source="pacik_submissions", source_id="sub1234567",
                                              contact_allowed=True, contact_phone="29999999",
                                              contact_name="Slepens Vārds", declared_intent="sell_soon",
                                              price=None, area=44, observed_at=date.today()))
    svc.rescore()
    plan = daily_plan.build(svc)
    assert plan["pacik_new"] and plan["priority"]
    messages = daily_plan.render(plan)
    text = "\n".join(messages)
    assert "Labrīt" in text and "Dienas stratēģija" in text and "PACIK.LV" in text
    assert "29999999" not in text and "Slepens" not in text and "+371" not in text
    assert all(len(m) <= 4096 for m in messages)


def test_render_splits_long_plans():
    block = "\n".join("x" * 100 for _ in range(100))
    parts = daily_plan._pack([block, "end"])
    assert len(parts) >= 3 and all(len(p) <= 3900 for p in parts)


def test_telegram_link_requires_code(svc):
    bot_fake = FakeBot()
    bot = telegram.Telegram("t", transport=bot_fake)
    link = telegram.start_link(svc.store, "default", bot)
    code = link["url"].split("start=")[1]
    assert link["url"].startswith("https://t.me/pacik_test_bot?start=")
    bot_fake.updates = [{"update_id": 1, "message": {"chat": {"id": 666, "type": "private"}, "text": "/start wrong"}}]
    assert not telegram.confirm_link(svc.store, "default", bot)["linked"]
    bot_fake.updates.append({"update_id": 2, "message": {"chat": {"id": 42, "type": "private"},
                                                         "text": f"/start {code}"}})
    assert telegram.confirm_link(svc.store, "default", bot)["linked"]
    assert telegram.get_setting(svc.store, "default", "telegram_chat_id") == 42
    assert bot_fake.sent[-1]["chat_id"] == 42
    assert not telegram.confirm_link(svc.store, "default", bot)["linked"]  # code used up


def test_api_send_plan(client, monkeypatch):
    from pacik_agent import api
    h = {"X-Agent-Token": "secret-test-token"}
    fake = FakeBot()
    monkeypatch.setattr(api, "_bot", lambda: telegram.Telegram("t", transport=fake))
    monkeypatch.setattr(telegram, "bot_token", lambda: "t")
    assert client.post("/api/v1/telegram/send-plan", headers=h).json() == {"sent": 0,
                                                                          "reason": "Telegram nav savienots"}
    svc = api._state["service"]
    telegram.set_setting(svc.store, "default", "telegram_chat_id", 7)
    r = client.post("/api/v1/telegram/send-plan", headers=h)
    assert r.json()["sent"] >= 1 and fake.sent[0]["parse_mode"] == "HTML"
    assert client.get("/api/v1/telegram/status", headers=h).json() == {"bot_configured": True, "linked": True}
    assert client.get("/api/v1/daily-plan", headers=h).json()["messages"]
    assert client.post("/internal/daily-plan").status_code == 404


def test_latvian_plural():
    assert daily_plan.plural(1, "klients", "klienti") == "1 klients"
    assert daily_plan.plural(21, "klients", "klienti") == "21 klients"
    assert daily_plan.plural(11, "klients", "klienti") == "11 klienti"
    assert daily_plan.plural(3, "klients", "klienti") == "3 klienti"


# ------------------------------------------------------------ Pipedrive (faked, no network)

from pacik_agent import crm  # noqa: E402


class FakePipedrive(crm.Pipedrive):
    """Records every call; returns scripted data. Never touches the network."""

    def __init__(self, persons=None, leads=None):
        super().__init__("fake-token")
        self.persons, self.leads, self.calls = persons or [], leads or [], []

    def call(self, method, path, body=None, params=None):
        self.calls.append((method, path, body, params))
        if path == "/api/v2/persons/search":
            return {"items": [{"item": p} for p in self.persons if p["phone"] == params["term"]]}
        if path == "/api/v2/leads/search":
            return {"items": [{"item": l} for l in self.leads]}
        if path == "/v1/leadLabels":
            return [{"id": "lbl-hot", "name": "HOT"}, {"id": "lbl-cold", "name": "COLD"}]
        if path == "/v1/activityTypes":
            return [{"name": "Aukstais zvans", "key_string": "aukstais_zvans"}, {"name": "Follow-up", "key_string": "followup"}]
        if method == "POST" and path == "/api/v2/persons":
            return {"id": 501}
        if method == "POST" and path == "/v1/leads":
            return {"id": "lead-uuid-1"}
        return {"id": 1}

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


def _crm_card(svc, **kw):
    kw.setdefault("source", "ss_com")
    return _score(svc, **kw)


def test_crm_lookup_finds_existing_lead_by_address(svc):
    card = _crm_card(svc)
    pd = FakePipedrive(leads=[{"id": "L1", "title": "[WARM] Dzīvoklis, Brīvības iela 1 (ss.com)"}])
    check = crm.lookup(svc.store, card, pd)
    assert check["in_crm"] and check["via"] == "lead_by_address" and check["lead_id"] == "L1"
    with pytest.raises(ValueError):
        crm.create_draft(svc.store, "default", card, check, "test")


def test_crm_lookup_website_sync_and_existing_person(svc):
    sub = _crm_card(svc, source="pacik_submissions", source_id="sub1", contact_allowed=True,
                    contact_phone="20000001", price=None)
    db = FakeFirestore({"crmSync": [_Doc("sub1", {"lead_id": "W1", "person_id": 7})]})
    assert crm.lookup(svc.store, sub, FakePipedrive(), firestore_db=db)["via"] == "website_sync"
    other = _crm_card(svc, source_id="o2", area=77, address="Tērbatas iela 5, Rīga",
                      contact_allowed=True, contact_phone="20000002")
    pd = FakePipedrive(persons=[{"id": 42, "name": "Jānis", "phone": "+37120000002"}])
    check = crm.lookup(svc.store, other, pd)
    assert check == {"in_crm": False, "via": None, "person_id": 42, "person_name": "Jānis"}
    assert not pd.writes()


def test_crm_draft_needs_phone_and_no_duplicate_drafts(svc):
    card = _crm_card(svc)
    check = crm.lookup(svc.store, card, FakePipedrive())
    with pytest.raises(ValueError, match="tālruņa"):
        crm.create_draft(svc.store, "default", card, check, "test")
    card = svc.set_contact(card["id"], "Anna", "20 000 003", "test")
    assert card["contact"]["phone"] == "+37120000003"
    draft = crm.create_draft(svc.store, "default", card, check, "test", due=date(2026, 12, 9))
    assert draft["payload"]["title"].endswith("Brīvības iela 1 (ss.com)")
    assert draft["payload"]["activity"] == {"type_name": "Aukstais zvans", "due": "2026-12-09",
                                            "subject": f"Aukstais zvans īpašniekam ({card['priority']})"}
    assert "+37120000003" not in draft["payload"]["note_html"]  # phone goes to the person, not the note
    with pytest.raises(ValueError, match="melnraksts"):
        crm.create_draft(svc.store, "default", card, check, "test")


def test_crm_test_mode_writes_nothing(svc, monkeypatch):
    monkeypatch.delenv("AGENT_CRM_MODE", raising=False)
    card = svc.set_contact(_crm_card(svc)["id"], None, "20000004", "test")
    pd = FakePipedrive()
    draft = crm.create_draft(svc.store, "default", card, crm.lookup(svc.store, card, pd), "test")
    result = crm.execute(svc.store, "default", draft["id"], pd, "test")
    assert result["status"] == "simulated" and result["would_send"]["person"]["phone"] == "+37120000004"
    assert not pd.writes()
    assert crm.lookup(svc.store, card, pd)["in_crm"]  # simulated link blocks a second draft in test mode
    with pytest.raises(ValueError):
        crm.execute(svc.store, "default", draft["id"], pd, "test")


def test_crm_live_mode_creates_person_lead_note_activity_once(svc, monkeypatch):
    monkeypatch.setenv("AGENT_CRM_MODE", "live")
    card = svc.set_contact(_crm_card(svc, description="bez starpniekiem")["id"], "Pēteris", "20000005", "test")
    pd = FakePipedrive()
    check = crm.lookup(svc.store, card, pd)
    draft = crm.create_draft(svc.store, "default", card, check, "test")
    result = crm.execute(svc.store, "default", draft["id"], pd, "test")
    assert result["status"] == "sent" and result["lead_id"] == "lead-uuid-1" and result["person_id"] == 501
    paths = [c[1] for c in pd.writes()]
    assert paths == ["/api/v2/persons", "/v1/leads", "/v1/notes", "/api/v2/activities"]
    lead_body = pd.writes()[1][2]
    assert lead_body["person_id"] == 501 and lead_body["value"]["currency"] == "EUR"
    assert pd.writes()[3][2]["type"] == "aukstais_zvans"
    again = crm.lookup(svc.store, card, pd)
    assert again["in_crm"] and again["via"] == "agent" and not again["simulated"]


def test_crm_live_reuses_person_found_at_send_time(svc, monkeypatch):
    monkeypatch.setenv("AGENT_CRM_MODE", "live")
    card = svc.set_contact(_crm_card(svc)["id"], None, "20000006", "test")
    draft = crm.create_draft(svc.store, "default", card, crm.lookup(svc.store, card, FakePipedrive()), "test")
    pd = FakePipedrive(persons=[{"id": 77, "name": "X", "phone": "+37120000006"}])  # appeared meanwhile
    assert crm.execute(svc.store, "default", draft["id"], pd, "test")["person_id"] == 77
    assert "/api/v2/persons" not in [c[1] for c in pd.writes()]


def test_crm_reject_and_retention_cleanup(svc):
    card = svc.set_contact(_crm_card(svc, observed_at=date(2026, 1, 1))["id"], None, "20000007", "test")
    draft = crm.create_draft(svc.store, "default", card, crm.lookup(svc.store, card, FakePipedrive()), "test")
    assert crm.reject(svc.store, "default", draft["id"], "test")["status"] == "rejected"
    with pytest.raises(KeyError):
        crm.reject(svc.store, "default", draft["id"], "test")
    retention.run(svc.store, _RetDB(set()), now=NOW)
    assert svc.store.one("SELECT COUNT(*) n FROM crm_actions")["n"] == 0


def test_crm_stale_leads():
    cards = [{"first_seen": "2026-12-01", "contact_outcome": None}, {"first_seen": "2026-12-07"},
             {"first_seen": "2026-12-01", "contact_outcome": "callback"}]
    assert crm.stale_leads(cards, days=3, today=TODAY) == [cards[0]]


def test_crm_api_flow(client, monkeypatch):
    from pacik_agent import api
    monkeypatch.delenv("AGENT_CRM_MODE", raising=False)
    monkeypatch.setattr(api, "_crm_client", lambda: FakePipedrive())
    monkeypatch.setattr(crm, "api_token", lambda: "fake")
    h = {"X-Agent-Token": "secret-test-token"}
    svc = api._state["service"]
    lid = _crm_card(svc)["id"]
    assert client.get("/api/v1/crm/status", headers=h).json()["mode"] == "test"
    assert client.post(f"/api/v1/leads/{lid}/crm/draft", headers=h, json={}).status_code == 409  # no phone
    assert client.post(f"/api/v1/leads/{lid}/contact", headers=h, json={"phone": "abc"}).status_code in (400, 422)
    assert client.post(f"/api/v1/leads/{lid}/contact", headers=h, json={"phone": "20000008"}).status_code == 200
    draft = client.post(f"/api/v1/leads/{lid}/crm/draft", headers=h, json={"due": "2026-12-10"}).json()
    assert [a["id"] for a in client.get("/api/v1/crm/actions?status=draft", headers=h).json()] == [draft["id"]]
    done = client.post(f"/api/v1/crm/actions/{draft['id']}/approve", headers=h).json()
    assert done["status"] == "simulated"
    assert client.get(f"/api/v1/leads/{lid}/crm", headers=h).json()["in_crm"] is True


def test_daily_plan_shows_crm_drafts(svc):
    card = svc.set_contact(_crm_card(svc, description="bez starpniekiem")["id"], "Slepens", "20000009", "test")
    crm.create_draft(svc.store, "default", card, crm.lookup(svc.store, card, FakePipedrive()), "test")
    text = "\n".join(daily_plan.render(daily_plan.build(svc)))
    assert "CRM melnraksti" in text and "20000009" not in text and "Slepens" not in text


# ------------------------------------------------------------ instant alerts

from pacik_agent import alerts  # noqa: E402

RIGA = alerts.RIGA
DAY = datetime(2026, 12, 8, 12, 0, tzinfo=RIGA)
NIGHT = datetime(2026, 12, 8, 23, 30, tzinfo=RIGA)


class _AlertBot:
    def __init__(self):
        self.sent = []

    def send(self, chat_id, text):
        self.sent.append(text)


def _pacik_sell_soon(svc, sid, area):
    r = pipeline.ingest(svc.store, "default", rec(source="pacik_submissions", source_id=sid, area=area,
                                                  contact_allowed=True, contact_phone="29999998",
                                                  contact_name="Slepens", declared_intent="sell_soon",
                                                  price=None, observed_at=date.today()))
    svc.rescore([r["listing_id"]])
    return r["listing_id"]


def test_alerts_first_run_marks_only_then_sends_new_once(svc):
    _pacik_sell_soon(svc, "s1", 40)
    bot = _AlertBot()
    first = alerts.notify(svc, bot, 1, now=DAY)
    assert first == {"new": 1, "sent": 0, "reason": "first_run"} and not bot.sent
    _pacik_sell_soon(svc, "s2", 61)
    assert alerts.notify(svc, bot, 1, now=DAY)["sent"] == 1
    text = "\n".join(bot.sent)
    assert "grib pārdot drīz" in text and "29999998" not in text and "Slepens" not in text
    assert alerts.notify(svc, bot, 1, now=DAY)["new"] == 0  # never twice


def test_alerts_quiet_hours_and_unlinked(svc):
    _pacik_sell_soon(svc, "s1", 40)
    alerts.notify(svc, None, None, now=DAY)  # first run
    _pacik_sell_soon(svc, "s2", 61)
    bot = _AlertBot()
    assert alerts.notify(svc, bot, 1, now=NIGHT)["reason"] == "quiet_hours" and not bot.sent
    _pacik_sell_soon(svc, "s3", 75)
    assert alerts.notify(svc, None, None, now=DAY)["reason"] == "telegram_not_linked"
    assert alerts.notify(svc, bot, 1, now=DAY)["new"] == 0  # marked, not re-sent in the morning


def test_alerts_price_drop_on_priority_listing(svc):
    _pacik_sell_soon(svc, "seed", 33)
    alerts.notify(svc, None, None, now=DAY)
    first = pipeline.ingest(svc.store, "default", rec(source="ss_com", source_id="d1", price=140_000,
                                                      description="bez starpniekiem, cena runājama",
                                                      observed_at=date(2026, 9, 1)))
    pipeline.ingest(svc.store, "default", rec(source="ss_com", source_id="d1", price=125_000,
                                              description="bez starpniekiem, cena runājama",
                                              observed_at=date(2026, 12, 7)))
    lid = first["listing_id"]
    with svc.store.tx() as conn:  # a WARM listing: the drop is the event (a HOT one alerts as HOT)
        conn.execute("UPDATE listings SET score=55 WHERE id=?", (lid,))
    assert f"drop:{lid}:125000" in [e[0] for e in alerts.events(svc)]
    bot = _AlertBot()
    assert alerts.notify(svc, bot, 1, now=DAY)["sent"] == 1


def test_internal_pacik_import_closed_without_config(client):
    assert client.post("/internal/import/pacik-submissions").status_code == 404
