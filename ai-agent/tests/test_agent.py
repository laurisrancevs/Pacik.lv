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


def test_score_v1_is_sum_of_reasons_and_bounded(svc):
    card = _score(svc, source="pacik_submissions", source_id="v1", declared_intent="sell_3_6m",
                  contact_allowed=True, contact_phone="20000001", price=None)
    assert card["score_model"] == "seller-motivation-v1"
    assert card["score"] == max(0, min(100, sum(r["points"] for r in card["score_reasons"])))
    assert all(r["reason"] for r in card["score_reasons"])


def test_score_v2_rescales_over_known_criteria(svc):
    card = _score(svc, description="bez starpniekiem, steidzami", published_at=date(2026, 1, 1))
    assert card["score_model"] == "lead-score-v2" and 0 <= card["score"] <= 100
    crit = card["score_criteria"]
    known = {k: v for k, v in crit.items() if v["fraction"] is not None}
    expected = round(sum(v["fraction"] * v["max"] for v in known.values()) / sum(v["max"] for v in known.values()) * 100)
    assert card["score"] == expected
    assert "Vājas fotogrāfijas" in card["score_missing"]  # not analysed = missing, not negative
    assert card["score_confidence"] in {"zema", "vidēja", "augsta"}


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
    assert card["score_criteria"]["price_vs_market"]["fraction"] == 1.0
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
    assert telegram.get_setting(svc.store, "default", "telegram_link") is None  # code used up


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
    def __init__(self, photo_fails=False):
        self.sent, self.buttons, self.silent, self.replies, self.photos = [], [], [], [], []
        self.photo_fails = photo_fails

    def send(self, chat_id, text, buttons=None, silent=False, reply_to=None):
        self.sent.append(text)
        self.buttons.append(buttons)
        self.silent.append(silent)
        self.replies.append(reply_to)
        return {"message_id": 100 + len(self.sent)}

    def send_photo(self, chat_id, photo, caption, silent=False):
        if self.photo_fails:
            raise RuntimeError("cannot fetch")
        self.photos.append(photo)
        return self.send(chat_id, caption, silent=silent)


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
    night = alerts.notify(svc, bot, 1, now=NIGHT)  # owner's 24/7 spec: delivered, but without sound
    assert night["reason"] == "silent_night" and night["sent"] == 1 and bot.silent == [True]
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
    svc.rescore([lid])  # valued at 120 000: 125 000 is within the owner's +10 % bar
    with svc.store.tx() as conn:  # a WARM listing: the drop is the event (a HOT one alerts as HOT)
        conn.execute("UPDATE listings SET score=55 WHERE id=?", (lid,))
    assert f"drop:{lid}:125000" in [e[0] for e in alerts.events(svc)]
    bot = _AlertBot()
    assert alerts.notify(svc, bot, 1, now=DAY)["sent"] == 1


def test_internal_pacik_import_closed_without_config(client):
    assert client.post("/internal/import/pacik-submissions").status_code == 404


# ------------------------------------------------------------ ss.com pages, Gemini (faked), Lead Score v2

from pacik_agent import enrich, outcomes, sscom_page  # noqa: E402
from pacik_agent import gemini as gemini_mod  # noqa: E402
import base64  # noqa: E402
import json as _json  # noqa: E402

PAGE = (FIX / "sscom_page_FAKE.html").read_text(encoding="utf-8")
PAGE_OK = PAGE.replace("Mākleriem lūdzu nezvanīt!", "Pārdod īpašnieks.").replace(
    'id="tdo_6">602.<', 'id="tdo_6">P. kara<')  # a "602." flat is excluded (owner, 2026-12-08)
PAGE_URL_T = "https://www.ss.com/msg/lv/real-estate/flats/riga/teika/abcdef.html"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100


class FakeGemini:
    def __init__(self, photo_score=30):
        self.calls, self.photo_score = [], photo_score

    def analyse_listing(self, facts, description, photos):
        self.calls.append(("listing", facts, len(photos)))
        return ({"photo_quality": {"score": self.photo_score, "issue_codes": ["dark"], "issues": ["Tumšas bildes"],
                                   "missing_views": [], "main_photo_ok": False, "recommendations": ["Gaismu"]},
                 "text_quality": {"score": 40, "issues": ["Īss"], "missing_info": [], "language_errors": [],
                                  "contradictions": [], "recommendations": []},
                 "seller": {"looks_like": "owner", "evidence": []},
                 "motivation_quotes": ["Cena runājama", "izdomāts citāts"],
                 "no_agents_requested": False, "no_agents_quote": "", "highlights": []}, 5000, 500)

    def call_strategy(self, facts, description, analysis):
        self.calls.append(("strategy", facts))
        return ({"why_call": "Jauns īpašnieka sludinājums", "problems": ["Tumšas bildes"], "value_offer": "x",
                 "opening": "Labdien! Mani sauc [vārds].", "questions": ["a", "b", "c", "d"],
                 "objections": [], "next_step": "Tikšanās"}, 2000, 800)


def _ss_listing(svc, **kw):
    base = dict(source="ss_com", source_id="flats/riga/centre/abcdef", url=PAGE_URL_T, area=52, rooms=2, floor=3,
                price=99_000, address="Testa iela 1, Rīga", observed_at=date.today())
    base.update(kw)
    r = pipeline.ingest(svc.store, "default", rec(**base))
    svc.rescore([r["listing_id"]])
    return r["listing_id"]


def test_page_parser_and_redaction():
    page = sscom_page.parse_page(PAGE)
    assert page["status"] == "ok" and page["price"] == 95_000 and page["views"] == 137
    assert page["options"]["Iela"] == "Testa iela 1" and page["date"] == "2026-12-05"
    assert page["photos"] == ["https://i.ss.com/gallery/1/2/3/flats-riga-teika-111.800.jpg",
                              "https://i.ss.com/gallery/1/2/3/flats-riga-teika-112.800.jpg"]  # no dupes, no foreign
    assert "20-00" not in _json.dumps(page, ensure_ascii=False)  # contact block never read
    assert sscom_page.parse_page((FIX / "sscom_page_removed_FAKE.html").read_text(encoding="utf-8"))["status"] == "removed"
    assert sscom_page.parse_page(PAGE.replace("/ Pārdod", "/ Izīrē"))["status"] == "mismatch"
    assert sscom_page.redact("zvani 26 123 456, a@b.lv; kadastrs 01000123456") == \
        "zvani [tālrunis], [e-pasts]; kadastrs 01000123456"


def test_no_agents_and_text_rules():
    assert classify.no_agents_request("Mākleriem lūdzu nezvanīt!")
    assert classify.no_agents_request("Агентам не беспокоить")
    assert not classify.no_agents_request("Pārdod īpašnieks bez starpniekiem")
    short = classify.text_quality("Pārdodu dzīvokli.", "apartment")
    assert short["score"] < 40 and "plānojums" in short["missing"]


def test_page_flow_do_not_contact(svc):
    lid = _ss_listing(svc)
    assert [i["listing_id"] for i in enrich.work(svc)] == [lid]
    result = enrich.ingest_page(svc, lid, PAGE_URL_T, PAGE)
    assert result["status"] == "ok" and result["do_not_contact"] and result["photos_wanted"] == []
    card = svc.card(lid)
    assert card["do_not_contact"] and card["price"] == 95_000 and "nezvanīt" in card["next_action"]
    assert card["id"] not in [c["id"] for c in svc.leads(callable_only=True)]
    assert enrich.work(svc) == []  # read once; no re-check before 7 days


