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
├── __main__.py        # entrypoint + pipeline: python -m phd_scout [--dry-run|--score|--preview]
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

`daily.yml` runs `python -m phd_scout`, which fetches new listings, scores them against `profile.md`, and emails a digest of matches. Zero action required from the user beyond reading. Note the monitor already surfaces *labs*, not just positions: per profile §6b a postdoc/RA listing counts as an active-lab signal for cold outreach.

## Decisions (don't relitigate without reason)

- **Hosting / scheduling:** GitHub Actions cron (`daily.yml`). No server. Mirror the `setup-uv`
  pattern from `ci.yml` for consistency.
- **Email out:** Gmail SMTP via app password (requires 2FA), stored as a GitHub Actions secret.
- **Scoring model:** default `claude-haiku-5-5` at low effort, in one config constant
  (`scoring.SCORING_MODEL`). `claude-sonnet-5-5` is the one-line quality swap (~20x pricier) — compare with
  `--score --model` before switching.
- **State:** `seen.json` is NOT committed — it lives in the Actions cache (rotating key) and is
  uploaded as a run artifact. A listing becomes seen only after a final outcome (scored, or
  skipped by a fetcher prefilter); scoring failures are retried up to 3 times.
- **Search terms** are private: `profile.md` `## Search config` JSON (stripped before scoring).
  Public code carries only generic defaults.
- **Deps:** add via `uv add` — `requests`, `feedparser`, `anthropic` (runtime); `python-dotenv`
  already present. No `requirements.txt`.

## Hard rules

- **`profile.md` is gitignored.** Make sure it's added to `.gitignore` before the first commit. Commit a
  sanitized `profile.template.md` so the public repo is self-explanatory.
- **No secrets in code or commits** — API key, Gmail address, app password → GitHub secrets only.

## Source verification

Don't trust hardcoded feed URLs. For each candidate source (FindAPhD, EURAXESS, jobs.ac.uk,
Nature Careers, others), verify the current feed format live, confirm it parses, and adapt —
prefer official RSS/APIs over scraping. A dead/blocked source logs and is skipped; it never
crashes the run; `fetch_all` reports it in the digest's "Source health" section. Per-board
quirks (pagination, filters, blocks) are recorded in the `sources.py` module docstring —
update it when re-verifying.

## Scoring contract

`profile.md` defines the rubric. Implement scoring as: send `profile.md` (minus its
`## Search config` section) + listing
text to the model, get structured JSON `{domain_fit, robustness, robustness_forms, justification,
surface}`, parse robustly (strip fences; skip-not-crash on malformed output). Mirror the §3
threshold logic in `scoring.py` but keep it a one-place edit.

## Working style

- **Diagnostics before automation.** Stage it: feed parsing prints raw listings → scoring prints
  scores+justifications on real listings (eyeball calibration vs `profile.md`) → email → cron.
  Lock each contract before the next.
- **Targeted edits over rewrites.** Surgical changes; don't rewrite working modules.
- **Honest pushback over validation.** If a choice here is wrong, say so.
- **Fail safe.** Degrade gracefully + log; an empty-but-successful run is fine, a silent failure
  is not.

## Optional — agentic tooling

The manual feedback loop (user edits `profile.md` §3/§9) is the baseline and is fine alone. Only
if it earns its place: a "retune-profile" skill that turns free-text digest feedback into proposed
targeted edits to `profile.md`. Build it following the existing `task-observer` / `skill-commons`
pattern — don't invent a parallel system, and don't force it.
