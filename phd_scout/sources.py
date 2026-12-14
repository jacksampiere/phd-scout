"""Job-board fetchers for phd_scout.

Each fetcher takes a ``FetchContext`` and returns a list of normalized listings::

    {"id", "title", "url", "description", "source", "date"}

plus an optional ``skip_reason`` — set when a fetcher's own deterministic
prefilter rules a listing out (e.g. an Inria internship). Skipped listings are
marked seen without being scored, so they cost no API call and aren't
re-fetched.

Fetchers return *every* listing they parsed, including already-seen ones, so the
health check can tell "nothing new today" (fine) from "parsed nothing" (broken);
dedup happens downstream in ``state.filter_unseen``. Expensive per-listing work
(detail-page fetches) is done only for unseen listings.

Failure handling: a fetcher raises ``SourceError`` when the source is broken for
this run (unreachable, or the page parsed to nothing); partial problems (one
keyword's request failed, page cap hit) are recorded with ``ctx.warn``.
``fetch_all`` catches everything per source, so one bad board never crashes the
run, and returns a ``SourceReport`` per source for the digest's health section.

Board notes (last verified live 2026-12-13):
  - Nature Careers: RSS; ignores query params and returns the latest ~20 jobs
    globally, so downstream scoring does all filtering.
  - EURAXESS: search HTML is keyword-blind, but the researcher-profile facet
    (R1 = First Stage Researcher) filters server-side when honoured (the fetcher
    warns when it isn't), and ``page=N`` paginates newest-first (10/page).
    Research-field facets are unreliable (often silently ignored), so only R1
    is used. Detail pages carry schema.org JobPosting JSON-LD.
  - jobs.ac.uk: RSS is defunct; the search page server-renders 25 results/page.
    ``sortOrder=1`` sorts by date placed (the default is relevance, which can
    bury new jobs); ``startIndex`` paginates. Detail pages carry JobPosting JSON-LD.
  - ETH Zurich: jobs.ethz.ch server-renders every open job on one page.
  - ELLIS: ellis.eu/research/jobs, 16/page, ``page`` starts at 1, sorted by
    application deadline (not posting date), so every page is read.
  - Inria: every offer on one server-rendered page; category filters only work
    via the site's POST form, so offers are filtered by the category stated on
    each detail page ("Fonction : ...").
  - AcademicTransfer: the HTML shows only 10 results per query (more needs their
    token-gated API), but ``q=`` filters server-side and the default list is
    newest-first. robots.txt asks for a 10 s crawl delay. Partial coverage.
  - FindAPhD and Academic Positions: Cloudflare-blocked (403). Not crawled; the
    digest carries manual-check links (``MANUAL_CHECK_LINKS``).
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from urllib.parse import quote_plus, urljoin

import feedparser
import requests
from bs4 import BeautifulSoup

from phd_scout.profile import DEFAULT_SEARCH_CONFIG

logger = logging.getLogger(__name__)

# --- Config (edit here) ----------------------------------------------------

# Browser-like UA: EURAXESS and Nature reject the default requests UA.
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
REQUEST_TIMEOUT = 20  # seconds
DESCRIPTION_LIMIT = 2000  # chars of listing text passed on to the scorer
DETAIL_WORKERS = 3  # concurrent detail-page fetches per board (6 drew HTTP 429s)

NATURE_RSS_URL = "https://www.nature.com/naturecareers/jobsrss/"

EURAXESS_BASE = "https://euraxess.ec.europa.eu"
# f[0]=job_research_profile:447 → First Stage Researcher (R1), i.e. PhD level.
EURAXESS_SEARCH = (
    EURAXESS_BASE + "/jobs/search?f%5B0%5D=job_research_profile%3A447&page={page}"
)
EURAXESS_MAX_PAGES = 15  # 10 listings/page; bounds the first run and backlogs

JOBSACUK_BASE = "https://www.jobs.ac.uk"
JOBSACUK_SEARCH = (
    JOBSACUK_BASE + "/search/?keywords={q}&sortOrder=1&pageSize=25&startIndex={start}"
)
JOBSACUK_PAGE_SIZE = 25
JOBSACUK_MAX_PAGES = 3  # per keyword

ETH_BASE = "https://jobs.ethz.ch"

ELLIS_BASE = "https://ellis.eu"
ELLIS_LIST = ELLIS_BASE + "/research/jobs?page={page}"
ELLIS_MAX_PAGES = 10

INRIA_BASE = "https://jobs.inria.fr"
INRIA_LIST = INRIA_BASE + "/public/classic/en/offres"
# Inria offer categories ("Fonction") that are never research positions.
INRIA_SKIP_FUNCTIONS = (
    "Internship",
    "Apprenticeship",
    "Support functions",
    "Executive",
)

ACADEMICTRANSFER_BASE = "https://www.academictransfer.com"
ACADEMICTRANSFER_NEWEST = ACADEMICTRANSFER_BASE + "/en/jobs/"
ACADEMICTRANSFER_SEARCH = ACADEMICTRANSFER_BASE + "/en/jobs/?q={q}"
ACADEMICTRANSFER_DELAY = 10  # seconds between requests (robots.txt crawl-delay)
ACADEMICTRANSFER_MAX_QUERIES = 5  # keyword queries per run, on top of "newest"

FINDAPHD_SEARCH = "https://www.findaphd.com/phds/?Keywords=machine+learning"
ACADEMIC_POSITIONS_SEARCH = "https://academicpositions.com/jobs/position/phd"

# Boards we can't crawl; the digest footer links them for a manual check.
MANUAL_CHECK_LINKS = {
    "FindAPhD": FINDAPHD_SEARCH,
    "Academic Positions": ACADEMIC_POSITIONS_SEARCH,
}


# --- Contract --------------------------------------------------------------


class SourceError(RuntimeError):
    """The source is broken for this run (unreachable, or parsed to nothing)."""


@dataclass
class FetchContext:
    """What a fetcher needs from the run, plus a place to record warnings."""

    name: str = ""
    seen: frozenset[str] = frozenset()
    keywords: tuple[str, ...] = tuple(DEFAULT_SEARCH_CONFIG["keywords"])
    warnings: list[str] = field(default_factory=list)

    def warn(self, message: str) -> None:
        logger.warning("%s: %s", self.name, message)
        self.warnings.append(message)


@dataclass
class SourceReport:
    """One source's outcome for the run.

    ``status`` is "ok", "empty" (fetched but parsed nothing — likely broken),
    "error" (raised), or "manual" (not crawlable by design).
    """

    name: str
    status: str
    count: int = 0
    new: int = 0
    detail: str = ""
    warnings: list[str] = field(default_factory=list)


# --- HTTP + parsing helpers ------------------------------------------------


def _get(url: str, source: str) -> requests.Response | None:
    """GET ``url`` with the configured UA/timeout, or None on any failure."""
    try:
        resp = requests.get(
            url, headers={"User-Agent": USER_AGENT}, timeout=REQUEST_TIMEOUT
        )
    except requests.RequestException as exc:
        logger.warning("%s: request failed (%s): %s", source, url, exc)
        return None
    if not resp.ok:
        logger.warning("%s: HTTP %s for %s", source, resp.status_code, url)
        return None
    return resp


def _clean(text: str | None, limit: int = DESCRIPTION_LIMIT) -> str:
    """Strip HTML tags, collapse whitespace, and truncate."""
    if not text:
        return ""
    plain = BeautifulSoup(text, "html.parser").get_text(" ", strip=True)
    plain = re.sub(r"\s+", " ", plain).strip()
    return plain[:limit]


def _text(el, sep: str = " ") -> str:
    """Whitespace-collapsed text of a BeautifulSoup element ("" for None)."""
    if el is None:
        return ""
    return re.sub(r"\s+", " ", el.get_text(sep, strip=True)).strip()


def _find_jobposting(html: str) -> dict | None:
    """Return the schema.org JobPosting object from a page's JSON-LD, or None."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(tag.string or "")
        except (json.JSONDecodeError, TypeError):
            continue
        # JSON-LD may be a single object, a list, or wrapped in @graph.
        candidates = data if isinstance(data, list) else data.get("@graph", [data])
        for obj in candidates:
            if isinstance(obj, dict) and obj.get("@type") == "JobPosting":
                return obj
    return None


