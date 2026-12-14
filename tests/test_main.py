"""Offline tests for the pipeline's state and email decisions (``__main__``).

Fetching, scoring and sending are replaced with fakes; state lives in tmp_path.
Covers the contract that matters most: only finished listings become seen,
failures are retried, prefiltered listings never cost an API call, the per-run
cap defers rather than drops, and a broken source triggers an email even with
zero matches.
"""

from __future__ import annotations

import pytest

from phd_scout import __main__ as main
from phd_scout import digest, scoring, sources, state


@pytest.fixture
def harness(monkeypatch, tmp_path):
    """Wire fakes; returns a dict the test fills in and inspects."""
    h = {
        "listings": {},
        "reports": [],
        "fail_ids": set(),
        "scored_calls": [],
        "sent": [],
        "state_path": tmp_path / "seen.json",
    }
    # The pipeline calls load_state()/save_state() with their default path;
    # point both at tmp_path.
    real_load, real_save = state.load_state, state.save_state
    monkeypatch.setattr(state, "load_state", lambda: real_load(h["state_path"]))
    monkeypatch.setattr(state, "save_state", lambda st: real_save(st, h["state_path"]))
    monkeypatch.setattr(scoring, "load_profile", lambda: "rubric")
    monkeypatch.setattr(
        main, "_fetch", lambda only, seen: (h["listings"], h["reports"])
    )

    def fake_score(batch, profile_text=None, client=None, model=None):
        h["scored_calls"].append([li["id"] for li in batch])
        return [
            {**li, "surface": li.get("match", False)}
            for li in batch
            if li["id"] not in h["fail_ids"]
        ]

    monkeypatch.setattr(scoring, "score_listings", fake_score)
    monkeypatch.setattr(digest, "send_digest", lambda *a: h["sent"].append(a[0]))
    return h


_real_load = state.load_state


def _ok(name: str, n: int) -> sources.SourceReport:
    return sources.SourceReport(name, "ok", n, n)


def test_failed_listings_are_retried_not_marked_seen(harness) -> None:
    harness["listings"] = {
        "Src": [{"id": "good", "match": True}, {"id": "flaky"}, {"id": "dull"}]
    }
    harness["reports"] = [_ok("Src", 3)]
    harness["fail_ids"] = {"flaky"}
    main._run_pipeline(preview=False)

    st = _real_load(harness["state_path"])
    assert st.seen == {"good", "dull"}  # finished outcomes only
    assert st.failures == {"flaky": 1}  # retried next run
    assert len(harness["sent"]) == 1  # one match → email

    # Next run: only the failed listing is scored again.
    harness["fail_ids"] = set()
    harness["sent"].clear()
    main._run_pipeline(preview=False)
    assert harness["scored_calls"][-1] == ["flaky"]
    assert _real_load(harness["state_path"]).seen == {"good", "dull", "flaky"}
    assert harness["sent"] == []  # no match, no alert → no email


def test_prefiltered_listings_are_seen_without_scoring(harness) -> None:
    harness["listings"] = {
        "Inria": [{"id": "intern", "skip_reason": "Inria category: Internship"}]
    }
    harness["reports"] = [_ok("Inria", 1)]
    main._run_pipeline(preview=False)
    assert harness["scored_calls"] == []
    assert _real_load(harness["state_path"]).seen == {"intern"}


def test_cap_defers_extra_listings_to_later_runs(harness) -> None:
    harness["listings"] = {"Src": [{"id": f"j{i}"} for i in range(5)]}
    harness["reports"] = [_ok("Src", 5)]
    main._run_pipeline(preview=False, limit=2)
    st = _real_load(harness["state_path"])
    assert st.seen == {"j0", "j1"} and st.failures == {}  # rest untouched


def test_broken_source_emails_even_with_zero_matches(harness) -> None:
    harness["listings"] = {"EURAXESS": []}
    harness["reports"] = [
        sources.SourceReport("EURAXESS", "error", detail="unreachable")
    ]
    main._run_pipeline(preview=False)
    assert len(harness["sent"]) == 1
    assert "source problems" in harness["sent"][0]


def test_preview_sends_nothing_and_writes_no_state(harness, capsys) -> None:
    harness["listings"] = {"Src": [{"id": "good", "match": True}]}
    harness["reports"] = [_ok("Src", 1)]
    main._run_pipeline(preview=True)
    assert harness["sent"] == []
    assert not harness["state_path"].exists()
    assert "1 new match" in capsys.readouterr().out
