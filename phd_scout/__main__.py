"""Entry point: ``python -m phd_scout [--dry-run | --score | --preview | --send-test]``.

Modes, cheapest first: ``--dry-run`` fetches and prints new listings plus a
per-source health table (no API, no email, no state write); ``--score`` prints
scores for a sample (API, no email/state); ``--send-test`` emails a synthetic
digest (SMTP only, no API); ``--preview`` renders the digest without sending or
touching state; and the default no-flag run is the full pipeline: fetch → dedup
→ score → email → update ``seen.json``. ``--source`` restricts any of these to
named boards; ``--model`` overrides the scoring model (e.g. to compare models).
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable

from dotenv import load_dotenv

from phd_scout import digest, profile, scoring, sources, state

# Most new listings scored in one run. Anything beyond stays unseen and is
# scored on a later run, so a backlog (first run, a newly added board) can't
# spike API cost. ``--limit`` overrides it.
MAX_SCORED_PER_RUN = 150


def _fetch(only: list[str] | None, seen: set[str]):
    keywords = profile.load_search_config()["keywords"]
    return sources.fetch_all(seen=seen, keywords=keywords, only=only)


def _interleave(all_listings: dict[str, list[dict]]) -> list[dict]:
    """Round-robin across sources so a capped sample spans every board."""
    mixed: list[dict] = []
    columns = [list(v) for v in all_listings.values()]
    while any(columns):
        for col in columns:
            if col:
                mixed.append(col.pop(0))
    return mixed


def _print_health(reports: list[sources.SourceReport], skipped: dict) -> None:
    bar = "=" * 72
    print(f"\n{bar}\nSOURCE HEALTH\n{bar}")
    print(f"{'source':<18}{'status':<8}{'parsed':>7}{'new':>6}{'skipped':>9}  notes")
    for r in reports:
        notes = "; ".join(([r.detail] if r.detail else []) + r.warnings)
        print(
            f"{r.name:<18}{r.status:<8}{r.count:>7}{r.new:>6}"
            f"{skipped.get(r.name, 0):>9}  {notes}"
        )
    alerts, _ = digest.health_issues(reports)
    if alerts:
        print("\nALERTS (a real run would email these):")
        for a in alerts:
            print(f"  ⚠ {a}")


def _print_dry_run(only: list[str] | None) -> None:
    """Fetch every source; print *new* listings, then a per-source health table.

    Reads ``seen.json`` (read-only) so the output matches what a real run would
    score. Nothing is scored, sent, or written.
    """
    st = state.load_state()
    all_listings, reports = _fetch(only, st.seen)
    bar = "=" * 72
    skipped: dict[str, int] = {}
    for source_name, listings in all_listings.items():
        fresh = state.filter_unseen(listings, st.seen)
        print(f"\n{bar}\n{source_name}  —  {len(fresh)} new listing(s)\n{bar}")
        for i, listing in enumerate(fresh, 1):
            print(f"\n[{i}] {listing['title']}")
            print(f"    id:   {listing['id']}")
            print(f"    url:  {listing['url']}")
            print(f"    date: {listing['date']}")
            if listing.get("skip_reason"):
                skipped[source_name] = skipped.get(source_name, 0) + 1
                print(f"    SKIP: {listing['skip_reason']} (seen, never scored)")
            desc = listing["description"] or ""
            suffix = "…" if len(desc) > 200 else ""
            print(f"    desc: {desc[:200]}{suffix}")
    _print_health(reports, skipped)


def _print_scored(limit: int | None, only: list[str] | None, model: str | None):
    """Fetch, score a (capped) sample of new listings, and print the scores."""
    st = state.load_state()
    all_listings, _ = _fetch(only, st.seen)
    fresh = state.filter_unseen(_interleave(all_listings), st.seen)
    sample = [li for li in fresh if not li.get("skip_reason")]
    if limit is not None:
        sample = sample[:limit]
    print(f"Scoring {len(sample)} listing(s) with {model or scoring.SCORING_MODEL}…\n")

    scored = scoring.score_listings(sample, model=model)
    bar = "=" * 72
    surfaced = 0
    for listing in scored:
        flag = "SURFACE" if listing["surface"] else "skip"
        if listing["surface"]:
            surfaced += 1
        forms = ", ".join(listing["robustness_forms"]) or "—"
        print(f"{bar}")
        print(
            f"[{flag}] A={listing['domain_fit']} B={listing['robustness']} "
            f"core={listing['in_core_domain']} type={listing['position_type']}  "
            f"({listing['source']})"
        )
        print(f"  {listing['title']}")
        print(f"  id:    {listing['id']}")
        print(f"  forms: {forms}")
        print(f"  why:   {listing['justification']}")
    failed = len(sample) - len(scored)
    print(f"\n{bar}")
    print(
        f"Scored {len(scored)}/{len(sample)} | surfaced {surfaced} | "
        f"skipped {len(scored) - surfaced} | {failed} failed"
    )
    print(bar)


def _run_pipeline(
    preview: bool,
    limit: int | None = None,
    only: list[str] | None = None,
    model: str | None = None,
) -> None:
    """Full run: fetch → dedup → score new → email → update state.

    Dedup happens *before* scoring so API calls are spent only on listings we
    haven't seen. A listing becomes seen only after a final outcome (scored, or
    skipped by a fetcher's prefilter); scoring failures are retried next run.
    State is written only after a clean pass: a ``FatalScoringError`` or SMTP
    failure aborts first, so the next run retries everything. ``preview`` prints
    the digest and sends/writes nothing.
    """
    log = logging.getLogger(__name__)
    profile_text = scoring.load_profile()  # fail loudly now if profile.md is missing
    st = state.load_state()
    all_listings, reports = _fetch(only, st.seen)
    fresh = state.filter_unseen(_interleave(all_listings), st.seen)
    skipped = [li for li in fresh if li.get("skip_reason")]
    candidates = [li for li in fresh if not li.get("skip_reason")]
    cap = limit if limit is not None else MAX_SCORED_PER_RUN
    batch, deferred = candidates[:cap], candidates[cap:]
    log.info(
        "pipeline: %d new (%d prefiltered, %d to score, %d deferred by cap)",
        len(fresh),
        len(skipped),
        len(batch),
        len(deferred),
    )

    scored = scoring.score_listings(batch, profile_text, model=model) if batch else []
    scored_ids = {rec["id"] for rec in scored}
    failed_ids = [li["id"] for li in batch if li["id"] not in scored_ids]
    surfaced = [rec for rec in scored if rec["surface"]]
    log.info(
        "pipeline: scored %d/%d, %d surfaced, %d failed",
        len(scored),
        len(batch),
        len(surfaced),
        len(failed_ids),
    )

    alerts, notes = digest.health_issues(reports, len(failed_ids), len(batch))
    if deferred:
        notes.append(f"Scoring cap: {len(deferred)} new listing(s) deferred to later")
    for line in alerts:
        log.warning("health alert: %s", line)
    subject, text_body, html_body = digest.format_digest(
        surfaced, alerts=alerts, notes=notes
    )

    if preview:
        print(subject, end="\n\n")
        print(text_body)
        log.info("preview: not sending; state left untouched.")
        return

    if surfaced or alerts:
        digest.send_digest(subject, text_body, html_body)
    else:
        log.info("pipeline: no matches and no health alerts; no email sent.")

    # Reached only on a clean pass (send succeeded, or nothing to send).
    done_ids = list(scored_ids) + [li["id"] for li in skipped]
    state.save_state(state.record_outcomes(st, done_ids, failed_ids))
    log.info(
        "pipeline: marked %d listing(s) seen; %d to retry.",
        len(done_ids),
        len(failed_ids),
    )


def _send_test() -> None:
    """Send one synthetic digest to verify Gmail SMTP without spending any API.

    Isolates the email boundary (credentials, app password, delivery) from
    fetching and scoring so the two can be debugged independently.
    """
    sample = [
        {
            "title": "TEST — PhD in machine learning",
            "url": "https://example.org/test-listing",
            "source": "send-test",
            "date": "2026-06-30",
            "domain_fit": 5,
            "robustness": 4,
            "in_core_domain": True,
            "robustness_forms": ["example form"],
            "location": "United Kingdom",
            "geo_out_of_scope": False,
            "known": None,
            "position_type": "phd",
            "justification": "Synthetic listing sent by --send-test to check delivery.",
        }
    ]
    subject, text_body, html_body = digest.format_digest(sample)
    digest.send_digest(f"[test] {subject}", text_body, html_body)
    print("Test digest sent.")


def _run_guarded(fn: Callable[[], None]) -> None:
    """Run a scoring-backed step, exiting loudly on a fatal (whole-run) error.

    A non-zero exit makes a scheduled job fail visibly (and email you) instead of
    silently producing an empty digest.
    """
    log = logging.getLogger(__name__)
    try:
        fn()
    except scoring.FatalScoringError as exc:
        log.error("Aborting run: %s", exc)
        sys.exit(1)
    except FileNotFoundError as exc:
        log.error("Aborting run: %s (is profile.md present?)", exc)
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="phd_scout",
        description="Scout PhD opportunities and email a scored digest of matches.",
    )
    # The run modes are alternatives; with none, the full pipeline runs.
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and print new listings plus a per-source health table; "
        "no scoring, email, or state write.",
    )
    mode.add_argument(
        "--score",
        action="store_true",
        help="Fetch, score new listings against profile.md, and print scores. "
        "No email, no state write.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Cap how many listings are scored, sampled across sources "
        f"(default for full runs: {MAX_SCORED_PER_RUN}).",
    )
    parser.add_argument(
        "--source",
        action="append",
        metavar="NAME",
        help="Only run this source (repeatable, case-insensitive). "
        f"Choices: {', '.join(sources.FETCHERS)}.",
    )
    parser.add_argument(
        "--model",
        default=None,
        help=f"Override the scoring model (default {scoring.SCORING_MODEL}).",
    )
    mode.add_argument(
        "--preview",
        action="store_true",
        help="Run the full pipeline but print the digest instead of sending it; "
        "sends no email and does not update seen.json.",
    )
    mode.add_argument(
        "--send-test",
        action="store_true",
        help="Send one synthetic digest to verify Gmail SMTP. No fetch or scoring.",
    )
    args = parser.parse_args()

    try:
        sources.resolve_sources(args.source)
    except ValueError as exc:
        parser.error(str(exc))

    load_dotenv()
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )

    if args.dry_run:
        _print_dry_run(args.source)
        return

    if args.send_test:
        _send_test()
        return

    if args.score:
        _run_guarded(lambda: _print_scored(args.limit, args.source, args.model))
        return

    _run_guarded(
        lambda: _run_pipeline(
            preview=args.preview, limit=args.limit, only=args.source, model=args.model
        )
    )


if __name__ == "__main__":
    main()
