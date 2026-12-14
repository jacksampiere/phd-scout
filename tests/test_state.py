"""Offline tests for seen.json state — load/save, dedup, and outcome recording.

No mocking: file tests hit a real (temporary) file on disk via tmp_path.
"""

from __future__ import annotations

import json

from phd_scout import state


def test_load_state_missing_file_is_empty(tmp_path) -> None:
    st = state.load_state(tmp_path / "does-not-exist.json")
    assert st.seen == set() and st.failures == {}


def test_load_state_malformed_file_degrades_to_empty(tmp_path) -> None:
    bad = tmp_path / "seen.json"
    bad.write_text("{ this is not valid json", encoding="utf-8")
    # A corrupt state file must not crash the run — worst case a duplicate send.
    assert state.load_state(bad).seen == set()

    wrong_shape = tmp_path / "obj.json"
    wrong_shape.write_text('{"seen": "not-a-list"}', encoding="utf-8")
    assert state.load_state(wrong_shape).seen == set()


def test_load_state_reads_legacy_array_format(tmp_path) -> None:
    legacy = tmp_path / "seen.json"
    legacy.write_text('["a", "b"]', encoding="utf-8")
    st = state.load_state(legacy)
    assert st.seen == {"a", "b"} and st.failures == {}


def test_save_then_load_round_trips(tmp_path) -> None:
    path = tmp_path / "seen.json"
    state.save_state(state.State(seen={"b", "a"}, failures={"x": 2}), path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload == {"seen": ["a", "b"], "failures": {"x": 2}}  # sorted, stable
    st = state.load_state(path)
    assert st.seen == {"a", "b"} and st.failures == {"x": 2}


def test_filter_unseen_drops_known_within_batch_and_idless() -> None:
    seen = {"seen-1"}
    listings = [
        {"id": "seen-1", "title": "already sent"},
        {"id": "new-1", "title": "fresh"},
        {"id": "new-1", "title": "duplicate in same batch"},
        {"id": "new-2", "title": "also fresh"},
        {"title": "no id at all"},
    ]
    fresh = state.filter_unseen(listings, seen)
    assert [x["id"] for x in fresh] == ["new-1", "new-2"]


def test_record_outcomes_marks_done_seen_and_counts_failures() -> None:
    before = state.State(seen={"old"}, failures={"retry-me": 1})
    after = state.record_outcomes(
        before, done_ids=["scored", "retry-me"], failed_ids=["flaky"]
    )
    assert after.seen == {"old", "scored", "retry-me"}
    # A listing that finally scored has its failure count cleared.
    assert after.failures == {"flaky": 1}
    # A failed listing is NOT seen, so the next run retries it.
    assert "flaky" not in after.seen
    # Input state is left untouched.
    assert before.seen == {"old"} and before.failures == {"retry-me": 1}


def test_record_outcomes_gives_up_after_max_attempts() -> None:
    st = state.State()
    for _ in range(state.MAX_ATTEMPTS - 1):
        st = state.record_outcomes(st, [], ["bad"])
        assert "bad" not in st.seen
    st = state.record_outcomes(st, [], ["bad"])
    assert "bad" in st.seen and "bad" not in st.failures


def test_record_outcomes_leaves_unattempted_ids_alone() -> None:
    # Listings deferred by the scoring cap are in neither list → untouched.
    st = state.record_outcomes(state.State(failures={"waiting": 1}), [], [])
    assert st.failures == {"waiting": 1} and st.seen == set()