def test_page_flow_analysis_cache_budget_and_strategy(svc, monkeypatch):
    monkeypatch.setattr(enrich, "STRATEGY_MIN_SCORE", 0)
    lid = _ss_listing(svc)
    result = enrich.ingest_page(svc, lid, PAGE_URL_T, PAGE_OK)
    assert len(result["photos_wanted"]) == 2
    with pytest.raises(ValueError):
        enrich.analyse(svc, lid, [{"url": "https://i.ss.com/gallery/9/9/9/x.800.jpg",
                                   "data": base64.b64encode(JPEG).decode()}], FakeGemini())
    ai = FakeGemini()
    photos = [{"url": u, "data": base64.b64encode(JPEG).decode()} for u in result["photos_wanted"]]
    out = enrich.analyse(svc, lid, photos, ai)
    assert out["status"] == "ok" and out["strategy"] == "ok" and out["usd"] > 0
    card = svc.card(lid)
    assert card["analysis"]["motivation_quotes"] == ["Cena runājama"]  # invented quote dropped
    assert card["strategy"]["questions"] == ["a", "b", "c"]
    assert card["score_criteria"]["photos"]["fraction"] == 0.7  # photo score 30 -> 70 % of 20 points
    assert enrich.analyse(svc, lid, photos, ai)["status"] == "cached"
    assert enrich.photos_wanted(svc, lid) == []
    assert len([c for c in ai.calls if c[0] == "listing"]) == 1
    usage = enrich.usage(svc.store, "default")
    assert usage["today"]["calls"] == 2 and usage["month"]["usd"] > 0


def test_daily_ai_cap(svc, monkeypatch):
    monkeypatch.setattr(enrich, "AI_DAILY_LISTINGS", 0)
    lid = _ss_listing(svc)
    assert enrich.ingest_page(svc, lid, PAGE_URL_T, PAGE_OK)["photos_wanted"] == []


def test_page_changes_recheck_and_removal(svc):
    lid = _ss_listing(svc, observed_at=date(2026, 11, 20), published_at=date(2026, 11, 20))
    enrich.ingest_page(svc, lid, PAGE_URL_T, PAGE_OK, today=date(2026, 11, 20))
    items = enrich.work(svc, today=date(2026, 12, 8))
    assert items and items[0]["reason"] == "recheck_14d"
    changed = PAGE_OK.replace("Remonts 2019. gadā.", "Remonts 2020. gadā. Cena runājama.")
    assert enrich.ingest_page(svc, lid, PAGE_URL_T, changed)["changes"] == ["description_changed"]
    enrich.ingest_page(svc, lid, PAGE_URL_T, (FIX / "sscom_page_removed_FAKE.html").read_text(encoding="utf-8"))
    card = svc.card(lid)
    assert card["status"] == "removed" and [e["kind"] for e in card["events"]] == ["description_changed",
                                                                                 "removed_confirmed"]


def test_page_for_other_advert_is_refused(svc):
    lid = _ss_listing(svc, area=120)  # page says 52 m2
    assert enrich.ingest_page(svc, lid, PAGE_URL_T, PAGE_OK)["status"] == "mismatch"
    with pytest.raises(KeyError):
        enrich.ingest_page(svc, lid, "https://www.ss.com/msg/lv/real-estate/flats/riga/x/zzz.html", PAGE_OK)


def test_gemini_cost():
    assert gemini_mod.cost_usd("gemini-3.5-flash-lite", 1_000_000, 0) == 0.33
    assert gemini_mod.price("gemini-3.8-flash", date(2026, 12, 20)) == (0.825, 4.125)
    assert gemini_mod.price("gemini-3.8-flash", date(2027, 1, 2)) == (1.65, 8.25)


def test_telegram_buttons(svc):
    lid = _ss_listing(svc)
    telegram.set_setting(svc.store, "default", "telegram_chat_id", 42)
    pressed = []

    def on_button(listing_id, action):
        pressed.append((listing_id, action))
        svc.record_outcome(listing_id, action, None, "telegram")
        return "ok"
    fake = FakeBot(updates=[
        {"update_id": 5, "callback_query": {"id": "q1", "data": f"o:{lid}:i", "message": {"chat": {"id": 42}, "message_id": 7}}},
        {"update_id": 6, "callback_query": {"id": "q2", "data": f"o:{lid}:x", "message": {"chat": {"id": 666}, "message_id": 8}}},
    ])
    calls = []
    bot = telegram.Telegram("t", transport=lambda m, p: calls.append((m, p)) or (
        {"ok": True, "result": fake.updates if "offset" not in p else []} if m == "getUpdates" else {"ok": True, "result": True}))
    result = telegram.poll(svc.store, "default", bot, on_button)
    assert result["updates"] == 2 and result["buttons"] == 1 and pressed == [(lid, "interested")]
    assert svc.card(lid)["contact_outcome"] == "interested"
    assert telegram.get_setting(svc.store, "default", "telegram_offset") == 7
    answers = [p["text"] for m, p in calls if m == "answerCallbackQuery"]
    assert answers == ["ok", "Nav atļauts."]
    log = svc.store.one("SELECT features_json FROM outcome_log WHERE listing_id=?", (lid,))
    assert _json.loads(log["features_json"])["model"] == "lead-score-v2"


def test_card_text_has_no_contacts(svc, monkeypatch):
    monkeypatch.setattr(enrich, "STRATEGY_MIN_SCORE", 0)
    lid = _ss_listing(svc)
    svc.set_contact(lid, "Slepens", "20000077", "test")
    result = enrich.ingest_page(svc, lid, PAGE_URL_T, PAGE_OK)
    enrich.analyse(svc, lid, [{"url": u, "data": base64.b64encode(JPEG).decode()} for u in result["photos_wanted"]],
                   FakeGemini())
    text = alerts.card_text(svc.card(lid))
    assert "Lead Score" in text and "Foto: 30/100" in text and "Sarunas ievads" in text
    assert "20000077" not in text and "Slepens" not in text
    assert len(telegram.lead_buttons(lid)[0]) == 3


def test_outcome_learning_needs_data_then_suggests(svc):
    report = outcomes.report(svc.store, "default", scoring.DEFAULT_WEIGHTS)
    assert "Nepietiek datu" in report["status"] and not report["suggestions"]
    with svc.store.tx() as conn:
        for i in range(40):
            photos_bad = i % 2 == 0
            outcome = "meeting" if photos_bad and i % 4 == 0 else ("interested" if photos_bad else "not_interested")
            conn.execute("INSERT INTO outcome_log (tenant_id, listing_id, outcome, at, actor, features_json) "
                         "VALUES ('default', ?, ?, datetime('now'), 't', ?)",
                         (1000 + i, outcome, _json.dumps({"criteria": {"photos": 0.8 if photos_bad else 0.1},
                                                          "source": "ss_com"})))
    report = outcomes.report(svc.store, "default", scoring.DEFAULT_WEIGHTS)
    photos = [s for s in report["suggestions"] if s["criterion"] == "photos"]
    assert photos and photos[0]["suggested"] > 20 and report["total"]["n"] == 40


