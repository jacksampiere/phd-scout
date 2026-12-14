# profile.md — Research Interest Profile for PhD Scout

> This file is the scoring rubric. The monitor reads it on every run and scores each new
> listing against it. Edit this file to retune the search — it is the single lever.
>
> **This is `profile.template.md` — a sanitized example committed to the public repo.**
> Copy it to `profile.md` (gitignored) and fill in your own research interests before
> running the monitor.

---

## 1. Who I am

_Describe your core technical identity and domain expertise in 2–3 sentences. Be specific
about methods (e.g. graph neural networks, reinforcement learning) and data modalities
(e.g. text, molecular graphs, satellite imagery). This section calibrates the domain-fit
scoring axis._

_Example: "ML engineer working on reinforcement learning for robotic manipulation. Core
methods are model-based RL and sim-to-real transfer. Industry background in warehouse
automation."_

> Optional: add CV specifics (named papers, datasets, tools, institutions) to sharpen
> scoring precision. The profile works without it.

---

## 2. The organizing criterion

_Describe the overarching property you want PhD research to have — the thing that makes
a position worth your attention beyond topic match alone. This is the most important
section for scoring; it drives the robustness scoring axis._

_Example: "I want research whose results get used outside academia within a few years."_

**Forms of this property that count (list any that apply to your criterion):**

_List the specific forms you recognize. Each listing will be scored on how strongly it
exhibits any one or more of these. Be explicit so the scorer can label which form(s) a
match hits — you'll learn the landscape, not just confirm known fits._

- _Form 1: e.g. a close industry or clinical partner who deploys the results_
- _Form 2: e.g. open-source tooling with an existing user base_
- _Form 3: ..._

_If a posting satisfies your criterion in a way not listed, surface it and say how —
you want to learn novel forms, not only confirm the ones you've named._

---

## 3. How to score

Score each listing on two independent axes, 0–5 each.

**Component A — Domain fit (0–5):** _[describe what 5, 3–4, 1–2, and 0 mean for your
domain. Example below — replace with your own.]_

- 5: [exact methods + data modality match]
- 3–4: [adjacent, interesting]
- 1–2: [weak connection]
- 0: [unrelated]

**Component B — [Your organizing criterion] orientation (0–5):** how strongly the work
exhibits any form listed above.

- 5: explicitly built around one or more forms
- 3–4: clearly has the property even if not framed that way
- 1–2: weak or only implicit
- 0: none

**Surface a listing to the digest if any of:**

- _[Set your thresholds here, mirrored in `scoring.decide_surface`. Default: A ≥ 3, or
  B ≥ 4 and in your core domain. B otherwise only ranks and annotates.]_

Each surfaced listing should include: both scores, a one-to-two-sentence justification,
and which form(s) of your criterion it hits.

_Tighten thresholds here if volume becomes noisy; loosen if too few results._

---

## 4. Positive signals (surface these)

_List specific topics, methods, or research patterns that are strong positive signals
for the scorer. Be concrete._

- _e.g. [method] applied to [your data modality]_
- _e.g. [open problem] in [your domain]_
- _..._

## 5. Adjacent — surface but lower priority

_Topics or areas that are interesting to learn from even if not a direct fit._

- _..._

## 6. Weak fit — deprioritize or drop

_What to filter out. Be specific about the false-positive traps in your area._

- _e.g. [Domain] work with no ML component_
- _e.g. Pure ML theory with no application grounding_
- _..._

## 6b. Position types

_Which roles reach the digest. PhD positions are the target; postdoc and research-staff
listings are kept as signals of an active lab worth contacting; faculty and non-research
roles are dropped. The model labels each listing's role; the filter itself is
`scoring.OMIT_POSITION_TYPES`, so change it there._

---

## 7. Geography

_List countries or regions in scope, any soft boundaries, and any relevant citizenship /
funding-eligibility notes (e.g. citizenship or residency requirements for national
funding)._

**In scope:** _[list countries/regions]_

**Out of scope / soft boundary:** _[countries or regions to exclude]_

---

## 8. Already aware of (surface anyway, flag as known)

_List labs or groups you're already aware of. The monitor surfaces these if they
appear but tags them `[KNOWN]`._

- _PI name / group / institution_
- _..._

---

## 9. Scoring notes / changelog

> Use this section to log retuning decisions over time (manual feedback loop). Example:
>
> - YYYY-MM-DD: initial profile.
> - (add: "downweighted [topic] — too many false positives")

---

## Search config

> Read by the fetchers, not the scorer (this section is stripped before the profile
> is sent to the model). `keywords` are the search terms for keyword-driven boards
> (jobs.ac.uk uses all of them; AcademicTransfer the first 5). Other boards are
> fetched broadly and filtered by scoring. Keep it a valid JSON block.

```json
{"keywords": ["machine learning", "[your field]", "[a method you care about]"]}
```
