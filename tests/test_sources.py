"""Offline tests for the fetchers — no network.

``sources._get`` is replaced by a fake that serves small HTML snippets modeled on
each board's real markup (captured 2026-12-13), keyed by URL. Unknown URLs return
None, exactly like a failed request.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from phd_scout import sources


def _serve(monkeypatch, pages: dict[str, str]) -> list[str]:
    """Patch ``sources._get`` to serve ``pages``; returns the list of URLs hit."""
    hits: list[str] = []

    def fake_get(url: str, source: str):
        hits.append(url)
        if url not in pages:
            return None
        body = pages[url]
        return SimpleNamespace(text=body, content=body.encode(), ok=True)

    monkeypatch.setattr(sources, "_get", fake_get)
    return hits


def _jsonld(description: str, org: str = "Uni", place: str = "Town") -> str:
    posting = {
        "@type": "JobPosting",
        "description": description,
        "datePosted": "2026-12-12",
        "hiringOrganization": {"name": org},
        "jobLocation": {"address": {"addressLocality": place}},
    }
    return f'<script type="application/ld+json">{json.dumps(posting)}</script>'


# --- EURAXESS ----------------------------------------------------------------


def _euraxess_card(job_id: int, profile: str = "First Stage Researcher (R1)") -> str:
    return f"""
    <article class="ecl-content-item"><div>
      <ul><li><a href="/org">Some University</a></li>
          <li>Posted on: 13 December 2026</li></ul>
      <h3 class="ecl-content-block__title">
        <a href="/jobs/{job_id}"><span>PhD position {job_id}</span></a></h3>
      <div><p>Short teaser.</p></div>
      <div>Work Locations: Sweden</div><div>Researcher Profile: {profile}</div>
    </div></article>"""


def _euraxess_page(*cards: str) -> str:
    return "<ul>" + "".join(f"<li>{c}</li>" for c in cards) + "</ul>"


def test_euraxess_pages_until_caught_up_and_enriches_unseen(monkeypatch) -> None:
    url = sources.EURAXESS_SEARCH.format
    hits = _serve(
        monkeypatch,
        {
            url(page=0): _euraxess_page(_euraxess_card(3), _euraxess_card(2)),
            url(page=1): _euraxess_page(_euraxess_card(1)),  # all seen → stop
            url(page=2): _euraxess_page(_euraxess_card(0)),
            "https://euraxess.ec.europa.eu/jobs/3": _jsonld("Full text for 3"),
        },
    )
    ctx = sources.FetchContext(
        name="EURAXESS", seen=frozenset({"euraxess:2", "euraxess:1"})
    )
    listings = sources.fetch_euraxess(ctx)

    assert [li["id"] for li in listings] == ["euraxess:3", "euraxess:2", "euraxess:1"]
    assert url(page=2) not in hits  # stopped once a page was fully seen
    new = listings[0]
    assert new["date"] == "13 December 2026"
    assert "Full text for 3" in new["description"]  # detail page appended
    assert "Sweden" in new["description"]  # card metadata kept
    # Detail pages are fetched only for unseen listings.
    assert "https://euraxess.ec.europa.eu/jobs/2" not in hits
    assert ctx.warnings == []


def test_euraxess_warns_when_r1_filter_is_ignored(monkeypatch) -> None:
    page = _euraxess_page(
        _euraxess_card(5), _euraxess_card(4, profile="Leading Researcher (R4)")
    )
    _serve(monkeypatch, {sources.EURAXESS_SEARCH.format(page=0): page})
    ctx = sources.FetchContext(name="EURAXESS", seen=frozenset({"euraxess:4"}))
    sources.fetch_euraxess(ctx)
    assert any("filter looks ignored" in w for w in ctx.warnings)


def test_euraxess_stops_when_pages_repeat(monkeypatch) -> None:
    # Observed live: the site ignored the page number and served page 0 again.
    same = _euraxess_page(_euraxess_card(9), _euraxess_card(8))
    pages = {sources.EURAXESS_SEARCH.format(page=p): same for p in range(15)}
    hits = _serve(monkeypatch, pages)
    ctx = sources.FetchContext(name="EURAXESS", seen=frozenset({"euraxess:8"}))
    listings = sources.fetch_euraxess(ctx)

    assert [li["id"] for li in listings] == ["euraxess:9", "euraxess:8"]  # no dupes
    search_hits = [u for u in hits if "/jobs/search" in u]
    assert len(search_hits) == 2  # page 0, then page 1 detected as a repeat
    assert any("pagination looks ignored" in w for w in ctx.warnings)


def test_euraxess_unreachable_or_unparseable_raises(monkeypatch) -> None:
    _serve(monkeypatch, {})
    with pytest.raises(sources.SourceError):
        sources.fetch_euraxess(sources.FetchContext(name="EURAXESS"))
    _serve(monkeypatch, {sources.EURAXESS_SEARCH.format(page=0): "<html></html>"})
    with pytest.raises(sources.SourceError, match="layout"):
        sources.fetch_euraxess(sources.FetchContext(name="EURAXESS"))


# --- jobs.ac.uk --------------------------------------------------------------


def test_jobsacuk_sorts_by_date_and_skips_seen_details(monkeypatch) -> None:
    search = sources.JOBSACUK_SEARCH.format(q="ml", start=1)
    page = '<a href="/job/AB1/x">New job</a><a href="/job/CD2/y">Old job</a>'
    hits = _serve(
        monkeypatch,
        {search: page, "https://www.jobs.ac.uk/job/AB1/x": _jsonld("Abstract")},
    )
    ctx = sources.FetchContext(
        name="jobs.ac.uk", seen=frozenset({"jobsacuk:CD2"}), keywords=("ml",)
    )
    listings = sources.fetch_jobsacuk(ctx)

    assert "sortOrder=1" in search  # newest first, not relevance
    assert {li["id"] for li in listings} == {"jobsacuk:AB1", "jobsacuk:CD2"}
    new = next(li for li in listings if li["id"] == "jobsacuk:AB1")
    assert "Abstract" in new["description"] and new["date"] == "2026-12-12"
    assert "https://www.jobs.ac.uk/job/CD2/y" not in hits
    # A short page (< 25 results) means no further pages are requested.
    assert sources.JOBSACUK_SEARCH.format(q="ml", start=26) not in hits


def test_jobsacuk_partial_failure_warns_total_failure_raises(monkeypatch) -> None:
    ok = sources.JOBSACUK_SEARCH.format(q="a", start=1)
    _serve(monkeypatch, {ok: '<a href="/job/AB1/x">Job</a>'})
    ctx = sources.FetchContext(name="jobs.ac.uk", keywords=("a", "b"))
    assert len(sources.fetch_jobsacuk(ctx)) == 1
    assert any("b" in w for w in ctx.warnings)

    _serve(monkeypatch, {})
    with pytest.raises(sources.SourceError):
        sources.fetch_jobsacuk(sources.FetchContext(name="jobs.ac.uk"))


# --- ETH ---------------------------------------------------------------------

ETH_PAGE = """
<ul class="job-ad__wrapper">
 <li class="job-ad__item__wrapper" role="article">
  <a class="job-ad__item__link" href="/job/view/JOPG_ethz_abc"><div>
   <h3 class="job-ad__item__title">Doctoral position in robust ML</h3>
   <div class="job-ad__item__details">100%, Zurich, fixed-term</div>
   <div class="job-ad__item__company">11.12.2026 | Department of Computer Science
   </div></div></a></li>
