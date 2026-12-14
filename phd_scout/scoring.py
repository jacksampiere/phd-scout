"""Score listings against profile.md via the Claude API.

Contract (per CLAUDE.md): send the full ``profile.md`` rubric plus one listing to
the model and get back structured JSON. The model returns the two score axes, the
robustness forms, an in-core-domain flag, and a justification; the §3 surfacing
decision is computed *here* (``decide_surface``) so the threshold logic lives in
one editable place rather than being delegated to the model.

This module is domain-agnostic: what counts as "in the core domain", which
robustness forms exist, and what the axes mean all live in ``profile.md``, not
here. Retune the search by editing the profile, not this file (the surfacing
thresholds in ``decide_surface`` are the one exception, per the contract).

The model output is parsed defensively — fenced ```json blocks are stripped and
malformed output is skipped (returns ``None``), never raised — so one bad
response can't crash a run.

We deliberately use prompt-and-parse rather than the API's structured-outputs
mode: the rubric is sent as-is and the parser tolerates fences/garbage, matching
the locked scoring contract. A refusal or a response cut off at ``max_tokens`` is
treated like malformed output: that listing fails (and is retried next run, see
``state.record_outcomes``) without affecting the rest.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import anthropic

from phd_scout import profile

logger = logging.getLogger(__name__)


class FatalScoringError(RuntimeError):
    """Unrecoverable scoring failure (auth, permission, or exhausted credit).

    Raised when an API error would be identical for every listing, so the run
    should abort loudly rather than silently skip all listings into an empty
    digest. Per-listing problems (a transient blip, one malformed response) are
    skipped instead.
    """


# --- Config (edit here) ----------------------------------------------------

# Default scoring model. "claude-sonnet-5-5" is the higher-quality swap — compare with
# `--score --model ...` before switching.
SCORING_MODEL = "claude-haiku-5-5"
# Low reasoning effort: this is a short classification against a fixed rubric.
EFFORT = "low"
# Headroom for the model's (adaptive) thinking plus the ~300-token JSON answer,
# so the answer is never cut off. Only tokens actually generated are billed.
MAX_TOKENS = 8000
PROFILE_PATH = profile.PROFILE_PATH

# Fields the model must return (justification + the two axes + context).
_REQUIRED_FIELDS = ("domain_fit", "robustness", "robustness_forms", "justification")

_SYSTEM_TEMPLATE = """\
You are a research-fit scorer for a PhD-opportunity scout. You are given a
RESEARCH PROFILE (the rubric) and a single JOB LISTING. Score the listing against
the profile and respond with ONLY a JSON object — no prose, no code fences.

Score on two independent 0–5 axes, both defined in the profile's §3:
- domain_fit: integer 0–5 (Component A — the domain-fit axis).
- robustness: integer 0–5 (Component B — the organizing-criterion axis; see §2–§3).

Also return:
- robustness_forms: array of short strings naming which form(s) of the organizing
  criterion (§2) the listing exhibits, using the profile's own names for them. Use
  [] if none. If the listing satisfies the criterion in a way NOT listed in §2,
  name it and prefix the string with "novel: ".
- in_core_domain: boolean — true if the listing falls within the core domain of
  research interest described in the profile (§1–§2), even if its methodological
  fit is weak. This gates one of the §3 surfacing rules; judge it from the
  profile, not from any fixed notion of the field.
- location: the position's country or region as a short string (e.g. "Germany",
  "Singapore"), or "unknown" if the listing doesn't say.
- geo_out_of_scope: boolean — apply the profile's own geography rules. True ONLY
  if the location is clearly out of the profile's stated scope; false if it is in
  scope OR the location is unknown. This is an advisory flag, not a filter.
- known: if the listing matches one of the groups/labs the profile says it is
  already aware of, return that group's name using the profile's own wording;
  otherwise null. Judge this from the profile, not from any fixed list.
