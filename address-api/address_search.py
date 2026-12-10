"""Address autocomplete over the VZD address register.

Matching is by word start, not by any substring: "miera" finds "Miera iela" but not "Valmieras nov.".
Diacritics and case are ignored, so "brivibas" finds "Brīvības iela". Ranking:
0. the address starts with the whole query ("miera iela 1" -> "Miera iela 1, ...");
1. the first word starts with the first query word (street or farmstead name);
2. every query word starts some word of the address (city, parish, ...).
Within a rank: the whole query as complete words first ("brivibas iela 1" -> house 1, not 108),
then, for a one-word query, whole-word matches before partial ones ("Miera iela" before "Mierkalna iela"),
street addresses before named properties in quotes ("Miera", ... pag.), Rīga (most users) before
other towns, then natural order
(house 2 before house 10), then the shorter address.

The register lists buildings, not flats: an apartment number ("95-23", "95 dz. 23") is dropped.
When nothing matches, trailing words are dropped one by one ("Lāčplēša iela 12/14" -> "Lāčplēša
iela 12"), so the user still gets the nearest addresses instead of an empty list.

Ranks 0 and 1 are prefix ranges of a sorted key list (binary search); the slow full scan for rank 2
only runs when they find nothing.
"""
import bisect
import heapq
import re
import unicodedata

_NON_WORD = re.compile(r"[^0-9a-z]+")
_LATVIAN = str.maketrans("āčēģīķļņōŗšūž", "acegiklnorsuz")
_NUMBER = re.compile(r"\d+")
# "95-23", "95 - 23", "12a-5" (not "125 k-1": a building block) and "dz. 5", "dzīv 5", "dzīvoklis 5".
_FLAT_DASH = re.compile(r"\b(\d+(?:(?!k)[a-z])?)\s*-\s*\d+[a-z]?\b", re.IGNORECASE)
_FLAT_WORD = re.compile(r",?\s*\b(?:dz|dzīv|dziv|dzīvoklis|dzivoklis|apt|flat)\b\.?\s*\d+[a-z]?\b", re.IGNORECASE)


# The flat part the user typed, for flat suggestions: "Brīvības 40-13" -> "13", "40-" -> "", "40 dz." -> "".
_FLAT_TYPED = re.compile(r"\d+(?:(?!k)[a-z])?\s*-\s*(\d*[a-z]?)\s*(?:,|$)"
                         r"|\b(?:dz|dzīv|dziv|dzīvoklis|dzivoklis|apt|flat)\b\.?\s*(\d*[a-z]?)\s*(?:,|$)", re.IGNORECASE)


def flat_part(query):
    """The typed flat number ("" when only "40-" or "dz." so far), or None when no flat is typed."""
    match = _FLAT_TYPED.search(query or "")
    if not match:
        return None
    return (match.group(1) if match.group(1) is not None else match.group(2) or "").lower()


def strip_flat(query):
    return re.sub(r"\s+", " ", _FLAT_WORD.sub(" ", _FLAT_DASH.sub(r"\1", query or ""))).strip(" ,")


def _house(address):
    """First number of the street part: 'Purvciema iela 44 k-2, Rīga' -> '44'."""
    match = _NUMBER.search((address or "").split(",", 1)[0])
    return match.group() if match else None


def _natural(key):
    return _NUMBER.sub(lambda m: m.group().zfill(6), key)


def fold(text):
    """Lower case, without diacritics, words separated by single spaces."""
    text = (text or "").casefold().translate(_LATVIAN)
    if not text.isascii():
        text = "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))
    return _NON_WORD.sub(" ", text).strip()


def _hints(words):
    """Word starts for the words a shortened retry dropped; endings cut so "adazi" also finds "Ādažu nov."."""
    return [" " + word[:max(3, len(word) - 2)] for word in words if len(word) >= 3 and not word.isdigit()]


class AddressSearch:
    def __init__(self, rows):
        # " word word ..." so that a word-start test is a plain substring test: " miera" in key.
        items = [(" " + fold(row["STD"]), len(row["STD"]), row["STD"], row.get("KODS", ""))
                 for row in rows if row.get("STD")]
        items.sort()
        self._items = items
        self._keys = [item[0] for item in items]

    def __len__(self):
        return len(self._items)

    def _prefix_range(self, prefix):
        start = bisect.bisect_left(self._keys, prefix)
        return start, bisect.bisect_left(self._keys, prefix + "￿", start)

    def search(self, query, limit=10):
        words = words_all = fold(strip_flat(query)).split()
        scan = True  # the slow full scan only for the query as typed, not for every shortened retry
        dropped = []
        while words:
            found = self._search(words, limit, scan, _hints(dropped))
            if found:
                return found
            words, scan = words[:-1], False
            dropped.insert(0, words_all[len(words)])
        return []

    def _search(self, words, limit, scan, hints=()):
        needles = [" " + word for word in words]
        whole = " " + " ".join(words)
        rest = needles[1:]
        last_word = " " + words[-1] + " "

        def order(rank, key, length, address, code):
            if words[-1].isdigit():
                partial = _house(address) != words[-1]  # house 12 before 120, 121, ...
            else:
                partial = len(words) == 1 and last_word not in key + " "
            # a word that matched nothing (often the town: "Meža iela 3, Ādaži") still lifts the addresses that mention it
            missed = bool(hints) and not any(hint in key for hint in hints)
            return (rank, not (key + " ").startswith(whole + " "), partial, missed, address.startswith('"'), ", Rīga, " not in address + ", ",
                    _natural(fold(address.split(",", 1)[0])), _natural(key), length, address, code)

        start, end = self._prefix_range(needles[0])
        exact_start, exact_end = self._prefix_range(whole)

        def ranked():
            for i in range(start, end):
                key, length, address, code = self._items[i]
                if all(needle in key for needle in rest):
                    yield order(0 if exact_start <= i < exact_end else 1, key, length, address, code)

        found = heapq.nsmallest(limit, ranked())
        if not found and scan:
            def anywhere():
                for key, length, address, code in self._items:
                    if all(needle in key for needle in needles):
                        yield order(2, key, length, address, code)
            found = heapq.nsmallest(limit, anywhere())
        return [{"address": address, "object_code": code} for *_, address, code in found]
