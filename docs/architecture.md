# Architecture

The project is organised by volatility: each area most likely to change sits behind one component, so a change stays
inside one place. Calls go downward only.

```
Clients         clients/cli.py  ·  clients/mcp_server.py (tools, prompts, resources)
                clients/mcp_runs.py (run registry, single flight)  ·  clients/mcp_extensions.py (tasks, skills wire shapes)
                clients/steps.py (shared sequencing)  ·  clients/skills/*/SKILL.md (content served over MCP)
   │  call managers only (the MCP SDK is imported by clients/ and nothing else)
Managers        managers/search_manager.py  ·  tracking_manager.py  ·  query_manager.py  ·  ops_manager.py
   │  call engines and resource access; never each other
Engines         engines/filtering · screening · matching · selection · reply · search · disclosure · answer_prompt
   │  pure: no I/O
ResourceAccess  resource_access/postings_access (+ postings/*) · advert · decision · mailbox · attachment
                · document · report · job_store · application (placeholder)
   │
Utilities       utilities/config · http · logging        (usable by every layer)
Contracts       contracts.py                              (plain dataclasses between layers)
Resources       APIs, job boards, OpenRouter, iCloud IMAP, sqlite file, filesystem
```

`tests/test_architecture_and_cli.py` reads the import graph and fails when a layer calls upward or sideways, when a
module outside `clients/` imports the MCP SDK, and when SQLite or IMAP are used outside their one module.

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
| Free-text application answer prompt (sections, rules, length limit, examples) | `engines/answer_prompt.py` | one file |
| CV rendering and page count | `resource_access/document_access.py` | one file |
| Bandit strategy: pools, arms, caps, prior | `engines/selection_engine.py` | one file |
| Which mail is job mail; reply classification; outcome mapping | `engines/reply_engine.py` | one file |
| Mailbox provider and protocol | `resource_access/mailbox_access.py` | one file |
| Mail attachment formats and limits | `resource_access/attachment_access.py`, `reply_engine.attachment_kind` / `accept_attachment` | those two |
| Storage: schema, migrations, queries | `resource_access/job_store.py` (the only module importing sqlite3) | one file |
| Report formats (markdown) | `resource_access/report_access.py` | one file |
| Search filters, ordering, paging, input rules | `engines/search_engine.py` | one file |
| What may leave the server (redaction, untrusted text, bounds) | `engines/disclosure_engine.py` | one file |
| Spend estimate before a search (unscreened jobs x planning cost) | `managers/search_manager.estimate_search_spend` | one function |
| Problem log format and location | `managers/ops_manager.record_problem` | one function |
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
| Apply channels (future) | `resource_access/application_access.py` (contract only, not implemented) | new adapter, no manager change |

## Use cases and call chains

**Daily (`jobbot daily`):** `cli._daily` → `steps.daily_steps` → then for each step a manager use case:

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
| Raw (bronze) | not built | planned for phase 2 on a separate branch (content-addressed payload store, rebuild, migrate-legacy) |
| Silver | `jobs`, `replies` tables | one row per (source, ext_id); job identity is not yet deduplicated across sources |
| Gold | shortlist, ATS match columns, `applications` | reports under `data/*.md` are views of these |
| Run state | memory (`mcp_runs`) | one hour per task; a restart clears it; one run at a time |
| Problem log | `data/problems.jsonl` | append-only, redacted and capped; written by `ops_manager.record_problem` |

`jobs.db` schema changes are additive and idempotent (`job_store.migrate`). Nothing is dropped.

## Deferred (not implemented)

- **File uploads** for a job spec or offer PDF. A documented contract exists in [mcp-usage.md](mcp-usage.md#file-uploads-disabled-contract);
  the tool is not registered until the host's upload extension ships and `attachment_access` can parse the file.
- **`jobs_run` task `rebuild`**: needs the bronze layer; not offered until it exists.
- **Apply step**: `application_access.py` holds the contract; `submit` must ask for confirmation before any submission.
- **Tasks across restarts**: runs live in memory. A durable store is a storage change and waits for the bronze layer.