def test_api_pc_endpoints(client, monkeypatch):
    from pacik_agent import api
    h = {"X-Agent-Token": "secret-test-token"}
    svc = api._state["service"]
    lid = _ss_listing(svc)
    monkeypatch.setattr(api, "_gemini", lambda: FakeGemini())
    work = client.get("/api/v1/sscom/work", headers=h).json()
    assert work["items"][0]["listing_id"] == lid
    page = client.post("/api/v1/sscom/page", headers=h, json={"listing_id": lid, "url": PAGE_URL_T, "html": PAGE_OK}).json()
    photos = [{"url": u, "data": base64.b64encode(JPEG).decode()} for u in page["photos_wanted"]]
    assert client.post("/api/v1/sscom/photos", headers=h, json={"listing_id": lid, "photos": photos}).json()["status"] == "ok"
    assert client.get("/api/v1/ai/usage", headers=h).json()["today"]["calls"] >= 1
    bad = client.put("/api/v1/scoring/weights", headers=h, json={"weights": {"nope": 5}})
    assert bad.status_code == 422
    ok = client.put("/api/v1/scoring/weights", headers=h, json={"weights": {"photos": 30}}).json()
    assert ok["weights"]["photos"] == 30
    assert "status" in client.get("/api/v1/insights/outcomes", headers=h).json()
    assert client.post("/internal/telegram/poll").status_code == 404


def test_work_retries_unanalysed_page(svc):
    lid = _ss_listing(svc)
    res = enrich.ingest_page(svc, lid, PAGE_URL_T, PAGE_OK, date.today())
    assert res["photos_wanted"]
    # the photo upload never arrived: the page comes back once, as a retry
    items = enrich.work(svc, today=date.today())
    assert [i["reason"] for i in items if i["listing_id"] == lid] == ["retry_analysis"]
    enrich.analyse(svc, lid, [], FakeGemini(), date.today())
    assert not [i for i in enrich.work(svc, today=date.today()) if i["listing_id"] == lid]


def test_persist_is_serialised():
    from pacik_agent import storage_sync
    assert storage_sync._lock.acquire(blocking=False)
    storage_sync._lock.release()


# ------------------------------------------------------------ 24/7 monitor: segments, two-stage alerts, commands

from pacik_agent import commands, monitor, segments  # noqa: E402

RSS_ITEM = """<rss><channel><item><title>Pārdod 2-ist. dzīvokli</title>
<link>https://www.ss.com/msg/lv/real-estate/flats/riga/centre/zzfake.html</link>
<pubDate>Tue, 08 Dec 2026 11:20:26 +0300</pubDate>
<description><![CDATA[<a href="https://www.ss.com/msg/lv/real-estate/flats/riga/centre/zzfake.html"><img src="https://i.ss.com/gallery/8/1/2/999.t.jpg"></a>
Iela: <b>Testa iela 9</b><br/>Ist.: <b>2</b><br/>m²: <b>55</b><br/>Stāvs: <b>3/5</b><br/>Cena: <b>120,000  €</b><br/>]]></description>
</item></channel></rss>"""


def test_segments_follow_owner_priorities():
    assert segments.classify("apartment", "real-estate/flats/riga/centre/abc")[0] == 1
    assert segments.classify("apartment", "flats/riga/teika/abc", "Skanstes rajonā, jauns projekts")[0] == 1
    assert segments.classify("apartment", "flats/riga/teika/abc") == (5, "Rīga — Teika (dzīvoklis)")
    assert segments.classify("house", "homes-summer-residences/riga/mezhapark/abc") == (2, "Māja Rīgā — Mežaparks")
    assert segments.classify("house", "homes-summer-residences/riga-region/marupes-pag/tiraine/a")[0] == 3
    assert segments.classify("apartment", "flats/jurmala/majori/abc")[0] == 4
    assert segments.classify("house", "homes-summer-residences/other/x/abc", "Rindu māja ar dārzu")[0] == 4
    assert segments.classify("land", "plots-and-lands/riga/centre/abc")[0] == 5
    assert segments.classify("apartment", "flats/riga-region/salaspils/abc")[0] == 6
    assert segments.classify("land", "plots-and-lands/riga-region/x/abc")[0] == 6


def test_rss_item_gives_photo_time_and_segment(svc):
    import xml.etree.ElementTree as ET
    from pacik_agent.sscom import SsComRssSource, parse_item
    item = next(ET.fromstring(RSS_ITEM).iter("item"))
    record = parse_item(item, "flats/riga/centre/sell")
    assert record.photo_url == "https://i.ss.com/gallery/8/1/2/999.800.jpg"
    assert record.published_ts == "2026-12-08T08:20:26+00:00"
    svc.run_import(SsComRssSource(feeds=["flats/riga/centre/sell"], fetch=lambda u: RSS_ITEM.encode(), pause_s=0),
                   value=False)
    row = svc.store.one("SELECT * FROM listings WHERE source_id LIKE '%zzfake'")
    assert row["segment"] == 1 and row["detected_at"] and row["photo_url"].endswith(".800.jpg")


def _new_centre_flat(svc, sid="zz1", agent=False, page=True, text="Pārdodu savu dzīvokli", where="riga/centre"):
    from datetime import timezone as _tz
    from pacik_agent import sellers
    r = pipeline.ingest(svc.store, "default", rec(
        source="ss_com", source_id=f"real-estate/flats/{where}/{sid}", price=120_000, area=55,
        address=f"Testa iela {len(sid)}{sid[-1]}, Rīga",
        url=f"https://www.ss.com/msg/lv/real-estate/flats/{where}/{sid}.html",
        photo_url="https://i.ss.com/gallery/8/1/2/999.800.jpg", photo_allowed=True,
        description=text, observed_at=date.today()))
    lid = r["listing_id"]
    if page:  # the PC read the page: ss.com's contact block with or without a company
        signals = {"company": agent, "company_name": "MANOR&CO" if agent else None, "company_logo": agent,
                   "website": False, "pdf": False, "profile_photo": False}
        now = datetime.now(_tz.utc).isoformat(timespec="seconds")
        with svc.store.tx() as conn:
            conn.execute("INSERT INTO listing_pages (listing_id, first_fetched_at, fetched_at, page_status, "
                         "description, seller_signals_json) VALUES (?,?,?, 'ok', ?, ?)",
                         (lid, now, now, text, _json.dumps(signals)))
        sellers.apply(svc.store, "default", lid)
    svc.rescore([lid])  # valued: the Telegram bar needs price vs value
    return lid


