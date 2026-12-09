import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from address_search import AddressSearch, fold  # noqa: E402

ROWS = [{"STD": a, "KODS": str(i)} for i, a in enumerate([
    "\"Riņņi\", Vecates pag., Valmieras nov., LV-4211",
    "\"Aivari\", Matīšu pag., Valmieras nov., LV-4210",
    "Rīgas iela 5, Valmiera, Valmieras nov., LV-4201",
    "Miera iela 10, Rīga, LV-1001",
    "Miera iela 1, Rīga, LV-1001",
    "Miera iela 2, Tukums, Tukuma nov., LV-3101",
    "\"Miera\", Kocēnu pag., Valmieras nov., LV-4220",
    "Brīvības iela 95 - 23, Rīga, LV-1001",
    "Lielā Miera iela 3, Jelgava, LV-3001",
    "Mierkalna iela 4, Rīga, LV-1001",
    "\"Miera ceļš A\", Mārupes pag., Mārupes nov., LV-2167",
])]


def addresses(query, rows=ROWS):
    return [r["address"] for r in AddressSearch(rows).search(query)]


def test_fold_ignores_case_and_diacritics():
    assert fold("Brīvības IELA 95 - 23") == "brivibas iela 95 23"


def test_word_start_not_substring():
    found = addresses("Miera")
    assert not any("Riņņi" in a or "Aivari" in a or "Rīgas iela 5" in a for a in found)
    assert found == ["Miera iela 1, Rīga, LV-1001", "Miera iela 10, Rīga, LV-1001",
                     "Miera iela 2, Tukums, Tukuma nov., LV-3101",
                     "\"Miera\", Kocēnu pag., Valmieras nov., LV-4220",
                     "\"Miera ceļš A\", Mārupes pag., Mārupes nov., LV-2167"]
    assert "Mierkalna iela 4, Rīga, LV-1001" not in addresses("Miera")
    assert addresses("Mier")[-2:] == ["\"Miera\", Kocēnu pag., Valmieras nov., LV-4220",
                                      "\"Miera ceļš A\", Mārupes pag., Mārupes nov., LV-2167"]


def test_house_number_in_natural_order():
    rows = [{"STD": a} for a in ["Purvciema iela 44 k-2, Rīga, LV-1082", "Purvciema iela 20, Rīga, LV-1035",
                                 "Purvciema iela 2, Rīga, LV-1035", "Brīvības iela 108 k-1, Rīga, LV-1001",
                                 "Brīvības iela 1, Aloja, Limbažu nov., LV-4064"]]
    assert addresses("purvciema 2", rows) == ["Purvciema iela 2, Rīga, LV-1035", "Purvciema iela 20, Rīga, LV-1035",
                                              "Purvciema iela 44 k-2, Rīga, LV-1082"]
    assert addresses("brivibas iela 1", rows)[0] == "Brīvības iela 1, Aloja, Limbažu nov., LV-4064"


def test_city_or_middle_word_only_when_nothing_starts_with_it():
    assert addresses("lielā miera") == ["Lielā Miera iela 3, Jelgava, LV-3001"]
    assert addresses("jelgava") == ["Lielā Miera iela 3, Jelgava, LV-3001"]


def test_without_diacritics_and_multiword():
    assert addresses("brivibas 95") == ["Brīvības iela 95 - 23, Rīga, LV-1001"]
    assert addresses("miera iela 1 riga") == ["Miera iela 1, Rīga, LV-1001", "Miera iela 10, Rīga, LV-1001"]


def test_town_name_found_in_any_position():
    assert len(addresses("valmiera")) == 4


def test_limit_and_empty():
    assert addresses("---") == []
    assert len(AddressSearch(ROWS * 5).search("iela", limit=10)) == 10
    assert addresses("mie")[0] == "Miera iela 1, Rīga, LV-1001"  # streets before named properties


def test_speed_on_register_size():
    rows = [{"STD": f"Iela{i % 5000} iela {i % 200}, Pilsēta{i % 300}, LV-{1000 + i % 9000}", "KODS": str(i)}
            for i in range(611_000)]
    index = AddressSearch(rows)
    start = time.perf_counter()
    assert len(index.search("iela12 iela 1")) == 10
    index.search("pilseta")
    assert time.perf_counter() - start < 3


def test_flat_number_is_dropped():
    from address_search import strip_flat
    assert strip_flat("Brīvības iela 95-23") == "Brīvības iela 95"
    assert strip_flat("Brīvības iela 95 - 23, Rīga") == "Brīvības iela 95, Rīga"
    assert strip_flat("Miera iela 12 dz. 5") == "Miera iela 12"
    assert strip_flat("Miera iela 12, dzīvoklis 5") == "Miera iela 12"
    assert strip_flat("Purvciema iela 44 k-2") == "Purvciema iela 44 k-2"
    assert addresses("Brīvības iela 95-23") == ["Brīvības iela 95 - 23, Rīga, LV-1001"]
    assert addresses("miera iela 1 dz 7")[0] == "Miera iela 1, Rīga, LV-1001"


def test_unknown_house_falls_back_to_street():
    assert addresses("Miera iela 999")[0] == "Miera iela 1, Rīga, LV-1001"
    assert addresses("Miera iela 1/3")[0] == "Miera iela 1, Rīga, LV-1001"
    assert addresses("xyzzy") == []


def test_exact_house_before_longer_numbers():
    rows = [{"STD": a} for a in ["Lāčplēša iela 120, Rīga, LV-1003", "Lāčplēša iela 12, Aizkraukle, LV-5101",
                                 "Lāčplēša iela 12, Rīga, LV-1010"]]
    assert addresses("Lāčplēša 12", rows) == ["Lāčplēša iela 12, Rīga, LV-1010", "Lāčplēša iela 12, Aizkraukle, LV-5101",
                                              "Lāčplēša iela 120, Rīga, LV-1003"]


def test_main_house_before_its_blocks():
    rows = [{"STD": a} for a in ["Dzirnavu iela 55 k-2, Rīga, LV-1010", "Dzirnavu iela 55, Rīga, LV-1010"]]
    assert addresses("Dzirnavu iela 55", rows) == ["Dzirnavu iela 55, Rīga, LV-1010", "Dzirnavu iela 55 k-2, Rīga, LV-1010"]


def test_town_that_matched_nothing_still_lifts_its_addresses():
    rows = [{"STD": a, "KODS": str(i)} for i, a in enumerate([
        "Meža iela 3, Rīga, LV-1048",
        "Meža iela 3, Aglona, Aglonas pag., Preiļu nov., LV-5304",
        "Meža iela 3, Garciems, Carnikavas pag., Ādažu nov., LV-2163",
    ])]
    found = [r["address"] for r in AddressSearch(rows).search("Meža iela 3, Ādaži")]
    assert found[0].startswith("Meža iela 3, Garciems")
    assert found[1] == "Meža iela 3, Rīga, LV-1048"
