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


def _natural(key):
    return _NUMBER.sub(lambda m: m.group().zfill(6), key)


def fold(text):
    """Lower case, without diacritics, words separated by single spaces."""
    text = (text or "").casefold().translate(_LATVIAN)
    if not text.isascii():
        text = "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))
    return _NON_WORD.sub(" ", text).strip()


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
        words = fold(query).split()
        if not words:
            return []
        needles = [" " + word for word in words]
        whole = " " + " ".join(words)
        rest = needles[1:]
        last_word = " " + words[-1] + " "

        def order(rank, key, length, address, code):
            partial = len(words) == 1 and last_word not in key + " "
            return (rank, not (key + " ").startswith(whole + " "), partial, address.startswith('"'), ", Rīga, " not in address + ", ",
                    _natural(key), length, address, code)

        start, end = self._prefix_range(needles[0])
        exact_start, exact_end = self._prefix_range(whole)

        def ranked():
            for i in range(start, end):
                key, length, address, code = self._items[i]
                if all(needle in key for needle in rest):
                    yield order(0 if exact_start <= i < exact_end else 1, key, length, address, code)

        found = heapq.nsmallest(limit, ranked())
        if not found:
            def anywhere():
                for key, length, address, code in self._items:
                    if all(needle in key for needle in needles):
                        yield order(2, key, length, address, code)
            found = heapq.nsmallest(limit, anywhere())
        return [{"address": address, "object_code": code} for *_, address, code in found]