def test_two_stage_alert_with_photo_then_reply(svc):
    _pacik_sell_soon(svc, "seed", 33)
    alerts.notify(svc, None, None, now=DAY)  # first run marks only
    lid = _new_centre_flat(svc)
    _new_centre_flat(svc, "zz2", agent=True)  # MANOR&CO logo in ss.com contacts: never announced
    waiting = _new_centre_flat(svc, "zz3", page=False)  # page not read yet: wait for the company check
    bot = _AlertBot()
    now = datetime.now(RIGA)  # real time: the 10-minute seller wait is checked
    first = alerts.notify(svc, bot, 1, now=now)
    assert first["sent"] == 1 and len(bot.photos) == 1, bot.sent
    assert "Jauns · Rīgas centrs" in bot.sent[0] and "Iespējams īpašnieks" in bot.sent[0]
    assert "provizorisks" in bot.sent[0] and "MANOR" not in "\n".join(bot.sent)
    assert svc.card(waiting)["seller_class"] == "UNKNOWN"
    stage1_id = {r["listing_id"]: r["message_id"] for r in svc.store.query(
        "SELECT listing_id, message_id FROM alerts_sent WHERE kind='new'")}
    assert alerts.notify(svc, bot, 1, now=now)["new"] == 0  # lid: analysis not ready yet
    enrich._store_ai(svc, lid, "listing", "k", "m", "ok",
                     {"photo_quality": {"score": 20, "issues": ["Tumšas bildes"]},
                      "text_quality": {"score": 30, "issues": []}}, 1, 1, 0.001)
    assert alerts.notify(svc, bot, 1, now=now)["sent"] == 1
    assert bot.replies[-1] == stage1_id[lid] and bot.buttons[-1] and "Tumšas bildes" in bot.sent[-1]
    assert alerts.notify(svc, bot, 1, now=now)["new"] == 0  # never twice
    # 15 minutes later the unread one goes out with a warning
    later = now + __import__("datetime").timedelta(minutes=15)
    with svc.store.tx() as conn:
        conn.execute("UPDATE listings SET detected_at=? WHERE id=?",
                     ((datetime.now(timezone.utc) - __import__("datetime").timedelta(minutes=15)).isoformat(timespec="seconds"), waiting))
    sent_before = len(bot.sent)
    alerts.notify(svc, bot, 1, now=later)
    # seller unknown and its page never read: no company check, so not sent (owner, 2026-12-09)
    assert svc.card(waiting)["score"] <= 30 and not alerts.wanted(svc.card(waiting))
    assert len(bot.sent) == sent_before


def test_rest_of_riga_announced_once_without_ai(svc):
    _pacik_sell_soon(svc, "seed", 33)
    alerts.notify(svc, None, None, now=DAY)
    lid = _new_centre_flat(svc, "rr1", where="riga/teika")
    _new_centre_flat(svc, "rr2", where="riga-region/salaspils")  # outside Riga: lists only
    bot = _AlertBot()
    now = datetime.now(RIGA)
    assert alerts.notify(svc, bot, 1, now=now)["sent"] == 1
    assert "Jauns · Rīga — Teika (dzīvoklis)" in bot.sent[0]
    assert svc.card(lid)["segment"] == 5
    from pacik_agent import sellers
    sellers.set_manual(svc.store, "default", lid, "UNKNOWN", "tests")  # owners would still get AI
    with svc.store.tx() as conn:  # an hour later: no AI for tier 5, so no second message
        conn.execute("UPDATE listing_pages SET fetched_at=? WHERE listing_id=?",
                     ((datetime.now(timezone.utc) - __import__("datetime").timedelta(hours=1)).isoformat(timespec="seconds"), lid))
    assert alerts.notify(svc, bot, 1, now=now)["sent"] == 0


def test_announced_then_agency_gets_correction(svc):
    from pacik_agent import sellers
    _pacik_sell_soon(svc, "seed", 33)
    alerts.notify(svc, None, None, now=DAY)
    lid = _new_centre_flat(svc)
    bot = _AlertBot()
    now = datetime.now(RIGA).replace(hour=12)
    alerts.notify(svc, bot, 1, now=now)
    sellers.set_manual(svc.store, "default", lid, "AGENT_CONFIRMED", "tests")
    assert alerts.notify(svc, bot, 1, now=now)["sent"] == 1
    assert "Labojums" in bot.sent[-1] and bot.silent[-1] is True and bot.replies[-1]


def test_photo_failure_falls_back_to_text_and_pause(svc):
    _pacik_sell_soon(svc, "seed", 33)
    alerts.notify(svc, None, None, now=DAY)
    _new_centre_flat(svc)
    bot = _AlertBot(photo_fails=True)
    assert commands.handle(svc, "/pause")[0].startswith("⏸")
    assert alerts.notify(svc, bot, 1, now=datetime.now(RIGA))["reason"] == "paused" and not bot.sent
    commands.handle(svc, "/resume")
    _new_centre_flat(svc, "zz9")
    alerts.notify(svc, bot, 1, now=datetime.now(RIGA).replace(hour=12))
    assert len(bot.sent) == 1 and not bot.photos and "Jauns" in bot.sent[0]


def test_seller_classes_from_page_text_and_photos():
    from pacik_agent import sellers
    names = sellers.agency_names.__wrapped__() if hasattr(sellers.agency_names, "__wrapped__") else \
        sorted(sellers.KNOWN_AGENCIES, key=len, reverse=True)
    none = {"company": False, "company_logo": False, "website": False, "pdf": False, "profile_photo": False}
    d = sellers.decide
    assert d(none | {"company": True, "company_name": "SIA Jauna Aģentūra"}, "Pārdod dzīvokli", None, names,
             True)[0] == "AGENT_CONFIRMED"
    assert d(none | {"company_logo": True}, "", None, names, True)[0] == "AGENT_CONFIRMED"
    assert d(none, "Piedāvājam ekskluzīvi. MANOR&CO", None, names, True)[0] == "AGENT_CONFIRMED"
    assert d(none, "Skaists dzīvoklis", {"agency_watermark": "Latio"}, names, True)[0] == "AGENT_CONFIRMED"
    assert d(none | {"website": True}, "Skaists dzīvoklis", None, names, True)[0] == "AGENT_LIKELY"
    assert d(none, "Piedāvājam dzīvokli, komisija 3%", None, names, True)[0] == "AGENT_LIKELY"
    assert d(none, "Pārdod īpašnieks, bez starpniekiem", None, names, True)[0] == "OWNER_CONFIRMED"
    assert d(none, "Skaists dzīvoklis", None, names, True)[0] == "OWNER_LIKELY"  # no logo: positive, not proof
    assert d(None, "Skaists dzīvoklis", None, names, False)[0] == "UNKNOWN"
    assert d(none, "Sludinājums arī City24", None, names, True)[0] == "OWNER_LIKELY"  # a portal is not a broker
    assert d(none, "Pārdodu bez komisijas", None, names, True)[0] == "OWNER_CONFIRMED"
    klass, reasons = d(none | {"company": True, "company_name": "ARCO"}, "", None, names, True)
    assert reasons and "ARCO" in reasons[0]


def test_unknown_agency_is_learned_and_spotted_in_text(svc):
    from pacik_agent import sellers
    sellers.learn_agency(svc.store, "default", "SIA Zilais Jumts")
    names = sellers.agency_names(svc.store, "default")
    assert "zilais jumts" in names
    none = {"company": False, "company_logo": False, "website": False, "pdf": False, "profile_photo": False}
    assert sellers.decide(none, "Zilais Jumts. Piedāvājam", None, names, True)[0] == "AGENT_CONFIRMED"
    assert sellers.decide(none, "Zilais Jumts", None, names, True)[0] == "AGENT_LIKELY"  # name alone: check


