# Architecture

The project is organised by volatility: each area most likely to change sits behind one component, so a change stays
inside one place. Calls go downward only.

```
Clients         clients/cli.py  ·  clients/mcp_server.py  ·  clients/steps.py (shared sequencing)
   │  call managers only
Managers        managers/search_manager.py  ·  tracking_manager.py  ·  query_manager.py  ·  ops_manager.py
   │  call engines and resource access; never each other
Engines         engines/filtering · screening · matching · selection · reply · search · disclosure
   │  pure: no I/O
ResourceAccess  resource_access/postings_access (+ postings/*) · advert · decision · mailbox · attachment
                · document · report · job_store · application (placeholder)
   │
Utilities       utilities/config · http · logging        (usable by every layer)
Contracts       contracts.py                              (plain dataclasses between layers)
Resources       APIs, job boards, OpenRouter, iCloud IMAP, sqlite file, filesystem
```

`tests/test_architecture_and_cli.py` reads the import graph and fails when a layer calls upward or sideways.

## Volatility map

| What changes, and why | Encapsulated by | Change touches |
|---|---|---|
| Job sources and their APIs (Adzuna, Reed, Jooble, Greenhouse/Lever/Ashby) | `resource_access/postings/*.py`, `postings_access.fetch_postings` | one adapter file and `config.toml` |
| LinkedIn public search markup, rate limits | `postings/linkedin_public.py`, `advert_access._linkedin` | those two files |
| Full advert fetching per site | `resource_access/advert_access.py` | one file |
| AI provider, model, data-handling policy | `resource_access/decision_access.py` | one file |
| Screening questions, score formula, status thresholds | `engines/screening_engine.py` | one file |
| Filtering rules and scoring weights | `engines/filtering_engine.py` | one file |
| ATS vocabulary, synonyms, known gaps, headline families | `engines/matching_engine.py` | one file |
| Truthful-tailoring rules and the two-page policy | `engines/matching_engine.py` (`tailor`, `page_fit_variants`) | one file |
| CV rendering and page count | `resource_access/document_access.py` | one file |
| Bandit strategy: pools, arms, caps, prior | `engines/selection_engine.py` | one file |
| Which mail is job mail; reply classification; outcome mapping | `engines/reply_engine.py` | one file |
| Mailbox provider and protocol | `resource_access/mailbox_access.py` | one file |
| Mail attachment formats and limits | `resource_access/attachment_access.py`, `reply_engine.attachment_kind` / `accept_attachment` | those two |
| Storage: schema, migrations, queries | `resource_access/job_store.py` (the only module importing sqlite3) | one file |
| Report formats (markdown) | `resource_access/report_access.py` | one file |
| Search filters, ordering, paging, input rules | `engines/search_engine.py` | one file |
| What may leave the server (redaction, untrusted text, bounds) | `engines/disclosure_engine.py` | one file |
| Order of pipeline steps | `clients/steps.py` | one file |
| AI-host interface: tool names, schemas, prompts, resources | `clients/mcp_server.py` | one file |
| Command-line interface | `clients/cli.py` | one file |
| Personal values, paths, secret locations | `utilities/config.py`, `config.toml` | those two |
| Apply channels (future) | `resource_access/application_access.py` (contract only, not implemented) | new adapter, no manager change |

## Use cases and call chains

**Daily (`jobbot daily`, also run by the MCP tool `jobs_run`):** `cli._daily` → `steps.daily_steps` → then for each step
a manager use case:

- `search_manager.discover` → `postings_access.fetch_postings` (async, bounded per host) → `filtering_engine.assess` →
  `job_store` → `report_access.write_shortlist`
- `search_manager.screen` → `advert_access.fetch_adverts` → `decision_access.decide_many` →
  `screening_engine.combine` → `job_store.save_screening` → `report_access.write_screened`
- `search_manager.tailor` → `matching_engine` (extract, analyse, fact-check batch, tailor, page fit) →
  `document_access.render_pdf` → `job_store.save_match` → `report_access.write_ats`
- `search_manager.pick` → `selection_engine.eligible` and `draw` → `job_store.insert_picks` → `report_access.write_today`
- `tracking_manager.ingest_replies` → `mailbox_access.fetch_recent` (read-only, attachments only for job mail) →
  `reply_engine` → `attachment_access` → `decision_access.decide` / `extract` → `job_store.save_reply`
- `tracking_manager.refresh_outcomes` → `reply_engine.resolve_outcome` → `job_store.set_outcome`
- `tracking_manager.write_learning` → `selection_engine.learning_rows` → `report_access.write_learning`

**MCP (`jobbot mcp`):** each `jobs_*` tool calls one manager function; `jobs_run` calls the same shared steps as `daily`.

| MCP tool | Manager call | Engines used | Writes |
|---|---|---|---|
| `jobs_search` | `query_manager.search` | `search_engine`, `selection_engine` | no |
| `jobs_get` | `query_manager.get` | `disclosure_engine`, `screening_engine`, `selection_engine` | no |
| `jobs_today` | `query_manager.today` | `search_engine`, `reply_engine` (via store) | no |
| `jobs_applications` | `query_manager.applications` | `search_engine` | no |
| `jobs_insights` | `query_manager.insight` | `filtering_engine`, `matching_engine`, `selection_engine` | no |
| `jobs_tailor_cv` | `search_manager.tailor_job` → `query_manager.tailored_summary` | `matching_engine`, `screening_engine` | `data/cvs`, the match columns |
| `jobs_run` | `steps.run_steps` over the manager use cases above | as above | `data/`, `last_run.json` |
| `jobs_record` | `tracking_manager.mark_applied` / `set_outcome` | `selection_engine` | applications table |

Resources: `jobbot://reports/{name}` (`query_manager.report_markdown`), `jobbot://cv/base`, `jobbot://cv/tailored/{job_id}`.

## Data flow and state

| Layer | Storage | Notes |
|---|---|---|
| Raw (bronze) | not built | planned for phase 2 on a separate branch (content-addressed payload store, rebuild, migrate-legacy) |
| Silver | `jobs`, `replies` tables | one row per (source, ext_id); job identity is not yet deduplicated across sources |
| Gold | shortlist, ATS match columns, `applications` | reports under `data/*.md` are views of these |

`jobs.db` schema changes are additive and idempotent (`job_store.migrate`). Nothing is dropped.

## Deferred (follow-up branch, not implemented)

- **MCP skills** (`jobs-daily-review`, `jobs-triage-replies`, `jobs-interview-prep`, `jobs-truthful-tailoring`): the pinned
  SDK (mcp 2.3.0) has no skills support, so the fallback is `skill://` resources with SKILL.md files.
- **Tasks** for `jobs_run` (a handle, progress, polling) and a **single-flight** lock across tasks: a lock already guards
  concurrent runs in-process.
- **Elicitation** before spending money or bulk changes, with `confirm=true` as the fallback for clients that lack it.
- **File uploads** for a job spec or offer PDF to `attachment_access` (stub only, once the SDK supports uploads).
- **`jobs_run` task `rebuild`**: needs the bronze layer; not offered until it exists.
- **Apply step**: `application_access.py` holds the contract; `submit` must ask for confirmation before any submission.
