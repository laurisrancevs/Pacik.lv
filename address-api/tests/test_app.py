"""Unit tests that run without Cloud Storage data (lifespan is not started)."""
from datetime import date

import pytest
from fastapi.testclient import TestClient

import app as pacik


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.delenv("PACIK_DEBUG_ENDPOINTS", raising=False)
    pacik._rate_buckets.clear()
    return TestClient(pacik.app)  # no "with": skips the GCS download in lifespan


def test_debug_endpoints_hidden_by_default(client):
    for path in ("/transaction-sample", "/address-debug?q=abc", "/building-db-columns"):
        assert client.get(path).status_code == 404


def test_debug_endpoints_enabled_by_env(client, monkeypatch):
    monkeypatch.setenv("PACIK_DEBUG_ENDPOINTS", "1")
    monkeypatch.setattr(pacik, "transactions", [])
    assert client.get("/transaction-sample").status_code == 503  # reachable, no data loaded


def test_valuation_rate_limited_per_ip(client, monkeypatch):
    monkeypatch.setattr(pacik, "transactions", [])
    headers = {"x-forwarded-for": "203.0.113.7"}
    statuses = [client.get("/valuation?q=abc&area=50&city=R%C4%ABga", headers=headers).status_code for _ in range(31)]
    assert statuses[:30] == [503] * 30
    assert statuses[30] == 429
    other = client.get("/valuation?q=abc&area=50&city=R%C4%ABga", headers={"x-forwarded-for": "203.0.113.8"})
    assert other.status_code == 503


def _row(address, day, price, area):
    return {"Adreses standartpieraksts_DTG": address, "Darījuma datums_DTG": day,
            "Darījuma summa_DTG": str(price), "Dzīvokļa platība_DTG": str(area)}


def test_price_index_and_time_factor(monkeypatch):
    rows = [_row("Iela 1 - 1, Rīga, LV-1000", "2020-02-10", 50_000, 50) for _ in range(30)]
    rows += [_row("Iela 1 - 1, Rīga, LV-1000", "2026-04-10", 75_000, 50) for _ in range(30)]
    rows += [_row("Iela 1 - 1, Rīga, LV-1000", "2026-07-10", 75_000, 50) for _ in range(30)]
    rows += [_row("Iela 1 - 1, Rīga, LV-1000", "2021-02-10", 50_000, 50) for _ in range(5)]  # too few: skipped
    index = pacik.build_price_index(rows)
    assert index[("riga", (2020, 0))] == 1000
    assert ("riga", (2021, 0)) not in index
    monkeypatch.setattr(pacik, "price_index", index)

    as_of = date(2026, 11, 15)  # reference = Q3 and Q2 2026, both 1500/m2
    assert pacik.time_adjustment_factor("Iela 1, Rīga, LV-1000", date(2020, 2, 1), as_of) == pytest.approx(1.5)
    assert pacik.time_adjustment_factor("Iela 1, Rīga, LV-1000", date(2026, 8, 1), as_of) == 1.0  # inside reference window
    assert pacik.time_adjustment_factor("Iela 1, Rīga, LV-1000", date(2021, 2, 1), as_of) == 1.0  # quarter without index
    assert pacik.time_adjustment_factor("Iela 1, Ogre, LV-5001", date(2020, 2, 1), as_of) == 1.0  # other region: no data
    # No future leakage: as of 2026-05-01 only quarters ending before Q2 2026 count; Q1 2026 is empty.
    assert pacik.time_adjustment_factor("Iela 1, Rīga, LV-1000", date(2020, 2, 1), date(2026, 5, 1)) == 1.0


def test_time_factor_is_clamped(monkeypatch):
    monkeypatch.setattr(pacik, "price_index", {("riga", (2016, 0)): 100.0, ("riga", (2026, 2)): 5000.0, ("riga", (2026, 1)): 5000.0})
    assert pacik.time_adjustment_factor("x, Rīga, y", date(2016, 1, 5), date(2026, 11, 1)) == 2.0