def test_pc_reduces_contact_block_to_company_signals():
    import importlib.util
    spec = importlib.util.spec_from_file_location("uploader", Path(__file__).parents[1] / "tools" / "sscom_uploader.py")
    uploader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(uploader)
    page = ('<div id="msg_div_msg">Teksts</div><div id="tr_cont"><table class="contacts_table"><tr>'
            '<td class="ads_contacts_name">Tālrunis:</td><td class="ads_contacts">(+371) 29-11-*** Jānis Bērziņš.</td>'
            '</tr><tr><td class="ads_contacts_name">WWW:</td><td><a href="/go/x.html">apskatīties</a></td></tr>'
            '<tr><td class="ads_contacts_name">Uzņēmums:</td><td class="ads_contacts">SIA MANOR&amp;CO '
            '<img src="https://i.ss.com/images/logo/6/1234.jpg?v=8"></td></tr></table>'
            '<img src="https://i.ss.com/images/profile/3/1/55.th.jpg"></div>'
            '<td class="msg_footer">Datums: 05.12.2026 09:15</td>')
    cleaned = uploader.clean_page(page)
    assert "Jānis" not in cleaned and "29-11" not in cleaned and "images/profile" not in cleaned
    signals = sscom_page.seller_signals(cleaned)
    assert signals["company"] and signals["company_logo"] and signals["website"] and signals["profile_photo"]
    assert signals["company_name"] == "SIA MANOR&CO"
    assert "Datums: 05.12.2026" in cleaned


def test_commands_answer_and_never_show_contacts(svc):
    lid = _new_centre_flat(svc)
    svc.set_contact(lid, "Slepens", "20000077", "test")
    for command in ["/new", "/centrs", "/majas", "/hot", "/owners", "/pricecuts", "/badphotos", "/today", "/parbaude",
                    "/stats", "/status", "/help", "/xyz"]:
        replies = commands.handle(svc, command)
        assert replies, command
        joined = "\n".join(replies)
        assert "20000077" not in joined and "Slepens" not in joined
    assert "Testa iela" in "\n".join(commands.handle(svc, "/centrs"))
    assert commands.handle(svc, "hello") == []


def test_poll_runs_commands_only_for_linked_chat(svc):
    telegram.set_setting(svc.store, "default", "telegram_chat_id", 42)
    calls = []
    updates = [{"update_id": 1, "message": {"chat": {"id": 42, "type": "private"}, "text": "/stats"}},
               {"update_id": 2, "message": {"chat": {"id": 666, "type": "private"}, "text": "/stats"}}]
    bot = telegram.Telegram("t", transport=lambda m, p: calls.append((m, p)) or (
        {"ok": True, "result": updates if "offset" not in p else []} if m == "getUpdates"
        else {"ok": True, "result": {"message_id": 1}}))
    telegram.poll(svc.store, "default", bot, lambda *a: "ok", lambda text: commands.handle(svc, text))
    sent = [p for m, p in calls if m == "sendMessage"]
    assert len(sent) == 1 and sent[0]["chat_id"] == 42 and "Monitorings šodien" in sent[0]["text"]


def test_feed_gaps_and_watchdog(svc):
    from datetime import timedelta as _td, timezone as _tz
    t0 = datetime(2026, 12, 8, 8, 0, tzinfo=_tz.utc)
    old = "".join(f"<item><pubDate>Tue, 08 Dec 2026 07:{i:02d}:00 +0000</pubDate></item>" for i in range(20))
    assert monitor.record_feeds(svc.store, "default", {"f": old}, now=t0) == []
    fresh = "".join(f"<item><pubDate>Tue, 08 Dec 2026 09:{i:02d}:00 +0000</pubDate></item>" for i in range(20))
    assert monitor.record_feeds(svc.store, "default", {"f": fresh}, now=t0 + _td(hours=2)) == ["f"]
    assert monitor.watchdog(svc.store, "default", now=t0 + _td(hours=2, minutes=5)) is None
    down = monitor.watchdog(svc.store, "default", now=t0 + _td(hours=2, minutes=30))
    assert down and "apstājies" in down
    assert monitor.watchdog(svc.store, "default", now=t0 + _td(hours=2, minutes=40)) is None  # once
    monitor.record_feeds(svc.store, "default", {"f": fresh}, now=t0 + _td(hours=3))
    assert "atkal darbojas" in monitor.watchdog(svc.store, "default", now=t0 + _td(hours=3, minutes=1))


def test_morning_and_evening_reports(svc):
    _new_centre_flat(svc)
    plan = daily_plan.render(daily_plan.build(svc))
    assert any("Jaunie dzīvokļi Rīgas centrā" in m for m in plan)
    evening = daily_plan.evening(svc)
    assert "Dienas kopsavilkums" in evening[0] and any("Sistēmas statuss" in m for m in evening)


def test_ai_only_for_priority_segments_or_owner(svc):
    lid = _ss_listing(svc, source_id="flats/riga/teika/abcdef")  # tier 5, seller not known
    assert enrich.ingest_page(svc, lid, PAGE_URL_T, PAGE_OK)["photos_wanted"] == [] or \
        svc.store.one("SELECT seller_type FROM listings WHERE id=?", (lid,))["seller_type"] == "owner"


def test_seller_text_rules_checked_on_real_false_alarms():
    from pacik_agent import sellers
    names = sorted(sellers.KNOWN_AGENCIES, key=len, reverse=True)
    none = {"company": False, "company_logo": False, "website": False, "pdf": False, "profile_photo": False}
    d = lambda text: sellers.decide(none, text, None, names, True)[0]  # noqa: E731
    assert d("Pārdošanā ekskluzīva, pilnībā pabeigta māja") == "OWNER_LIKELY"
    assert d("Iespēja iegādāties nomaksā bez bankas starpniecības") == "OWNER_LIKELY"
    assert d("Dzīvoklis pieder SIA, pārdodu") == "OWNER_LIKELY"
    assert d("Attīstītājs piedāvā iegādāties dzīvokļus") == "AGENT_LIKELY"
    assert d("Labā māja. Pārdošanā 8. kārta, bezprocentu nomaksa") == "AGENT_LIKELY"
    assert d("Piedāvājam dzīvokli. Komisija 3 %") == "AGENT_LIKELY"
    assert d("Piedāvājam iegādāties dzīvokli") == "OWNER_LIKELY"  # one weak word alone is not enough


# ------------------------------------------------------------ VZD cadastre profile (spec of 2026-12-08)

def _cadastre_db(path):
    """A tiny made-up cadastre DB in the real schema (TEST DATA, not real properties)."""
    import sqlite3
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
    import build_cadastre_db as b
    con = sqlite3.connect(path)
    con.executescript(b.SCHEMA + b.INDEXES)
    con.executemany("INSERT INTO buildings VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
        ("01000999001001", "900001", "01000999001", "Dzīvojamā ēka", "Triju vai vairāku dzīvokļu mājas",
         1200.0, 5, 1912, "Ķieģeļu mūris", "V3", 24),
        ("80760999002001", "900002", "80760999002", "Dzīvojamā māja", "Viena dzīvokļa mājas",
         180.0, 2, 2006, "Gāzbetona bloki", "V1", 1),
        ("80760999002002", "900002", "80760999002", "Šķūnis", "Citas ēkas", 20.0, 1, 1990, None, "V4", 0)])
    con.executemany("INSERT INTO premises VALUES (?,?,?,?,?,?,?)", [
        ("01000999001001005", "01000999001001", "910005", "Dzīvoklis", 2, 3, 61.2),
        ("01000999001001006", "01000999001001", "910006", "Dzīvoklis", 3, 3, 61.0),
        ("01000999001001007", "01000999001001", "910007", "Dzīvoklis", 3, 2, 48.0)])
    con.executemany("INSERT INTO parcels VALUES (?,?,?,?)", [
        ("01000999001", 900.0, "Daudzdzīvokļu māju apbūve (900 m²)", "privāta"),
        ("80760999002", 1500.0, "Individuālo dzīvojamo māju apbūve (1500 m²)", "privāta")])
    con.executemany("INSERT INTO cad_values VALUES (?,?,?,?)", [
        ("01000999001001006", "univ", 70000, "2025-01-01"), ("80760999002001", "univ", 150000, "2025-01-01"),
        ("80760999002", "univ", 40000, "2025-01-01")])
    con.executemany("INSERT INTO encumbrances VALUES (?,?,?,?,?,?)", [
        ("80760999002001", "7312050601", "ekspluatācijas aizsargjoslas teritorija ap elektrisko tīklu gaisvadu līniju",
         0.01, "ha", "2025-02-01"),  # routine in towns: not a risk
        ("80760999002", "7315030100", "ceļa servitūta teritorija", 0.02, "ha", "2025-02-01")])
    con.execute("INSERT INTO meta VALUES ('built_at','2026-12-08T00:00:00Z')")
    con.commit()
    con.close()
    return str(path)