def _jsonld_detail(url: str, source: str) -> tuple[str, str | None]:
    """Fetch a detail page's JobPosting JSON-LD → (description, datePosted).

    The description is prefixed with employer and locality when present. Returns
    ("", None) on any failure so callers keep the listing with what they have.
    """
    resp = _get(url, source)
    if resp is None:
        return "", None
    posting = _find_jobposting(resp.text)
    if posting is None:
        return "", None
    employer = posting.get("hiringOrganization") or {}
    employer_name = employer.get("name", "") if isinstance(employer, dict) else ""
    location = posting.get("jobLocation") or {}
    if isinstance(location, list):
        location = location[0] if location else {}
    address = location.get("address", {}) if isinstance(location, dict) else {}
    place = address.get("addressLocality", "") if isinstance(address, dict) else ""
    prefix = " — ".join(p for p in (employer_name, place) if p)
    body = _clean(posting.get("description"))
    description = f"{prefix}. {body}" if prefix else body
    return description, posting.get("datePosted") or None


def _detail_text(url: str, source: str, selector: str) -> str:
    """Fetch a detail page and return the text of ``selector`` ("" on failure)."""
    resp = _get(url, source)
    if resp is None:
        return ""
    el = BeautifulSoup(resp.text, "html.parser").select_one(selector)
    return _text(el)[:DESCRIPTION_LIMIT]


