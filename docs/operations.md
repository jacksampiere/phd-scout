# Operations guide

Everything needed to set up, run, and manage phd_scout. For what the tool *is*, see the
[README](../README.md).

## 1. First-time setup

```shell
git clone https://github.com/jacksampiere/phd-scout.git
cd phd-scout
uv sync && source .venv/bin/activate   # install deps + activate venv
pre-commit install                     # ruff hooks (enforced locally + in CI)
cp profile.template.md profile.md      # then edit with your research interests
```

`profile.md` is gitignored — it holds your personal positioning and drives scoring (rubric,
axes, geography, known labs, search keywords). The §3 surfacing thresholds and the role filter
are mirrored in code (`scoring.decide_surface`, `scoring.OMIT_POSITION_TYPES`).

## 2. GitHub Actions secrets

The scheduled monitor ([`.github/workflows/daily.yml`](../.github/workflows/daily.yml)) reads
**five** secrets. Set them once with the `gh` CLI (authenticated, run from the repo):

```shell
gh secret set ANTHROPIC_API_KEY        # Claude API key
gh secret set GMAIL_ADDRESS            # sending Gmail account
gh secret set GMAIL_APP_PASSWORD       # 16-char Gmail app password (requires 2FA on the account)
gh secret set DIGEST_RECIPIENT         # where the digest goes; optional, defaults to GMAIL_ADDRESS
gh secret set PROFILE_MD < profile.md  # the full scoring rubric (see note below)
gh secret list                         # confirm all five are present
```

**Why `PROFILE_MD` is a secret:** `profile.md` is gitignored, so it does not exist in the CI
checkout. The workflow writes the secret to disk before the run. This keeps the rubric private
while still feeding it to the scorer.

**Keep it in sync:** every time you edit `profile.md` locally, re-upload it or CI keeps
scoring against the old rubric:
> ```shell
> gh secret set PROFILE_MD < profile.md
> ```

## 3. Running locally