def test_cadastre_profile_flat_house_and_no_guessing(tmp_path):
    from pacik_agent import cadastre
    db = _cadastre_db(tmp_path / "c.db")
    flat = cadastre.profile("900001", "apartment", area=61, floor=3, path=db)
    assert flat["match"] == "flat" and flat["flat"]["nr"] == "01000999001001006"
    assert flat["cadastral_value"]["value"] == 70000 and flat["building"]["year"] == 1912
    unsure = cadastre.profile("900001", "apartment", area=61, floor=None, path=db)  # two flats fit: no flat
    assert unsure["match"] == "building" and "flat" not in unsure and unsure["flat_candidates"] == 2
    house = cadastre.profile("900002", "house", area=120, land_area=2000, path=db)
    assert house["building"]["nr"] == "80760999002001"  # the dwelling, not the shed
    assert house["cadastral_value"]["value"] == 190000  # building + land
    assert len(house["mismatches"]) == 2 and "zemes platība 2000" in house["mismatches"][1]
    assert house["risks"] == ["ceļa servitūta teritorija"]
    assert cadastre.profile("999999", "house", area=100, path=db)["status"] == "no_match"
    assert cadastre.profile(None, "house", area=100, path=db)["status"] == "no_match"
    links = cadastre.links("https://www.ss.com/msg/lv/x.html", "80760999002001", None)
    assert links["tirgusdati"].startswith("https://tirgusdati.lv/vesture?q=https%3A")
    assert links["kadastrakarte"].endswith("q=80760999002001")


def test_value_levels_use_deal_quartiles_or_say_why_not():
    from pacik_agent.valuation import value_levels
    comps = [{"price_per_m2": x} for x in (1500, 1600, 1700, 1800, 1900, 2000)]
    lv = value_levels(100_000, 55, comps)
    assert lv["conservative"] <= 100_000 <= lv["optimistic"] and "6 darījumu" in lv["basis"]
    house = value_levels(300_000, 150, comps, 240_000, 360_000, "house")
    assert house["conservative"] == 240_000 and "modeļa" in house["basis"]
    few = value_levels(100_000, 55, comps[:3], 80_000, 120_000)
    assert few["conservative"] == 80_000 and "mazāk par 5" in few["basis"]


def test_profile_feeds_score_and_telegram_report(tmp_path, monkeypatch):
    from pacik_agent import alerts, cadastre, enrich
    db = _cadastre_db(tmp_path / "c.db")
    monkeypatch.setattr(cadastre, "DB_PATH", db)

    class Valuer(FakeValuer):
        def value(self, prop):
            out = super().value(prop)
            out.update(address_code="900002", levels={"conservative": 230_000, "likely": 250_000,
                                                      "optimistic": 270_000, "basis": "6 darījumu"},
                       comparables=[{"address": "Testa iela 3, Mārupe", "date": "2026-05-01", "price": 240_000,
                                     "price_per_m2": 1900}])
            return out
    s = AgentService(Store(), Valuer(250_000))
    r = pipeline.ingest(s.store, "default", rec(
        source="ss_com", source_id="homes-summer-residences/riga-region/marupes-pag/h1", property_type="house",
        address="Testa iela 1, Mārupe", city="Mārupe", area=120, land_area=2000, rooms=4, floor=None,
        price=300_000, url="https://www.ss.com/msg/lv/real-estate/homes-summer-residences/h1.html",
        description="Pārdodu savu māju", observed_at=TODAY))
    lid = r["listing_id"]
    s.rescore([lid])
    profile = enrich.build_profile(s, lid)
    assert profile["status"] == "ok"
    card = s.card(lid)
    assert card["score_criteria"]["register"]["fraction"] == 1.0
    text = alerts.card_text(card)
    assert "230 000 €" in text and "<b>250 000 €</b>" in text and "Kadastrs:" in text
    assert "ēka 2006. g." in text and "zeme 1500 m²" in text and "Riski:" in text
    assert "tirgusdati.lv/vesture" in text and "kadastrakarte.lv" in text and "Testa iela 3" in text
    assert "kadastrālā vērtība 190 000 €" in text
    assert enrich.refresh_profiles(s) == 0  # done once per property


def test_street_abbreviations_expand():
    c = PacikValuationClient()
    assert c.street_variants("Kurzemes pr. 96") == ["Kurzemes prospekts 96"]
    assert c.street_variants("Valdemāra 39")[0] == "Valdemāra 39"
    assert c.street_variants("Ganību d. 11") == ["Ganību dambis 11"]
    assert c.street_variants("Brīvības 162k2")[0] == "Brīvības 162 k-2"
    assert "Brīvības gatve 162 k-2" in c.street_variants("Brīvības 162k2")
    assert c.street_variants("Latgales 285 k. 5")[1] == "Latgales iela 285 k-5"


TD_PAGE = """<html><body><!-- TEST DATA: made-up tirgusdati.lv history page, not a real advert -->
<ul class="spec-status">
  <li><i class="dot dot--green"></i>Aktīvs, pārbaudīts 08.12.2026 03:10</li>
  <li><i class="dot dot--soft"></i>Pirmoreiz fiksēts 01.03.2026</li>
  <li><i class="dot dot--soft"></i>4 fiksēti stāvokļi</li>
</ul>
<table class="history"><thead><tr><th>Datums</th><th>Cena</th><th>Izmaiņa</th><th>Piezīme</th></tr></thead><tbody>
<tr><td>08.12.2026 01:10</td><td>300 000 EUR</td><td class="delta-flat">—</td><td class="muted">bez izmaiņām</td></tr>
<tr><td>01.09.2026 10:00</td><td>300 000 EUR</td><td class="delta-down">−10 000 EUR</td><td class="muted">cena pazemināta</td></tr>
<tr><td>01.06.2026 10:00</td><td>310 000 EUR</td><td class="delta-down">−20 000 EUR</td><td class="muted">cena pazemināta</td></tr>
<tr><td>01.03.2026 12:15</td><td>330 000 EUR</td><td class="delta-flat">—</td><td class="muted">Sludinājums pievienots</td></tr>
</tbody></table></body></html>"""

