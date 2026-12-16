# job-bot

A personal job-search pipeline. It finds roles from several sources, screens each advert with the Jev decision model,
matches it to the CV without inventing experience, renders a tailored PDF, picks a few applications each day with
Thompson sampling, and reads job replies from the inbox read-only. An MCP server lets an AI assistant review and act
on the same data.

**Safety:** answers are truthful only; LinkedIn is capped; the mailbox is read-only; an application is sent only after the
user approves its answers (`jobbot apply --submit` or the `jobs_apply` tool), and nothing sends email.

## Setup

```sh
uv sync                      # Python 3.12+; installs the pinned dependencies from uv.lock
uv run jobbot --help
```

WeasyPrint needs Pango to render CVs. Without it everything works except `ats` and CV rendering.

- macOS: `brew install pango`, then `export DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib` (macOS needs it to find
  Homebrew libraries). The MCP configs below pass the same variable to the server.
- Debian/Ubuntu: `apt install libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-liberation`.

Secrets live outside the repo, in `~/.config/job-bot/`:

| File | Contents |
|---|---|
| `openrouter` | OpenRouter API key (Jev decisions and Clairic extraction) |
| `adzuna.json` | `{"app_id": "...", "app_key": "..."}` |
| `reed` | Reed API key |
| `jooble` | Jooble API key |
| `icloud` | iCloud app-specific password for the read-only inbox |
| `mcp_token` | optional: bearer token required by the HTTP MCP transport |

The base CV is read from `~/Documents/Finances/Kaka_Patel_CV_2026_2page.md`. Personal values are in `config.toml`
and `utilities/config.py`.

## Commands

| Command | What it does |
|---|---|
| `jobbot discover [--only adzuna,reed] [--rescore]` | fetch postings, filter, write the shortlist |
| `jobbot screen [--limit 400]` | fetch full adverts, Jev screening |
| `jobbot resolve [--limit 100]` | follow shortlisted Adzuna and Jooble links to the employer's apply address (also a step of `daily`) |
| `jobbot ats [--limit 1000]` | match to the CV, fact-check added terms, render PDFs |
| `jobbot pick [--date YYYY-MM-DD]` | choose today's applications |
| `jobbot replies [--days 14] [--dry]` | read job mail (read-only) and classify it |
| `jobbot daily` | discover, screen, ats, pick, then replies, outcomes, learning; prints per-step timings |
| `jobbot rebuild [--from bronze\|silver] [--refresh-decisions]` | recompute silver and gold offline from the raw store (no network) |
| `jobbot apply [--dry-run \| --submit] [--route R] [--job ID] [--check-routes] [--login ROUTE]` | fill application forms (a dry run by default, which submits nothing) or submit those that pass every gate; `--check-routes` runs one dry run per route |
| `jobbot migrate-legacy` | convert a pre-medallion `data/jobs.db` into the warehouse, once; idempotent; the old file is only read |
| `jobbot prune [--days N]` | delete raw payloads older than N days (default 90); keeps mail and attachments linked to applications |
| `jobbot mcp [--http --port 8765]` | MCP server: stdio by default, or Streamable HTTP on 127.0.0.1 |

Exit codes: 0 ok, 1 failure, 2 bad usage. `daily` keeps going past a failing step and exits 1 if any step failed.

`rebuild` is offline by policy: it reads what was recorded. `--refresh-decisions` is the only way it calls the AI provider,
and it costs money. See [docs/architecture.md](docs/architecture.md) for the layers and the flows.

## Application routes (browser forms)

The apply step fills an application form in a browser for these sites: Ashby, Greenhouse, Lever, Workable
and LinkedIn Easy Apply. Any other site stays manual, including Reed (its sign-in did not hold) and SmartRecruiters (it
blocks automated browsers): their routes are kept but turned off. LinkedIn needs a sign-in, which you do once (the only step that opens a window; apply runs are headless):

```sh
uv run jobbot apply --login linkedin     # opens a visible browser; sign in; it returns when the feed loads
uv run jobbot apply --check-routes       # one dry run per route on a shortlisted job of that route: PASS or FAIL
```

The sign-in lives in `data/browser/linkedin/` and `data/browser/linkedin.state.json`. Keep `data/` private. The route checks use
the warehouse: a route with no shortlisted job reports FAIL with that reason. They never submit.