</ul>"""


def test_eth_parses_cards_and_fetches_detail(monkeypatch) -> None:
    detail = '<section class="description">We seek a doctoral student.</section>'
    _serve(
        monkeypatch,
        {
            "https://jobs.ethz.ch/": ETH_PAGE,
            "https://jobs.ethz.ch/job/view/JOPG_ethz_abc": detail,
        },
    )
    [job] = sources.fetch_eth(sources.FetchContext(name="ETH Zurich"))
    assert job["id"] == "eth:JOPG_ethz_abc"
    assert job["title"] == "Doctoral position in robust ML"
    assert job["date"] == "2026-12-11"
    assert "Department of Computer Science" in job["description"]
    assert "We seek a doctoral student." in job["description"]


# --- ELLIS -------------------------------------------------------------------


def _ellis_page(*slugs: str) -> str:
    return "".join(
        f"""<div class="py-3"><div>
          <div class="flex"><span></span>
            <span class="ml-4 italic text-sm">Apply by 31/12/26 • Tübingen</span></div>
          <a href="/research/jobs/{s}">Title {s}</a></div></div>"""
        for s in slugs
    )


def test_ellis_reads_all_pages_until_empty(monkeypatch) -> None:
    page = sources.ELLIS_LIST.format
    hits = _serve(
        monkeypatch,
        {
            page(page=1): _ellis_page("2026-12-31-phd-a", "2026-11-06-postdoc-b"),
            page(page=2): _ellis_page("2027-02-28-phd-c"),
            page(page=3): "<html></html>",
        },
    )
    listings = sources.fetch_ellis(sources.FetchContext(name="ELLIS"))
    assert [li["id"] for li in listings] == [
        "ellis:2026-12-31-phd-a",
        "ellis:2026-11-06-postdoc-b",
        "ellis:2027-02-28-phd-c",
    ]
    assert "Tübingen" in listings[0]["description"]
    assert page(page=4) not in hits


# --- Inria -------------------------------------------------------------------


def _inria_card(ref: str, title: str) -> str:
    return f"""<li class="media list-group list-group-item resultats">
      <div class="job-card"><h2>
        <a class="list-offres-link a-inria" href="/public/classic/en/offres/{ref}">
          {title}</a></h2>
        <ul class="list-unstyled infos-liste-offre-inria">
          <li>Town/city : Rennes</li><li>Deadline to apply : 2027-01-15</li></ul>
      </div></li>"""


def _inria_detail(function: str) -> str:
    return (
        '<div class="list-group content-offre-detail-inria">'
        f"Contract type : Fixed-term contract Fonction : {function} "
        "Level of experience : Recently graduated Context Some context.</div>"
    )


def test_inria_skips_non_research_categories(monkeypatch) -> None:
    base = "https://jobs.inria.fr/public/classic/en/offres/"
    _serve(
        monkeypatch,
        {
            sources.INRIA_LIST: "<ul>"
            + _inria_card("2026-00001", "PhD Position F/M Learning")
            + _inria_card("2026-00002", "Stage M2 Something")
            + _inria_card("2026-00003", "Research Engineer F/M")
            + _inria_card("2026-00004", "Detail page unreachable")
            + "</ul>",
            base + "2026-00001": _inria_detail("PhD Position"),
            base + "2026-00002": _inria_detail("Internship Research"),
            base + "2026-00003": _inria_detail("Temporary scientific engineer"),
        },
    )
    by_id = {
        li["id"]: li for li in sources.fetch_inria(sources.FetchContext(name="Inria"))
    }
    assert "skip_reason" not in by_id["inria:2026-00001"]
    assert by_id["inria:2026-00002"]["skip_reason"] == (
        "Inria category: Internship Research"
    )
    assert "skip_reason" not in by_id["inria:2026-00003"]  # engineers kept
    assert "skip_reason" not in by_id["inria:2026-00004"]  # unknown → kept


def test_inria_function_parser() -> None:
    assert sources.inria_function(_inria_detail("PhD Position")) == "PhD Position"
    assert sources.inria_function("no category here") is None


# --- AcademicTransfer --------------------------------------------------------


def _at_page(*job_ids: int) -> str:
    return "".join(
        f"""<li><article class="grid">
          <a href="/en/jobs/{i}/slug-{i}/"></a>
          <h3>Promovendus {i}</h3><p>Teaser.</p>
          <div>Deadline 10 Jan ’27 Published 25 Nov ’26 Amsterdam VU</div>
        </article></li>"""
        for i in job_ids
    )


def test_academictransfer_newest_plus_queries_deduped(monkeypatch) -> None:
    monkeypatch.setattr(sources, "ACADEMICTRANSFER_DELAY", 0)
    _serve(
        monkeypatch,
        {
            sources.ACADEMICTRANSFER_NEWEST: _at_page(3, 2),
            sources.ACADEMICTRANSFER_SEARCH.format(q="phd"): _at_page(2, 1),
        },
    )
    ctx = sources.FetchContext(name="AcademicTransfer", keywords=("phd", "missing"))
    listings = sources.fetch_academictransfer(ctx)
    assert [li["id"] for li in listings] == [
        "academictransfer:3",
        "academictransfer:2",
        "academictransfer:1",
    ]
    assert "Amsterdam VU" in listings[0]["description"]
    assert any("missing" in w for w in ctx.warnings)


# --- fetch_all / health ------------------------------------------------------


def test_fetch_all_reports_status_per_source(monkeypatch) -> None:
    def ok(ctx):
        return [{"id": "a", "title": "t"}, {"id": "b", "title": "t"}]

    def empty(ctx):
        return []

    def broken(ctx):
        raise sources.SourceError("unreachable")

    monkeypatch.setattr(
        sources,
        "FETCHERS",
        {"Good": ok, "Quiet": empty, "Broken": broken, "FindAPhD": empty},
    )
    results, reports = sources.fetch_all(seen={"a"})
    by_name = {r.name: r for r in reports}
    assert (by_name["Good"].status, by_name["Good"].count, by_name["Good"].new) == (
        "ok",
        2,
        1,
    )
    assert by_name["Quiet"].status == "empty"
    assert by_name["Broken"].status == "error"
    assert by_name["Broken"].detail == "unreachable"
    assert by_name["FindAPhD"].status == "manual"  # blocked by design, not broken
    assert results["Broken"] == []


def test_resolve_sources_is_case_insensitive_and_rejects_unknown() -> None:
    assert sources.resolve_sources(["euraxess", "ETH zurich"]) == [
        "EURAXESS",
        "ETH Zurich",
    ]
    with pytest.raises(ValueError, match="unknown source"):
        sources.resolve_sources(["nope"])