KK_PAGE = """<html><body><!-- TEST DATA: made-up kadastrakarte.lv building card -->
<h1>Testa iela 1, Mārupe</h1><p class="sc-type">Dzīvojamā ēka · kadastra apzīmējums 8076 099 9002 001</p>
<dl class="sc-facts"><div class="sc-f"><dt>Veids</dt><dd>Viena dzīvokļa mājas</dd></div>
<div class="sc-f"><dt>Būvēts</dt><dd>2006. gadā</dd></div><div class="sc-f"><dt>Stāvi</dt><dd>2</dd></div>
<div class="sc-f"><dt>Platība</dt><dd>180 m²</dd></div><div class="sc-f"><dt>Renovēta</dt><dd>2024. gadā</dd></div>
<div class="sc-f"><dt>Kadastrālā vērtība</dt><dd>150 000 €</dd></div></dl>
<h2>Riski</h2><p>Plūdi: daļa zemes applūstošā teritorijā. Komunālie parādi: RS parāds 120 €.</p></body></html>"""


def test_external_history_and_building_card_from_pc(tmp_path, monkeypatch):
    from pacik_agent import alerts, cadastre, enrich, extsources
    db = _cadastre_db(tmp_path / "c.db")
    monkeypatch.setattr(cadastre, "DB_PATH", db)

    class Valuer(FakeValuer):
        def value(self, prop):
            return super().value(prop) | {"address_code": "900002"}
    s = AgentService(Store(), Valuer(250_000))
    ss_url = "https://www.ss.com/msg/lv/real-estate/homes-summer-residences/riga-region/marupes-pag/h1.html"
    lid = pipeline.ingest(s.store, "default", rec(
        source="ss_com", source_id="homes-summer-residences/riga-region/marupes-pag/h1", property_type="house",
        address="Testa iela 1, Mārupe", city="Mārupe", area=120, land_area=2000, rooms=4, floor=None,
        price=300_000, url=ss_url, description="Pārdodu savu māju", observed_at=TODAY))["listing_id"]
    s.rescore([lid])
    with s.store.tx() as conn:  # "no agents, please" in the advert: other sites are not read either
        conn.execute("INSERT INTO listing_pages (listing_id, first_fetched_at, fetched_at, page_status, "
                     "do_not_contact) VALUES (?, '2026-12-08', '2026-12-08', 'ok', 1)", (lid,))
    assert extsources.work(s) == []
    with s.store.tx() as conn:
        conn.execute("UPDATE listing_pages SET do_not_contact=0 WHERE listing_id=?", (lid,))
    enrich.build_profile(s, lid)
    items = extsources.work(s, limit=5)
    assert [i["source"] for i in items] == ["tirgusdati", "kadastrakarte"]
    td, kk = items[0]["url"], items[1]["url"]
    assert td == "https://tirgusdati.lv/vesture?q=https%3A%2F%2Fwww.ss.com%2Fmsg%2Flv%2Freal-estate%2F" \
                 "homes-summer-residences%2Friga-region%2Fmarupes-pag%2Fh1.html"
    assert kk == "https://kadastrakarte.lv/ipasums/marupe/testa-iela-1/80760999002001"
    with pytest.raises(ValueError):  # a page for another advert is refused
        extsources.ingest(s, lid, "tirgusdati", kk, TD_PAGE)
    assert extsources.ingest(s, lid, "tirgusdati", td, TD_PAGE) == {"status": "ok"}
    wrong = KK_PAGE.replace("8076 099 9002 001", "8076 099 9002 002")
    assert extsources.ingest(s, lid, "kadastrakarte", kk, wrong) == {"status": "no_match"}
    assert extsources.ingest(s, lid, "kadastrakarte", kk, KK_PAGE) == {"status": "ok"}
    assert extsources.work(s) == []  # both read: nothing until the weekly / 90-day refresh
    card = s.card(lid)
    assert card["history_source"] == "tirgusdati" and card["first_seen"] == "2026-03-01"
    assert card["price_reductions"] == 2 and card["peak_price"] == 330_000
    assert card["score_criteria"]["price_drops"]["fraction"] > 0
    assert card["building_card"]["year_renovated"] == 2024
    assert card["building_card"]["risks"] == ["Plūdi: daļa zemes applūstošā teritorijā"]  # debts never kept
    stored = s.store.one("SELECT data_json FROM external_pages WHERE source='kadastrakarte'")["data_json"]
    assert "parād" not in stored and "<html" not in stored
    text = alerts.card_text(card)
    assert "pēc Tirgus Dati" in text and "prasītā cena 330 000 € → 310 000 € → 300 000 €" in text
    assert "Kadastra karte:</b> renovēta 2024. g." in text and "parād" not in text
    chips = extsources.parse_kadastrakarte(KK_PAGE.split("<h2>Riski")[0] + (
        '<h2>Riski</h2><ul class="sc-chips"><li class="warn">Komunālie parādi namā: 999 € (TEST)</li>'
        '<li class="warn">Degradēta ēka ≤ 100 m</li></ul>'), "80760999002001")
    assert chips["risks"] == ["Degradēta ēka ≤ 100 m"] and not chips["risks_none"]
    facts = enrich.facts_for(s, lid)
    assert facts["advert_history_tirgusdati"]["asking_price_cuts"] == 2
    none = extsources.parse_tirgusdati("<main>Par šo sludinājumu vēl nav vēstures datu.</main>")
    assert none == {"status": "no_history"}


def test_external_urls_pass_the_pc_reader_whitelist():
    """The PC uploader re-checks every URL with its own patterns: both sides must agree."""
    import importlib.util
    from pacik_agent import extsources
    spec = importlib.util.spec_from_file_location(
        "uploader", Path(__file__).resolve().parents[1] / "tools" / "sscom_uploader.py")
    up = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(up)
    td = extsources.tirgusdati_url("https://www.ss.com/msg/lv/real-estate/flats/riga/centre/efjie.html")
    kk = extsources.kadastrakarte_url("Jūrmala", "Ķemeru iela 16", "13000085911001")
    assert up.EXT_URL["tirgusdati"].match(td) and up.EXT_URL["kadastrakarte"].match(kk)
    assert not up.EXT_URL["kadastrakarte"].match("https://kadastrakarte.lv/api/parcel/1300008591")
    assert not up.EXT_URL["tirgusdati"].match("https://tirgusdati.lv/api/history?q=x")


def test_card_parser_version_requeues(tmp_path, monkeypatch):
    from pacik_agent import cadastre, enrich, extsources
    monkeypatch.setattr(cadastre, "DB_PATH", _cadastre_db(tmp_path / "c.db"))

    class Valuer(FakeValuer):
        def value(self, prop):
            return super().value(prop) | {"address_code": "900002"}
    s = AgentService(Store(), Valuer(250_000))
    lid = pipeline.ingest(s.store, "default", rec(
        source="ss_com", source_id="homes-summer-residences/riga-region/marupes-pag/h2", property_type="house",
        address="Testa iela 1, Mārupe", city="Mārupe", area=120, land_area=2000, price=300_000,
        url="https://www.ss.com/msg/lv/real-estate/homes-summer-residences/riga-region/marupes-pag/h2.html",
        description="Pārdodu savu māju", observed_at=TODAY))["listing_id"]
    s.rescore([lid])
    enrich.build_profile(s, lid)
    for item in extsources.work(s, limit=5):
        extsources.ingest(s, lid, item["source"], item["url"], TD_PAGE if item["source"] == "tirgusdati" else KK_PAGE)
    assert extsources.work(s) == []
    with s.store.tx() as conn:  # a card stored by the first parser (no version)
        conn.execute("UPDATE external_pages SET data_json=REPLACE(data_json, '\"parser\": 2, ', '') "
                     "WHERE source='kadastrakarte'")
    assert [i["source"] for i in extsources.work(s)] == ["kadastrakarte"]
    with s.store.tx() as conn:  # another building on the page: not retried before 90 days
        conn.execute("UPDATE external_pages SET status='no_match', data_json='{\"status\": \"no_match\"}' "
                     "WHERE source='kadastrakarte'")
    assert extsources.work(s) == []