def _map_unseen(listings: list[dict], ctx: FetchContext, fn: Callable, default):
    """Run ``fn(listing)`` concurrently for unseen listings → ``{id: result}``.

    Seen listings cost no request. A crash inside ``fn`` yields ``default`` for
    that listing rather than failing the whole source.
    """
    todo = [li for li in listings if li["id"] not in ctx.seen]

    def safe(listing: dict):
        try:
            return fn(listing)
        except Exception as exc:  # a parser bug must not sink the source
            logger.warning("%s: detail failed for %s: %s", ctx.name, listing["id"], exc)
            return default

    if not todo:
        return {}
    with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as pool:
        return {li["id"]: r for li, r in zip(todo, pool.map(safe, todo))}


def _enrich_unseen(
    listings: list[dict],
    ctx: FetchContext,
    fetch_detail: Callable[[dict], tuple[str, str | None]],
) -> None:
    """Append detail-page text to unseen listings, in place.

    Seen listings are skipped (no request). A failed detail fetch leaves the
    listing as-is — a missing detail page never drops a listing.
    """
    details = _map_unseen(listings, ctx, fetch_detail, ("", None))
    for listing in listings:
        if listing["id"] not in details:
            continue
        extra, date = details[listing["id"]]
        if extra:
            combined = f"{listing['description']} | {extra}".strip(" |")
            listing["description"] = combined[:DESCRIPTION_LIMIT]
        if date and not listing.get("date"):
            listing["date"] = date


def _listing(
    lid: str, title: str, url: str, description: str, source: str, date=None
) -> dict:
    return {
        "id": lid,
        "title": title,
        "url": url,
        "description": description or title,
        "source": source,
        "date": date,
    }


# --- Fetchers --------------------------------------------------------------