Local runs read the same env vars from a `.envrc` file (gitignored), exported by
[direnv](https://direnv.net/) when you `cd` into the repo (`export` each line, then `direnv allow`):

```
ANTHROPIC_API_KEY=...
GMAIL_ADDRESS=...
GMAIL_APP_PASSWORD=...
DIGEST_RECIPIENT=...
```

Staged flags, cheapest → most complete:

| Command | What it does |
| --- | --- |
| `uv run python -m phd_scout --dry-run` | Fetch and print **new** listings per source, then a **source health table** (parsed / new / skipped / status / notes). No API calls, no email, no state write. |
| `uv run python -m phd_scout --score [--limit N] [--model ID]` | Fetch + score new listings against `profile.md`, print scores + justifications. No email, no state. `--limit` caps how many are scored (sampled across sources); `--model` overrides the scoring model. |
| `uv run python -m phd_scout --preview [--limit N]` | Full pipeline, but **print** the digest instead of sending. No email, no state write. |
| `uv run python -m phd_scout --send-test` | Send one synthetic digest to verify Gmail SMTP. No fetch, no scoring. |
| `uv run python -m phd_scout` | **Real run:** fetch → dedup → score new → email matches → update `seen.json`. |

Every flag above also takes `--source NAME` (repeatable, case-insensitive) to run just some
boards, e.g. `--dry-run --source euraxess --source "eth zurich"`. Boards: Nature Careers,
EURAXESS, jobs.ac.uk, ETH Zurich, ELLIS, Inria, AcademicTransfer, FindAPhD (blocked; only
checks whether it still is).

A local run uses a **local** `seen.json` at the repo root, completely independent from the CI
cache (see §6) — running locally never touches or syncs CI state. `--dry-run`, `--score` and
`--preview` read it but never write it. A stale or missing local `seen.json` makes every
listing look new, so the first local run is slow (hundreds of detail pages) and `--score`
should always be used with `--limit`.

**Comparing scoring models** (the default is Haiku; Sonnet is the quality swap): score the same
sample with each and compare which listings come out `SURFACE`:

```shell
uv run python -m phd_scout --score --limit 30 > haiku.txt
uv run python -m phd_scout --score --limit 30 --model claude-sonnet-5-5 > sonnet.txt
```

The sample is the same as long as nothing new was posted between the two runs. To switch,
change `SCORING_MODEL` in `phd_scout/scoring.py`.

## 4. The scheduled workflow

`daily.yml` runs daily at **15:00 UTC (~7 AM Pacific)** and can also be triggered on demand.

```shell
gh workflow run daily.yml     # manual trigger (also: Actions tab → Daily digest → Run workflow)
```

Steps: checkout → `uv sync` → restore dedup state from cache → write `profile.md` from the
secret → run the monitor → publish the state snapshot as an artifact.

## 5. Verifying a run

```shell
gh run watch                             # live step-by-step status (✓/∗), not log contents
gh run view <run-id> --web               # open in browser — the UI streams step logs live
gh run view <run-id> --log               # full logs (after the run finishes)
gh run view <run-id> --log | grep pipeline:   # the "N new / scored / surfaced" summary lines
```

- **Watch logs while a run is in progress:** use the **web UI** (`--web`) and expand the
  running step — the CLI `--log` only populates once a step completes.
- **First CI runs surface a lot.** With an empty cache (or newly added boards) every listing
  looks new; at most 150 are scored per run and the rest are deferred, so the backlog drains over
  the first few runs. After that, digests contain only genuinely new listings.

## 6. State management (dedup)

`seen.json` is **gitignored** and lives in the **GitHub Actions cache**, not in the repo — this
keeps the public repo a clean tool with no personal search data. It holds
`{"seen": [ids...], "failures": {id: attempts}}`:

- A listing becomes **seen** only after a final outcome: it was scored (matched or not), or a
  fetcher's prefilter skipped it (e.g. an Inria internship).
- A listing whose scoring **failed** (API error, refusal, malformed answer) is retried on the
  next runs; after 3 failures it is given up on and logged.
- Listings over the per-run scoring cap (150) are left untouched and scored on a later run.
- The file is written only on a clean pass (email sent or nothing to send), so a failed run
  never corrupts it.

The cache is opaque, so every run also publishes `seen.json` as a downloadable artifact:

```shell
gh run download <run-id> -n seen-json   # fetch the state snapshot for a run
```

- **Viewing:** download the artifact (above), or Actions tab → a run → Artifacts.
- **Self-healing:** if the cache is ever evicted (unused >7 days, or repo cache >10 GB — neither
  expected for a daily job on a tiny file), the next run starts fresh: one duplicate digest,
  then normal.
- **Editing CI state by hand is not supported** — there's no clean way to push a local
  `seen.json` back into the cache. You rarely need to; rely on self-heal.

## 7. Updating the search

Edit `profile.md` (rubric, axes, §7 geography, §8 known labs). The §3 thresholds and role
filtering are mirrored in code (`scoring.decide_surface`, `scoring.OMIT_POSITION_TYPES`) — change
both if you retune them. The search **keywords** for keyword-driven boards
(jobs.ac.uk, AcademicTransfer) live in its optional `## Search config` section as a JSON
block — see `profile.template.md`. That section is stripped before the profile is sent to the
model; without it the code falls back to generic defaults. Then **re-upload the secret** so CI
picks it up:

```shell
gh secret set PROFILE_MD < profile.md
```

## 8. Troubleshooting

- **A run failed (red).** GitHub emails you a terse notice; the full error/traceback is in the
  logs for 90 days: `gh run view <run-id> --log-failed`.
- **The pipeline fails safe.** Fatal errors — bad/expired `ANTHROPIC_API_KEY`, exhausted API
  credit, Gmail SMTP auth — abort *before* `seen.json` is written, so the next run retries the
  same listings. Fix the underlying secret and re-trigger.
- **Per-listing errors don't fail the run.** A malformed listing or transient fetch error is
  logged and skipped, so a failed run is never caused by one bad listing.
- **CI scoring seems out of date.** You edited `profile.md` but didn't re-upload `PROFILE_MD`
  (§2).
- **"⚠ source problems" in the subject / a "Source health" section.** A board errored or
  returned nothing, or most scoring calls failed. This email is sent even when there are no
  matches, so a broken run never looks like a quiet day. One bad day is usually a transient
  network problem — nothing is lost, since unscored listings are retried. If the same board
  stays broken for several runs, its page layout probably changed: reproduce locally with
  `uv run python -m phd_scout --dry-run --source NAME` and fix that fetcher. Notes (one
  keyword's request failed, a page cap hit) only appear when an email goes out anyway.
- **Blocked boards.** FindAPhD and Academic Positions are Cloudflare-blocked and never crawled;
  every digest links them for a manual check. AcademicTransfer is only partially covered (its
  pages show 10 results per query; full access needs their API).