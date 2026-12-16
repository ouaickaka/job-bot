# Architecture

The project is organised by volatility: each area most likely to change sits behind one component, so a change stays
inside one place. Calls go downward only.

```
Clients         clients/cli.py  ·  clients/mcp_server.py (tools, prompts, resources)
                clients/mcp_runs.py (run registry, single flight)  ·  clients/mcp_extensions.py (tasks, skills wire shapes)
                clients/steps.py (shared sequencing)  ·  clients/skills/*/SKILL.md (content served over MCP)
   │  call managers only (the MCP SDK is imported by clients/ and nothing else)
Managers        managers/search_manager.py  ·  tracking_manager.py  ·  query_manager.py  ·  ops_manager.py  ·  apply_manager.py
   │  call engines and resource access; never each other
Engines         engines/filtering · screening · matching · selection · reply · search · disclosure · answer_prompt · application
   │  pure: no I/O
ResourceAccess  resource_access/postings_access (+ postings/*) · advert · apply_links · decision · mailbox · attachment
                · document · report · problem · raw_store (bronze) · identity + job_store (silver, gold) · application (route registry, per-job files; browser routes in applications/)
   │
Utilities       utilities/config · http (incl. the network policy) · logging    (usable by every layer)
Contracts       contracts.py                              (plain dataclasses between layers)
Resources       APIs, job boards, OpenRouter, iCloud IMAP, sqlite file, filesystem
```

`tests/test_architecture_and_cli.py` reads the import graph and fails when a layer calls upward or sideways, when a
module outside `clients/` imports the MCP SDK, and when SQLite or IMAP are used outside their one module. It also checks that only
the two storage modules (`job_store.py`, `raw_store.py`) import sqlite3, that identity rules stay inside the warehouse, and that
managers may read bronze but never write it, and that only `resource_access/applications/` may import playwright.

## Volatility map