- position_type: classify the role as exactly one of "phd" (PhD / DPhil / doctoral
  studentship or researcher), "postdoc" (postdoctoral researcher / fellow /
  associate), "research_staff" (research assistant / associate / technician not
  requiring a doctorate), "faculty" (lecturer, professor, group leader, PI,
  director, senior fellow), "other" (a clearly non-research role — teaching-only,
  admin), or "unknown" if the listing doesn't make the role type clear. When
  genuinely unsure, prefer "unknown" over "other".
- justification: one or two sentences explaining the scores.

Do NOT decide whether to surface the listing — only score it. Respond with exactly
this JSON shape and nothing else:
{{"domain_fit": <int 0-5>, "robustness": <int 0-5>, "robustness_forms": [<str>, ...], \
"in_core_domain": <bool>, "location": "<str>", "geo_out_of_scope": <bool>, \
"known": <str or null>, "position_type": "<str>", "justification": "<str>"}}

=== RESEARCH PROFILE ===
{profile}
"""


# --- Profile + client ------------------------------------------------------


def load_profile(path: Path | str = PROFILE_PATH) -> str:
    """Read the scoring rubric: profile.md minus its ``## Search config``."""
    return profile.rubric(profile.load_profile_text(path))


def get_client() -> anthropic.Anthropic:
    """Anthropic client; reads ANTHROPIC_API_KEY from the environment."""
    return anthropic.Anthropic()


# --- §3 surfacing logic (single source of truth) ---------------------------


def decide_surface(domain_fit: int, robustness: int, in_core_domain: bool) -> bool:
    """Mirror profile.md §3 surfacing thresholds. Edit here to retune in code.

    Surface if any of:
      - A >= 3 (good domain fit), or
      - B >= 4 and in the core domain (novel robustness form to learn from).

    B (robustness) is otherwise display/sort-only.
    """
    if domain_fit >= 3:
        return True
    if robustness >= 4 and in_core_domain:
        return True
    return False


# Position types to keep out of the digest, per profile.md §6b. PhD is the target;
# postdoc/research_staff are kept as active-lab / cold-outreach signal; faculty and
# non-research "other" roles are dead-ends. "unknown" is kept (broad net). One-place
# edit to retune (e.g. drop "other" from this set to also surface those).
OMIT_POSITION_TYPES = frozenset({"faculty", "other"})


def is_eligible_position(position_type: str) -> bool:
    """Whether a role type should reach the digest at all (profile.md §6b)."""
    return position_type not in OMIT_POSITION_TYPES


# --- Response parsing ------------------------------------------------------


def parse_response(text: str | None) -> dict | None:
    """Extract the JSON score object from model text, or None if unparseable.

    Strips ```json fences, isolates the outermost {...}, and json.loads it.
    Returns None on malformed output rather than raising.
    """
    if not text:
        return None
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped).strip()
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start == -1 or end == -1 or end < start:
        return None
    try:
        data = json.loads(stripped[start : end + 1])
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if any(field not in data for field in _REQUIRED_FIELDS):
        logger.warning("scoring: response missing required fields: %s", data)
        return None
    return data


def _normalize(data: dict) -> dict | None:
    """Coerce parsed fields to expected types; return None if scores aren't numeric."""
    try:
        domain_fit = int(data["domain_fit"])
        robustness = int(data["robustness"])
    except (TypeError, ValueError):
        logger.warning("scoring: non-numeric scores: %s", data)
        return None
    forms = data.get("robustness_forms") or []
    if not isinstance(forms, list):
        forms = [str(forms)]
    known = data.get("known")
    return {
        "domain_fit": domain_fit,
        "robustness": robustness,
        "robustness_forms": [str(f) for f in forms],
        "in_core_domain": bool(data.get("in_core_domain", False)),
        "location": (str(data.get("location", "")).strip() or "unknown"),
        "geo_out_of_scope": bool(data.get("geo_out_of_scope", False)),
        "known": (str(known).strip() or None) if known else None,
        "position_type": (
            str(data.get("position_type", "")).strip().lower() or "unknown"
        ),
        "justification": str(data.get("justification", "")).strip(),
    }