def fetch_nature(ctx: FetchContext) -> list[dict]:
    """Latest Nature Careers jobs via RSS (global firehose; scoring filters)."""
    resp = _get(NATURE_RSS_URL, ctx.name)
    if resp is None:
        raise SourceError("RSS feed unreachable")
    feed = feedparser.parse(resp.content)
    listings: list[dict] = []
    for entry in feed.entries:
        link = entry.get("link", "")
        listings.append(
            _listing(
                entry.get("id") or entry.get("guid") or link,
                _clean(entry.get("title"), limit=300),
                link,
                _clean(entry.get("summary")),
                "Nature Careers",
                entry.get("published") or None,
            )
        )
    return listings


def _parse_euraxess(html: str) -> list[dict]:
    """Parse EURAXESS search-result cards (title, employer, location, field…)."""
    soup = BeautifulSoup(html, "html.parser")
    listings: list[dict] = []
    seen_ids: set[str] = set()
    for card in soup.select("article.ecl-content-item"):
        anchor = card.select_one("h3 a[href]")
        if anchor is None:
            continue
        match = re.search(r"/jobs/(\d+)$", anchor.get("href", ""))
        if not match or match.group(1) in seen_ids:
            continue
        seen_ids.add(match.group(1))
        text = _text(card, " | ")
        posted = re.search(r"Posted on:\s*(\d{1,2} \w+ \d{4})", text)
        listings.append(
            _listing(
                f"euraxess:{match.group(1)}",
                _text(anchor),
                urljoin(EURAXESS_BASE, anchor["href"]),
                text[:DESCRIPTION_LIMIT],
                "EURAXESS",
                posted.group(1) if posted else None,
            )
        )
    return listings


def fetch_euraxess(ctx: FetchContext) -> list[dict]:
    """PhD-level (R1) EURAXESS jobs, newest first, paged until caught up.

    Pages stop once a whole page is already seen (or at ``EURAXESS_MAX_PAGES``),
    then each unseen job is enriched from its detail page's JSON-LD. If a page
    brings no listings earlier pages didn't already have, the site is ignoring
    the page number, so paging stops with a warning instead of re-fetching the
    same page.
    """
    listings: list[dict] = []
    collected: set[str] = set()
    for page in range(EURAXESS_MAX_PAGES):
        resp = _get(EURAXESS_SEARCH.format(page=page), ctx.name)
        if resp is None:
            if page == 0:
                raise SourceError("search page unreachable")
            ctx.warn(f"page {page} failed; stopped paging early")
            break
        cards = _parse_euraxess(resp.text)
        if not cards:
            if page == 0:
                raise SourceError("no listings parsed (page layout changed?)")
            break
        if page == 0 and not all("(R1)" in c["description"] for c in cards):
            ctx.warn("R1 researcher-profile filter looks ignored; results unfiltered")
        fresh_cards = [c for c in cards if c["id"] not in collected]
        if not fresh_cards:
            ctx.warn(
                f"page {page} repeated earlier results; pagination looks ignored, "
                "stopped paging"
            )
            break
        collected.update(c["id"] for c in fresh_cards)
        listings.extend(fresh_cards)
        if all(c["id"] in ctx.seen for c in fresh_cards):
            break
    else:
        if ctx.seen:
            ctx.warn(
                f"hit the {EURAXESS_MAX_PAGES}-page cap; older new listings deferred"
            )
    _enrich_unseen(listings, ctx, lambda li: _jsonld_detail(li["url"], ctx.name))
    return listings