def test_owner_flat_rules_floor_series_era_and_telegram_bar(svc):
    """Owner, 2026-12-08: no 1st-floor or Soviet-series flats; pre-war / Stalin first; flats > 100k and > 30/100."""
    flats = "flats/riga/centre/abc"
    assert segments.classify("apartment", flats, floor=1) == (6, "Izslēgts — 1. stāvs")
    assert segments.classify("apartment", flats, series="467.", floor=3) == (6, "Izslēgts — sērijveida māja (467.)")
    for s in ("103.", "602.", "Hrušč.", "LT proj.", "M. ģim.", "Čehu pr.", "119."):
        assert segments.classify("apartment", flats, series=s, floor=4)[0] == 6, s
    assert segments.classify("apartment", flats, series="P. kara", floor=2) == (1, "Rīgas centrs — Centrs · pirmskara māja")
    assert segments.classify("apartment", flats, series="Staļina", floor=5)[1].endswith("Staļina laika māja")
    assert segments.classify("apartment", flats, series="Jaun.", floor=2)[0] == 1  # new builds stay
    assert segments.classify("house", "homes-summer-residences/riga/teika/a", floor=1)[0] == 2  # houses: no floor rule
    assert segments.series_from("Labs dzīvoklis ... [Purvciems] Sērija: 467..") == "467."
    assert segments.series_from("Platība 156 m². Sērija: P. kara.") == "P. kara"
    assert segments.series_from("x", {"Sērija": "Staļina"}) == "Staļina"
    assert segments.era(None, 1935) == "prewar" and segments.era(None, 1955) == "stalin"
    assert segments.era(None, 1975) == "other" and segments.era(None, None) is None
    # ingest: a 1st-floor flat is stored, scored, but never announced
    low = pipeline.ingest(svc.store, "default", rec(source="ss_com", source_id="real-estate/flats/riga/centre/f1",
                                                  floor=1, price=150_000, description="Sērija: P. kara."))
    assert svc.card(low["listing_id"])["segment"] == 6
    pre = pipeline.ingest(svc.store, "default", rec(source="ss_com", source_id="real-estate/flats/riga/centre/f2",
                                                  address="Testa iela 9, Rīga", floor=3, price=150_000,
                                                  description="Sērija: P. kara."))
    svc.rescore([pre["listing_id"]], value=False)
    card = svc.card(pre["listing_id"])
    assert card["segment"] == 1 and card["score_criteria"]["era"]["fraction"] == 1.0
    assert "pirmskara" in card["segment_label"]
    # Telegram bar (owner, 2026-12-09): >= 100 000 EUR, Lead Score >= 35, no brokerages, all types
    flat = {"property_type": "apartment", "price": 100_000, "score": 35, "price_vs_value": 0.0}
    # price vs our valuation (owner, 2026-12-11): at most +10 %, anything below passes, no valuation = sent, marked
    assert alerts.wanted(flat | {"price_vs_value": 0.10}) and alerts.wanted(flat | {"price_vs_value": -0.35})
    assert not alerts.wanted(flat | {"price_vs_value": 0.1001}) and alerts.wanted(flat | {"price_vs_value": None})
    assert "nav PACIK vērtējuma" in alerts._facts(flat | {"price_vs_value": None, "valuation": None})[1]
    assert "nav PACIK" not in alerts._facts(flat | {"valuation": {"status": "ok", "estimated_value": 100_000}})[1]
    assert alerts.wanted(flat) and alerts.wanted(flat | {"property_type": "house"})
    assert not alerts.wanted(flat | {"price": 99_999}) and not alerts.wanted(flat | {"score": 34})
    assert not alerts.wanted({"property_type": "house", "price": 50_000, "score": 60})  # houses too now
    assert not alerts.wanted(flat | {"seller_class": "AGENT_LIKELY"})
    assert not alerts.wanted(flat | {"analysis": {"seller": {"looks_like": "agent"}}})
    assert not alerts.wanted(flat | {"analysis": {"agency_watermark": "Latio"}})
    assert alerts.wanted(flat | {"seller_class": "OWNER_LIKELY", "analysis": {"seller": {"looks_like": "agent"}}})
    assert alerts.wanted({"source": "pacik_submissions", "price": None, "score": 10})  # own site leads always
    assert alerts._era_mark(card) == "🏛 "


def test_struggling_owner_stretch_and_marks():
    """Agent's exception (2026-12-11): an overpriced owner's advert passes when the seller is struggling."""
    base = {"property_type": "apartment", "price": 150_000, "score": 40, "seller_class": "OWNER_LIKELY",
            "valuation": {"status": "ok", "estimated_value": 120_000}}
    crit = lambda **f: {k: {"fraction": v} for k, v in f.items()}  # noqa: E731
    assert not alerts.wanted(base | {"price_vs_value": 0.25})
    one = base | {"price_vs_value": 0.25, "score_criteria": crit(long_on_market=1.0)}
    assert alerts.wanted(one) and alerts.stretch(one) == ["ilgi tirgū"]
    assert "pārdevējam var vajadzēt aģentu" in "\n".join(alerts._facts(one))
    assert not alerts.wanted(one | {"price_vs_value": 0.40})          # one sign: up to +35 %
    two = one | {"price_vs_value": 0.55, "score_criteria": crit(long_on_market=1.0, price_drops=0.7)}
    assert alerts.wanted(two) and not alerts.wanted(two | {"price_vs_value": 0.61})
    assert not alerts.wanted(two | {"seller_class": "UNKNOWN"})       # owners only
    low = base | {"price_vs_value": -0.5}
    assert alerts.wanted(low) and "Cena daudz zem vērtējuma" in "\n".join(alerts._facts(low))


def test_motivated_alert_for_older_struggling_owner_advert(svc):
    _pacik_sell_soon(svc, "seed", 33)
    alerts.notify(svc, None, None, now=DAY)  # first run marks only
    lid = _new_centre_flat(svc)
    with svc.store.tx() as conn:  # long on the market, 25 % above the 120 000 valuation, owner, not announced yet
        conn.execute("UPDATE listings SET price=150000, score=40, seller_class='OWNER_LIKELY', "
                     "detected_at=datetime('now','-30 days'), score_json=? WHERE id=?",
                     (_json.dumps(_json.loads(svc.store.one("SELECT score_json FROM listings WHERE id=?", (lid,))["score_json"])
                                 | {"score": 40, "criteria": {"long_on_market": {"fraction": 1.0}}}), lid))
    keys = [e[0] for e in alerts.events(svc)]
    assert f"mot:{lid}" in keys
    bot = _AlertBot()
    alerts.notify(svc, bot, 1, now=DAY)
    assert f"mot:{lid}" not in [e[0] for e in alerts.events(svc) if e[0] not in {
        r["key"] for r in svc.store.query("SELECT key FROM alerts_sent")}]
