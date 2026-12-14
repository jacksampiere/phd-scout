"""seen.json state: which listings are done, and which failed and should be retried.

The digest must never re-send a listing, and a listing that failed transiently
must not be lost. So a listing is marked *seen* only once it reaches a final
outcome — scored (surfaced or not), or deliberately skipped by a fetcher's
prefilter. A listing whose scoring failed (API blip, refusal, malformed output)
gets a failure count instead and is retried on later runs; after
``MAX_ATTEMPTS`` failures it is given up on (marked seen, logged) so one
permanently-bad listing can't loop forever. Listings never attempted (e.g. over
the per-run scoring cap) are left untouched and come back next run.

File format::

    {"seen": ["id", ...], "failures": {"id": attempts, ...}}

A legacy plain JSON array (the pre-retry format) still loads as the seen-set.
Reads are defensive: a missing or malformed file degrades to empty state (logged)
rather than crashing the run — worst case is a one-off duplicate.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

STATE_PATH = Path(__file__).resolve().parent.parent / "seen.json"

# Scoring attempts before a failing listing is given up on (marked seen).
MAX_ATTEMPTS = 3


@dataclass
class State:
    seen: set[str] = field(default_factory=set)
    failures: dict[str, int] = field(default_factory=dict)


def load_state(path: Path | str = STATE_PATH) -> State:
    """Read state; missing/malformed files degrade to empty state (logged)."""
    p = Path(path)
    if not p.exists():
        return State()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError, OSError):
        logger.warning("state: could not read %s; treating as empty", p)
        return State()
    if isinstance(data, list):  # legacy format: a bare array of seen ids
        return State(seen={str(x) for x in data})
    if not isinstance(data, dict) or not isinstance(data.get("seen", []), list):
        logger.warning("state: %s has an unexpected shape; treating as empty", p)
        return State()
    failures_raw = data.get("failures") or {}
    failures = {}
    if isinstance(failures_raw, dict):
        for k, v in failures_raw.items():
            if isinstance(v, int) and v > 0:
                failures[str(k)] = v
    return State(seen={str(x) for x in data.get("seen", [])}, failures=failures)


def save_state(state: State, path: Path | str = STATE_PATH) -> None:
    """Write state as sorted, diff-friendly JSON."""
    payload = {
        "seen": sorted(state.seen),
        "failures": dict(sorted(state.failures.items())),
    }
    Path(path).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def filter_unseen(listings: list[dict], seen: set[str]) -> list[dict]:
    """Return listings whose id is not in ``seen`` (also de-dups within the batch).

    Listings without an id are dropped — an un-idable listing can't be tracked, so
    surfacing it would risk re-sending it every run.
    """
    fresh: list[dict] = []
    batch_ids: set[str] = set()
    for listing in listings:
        lid = str(listing.get("id") or "")
        if not lid or lid in seen or lid in batch_ids:
            continue
        batch_ids.add(lid)
        fresh.append(listing)
    return fresh


def record_outcomes(
    state: State,
    done_ids: list[str] | set[str],
    failed_ids: list[str] | set[str],
    max_attempts: int = MAX_ATTEMPTS,
) -> State:
    """Return a new State after a run.

    ``done_ids`` reached a final outcome → seen, failure count cleared.
    ``failed_ids`` failed → attempts += 1; at ``max_attempts`` they are given up
    on (moved to seen). Ids in neither list are left as they were.
    """
    seen = set(state.seen)
    failures = dict(state.failures)
    for lid in done_ids:
        seen.add(lid)
        failures.pop(lid, None)
    for lid in failed_ids:
        if lid in seen:
            continue
        attempts = failures.get(lid, 0) + 1
        if attempts >= max_attempts:
            logger.warning(
                "state: giving up on %s after %d failed attempts", lid, attempts
            )
            seen.add(lid)
            failures.pop(lid, None)
        else:
            failures[lid] = attempts
    return State(seen=seen, failures=failures)
