# phd_scout

Automated scouting for PhD opportunities — built to surface positions and labs that align with a specific research direction via recurring email digests.

## Setup

```shell
uv sync && source .venv/bin/activate
```

## Common commands

| Task                      | Command                                |
| ------------------------- | -------------------------------------- |
| Run tests                 | `uv run pytest`                        |
| Lint                      | `uv run ruff check .`                  |
| Format                    | `uv run ruff format .`                 |
| Run the monitor (dry run) | `uv run python -m phd_scout --dry-run` |
| Run the monitor           | `uv run python -m phd_scout`           |

## Conventions

- Dependencies are managed with `uv`. Add dependencies via `uv add <package>`, dev dependencies via `uv add --dev <package>`.
- All code must pass `ruff` before merging. Pre-commit hooks enforce this locally.
- Tests live in `tests/` and mirror the source structure.
- Python 3.12 (`>=3.12, <3.13`), line length 88, ruff lint selects E/F/I.

## Project structure

```
phd_scout/
├── __init__.py
├── __main__.py        # entrypoint + pipeline: python -m phd_scout [--dry-run|--score|--preview|--send-test]
├── profile.py         # profile.md → scoring rubric + "## Search config" (keywords)
├── sources.py         # one fetcher per job board → normalized listings + health report
├── scoring.py         # Claude API scoring against profile.md
├── state.py           # seen.json: seen ids + failure retry counts
└── digest.py          # email formatting (+ source-health section) + Gmail SMTP send
tests/                 # mirror source: test_sources.py, test_state.py, test_main.py, ...
.github/workflows/
├── ci.yml             # ruff + pytest on push/PR
└── daily.yml          # scheduled monitor run
profile.md             # scoring rubric + private search keywords — GITIGNORED (personal)
profile.template.md    # sanitized committed example
seen.json              # dedup state — GITIGNORED; lives in the Actions cache (+ run artifact)
```

## What this is — the rolling monitor

`daily.yml` runs `python -m phd_scout`, which fetches new listings, scores them against `profile.md`, and emails a digest of matches. Zero action required from the user beyond reading. The monitor surfaces *labs*, not just positions: a postdoc/RA listing counts as an active-lab signal for cold outreach (profile §6b; enforced by `scoring.OMIT_POSITION_TYPES`).

## Decisions (don't relitigate without reason)

- **Hosting / scheduling:** GitHub Actions cron (`daily.yml`). No server. Mirror the `setup-uv`
  pattern from `ci.yml` for consistency.
- **Email out:** Gmail SMTP via app password (requires 2FA), stored as a GitHub Actions secret.
- **Scoring model:** default `claude-haiku-5-5` at low effort, in one config constant
  (`scoring.SCORING_MODEL`). `claude-sonnet-5-5` is the one-line quality swap — compare with
  `--score --model` before switching.
- **State:** `seen.json` is NOT committed — it lives in the Actions cache (rotating key) and is
  uploaded as a run artifact. A listing becomes seen only after a final outcome (scored, or
  skipped by a fetcher prefilter); scoring failures are retried up to 3 times.
- **Search terms** are private: `profile.md` `## Search config` JSON (stripped before scoring).
  Public code carries only generic defaults.
- **Deps:** add via `uv add` — `requests`, `feedparser`, `beautifulsoup4`, `anthropic`,
  `python-dotenv` (runtime). No `requirements.txt`.

## Hard rules

- **`profile.md` is gitignored — never commit it.** Keep `profile.template.md` as the sanitized
  public example, free of the owner's specific interests.
- **No secrets in code or commits** — API key, Gmail address, app password → GitHub secrets only.

## Source verification

Don't trust hardcoded feed URLs. For each candidate source (FindAPhD, EURAXESS, jobs.ac.uk,
Nature Careers, others), verify the current feed format live, confirm it parses, and adapt —
prefer official RSS/APIs over scraping. A dead/blocked source logs and is skipped; it never
crashes the run; `fetch_all` reports it in the digest's "Source health" section. Per-board
quirks (pagination, filters, blocks) are recorded in the `sources.py` module docstring —
update it when re-verifying.

## Scoring contract

`profile.md` defines the rubric. Scoring sends `profile.md` (minus its `## Search config`
section) + one listing to the model and gets JSON `{domain_fit, robustness, robustness_forms,
in_core_domain, location, geo_out_of_scope, known, position_type, justification}`; `surface` is
computed in code (`decide_surface` + `is_eligible_position`). Parse robustly (strip fences;
skip-not-crash on malformed output). The §3 thresholds are mirrored in `decide_surface` — keep
it a one-place edit.

## Working style

- **Diagnostics before automation.** Check changes with `--dry-run` / `--score` / `--preview`
  before a real run.
- **Targeted edits over rewrites.** Surgical changes; don't rewrite working modules.
- **Honest pushback over validation.** If a choice here is wrong, say so.
- **Fail safe.** Degrade gracefully + log; an empty-but-successful run is fine, a silent failure
  is not.