| What changes, and why | Encapsulated by | Change touches |
|---|---|---|
| Job sources and their APIs (Adzuna, Reed, Jooble, Greenhouse/Lever/Ashby, HN "Who is hiring?", YC jobs) | `resource_access/postings/*.py`, `postings_access.fetch_postings` | one adapter file and `config.toml` (its `parse_recorded` must replay what its `fetch` records) |
| Which apply URLs the apply step can route (ATS hosts); reading UK places and closed remote offers from free text | `resource_access/ats_links.py`, `resource_access/location_text.py` | those files |
| LinkedIn public search markup, rate limits | `postings/linkedin_public.py`, `advert_access._linkedin` | those two files |
| Full advert fetching per site | `resource_access/advert_access.py` | one file |
| Aggregator links (Adzuna, Jooble) to the employer's apply address: which links, redirect rules, bot-check detection, pacing | `resource_access/apply_links.py`, stored in `job_sources.apply_url` | that file and `config`-free constants in it |
| AI provider, model, data-handling policy (decisions and the apply writer) | `resource_access/decision_access.py` | one file |
| Screening questions, score formula, status thresholds | `engines/screening_engine.py` | one file |
| Filtering rules and scoring weights | `engines/filtering_engine.py` | one file |
| ATS vocabulary, synonyms, known gaps, headline families | `engines/matching_engine.py` | one file |
| Truthful-tailoring rules and the two-page policy | `engines/matching_engine.py` (`tailor`, `page_fit_variants`) | one file |
| Free-text application answer prompt (sections, rules, length limit, examples) | `engines/answer_prompt.py` | one file |
| Apply: answer bank rules, years by topic, equal-opportunity handling, Jev and writer thresholds (0.9), the submit gate | `engines/application_engine.py` | one file |
| Apply: caps and submit pause (`daily_total`, `linkedin_daily`, `delay_seconds`) | `config.toml [apply]`, read by `selection_engine` and `apply_manager` | those |
| Apply: contact details and the truthful answers | `config.toml [profile]`, `[answers]` | that file |
| CV rendering and page count | `resource_access/document_access.py` | one file |
| Bandit strategy: pools, arms, caps, prior | `engines/selection_engine.py` | one file |
| Which mail is job mail; reply classification; outcome mapping | `engines/reply_engine.py` | one file |
| Mailbox provider and protocol | `resource_access/mailbox_access.py` | one file |
| Mail attachment formats and limits | `resource_access/attachment_access.py`, `reply_engine.attachment_kind` / `accept_attachment` | those two |
| Silver and gold storage: schema, queries, status rules | `resource_access/job_store.py` (warehouse.db) | one file |
| Job identity across sources: dedup key, fuzzy title match, canonical id, primary posting | `resource_access/identity.py` (used only by job_store) | one file |
| Raw layer: payload files, content addressing, manifest, cache keys, pruning | `resource_access/raw_store.py` (bronze/) | one file |
| Replaying a recorded response (rebuild) | each `postings/*.py` `parse_recorded`, `advert_access.parse_recorded` | the source's module |
| Network policy: offline runs, refresh of decisions | `utilities/http.py` (`Policy`, `require_network`) | one file |
| Retention: which raw mail is linked to an application | `engines/reply_engine.linked_to_application`, `ops_manager.prune_bronze` | those two |
| Legacy migration (pre-medallion jobs.db) | `ops_manager.migrate_legacy`, `job_store.read_legacy` | those two |
| Rebuild order and offline steps | `clients/steps.py` (`rebuild_steps`) | one file |
| Report formats (markdown) | `resource_access/report_access.py` | one file |
| Search filters, ordering, paging, input rules | `engines/search_engine.py` | one file |
| What may leave the server (redaction, untrusted text, bounds) | `engines/disclosure_engine.py` | one file |
| Spend estimate before a search (unscreened jobs x planning cost) | `managers/search_manager.estimate_search_spend` | one function |
| Problem log format, redaction and caps | `engines/disclosure_engine.problem_entry` | one function |
| Problem log location and file handling | `resource_access/problem_access.py` (`data/problems.jsonl`) | one file |
| Order of pipeline steps; progress and cancel between steps | `clients/steps.py` | one file |
| MCP tool names, schemas, descriptions, prompts, resources | `clients/mcp_server.py` | one file |
| Which runs spend and need confirmation; the confirmation question | `clients/mcp_server.py` (`_confirm_run`, `_confirm_record`) | one file |
| Task protocol shapes (CreateTaskResult, tasks/get, tasks/update, tasks/cancel) | `clients/mcp_extensions.py` (`TasksExtension`) | one file |
| Skills protocol shapes (skills/list, skills/get, skill:// resources, manifests) | `clients/mcp_extensions.py` (`SkillsExtension`, `load_skills`) | one file |
| Run state: single flight, progress, cancel, one-hour TTL | `clients/mcp_runs.py` | one file |
| Skill wording (what each skill does and when to use it) | `clients/skills/<name>/SKILL.md` | that file |
| Prompt conventions for every model-facing text | `docs/prompting.md` | one page |
| Command-line interface | `clients/cli.py` | one file |
| Personal values, paths, secret locations | `utilities/config.py`, `config.toml` | those two |
| Apply routes (an employer's form, a job board's form) | `resource_access/application_access.py` (protocol, registry, per-job files) and one adapter per route in `resource_access/applications/` | the adapter module and its entry in `applications/__init__.py` `adapters()`; no manager change |
| Apply sequence: route, open, read, answer, fill, screenshot, gated submit, records | `managers/apply_manager.py` | one file |

### Apply routes: where each one is likely to break

Each route is one module in `resource_access/applications/`. None of them has been run against the live site: the fixtures
under `tests/fixtures/forms/` copy each route's markup from memory, and the tests prove the adapter logic against those pages
only. The first real run is `jobbot apply --check-routes` on a shortlisted job of each route. The ratings below are the
expected risk, not measurements.

| Route | Detected by | Markup drift | Anti-bot | Login | Flow and what is left to a person |
|---|---|---|---|---|---|
| Ashby | `jobs.ashbyhq.com` | medium: a React form with generated field ids | low | none | opens `<job>/application`; submit: Submit Application |
| Greenhouse | `boards.greenhouse.io`, `job-boards.greenhouse.io` (and EU), `grnh.se`, any `?gh_jid=` embed | low: long-standing public markup; `#grnhse_iframe` for embeds | low | none | the form on the advert page, or inside the embed frame; a react-select drop-down reads as a blank question, so the run needs review |
| Lever | `jobs.lever.co` | low to medium | low | none | opens `<job>/apply`; custom questions read from the label beside the field |
| Workable | `apply.workable.com` | medium | medium: a challenge page is possible | none | opens `<job>/apply/` |
| SmartRecruiters | `jobs.smartrecruiters.com` | high: some advert pages show the form only after an Apply button | medium | none | presses Apply when no field is shown yet; the one-click form's own URL is not verified |
| Reed (off: not registered, adverts are manual) | `reed.co.uk/jobs/` | high | high: Reed's apply step is behind its site protection and a sign-in | `jobbot apply --login reed` once; the profile is `data/browser/reed/` | presses Apply now, then the CV choice, screening questions and the final Apply now (the submit). Sign-in is `/account/signin`; the session did not survive a restart, so the route is off |
| LinkedIn Easy Apply | `linkedin.com/jobs/view/<id>` and only `apply_type` `linkedin_easy_apply` | high: class names churn | very high: automation is detected; LinkedIn's terms restrict automated access | `jobbot apply --login linkedin` once; the profile is `data/browser/linkedin/` | walks the modal; questions on steps after the first need answers the run already has (see Deferred). Capped at 8 a day (`linkedin_daily`) |

Other sites (Workday, iCIMS, Taleo, a company's own careers page) have no adapter: their adverts are applied to by hand.
Every route runs headless with a desktop user agent and en-GB locale; a route that needs a sign-in keeps its own browser
profile. A failed route stops its own run and records why; it never submits in its place.

## Medallion layers (bronze → silver → gold)

Data moves through three layers, all inside ResourceAccess. Managers and engines see only contracts (`StoredJob`,
`Reply`, ...); they never import the raw store or the identity rules.

| Layer | Holds | Where | Rules |
|---|---|---|---|
| **Bronze** (raw) | every external payload exactly as received: posting responses per source and query, advert pages and JSON, Jev and Clairic requests with their answers, writer requests, job mail as RFC822, attachments, apply run records | `data/bronze/<kind>/<source>/<YYYY-MM-DD>/<sha256>.<ext>.gz` and the manifest `data/bronze/manifest.db` (table `bronze`) | append only; content addressed (identical payloads stored once); gzip with mtime 0; the only delete is `prune` |
| **Silver** (cleaned) | `jobs` (one row per canonical job), `job_sources` (one row per source posting, linked by `job_id`), `replies`, `reply_attachments` | `data/warehouse.db` | deduplicated and conformed; rebuildable from bronze; upserts only, never deleted by a rebuild |
| **Gold** (business-ready) | `screenings` (Jev), `matches` (ATS and the tailored CV path), `applications` (picks, applied dates, outcomes), `arm_stats` (the bandit table) | `data/warehouse.db` | keyed by the posting the decision was made for; recomputed by `rebuild` |

The reports under `data/*.md` are views of gold. `data/jobs.db` is the pre-medallion database: nothing writes it any
more, and `jobbot migrate-legacy` reads it once, read-only.

### Bronze: the rule for recording

- **Kinds:** `posting` (a search response, keyed by its query), `advert` (an advert page or JSON, keyed by the job's
  `ext_id`), `decision` and `extraction` (the Jev and Clairic request with its answer), `email` (a job mail, raw RFC822,
  keyed by its Message-ID), `attachment` (the bytes of a mail attachment), `writing` (the writer's request and its answer,
  so a dry run and the submit after it send the same words) and `application` (every apply run record, keyed by job, mode
  and time).
- **Recording happens before parsing.** Each adapter writes the response first (`raw_store.record`), then parses it.
  Mail is archived as soon as it is accepted as job mail, before any decision is made about it.
- **Secrets are never recorded.** A record keeps only the non-secret request identity (`request_meta.query`). API keys
  travel in headers or in URLs that are not stored.
- **Content addressing.** The file name is the sha256 of the payload, so identical bytes are one file. A manifest row is
  one (kind, payload, request): the same bytes answering two requests give two rows and one file.
- **Decision cache.** The key is the sha256 of the canonical request (`raw_store.key_of`). `decision_access` looks up the
  newest row with that key before any network call. A hit costs nothing and is reported as cost 0.
  `--refresh-decisions` skips the lookup and asks again; the new answer is recorded and becomes the newest.

### Silver: identity and deduplication

- **Dedup key:** normalised title | normalised company | location bucket (`identity.dedup_key`). Normalising removes
  bracketed text, remote, hybrid and UK wording, and legal suffixes (Ltd, Limited, Group). The bucket is `uk` for UK,
  remote and unknown locations, and `other:<place>` otherwise.
- **Fuzzy match:** a posting with the same normalised company and bucket joins a job when its normalised title has a
  difflib ratio of at least 0.9 with the job's title ("AI Enginer" joins "AI Engineer"; "Lead AI Engineer" does not).
- **Canonical `job_id`:** `sha1(dedup key)` of the first posting that created the job. It never changes, so every
  `(source, ext_id)` link stays valid across runs and rebuilds. Known limit: an agency board that names the agency as the
  employer does not merge with the employer's own copy.
- **Primary posting:** each job reads through one source row, chosen by `identity.choose_primary`: a posting with Jev or
  application results first, then a shortlisted one, then the higher filter score, then the earliest sighting. Every
  `(source, ext_id)` still addresses the job, and the MCP ids (`source:ext_id`) are unchanged.
- **Status:** applied beats the filter gate, the filter gate beats the Jev screening, and the screening beats
  `shortlist`. Filter status (silver) and Jev status (gold) are stored separately, so a rebuild can apply new rules.

### Gold

- `screenings` and `matches` are keyed by the posting they were made for; the job reads its primary posting's gold.
- `applications` keep their own posting key, so an application recorded on a duplicate source is never merged or lost.
- Picks are a seeded random draw, so they are not rebuilt. Applications and outcomes are facts and are never rebuilt.

### Flows

- **Live (`discover`, `screen`, `ats`, `replies`):** adapters and access record bronze, the engines decide, and the store
  writes silver and gold. `screen` asks Jev only for requests that are not already in bronze.
- **`jobbot rebuild --from bronze`:** runs offline. `ops_manager.replay_silver` replays recorded postings (in fetched
  order) and then recorded adverts, through the same parsers a live run uses. `tracking_manager.replay_replies` replays
  archived mail. `search_manager.screen(rescreen=True)` and `tailor(rescreen=True)` apply the current rules to every job
  that passed the filter gate, with decisions taken from the bronze cache. Outcomes and learning are then recomputed.
  A rebuild never deletes data it cannot reproduce: a gold row is replaced only when bronze yields an answer, and a job
  without one keeps its stored result (the run reports how many).
- **`jobbot rebuild --from silver`:** the same gold steps, starting from silver as it is.
- **`jobbot rebuild --refresh-decisions`:** as above, but Jev is called again for every decision. It is the only network
  call a rebuild can make, and it costs money.
- **`jobbot migrate-legacy`:** reads `data/jobs.db` read-only and writes silver (origin `legacy`) and gold: screenings,
  matches, applications with their outcomes, and replies with their attachment paths. Legacy rows have no bronze
  payloads. Idempotent: a second run changes nothing. The store refuses to open an un-migrated `jobs.db` and says so.
- **`jobbot prune [--days N]`:** deletes bronze payloads fetched before the cutoff (default `bronze_retention_days = 90`
  in `config.toml`). It keeps every email and attachment linked to an application: a reply whose sender, subject or
  company names an applied company on or after the applied date (`reply_engine.linked_to_application`). It never touches
  silver or gold. A pruned decision can no longer be replayed, so a later rebuild keeps the stored result for that job.

### Network policy

`utilities/http.Policy` holds the run's rules: `offline` (refuse every outbound call except the keys in `allow`),
`allow`, and `refresh_decisions` (bypass the cache). Each outbound call names its source key, and `require_network(key)`
raises `OfflineError` when the policy forbids it. A rebuild is offline, so an unrecorded decision is reported as "not in
bronze". `--refresh-decisions` allows only `openrouter`.

## Use cases and call chains

**Apply (`jobbot apply`, `jobs_apply`):** `cli._apply` or `mcp_server.jobs_apply` → `apply_manager.dry_run` or `submit` →
for each job: `application_access.select_route` (none means `manual`), the route's `open`, `read_questions`,
`application_engine.resolve`, then `decision_access.decide` (Jev choices) and `decision_access.write` plus a fact-check
(writer answers), `fill`, `screenshot`; in submit mode the gate (`application_engine.refusal`), `submit`, then
`job_store.record_submission`. Each run is recorded by `application_access.write_run` (`run.json` and bronze).
`check_routes` runs one dry run per route. `view_of` gives a client the redacted, bounded version of a run.

**Daily (`jobbot daily`):** `cli._daily` → `steps.daily_steps` → then for each step a manager use case:

- `search_manager.discover` → `postings_access.fetch_postings` (async, bounded per host; each response recorded in
  bronze) → `filtering_engine.assess` → `job_store.insert_job` (silver: join an existing job or create one) →
  `report_access.write_shortlist`
- `search_manager.screen` → `advert_access.fetch_adverts` (recorded) → `decision_access.decide_many` (cache first) →
  `screening_engine.combine` → `job_store.save_screening` → `report_access.write_screened`
- `search_manager.resolve_links` → `job_store.links_to_resolve` (screened, shortlisted jobs whose primary posting is Adzuna or
  Jooble) → `apply_links.resolve` (follows the aggregator's apply link and its redirects, paced per aggregator, recorded in
  bronze as kind `apply_link`) → `job_store.set_apply_resolution` (`job_sources.apply_url`, `apply_status`, `apply_checked`).
  `application_access.select_route` and the routes read `StoredJob.route_url` (the resolved address, else `url`). A bot check
  (AWS WAF, Cloudflare, CAPTCHA) ends the attempt as `blocked`; it is never worked around and is tried again after 7 days.
  `resolved` and `gone` are final. `rebuild` replays the recorded attempts.
- `search_manager.tailor` → `matching_engine` (extract, analyse, fact-check batch, tailor, page fit) →
  `document_access.render_pdf` → `job_store.save_match` → `report_access.write_ats`
- `search_manager.pick` → `selection_engine.eligible` and `draw` → `job_store.insert_picks` → `report_access.write_today`
- `tracking_manager.ingest_replies` → `mailbox_access.fetch_recent` (read-only; job mail archived) → `reply_engine` →
  `attachment_access.archive` / `save` → `decision_access.decide` / `extract` → `job_store.save_reply`
- `tracking_manager.refresh_outcomes` → `reply_engine.resolve_outcome` → `job_store.set_outcome`
- `tracking_manager.write_learning` → `selection_engine.learning_rows` → `job_store.replace_arm_stats` →
  `report_access.write_learning`

**Rebuild (`jobbot rebuild`):** `cli._rebuild` sets the offline policy → `steps.rebuild_steps(layer)`:
`ops_manager.replay_silver` → `tracking_manager.replay_replies` → `search_manager.screen(rescreen=True)` →
`search_manager.tailor(rescreen=True)` → `tracking_manager.refresh_outcomes` → `tracking_manager.write_learning`.
The `silver` layer omits the two replay steps.

**Maintenance:** `jobbot migrate-legacy` → `ops_manager.migrate_legacy`; `jobbot prune` → `ops_manager.prune_bronze`.
Each is a single manager use case; neither calls another manager.

**MCP (`jobbot mcp`):** read tools call one query or tracking function each. `jobs_run` runs the shared steps on a
background thread (`mcp_runs`), so a task-capable client gets a handle at once.

| MCP tool | Manager call | Engines used | Writes | Asks the user first |
|---|---|---|---|---|
| `jobs_search` | `query_manager.search` | `search_engine`, `selection_engine` | no | no |
| `jobs_get` | `query_manager.get` | `disclosure_engine`, `screening_engine`, `selection_engine` | no | no |
| `jobs_today` | `query_manager.today` | `search_engine`, `reply_engine` (via store) | no | no |
| `jobs_applications` | `query_manager.applications` | `search_engine` | no | no |
| `jobs_insights` | `query_manager.insight` | `filtering_engine`, `matching_engine`, `selection_engine` | no | no |
| `jobs_tailor_cv` | `search_manager.tailor_job` → `query_manager.tailored_summary` | `matching_engine`, `screening_engine` | `data/cvs`, the match columns | no |
| `jobs_run` (search) | `steps.search_steps` (`discover`, `screen`, `tailor`, `pick`) | as the daily steps | `data/`, `last_run.json` | yes: spend estimate |
| `jobs_run` (tracking) | `steps.tracking_steps` | `reply_engine` | `data/`, `replies` | yes: inbox read and spend |
| `jobs_run` (pick) | `steps.pick_steps` | `selection_engine` | `picks`, `data/` | no (no spend) |
| `jobs_record` (applied) | `tracking_manager.mark_applied` | `selection_engine` | applications table | no |
| `jobs_record` (outcome) | `tracking_manager.set_outcome` | `selection_engine` | applications table | yes |
| `jobs_apply` (dry run) | `apply_manager.dry_run` (then `view_of`) | `application_engine`, `decision_access` (Jev, writer) | `data/applications`, bronze | no |
| `jobs_apply` (submit) | `apply_manager.submit` after `check_submit_allowed` | `application_engine` (gate) | `data/applications`, the applications table | yes: approval per application (or `confirm=true`) |
| `jobs_report_problem` | `ops_manager.record_problem` | `disclosure_engine` | `data/problems.jsonl` | no |

Resources: `jobbot://reports/{name}`, `jobbot://cv/base`, `jobbot://cv/tailored/{job_id}`, and `skill://<name>/SKILL.md`
(plus any supporting file a skill folder holds).

Prompts: `daily_review` and `interview_prep` are built on the server from the same managers the tools use, as XML-tagged
text. Their rules are in [prompting.md](prompting.md).

### How the MCP extensions fit (SDK mcp 2.3.0)

The SDK has no Tasks or Skills extension in 2.3.0, and PyPI has no newer `mcp` release, so there is no upgrade to take.
Both are bound through the SDK's `Extension` API (`MethodBinding` for the methods, `ResourceBinding` for the files, and
`intercept_tool_call` to turn a started run into a `CreateTaskResult`):

- **Tasks** (`io.modelcontextprotocol/tasks`, protocol 2026-07-28). A client that declares the extension on a request gets
  a `resultType: "task"` handle from `jobs_run` search or tracking. A second search while one runs gets the running task.
  Progress is the task's `statusMessage` (the tasks spec sends no progress notifications). `tasks/cancel` stops the run
  after its current step. Clients without the extension get the result synchronously, with `notifications/progress`.
- **Skills** (`io.modelcontextprotocol/skills`, protocol 2026-07-28). `skills/list` and `skills/get` return manifests with a
  SHA-256 digest and a byte size per file. Older clients see the same files as `skill://` resources.
- **Elicitation** uses the SDK's own `Resolve(...)` mechanism. On 2026-07-28 the server returns an `input_required` result
  and the client retries; on older protocols the question is asked mid-call. A client without elicitation support is sent
  an error that says to pass `confirm=true` after the user agrees.

## Data flow and state

| Layer | Storage | Notes |
|---|---|---|
| Bronze | `data/bronze/` (gzip payloads) and `data/bronze/manifest.db` | append only; the only delete is `prune` |
| Silver | `warehouse.db`: `jobs`, `job_sources`, `replies`, `reply_attachments` | one canonical job per cross-source group; `job_sources` keeps every (source, ext_id) |
| Gold | `warehouse.db`: `screenings`, `matches`, `applications`, `arm_stats` | reports under `data/*.md` are views of these |
| Legacy | `data/jobs.db` | read once by `migrate-legacy`; never written |
| Run state | memory (`mcp_runs`) | one hour per task; a restart clears it; one run at a time |
| Problem log | `data/problems.jsonl` | append-only, redacted and capped; the engine shapes each entry and `problem_access` appends it |

The warehouse schema is created idempotently on connect (`CREATE ... IF NOT EXISTS`). The code drops nothing.

## Deferred (not implemented)

- **File uploads** for a job spec or offer PDF. A documented contract exists in [mcp-usage.md](mcp-usage.md#file-uploads-disabled-contract);
  the tool is not registered until the host's upload extension ships and `attachment_access` can parse the file.
- **`jobs_run` task `rebuild`**: the shared steps exist (`steps.rebuild_steps`); wiring is one entry in the MCP task list,
  run under `http.use_policy(Policy(offline=True))` as `cli._rebuild` does.
- **LinkedIn questions on later Easy Apply steps**: the manager reads questions once, so the LinkedIn route can answer a later
  step only with an answer it already has. A required question without one stops the run before the submit step. Closing this
  needs a read-answer-fill loop in `apply_manager` (see the volatility table below).
- **Greenhouse pre-read from the public boards API** (`boards-api.greenhouse.io`, `?questions=true`): optional, not built. The
  route reads the form from the page itself.
- **Tasks across restarts**: runs live in memory. A durable store is a storage change and waits for the bronze layer.