def fetch_jobsacuk(ctx: FetchContext) -> list[dict]:
    """jobs.ac.uk: per-keyword search sorted by date placed, paged until caught up.

    Unseen jobs are enriched from their detail page's JSON-LD (description,
    employer, location, date posted).
    """
    candidates: dict[str, dict] = {}  # listing id -> listing
    ok_requests = 0
    failed: list[str] = []
    for keyword in ctx.keywords:
        for page in range(JOBSACUK_MAX_PAGES):
            url = JOBSACUK_SEARCH.format(
                q=quote_plus(keyword), start=1 + page * JOBSACUK_PAGE_SIZE
            )
            resp = _get(url, ctx.name)
            if resp is None:
                failed.append(keyword)
                break
            ok_requests += 1
            soup = BeautifulSoup(resp.text, "html.parser")
            page_ids: list[str] = []
            for anchor in soup.select('a[href^="/job/"]'):
                match = re.match(r"/job/([A-Z0-9]+)", anchor.get("href", ""))
                title = _text(anchor)
                if not match or not title:
                    continue
                lid = f"jobsacuk:{match.group(1)}"
                if lid not in page_ids:
                    page_ids.append(lid)
                candidates.setdefault(
                    lid,
                    _listing(
                        lid,
                        title,
                        urljoin(JOBSACUK_BASE, anchor["href"]),
                        title,
                        "jobs.ac.uk",
                    ),
                )
            caught_up = all(lid in ctx.seen for lid in page_ids)
            if len(page_ids) < JOBSACUK_PAGE_SIZE or caught_up:
                break
    if ok_requests == 0:
        raise SourceError("every search request failed")
    if failed:
        ctx.warn(f"search failed for keyword(s): {', '.join(failed)}")
    listings = list(candidates.values())
    _enrich_unseen(listings, ctx, lambda li: _jsonld_detail(li["url"], ctx.name))
    return listings