## Data outputs (under `data/`, git-ignored)

`warehouse.db` (silver and gold: jobs, sources, screenings, matches, applications, replies), `bronze/` (every raw
payload, gzip, content addressed, with `bronze/manifest.db`), `shortlist.md`, `screened.md`, `ats.md`, `today.md`,
`learning.md`, `replies.md`, `cvs/` (tailored PDFs and their markdown), `attachments/` (job-related mail attachments),
`ats_slugs.json`, `last_run.json` (timings of the last run), `problems.jsonl` (problems reported through the MCP server, one JSON line each), `applications/<source>-<ext_id>/` (per job: `run.json` with every question, answer and its source; `evidence.json` after a submit; screenshots; `submitting.json` while a submit is in progress), `browser/<route>/` (the LinkedIn sign-in profile). While `data/STOP` exists, nothing is submitted. A pre-medallion `jobs.db` is read once by
`migrate-legacy`; the bot refuses to start on it until that has run.

## Costs

- Jev screening and fact-checks: about $0.00002 per job (the project's planning figure). A search of 400 screened jobs is
  therefore under a cent at that figure. The MCP confirmation shows the estimate for the current unscreened count.
- Jooble: the free key allows 100 requests a day; a run uses about 22.
- Jev decisions are cached in bronze by request, so an identical request (a rerun, or a rebuild) costs nothing.
- LinkedIn: at most 66 search calls and two in flight per run, with 1.5 s spacing; a 429 backs off 20 s. At most 8 LinkedIn
  picks a day (the daily plan holds 5 picks, so the cap does not bind).
- Apply: a dry run asks the model for the form's choices and a fact-check of each written answer (planning figure as for
  screening) and a chat completion per open question. Submissions are capped at 5 a day and 8 through LinkedIn
  (`config.toml [apply]`), with a random 30 to 120 s pause between two submissions.
- Adzuna, Reed and the company boards have no per-call cost on the keys used here.
- `hn` (Hacker News "Who is hiring?" through the public Algolia HN API) and `yc` (public ycombinator.com job pages) need no key.
  They send an honest User-Agent, make one request at a time (1 to 1.5 s apart) and use about 3 and 3 + up to 60 calls a run.
  An apply link on Greenhouse, Lever, Ashby, Workable or SmartRecruiters becomes the job's url, so the apply routes can use it.
  YC's own apply button needs a YC sign-in, which the bot never uses: those jobs are applied to by hand.

## Safety rules

- Experience text, numbers and dates are never changed. Only the headline and the skills order change, and only with
  terms the evidence supports (Jev fact-check at 0.9 or higher).
- Known gaps (for example Kubernetes, Azure) are reported and never claimed.
- The inbox is read with `readonly` select and `BODY.PEEK`: nothing is marked, moved or deleted. Attachments are read
  only for job mail, and only `.ics`, `.pdf` and `.docx` up to 5 MB.
- The MCP server removes email addresses and phone numbers from its output (the CV is returned as written), trims paths
  to `data/`, marks adverts and email subjects as untrusted text, and asks the user before a search, a tracking run or an
  outcome change.

## MCP

Tools: `jobs_search`, `jobs_get`, `jobs_today`, `jobs_applications`, `jobs_insights`, `jobs_tailor_cv`, `jobs_run`,
`jobs_record`, `jobs_apply`, `jobs_report_problem`. Resources: `jobbot://reports/{name}`, `jobbot://cv/base`,
`jobbot://cv/tailored/{job_id}`, and `skill://<name>/SKILL.md`. Prompts: `daily_review`, `interview_prep`. Skills:
`jobs-daily-review`, `jobs-triage-replies`, `jobs-interview-prep`, `jobs-truthful-tailoring`.

Workflows and the host-facing rules: [docs/mcp-usage.md](docs/mcp-usage.md). The conventions behind the prompts, skills
and tool descriptions: [docs/prompting.md](docs/prompting.md).

Protocol support. The pinned SDK is `mcp` 2.3.0, the newest release on PyPI. Its server accepts protocol versions
2025-06-18, 2025-11-25 and 2026-07-28. The SDK does not implement the Tasks or Skills extensions, so both are bound by
this project on the SDK's extension API (see [docs/architecture.md](docs/architecture.md)):

