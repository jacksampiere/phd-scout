"""Offline tests for profile.md parsing: rubric stripping and search config."""

from __future__ import annotations

from phd_scout import profile

PROFILE = """# Profile

## 1. Who I am

Rubric text the model needs.

## Search config

```json
{"keywords": ["graph learning", " climate modelling ", ""]}
```

## 9. Notes

More rubric.
"""


def test_rubric_strips_only_the_search_config_section() -> None:
    text = profile.rubric(PROFILE)
    assert "Rubric text the model needs." in text
    assert "## 9. Notes" in text and "More rubric." in text
    assert "Search config" not in text and "graph learning" not in text


def test_search_config_parses_and_cleans_keywords() -> None:
    assert profile.search_config(PROFILE)["keywords"] == [
        "graph learning",
        "climate modelling",
    ]


def test_search_config_falls_back_to_defaults() -> None:
    defaults = profile.DEFAULT_SEARCH_CONFIG["keywords"]
    assert profile.search_config(None)["keywords"] == defaults
    assert profile.search_config("# no config section")["keywords"] == defaults
    broken = "## Search config\n\n```json\n{not json}\n```\n"
    assert profile.search_config(broken)["keywords"] == defaults
    wrong_type = '## Search config\n\n```json\n{"keywords": "ml"}\n```\n'
    assert profile.search_config(wrong_type)["keywords"] == defaults


def test_load_search_config_missing_file_uses_defaults(tmp_path) -> None:
    cfg = profile.load_search_config(tmp_path / "nope.md")
    assert cfg["keywords"] == profile.DEFAULT_SEARCH_CONFIG["keywords"]


def test_template_search_config_parses() -> None:
    # The committed template must carry a working example section.
    with open("profile.template.md", encoding="utf-8") as fh:
        text = fh.read()
    assert "## Search config" in text
    cfg = profile.search_config(text)
    assert cfg["keywords"] != profile.DEFAULT_SEARCH_CONFIG["keywords"]
    assert "Search config" not in profile.rubric(text)