# --- Scoring ---------------------------------------------------------------

# HTTP statuses that mean the whole run is doomed (bad key / no access).
_FATAL_STATUSES = {401, 403}


def _raise_if_fatal(exc: anthropic.APIError) -> None:
    """Re-raise as FatalScoringError if the error dooms every call; else return.

    Auth (401) and permission (403) are always fatal. A 400 is fatal only when
    it's a billing/credit-exhaustion error (otherwise a 400 is treated as a
    per-listing problem — e.g. one oversized listing). Connection blips, rate
    limits, and 5xx have no fatal status and fall through to per-listing skip.
    """
    status = getattr(exc, "status_code", None)
    message = str(exc).lower()
    if status in _FATAL_STATUSES:
        raise FatalScoringError(f"fatal API error (HTTP {status}): {exc}") from exc
    if status == 400 and ("credit balance" in message or "billing" in message):
        raise FatalScoringError(f"out of API credit (HTTP 400): {exc}") from exc


def _listing_block(listing: dict) -> str:
    return (
        "JOB LISTING\n"
        f"Source: {listing.get('source', '')}\n"
        f"Title: {listing.get('title', '')}\n"
        f"URL: {listing.get('url', '')}\n"
        f"Date: {listing.get('date') or 'unknown'}\n"
        f"Description: {listing.get('description', '')}"
    )


def score_listing(
    listing: dict,
    profile_text: str,
    client: anthropic.Anthropic,
    model: str | None = None,
) -> dict | None:
    """Score one listing. Returns the listing merged with scores, or None on failure.

    The returned record adds: domain_fit, robustness, robustness_forms,
    in_core_domain, justification, and the computed `surface` flag.
    """
    system = [
        {
            "type": "text",
            "text": _SYSTEM_TEMPLATE.format(profile=profile_text),
            "cache_control": {"type": "ephemeral"},  # rubric is stable across a run
        }
    ]
    try:
        resp = client.messages.create(
            model=model or SCORING_MODEL,
            max_tokens=MAX_TOKENS,
            output_config={"effort": EFFORT},
            system=system,
            messages=[{"role": "user", "content": _listing_block(listing)}],
        )
    except anthropic.APIError as exc:
        _raise_if_fatal(exc)  # aborts the run on auth/permission/billing errors
        logger.warning("scoring: API error for %s: %s", listing.get("id"), exc)
        return None

    if resp.stop_reason in ("refusal", "max_tokens"):
        logger.warning(
            "scoring: %s for %s; skipping", resp.stop_reason, listing.get("id")
        )
        return None
    text = next((b.text for b in resp.content if b.type == "text"), None)
    parsed = parse_response(text)
    if parsed is None:
        logger.warning(
            "scoring: unparseable response for %s; skipping", listing.get("id")
        )
        return None
    scores = _normalize(parsed)
    if scores is None:
        return None

    # Surface = clears the §3 research-fit bar AND is an eligible role type (§6b).
    scores["surface"] = decide_surface(
        scores["domain_fit"], scores["robustness"], scores["in_core_domain"]
    ) and is_eligible_position(scores["position_type"])
    return {**listing, **scores}


def score_listings(
    listings: list[dict],
    profile_text: str | None = None,
    client: anthropic.Anthropic | None = None,
    model: str | None = None,
) -> list[dict]:
    """Score many listings, skipping any that fail. Returns scored records.

    Callers find the failures as the input ids missing from the output.
    """
    if profile_text is None:
        profile_text = load_profile()
    if client is None:
        client = get_client()
    scored: list[dict] = []
    for listing in listings:
        record = score_listing(listing, profile_text, client, model)
        if record is not None:
            scored.append(record)
    return scored
