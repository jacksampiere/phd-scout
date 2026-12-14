"""Load profile.md and split it into the scoring rubric and the search config.

``profile.md`` stays the single private file that drives the search. It may end
with an optional ``## Search config`` section holding a fenced JSON block, e.g.::

    ## Search config

    ```json
    {"keywords": ["machine learning", "computational biology"]}
    ```

That section configures the *fetchers* (which search terms keyword-driven boards
are queried with), so it is stripped before the profile is sent to the scoring
model. A missing or malformed section falls back to ``DEFAULT_SEARCH_CONFIG``
(logged), never a crash.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)

PROFILE_PATH = Path(__file__).resolve().parent.parent / "profile.md"

# Generic public defaults. Personal search terms belong in profile.md's
# "## Search config" section, not here.
DEFAULT_SEARCH_CONFIG: dict = {
    "keywords": ["phd", "machine learning", "artificial intelligence"],
}

# The "## Search config" heading through to the next "## " heading (or EOF).
_SECTION_RE = re.compile(
    r"^##[ \t]+Search config[ \t]*$.*?(?=^##[ \t]|\Z)",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)
_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def load_profile_text(path: Path | str = PROFILE_PATH) -> str:
    """Read profile.md verbatim (raises if missing — scoring can't run without it)."""
    return Path(path).read_text(encoding="utf-8")


def rubric(profile_text: str) -> str:
    """The profile minus its ``## Search config`` section (what the model sees)."""
    return _SECTION_RE.sub("", profile_text).rstrip() + "\n"


def search_config(profile_text: str | None) -> dict:
    """Parse the ``## Search config`` JSON, merged over the generic defaults."""
    config = {k: list(v) for k, v in DEFAULT_SEARCH_CONFIG.items()}
    if not profile_text:
        return config
    section = _SECTION_RE.search(profile_text)
    if section is None:
        logger.info("profile: no '## Search config' section; using default keywords")
        return config
    block = _JSON_BLOCK_RE.search(section.group(0))
    if block is None:
        logger.warning("profile: '## Search config' has no JSON block; using defaults")
        return config
    try:
        data = json.loads(block.group(1))
    except json.JSONDecodeError as exc:
        logger.warning("profile: invalid Search config JSON (%s); using defaults", exc)
        return config
    keywords = data.get("keywords") if isinstance(data, dict) else None
    if isinstance(keywords, list) and all(isinstance(k, str) for k in keywords):
        cleaned = [k.strip() for k in keywords if k.strip()]
        if cleaned:
            config["keywords"] = cleaned
    else:
        logger.warning("profile: Search config 'keywords' must be a list of strings")
    return config


def load_search_config(path: Path | str = PROFILE_PATH) -> dict:
    """Search config from profile.md on disk; defaults if the file is absent."""
    p = Path(path)
    if not p.exists():
        logger.warning("profile: %s not found; using default search keywords", p)
        return search_config(None)
    return search_config(p.read_text(encoding="utf-8"))