def _parse_eth(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    listings: list[dict] = []
    for item in soup.select("li.job-ad__item__wrapper"):
        anchor = item.select_one('a[href^="/job/view/"]')
        if anchor is None:
            continue
        job_id = anchor["href"].rstrip("/").rsplit("/", 1)[-1]
        title = _text(item.select_one(".job-ad__item__title"))
        details = _text(item.select_one(".job-ad__item__details"))
        company = _text(item.select_one(".job-ad__item__company"))
        date = None
        match = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", company)
        if match:
            date = f"{match.group(3)}-{match.group(2)}-{match.group(1)}"
            company = company.replace(match.group(0), "").strip(" |")
        if not title:
            continue
        description = " — ".join(p for p in ("ETH Zurich", details, company) if p)
        listings.append(
            _listing(
                f"eth:{job_id}",
                title,
                urljoin(ETH_BASE, anchor["href"]),
                description,
                "ETH Zurich",
                date,
            )
        )
    return listings


def fetch_eth(ctx: FetchContext) -> list[dict]:
    """ETH Zurich job portal: every open job on one page; details for unseen."""
    resp = _get(ETH_BASE + "/", ctx.name)
    if resp is None:
        raise SourceError("job portal unreachable")
    listings = _parse_eth(resp.text)
    if not listings:
        raise SourceError("no listings parsed (page layout changed?)")
    _enrich_unseen(
        listings,
        ctx,
        lambda li: (_detail_text(li["url"], ctx.name, "section.description"), None),
    )
    return listings


def _parse_ellis(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    listings: list[dict] = []
    for anchor in soup.select('a[href^="/research/jobs/20"]'):
        title = _text(anchor)
        if not title:
            continue
        slug = anchor["href"].rstrip("/").rsplit("/", 1)[-1]
        meta = _text(anchor.parent.select_one("span.italic")) if anchor.parent else ""
        listings.append(
            _listing(
                f"ellis:{slug}",
                title,
                urljoin(ELLIS_BASE, anchor["href"]),
                meta,
                "ELLIS",
            )
        )
    return listings


def fetch_ellis(ctx: FetchContext) -> list[dict]:
    """ELLIS jobs board: read every page (sorted by deadline, not posting date)."""
    listings: dict[str, dict] = {}
    for page in range(1, ELLIS_MAX_PAGES + 1):
        resp = _get(ELLIS_LIST.format(page=page), ctx.name)
        if resp is None:
            if page == 1:
                raise SourceError("jobs page unreachable")
            ctx.warn(f"page {page} failed; stopped paging early")
            break
        cards = [c for c in _parse_ellis(resp.text) if c["id"] not in listings]
        if not cards:
            break
        listings.update((c["id"], c) for c in cards)
    if not listings:
        raise SourceError("no listings parsed (page layout changed?)")
    result = list(listings.values())
    _enrich_unseen(
        result, ctx, lambda li: (_detail_text(li["url"], ctx.name, "div.prose"), None)
    )
    return result


def _parse_inria(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    listings: list[dict] = []
    for card in soup.select("li.resultats"):
        anchor = card.select_one("a.list-offres-link[href]")
        if anchor is None:
            continue
        match = re.search(r"/offres/(\d{4}-\d{5})", anchor["href"])
        title = _text(anchor)
        if not match or not title:
            continue
        infos = [_text(li) for li in card.select("ul.infos-liste-offre-inria li")]
        listings.append(
            _listing(
                f"inria:{match.group(1)}",
                title,
                urljoin(INRIA_BASE, anchor["href"]),
                " | ".join(["Inria (France)"] + [i for i in infos if i]),
                "Inria",
            )
        )
    return listings


def inria_function(detail_text: str) -> str | None:
    """The offer category from an Inria detail page ("Fonction : X"), if found."""
    match = re.search(
        r"Fonction\s*:\s*(.+?)\s+(?=Level of|Context|Contexte|About|$)", detail_text
    )
    return match.group(1).strip() if match else None


def fetch_inria(ctx: FetchContext) -> list[dict]:
    """Inria offers; unseen ones are categorised from their detail page.

    Offers whose category is never a research position (internships,
    apprenticeships, support functions) get a ``skip_reason`` and are marked seen
    without scoring. If a detail page can't be read the offer is kept — the
    scorer judges it rather than risk dropping a real position.
    """
    resp = _get(INRIA_LIST, ctx.name)
    if resp is None:
        raise SourceError("offers page unreachable")
    listings = _parse_inria(resp.text)
    if not listings:
        raise SourceError("no listings parsed (page layout changed?)")
    details = _map_unseen(
        listings,
        ctx,
        lambda li: _detail_text(li["url"], ctx.name, ".content-offre-detail-inria"),
        "",
    )
    for listing in listings:
        detail = details.get(listing["id"], "")
        if not detail:
            continue
        listing["description"] = f"{listing['description']} | {detail}"[
            :DESCRIPTION_LIMIT
        ]
        function = inria_function(detail)
        if function and function.startswith(INRIA_SKIP_FUNCTIONS):
            listing["skip_reason"] = f"Inria category: {function}"
    return listings


def _parse_academictransfer(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    listings: list[dict] = []
    for card in soup.select("article"):
        anchor = card.select_one('a[href^="/en/jobs/"]')
        if anchor is None:
            continue
        match = re.match(r"/en/jobs/(\d+)/", anchor.get("href", ""))
        title = _text(card.select_one("h3"))
        if not match or not title:
            continue
        listings.append(
            _listing(
                f"academictransfer:{match.group(1)}",
                title,
                urljoin(ACADEMICTRANSFER_BASE, anchor["href"]),
                _text(card, " | ")[:DESCRIPTION_LIMIT],
                "AcademicTransfer",
            )
        )
    return listings


def fetch_academictransfer(ctx: FetchContext) -> list[dict]:
    """AcademicTransfer: the newest 10 jobs plus the top 10 per keyword query.

    The public HTML shows only 10 results per query, so this is partial coverage
    of the board. Requests are spaced by the site's robots.txt crawl delay.
    """
    keywords = list(ctx.keywords)[:ACADEMICTRANSFER_MAX_QUERIES]
    urls = [ACADEMICTRANSFER_NEWEST] + [
        ACADEMICTRANSFER_SEARCH.format(q=quote_plus(k)) for k in keywords
    ]
    listings: dict[str, dict] = {}
    ok_requests = 0
    failed: list[str] = []
    for i, url in enumerate(urls):
        if i:
            time.sleep(ACADEMICTRANSFER_DELAY)
        resp = _get(url, ctx.name)
        if resp is None:
            failed.append("newest" if i == 0 else keywords[i - 1])
            continue
        ok_requests += 1
        for card in _parse_academictransfer(resp.text):
            listings.setdefault(card["id"], card)
    if ok_requests == 0:
        raise SourceError("every request failed")
    if failed:
        ctx.warn(f"request failed for: {', '.join(failed)}")
    if not listings:
        raise SourceError("no listings parsed (page layout changed?)")
    return list(listings.values())


def fetch_findaphd(ctx: FetchContext) -> list[dict]:
    """FindAPhD is Cloudflare-blocked; check whether that's still true, then skip.

    The digest carries a manual-check link instead. If the block ever lifts this
    records a warning so a parser can be built.
    """
    resp = _get(FINDAPHD_SEARCH, ctx.name)
    if resp is not None and "Just a moment" not in resp.text:
        ctx.warn("now reachable — a parser could be built for it")
    return []


# --- Registry --------------------------------------------------------------

FETCHERS: dict[str, Callable[[FetchContext], list[dict]]] = {
    "Nature Careers": fetch_nature,
    "EURAXESS": fetch_euraxess,
    "jobs.ac.uk": fetch_jobsacuk,
    "ETH Zurich": fetch_eth,
    "ELLIS": fetch_ellis,
    "Inria": fetch_inria,
    "AcademicTransfer": fetch_academictransfer,
    "FindAPhD": fetch_findaphd,
}

# Registered but not crawlable by design: never reported as broken.
MANUAL_SOURCES = frozenset({"FindAPhD"})


def resolve_sources(only: Iterable[str] | None) -> list[str]:
    """Map case-insensitive source names to registry names; ValueError if unknown."""
    if not only:
        return list(FETCHERS)
    by_lower = {name.lower(): name for name in FETCHERS}
    names: list[str] = []
    for requested in only:
        name = by_lower.get(requested.lower())
        if name is None:
            raise ValueError(
                f"unknown source {requested!r}; choose from: {', '.join(FETCHERS)}"
            )
        names.append(name)
    return names


def fetch_all(
    seen: Iterable[str] = (),
    keywords: Iterable[str] | None = None,
    only: Iterable[str] | None = None,
) -> tuple[dict[str, list[dict]], list[SourceReport]]:
    """Run fetchers, isolating failures; return listings and a health report each.

    ``seen`` lets fetchers stop paging early and skip detail fetches for known
    listings; ``keywords`` drives the keyword-searched boards; ``only`` restricts
    the run to the named sources.
    """
    seen_set = frozenset(seen)
    kw = tuple(keywords) if keywords else tuple(DEFAULT_SEARCH_CONFIG["keywords"])
    results: dict[str, list[dict]] = {}
    reports: list[SourceReport] = []
    for name in resolve_sources(only):
        ctx = FetchContext(name=name, seen=seen_set, keywords=kw)
        try:
            listings = FETCHERS[name](ctx)
        except Exception as exc:  # SourceError, or an unexpected parser crash
            logger.warning("%s: source failed: %s", name, exc)
            results[name] = []
            reports.append(
                SourceReport(name, "error", detail=str(exc), warnings=ctx.warnings)
            )
            continue
        results[name] = listings
        ids = {li["id"] for li in listings}  # unique: pages can repeat a listing
        new = len(ids - seen_set)
        if name in MANUAL_SOURCES:
            status, detail = "manual", "not crawlable; check by hand"
        elif not listings:
            status, detail = "empty", "returned no listings"
        else:
            status, detail = "ok", ""
        reports.append(SourceReport(name, status, len(ids), new, detail, ctx.warnings))
    return results, reports
