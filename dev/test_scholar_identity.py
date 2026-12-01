#!/usr/bin/env python3
"""
Whether a record found by search is this work (#140): Google Scholar's top
result, or a CrossRef title match.

Scholar's first result used to fill missing fields unexamined: Bleij's
undated "A Theory of Tonal Jazz Harmony" took 2025 from her dissertation, "An
annotated theory of tonal jazz harmony". enrich.same_work() now decides first,
and only "same" fills.

Fixtures are constructed: the Bleij titles and names as the maintainer's log
showed them, the rest invented to exercise one normalization each. Scholar and
CrossRef are stubbed; same_work(), _admit() and the fill logic run for real.

    python3 dev/test_scholar_identity.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import enrich  # noqa: E402

BLEIJ = "Bleij, Barbara"
ANNOTATED = {"title": "An annotated theory of tonal jazz harmony",
             "author": "Bleij, Barbara", "date": "2025"}


def _verdict(title, names, year, record):
    return enrich.same_work(title, names, year, record)[0]


# --- same_work() ---------------------------------------------------------

def test_a_title_inside_another_is_a_different_work():
    assert enrich.same_work("A Theory of Tonal Jazz Harmony", BLEIJ, None, ANNOTATED) == \
        ("different", "titles differ")


def test_formatting_differences_are_the_same_work():
    rec = lambda title, **kw: dict({"title": title, "author": "Suurpää, Lauri", "date": "2010"}, **kw)
    cases = [
        # subtitle separator: the entry's joined colon against a period or a dash
        ("Waiting for the Schlußsatz: Beethoven's Op. 59", rec("Waiting for the Schlußsatz. Beethoven’s op 59")),
        ("Waiting for the Schlußsatz: Beethoven's Op. 59", rec("Waiting for the Schlußsatz – Beethoven's Op. 59")),
        # quotation marks, curly and straight
        ("“Alien” Listening", rec('"Alien" listening')),
        # ampersand, leading article, accents, LaTeX
        ("Form & Function", rec("The Form and Function")),
        (r"\foreignlanguage{french}{Le Chant Intérieur}", rec("Le chant interieur")),
    ]
    for title, record in cases:
        assert _verdict(title, "Suurpää, Lauri", "2010", record) == "same", (title, record)


def test_a_subtitle_on_one_side_only_is_not_the_same():
    # Stricter than it might be; a declined fill is the safe failure (#140).
    record = {"title": "Sensing the World: Essays", "author": "Gribenski, Fanny"}
    assert _verdict("Sensing the World", "Gribenski, Fanny", None, record) == "different"


def test_authors():
    chicago = {"title": "VirtuosoNet", "author": "Jeong, Dasaem, Taegyun Kwon, and Yoojin Kim"}
    assert _verdict("VirtuosoNet", "Jeong, Dasaem and Kwon, Taegyun", None, chicago) == "same"
    assert _verdict("VirtuosoNet", "Kwon, Taegyun", None, chicago) == "same"
    assert _verdict("VirtuosoNet", "Park, Jiyoung", None, chicago) == "different"
    assert _verdict("VirtuosoNet", "", None, chicago) == "undecidable"
    assert _verdict("VirtuosoNet", "Jeong, Dasaem", None, {"title": "VirtuosoNet"}) == "undecidable"
    # a surname inside another word is not a match
    assert _verdict("VirtuosoNet", "Kim, A", None, {"title": "VirtuosoNet", "author": "Kimura, B"}) == "different"
    corporate = {"title": "Guidelines", "author": "Society for Music Theory"}
    assert _verdict("Guidelines", "{Society for Music Theory}", None, corporate) == "same"


def test_years():
    record = dict(ANNOTATED, title="A Theory of Tonal Jazz Harmony")
    assert _verdict("A Theory of Tonal Jazz Harmony", BLEIJ, "2023", record) == "different"
    assert _verdict("A Theory of Tonal Jazz Harmony", BLEIJ, "2024", record) == "same"  # online-first
    assert _verdict("A Theory of Tonal Jazz Harmony", BLEIJ, "2025-03", record) == "same"
    assert _verdict("A Theory of Tonal Jazz Harmony", BLEIJ, None, record) == "same"


def test_no_title_is_undecidable():
    assert _verdict("", BLEIJ, None, ANNOTATED) == "undecidable"
    assert _verdict("A Theory", BLEIJ, None, {"author": BLEIJ}) == "undecidable"


# --- verify_recollection(): the Bleij case end to end --------------------

def _recollect(fields, record, flagged=()):
    lines = []
    with mock.patch.object(enrich, "crossref_by_biblio", return_value=None), \
         mock.patch.object(enrich, "scrapingdog_search", return_value=[{"id": "x"}]), \
         mock.patch.object(enrich, "scrapingdog_cite_fields", return_value=record):
        out = enrich.verify_recollection(fields["title"], list(flagged), fields,
                                         year=fields.get("date"),
                                         scrapingdog_api_key="k", log=lines.append)
    return out, lines


def test_the_dissertation_no_longer_dates_the_course_text():
    fields = {"author": BLEIJ, "title": "A Theory of Tonal Jazz Harmony"}
    (cands, additions, unresolved), lines = _recollect(fields, ANNOTATED)
    assert additions == {} and cands == [] and unresolved is True, (additions, cands)
    assert ('Google Scholar offers date 2025 from "An annotated theory of tonal jazz harmony"; '
            'titles differ; not filled') in lines, lines


def test_the_same_work_still_fills():
    fields = {"author": BLEIJ, "title": "An Annotated Theory of Tonal Jazz Harmony"}
    (_, additions, _), lines = _recollect(fields, ANNOTATED)
    assert additions == {"date": "2025"}, (additions, lines)


def test_a_flagged_author_cannot_vouch_for_the_record():
    fields = {"author": BLEIJ, "title": "An Annotated Theory of Tonal Jazz Harmony"}
    (_, additions, _), lines = _recollect(fields, ANNOTATED, flagged=["author"])
    assert additions == {}, additions
    assert any("no author to compare" in l for l in lines), lines


def test_a_crossref_title_match_is_held_to_the_same_test():
    # crossref_by_biblio() accepts a title only similar (0.72); the Bleij pair
    # would pass it, with the same author and no year to differ.
    message = {"title": ["An Annotated Theory of Tonal Jazz Harmony"],
               "author": [{"family": "Bleij", "given": "Barbara"}],
               "published-print": {"date-parts": [[2025]]}, "publisher": "UvA"}
    fields = {"author": BLEIJ, "title": "A Theory of Tonal Jazz Harmony"}
    lines = []
    with mock.patch.object(enrich, "crossref_by_biblio", return_value=message):
        _, additions, _ = enrich.verify_recollection(fields["title"], [], fields, log=lines.append)
    assert additions == {}, additions
    assert any(l.startswith("CrossRef offers date 2025") and "titles differ" in l for l in lines), lines

    fields["title"] = "An Annotated Theory of Tonal Jazz Harmony"
    with mock.patch.object(enrich, "crossref_by_biblio", return_value=message):
        _, additions, _ = enrich.verify_recollection(fields["title"], [], fields)
    assert additions.get("date") == "2025", additions


# --- gather_enrichment() -------------------------------------------------

def _gather(fields, record):
    lines = []
    with mock.patch.object(enrich, "crossref_by_biblio", return_value=None), \
         mock.patch.object(enrich, "scrapingdog_search", return_value=[{"id": "x"}]), \
         mock.patch.object(enrich, "scrapingdog_cite_fields", return_value=record):
        found, _ = enrich.gather_enrichment("no identifier", fields["title"], "article", fields,
                                            scrapingdog_api_key="k", log=lines.append)
    return found, lines


ARTICLE = {"title": "Mozart's Operatic Cadence", "author": "Mirka, Danuta", "date": "2020",
           "journaltitle": "Music Analysis", "volume": "39", "pages": "1-30"}


def test_gather_fills_from_the_same_work_only():
    fields = {"author": "Mirka, Danuta", "title": "Mozart's Operatic Cadence", "date": "2020"}
    found, _ = _gather(fields, ARTICLE)
    assert found.get("journaltitle") == "Music Analysis", found

    other = dict(ARTICLE, title="Mozart's Operatic Cadences Revisited")
    found, lines = _gather(fields, other)
    assert found == {}, found
    assert any(l.startswith("Google Scholar offers ") and "titles differ" in l for l in lines), lines


def test_gather_holds_a_crossref_title_match_to_the_same_test():
    fields = {"author": "Mirka, Danuta", "title": "Mozart's Operatic Cadence", "date": "2020"}
    message = {"title": ["Mozart's Operatic Cadences Revisited"],
               "author": [{"family": "Mirka", "given": "Danuta"}],
               "published-print": {"date-parts": [[2020]]},
               "container-title": ["Music Analysis"], "volume": "39", "page": "1-30"}
    lines = []
    with mock.patch.object(enrich, "crossref_by_biblio", return_value=message), \
         mock.patch.object(enrich, "scrapingdog_search", return_value=[]):
        found, _ = enrich.gather_enrichment("no identifier", fields["title"], "article", fields,
                                            log=lines.append)
    assert found == {}, found
    assert any(l.startswith("CrossRef offers ") for l in lines), lines

    message["title"] = ["Mozart’s operatic cadence"]
    with mock.patch.object(enrich, "crossref_by_biblio", return_value=message):
        found, _ = enrich.gather_enrichment("no identifier", fields["title"], "article", fields)
    assert found.get("journaltitle") == "Music Analysis", found


if __name__ == "__main__":
    tests = [v for k, v in globals().items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"{len(tests)} passed")