- **Tasks** (`io.modelcontextprotocol/tasks`, 2026-07-28 only): a long `jobs_run` returns a handle to a client that declares
  the extension; poll with `tasks/get`, stop with `tasks/cancel`. Other clients get the synchronous result with progress.
- **Skills** (`io.modelcontextprotocol/skills`, 2026-07-28 only): `skills/list` and `skills/get`. On older protocols the same
  SKILL.md files are plain resources at `skill://` URIs with `text/markdown`. A host that does not load skill resources
  will not see them as skills; the tools still work without them.
- **Elicitation**: the SDK's own mechanism. A client that cannot show a question gets `confirm=true` as the alternative.

Claude Desktop (`claude_desktop_config.json`). The `env` entry gives the server the Homebrew library path that WeasyPrint
needs on macOS; drop it on Linux.

```json
{
  "mcpServers": {
    "jobbot": {
      "command": "uv",
      "args": ["--directory", "/Users/kaka.patel/job-bot", "run", "jobbot", "mcp"],
      "env": {"DYLD_FALLBACK_LIBRARY_PATH": "/opt/homebrew/lib"}
    }
  }
}
```

Claude Code (the same variable, passed with `--env`):

```sh
claude mcp add --env DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib jobbot -- uv --directory /Users/kaka.patel/job-bot run jobbot mcp
```

HTTP (local clients only): `uv run jobbot mcp --http --port 8765` listens on 127.0.0.1 only. If
`~/.config/job-bot/mcp_token` exists, every request must carry `Authorization: Bearer <token>`.

### Browsing the server as files (mcpfs, development demo)

OpenAI's `mcpfs` mounts an MCP server's tools, resources and skills as a read-only directory. Use it only with servers
you trust, for demonstration and debugging: the mount shows adverts and email subjects, so the untrusted-text rules
still apply to anything you read through it. Tool names are lowercase snake_case, arguments are simple named values, and
`sources` takes a comma list or a JSON array, so the tools also work from a shell. Resource URIs are stable and return
`text/markdown`.

## Running every day (macOS)

`scripts/daily.sh` runs `jobbot daily` and then `jobbot apply --auto`, which applies unattended to the best shortlisted
jobs a working route can take (UK or remote UK) until the daily cap (`[apply] daily_total`). A form is sent only when
every required answer is filled; CAPTCHAs, questions without a truthful answer and sites that refuse the form are
skipped and left for you. The LaunchAgent `~/Library/LaunchAgents/uk.kakapatel.jobbot.daily.plist` runs it at 09:00
(or when the Mac next wakes); output goes to `data/launchd.log`.

```sh
launchctl kickstart gui/$(id -u)/uk.kakapatel.jobbot.daily              # run it now
launchctl bootout gui/$(id -u)/uk.kakapatel.jobbot.daily                # turn it off
touch data/STOP                                                          # stop all submitting until the file is removed
```

## Docker (Linux)

```sh
docker build -t job-bot .
docker run --rm \
  -v ~/.config/job-bot:/root/.config/job-bot:ro \
  -v "$PWD/data:/app/data" \
  job-bot daily
```

Mount the base CV at `/root/Documents/Finances/` as well if you want `ats` to run in the container. The image is
built with `uv sync --frozen --no-dev`. The Dockerfile has not been built in CI for this repository yet.

## Development

```sh
uv run ruff check . && uv run ruff format --check .
uv run pytest -q            # offline; the CV render test needs Pango and the base CV
```

On macOS with Homebrew, set `DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib` for the tests (WeasyPrint). The tests write only
under a temporary `data/` folder and never read `~/.config/job-bot`.

The evaluation of the MCP tool surface lives in `tests/eval_mcp.py` (collected by pytest). Tests drive the server
in-process: a 2025-11-25 client for the handshake paths and a 2026-07-28 client for tasks and skills.

## Not built yet

- MCP wiring of `rebuild` (the shared steps exist; see docs/architecture.md).
- File uploads: a documented, disabled contract only (see docs/mcp-usage.md). No tool accepts uploads yet.
- Tasks that survive a restart (runs live in memory for one hour).
- LinkedIn Easy Apply questions on steps after the first: the apply manager reads questions once, so a later-step question is
  answered only when the run already has its answer (see docs/architecture.md). Greenhouse's public boards API is not used.

## License

MIT. See [LICENSE](LICENSE).
