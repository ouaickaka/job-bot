# job-bot

A personal job-search pipeline. It finds roles from several sources, screens each advert with the Jev decision model,
matches it to the CV without inventing experience, renders a tailored PDF, picks a few applications each day with
Thompson sampling, and reads job replies from the inbox read-only. An MCP server lets an AI assistant review and act
on the same data.

**Safety:** answers are truthful only; LinkedIn is capped; the mailbox is read-only; nothing submits applications or
sends email.

## Setup

```sh
uv sync                      # Python 3.12+; installs the pinned dependencies from uv.lock
uv run jobbot --help
```

WeasyPrint needs Pango to render CVs. Without it everything works except `ats` and CV rendering.

- macOS: `brew install pango`, then `export DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib` (macOS needs it to find
  Homebrew libraries).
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
| `jobbot ats [--limit 1000]` | match to the CV, fact-check added terms, render PDFs |
| `jobbot pick [--date YYYY-MM-DD]` | choose today's applications |
| `jobbot replies [--days 14] [--dry]` | read job mail (read-only) and classify it |
| `jobbot daily` | discover, screen, ats, pick, then replies, outcomes, learning; prints per-step timings |
| `jobbot mcp [--http --port 8765]` | MCP server: stdio by default, or Streamable HTTP on 127.0.0.1 |

Exit codes: 0 ok, 1 failure, 2 bad usage. `daily` keeps going past a failing step and exits 1 if any step failed.

## Data outputs (under `data/`, git-ignored)

`jobs.db` (all state), `shortlist.md`, `screened.md`, `ats.md`, `today.md`, `learning.md`, `replies.md`,
`cvs/` (tailored PDFs and their markdown), `attachments/` (job-related mail attachments), `ats_slugs.json`,
`last_run.json` (timings of the last run).

## Costs

- Jev screening and fact-checks: about $0.00002 per job (the project's planning figure).
- Jooble: the free key allows 100 requests a day; a run uses about 22.
- LinkedIn: at most 66 search calls and two in flight per run, with 1.5 s spacing; a 429 backs off 20 s.
- Adzuna, Reed and the company boards have no per-call cost on the keys used here.

## Safety rules

- Experience text, numbers and dates are never changed. Only the headline and the skills order change, and only with
  terms the evidence supports (Jev fact-check at 0.9 or higher).
- Known gaps (for example Kubernetes, Azure) are reported and never claimed.
- The inbox is read with `readonly` select and `BODY.PEEK`: nothing is marked, moved or deleted. Attachments are read
  only for job mail, and only `.ics`, `.pdf` and `.docx` up to 5 MB.
- The MCP server removes email addresses and phone numbers from its output (the CV is returned as written), trims paths
  to `data/`, and marks adverts and email subjects as untrusted text.

## MCP

Tools: `jobs_search`, `jobs_get`, `jobs_today`, `jobs_applications`, `jobs_insights`, `jobs_tailor_cv`, `jobs_run`,
`jobs_record`. Resources: `jobbot://reports/{name}`, `jobbot://cv/base`, `jobbot://cv/tailored/{job_id}`.
Prompts: `daily_review`, `interview_prep`. Workflows: [docs/mcp-usage.md](docs/mcp-usage.md).

The pinned SDK is `mcp` 2.3.0. Its server accepts protocol versions 2025-06-18, 2025-11-25 and 2026-07-28. The SDK's own
client settled on 2025-11-25 in the tests; a 2026-07-28 host has not been tested.

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "jobbot": {
      "command": "uv",
      "args": ["--directory", "/Users/kaka.patel/job-bot", "run", "jobbot", "mcp"]
    }
  }
}
```

Claude Code:

```sh
claude mcp add jobbot -- uv --directory /Users/kaka.patel/job-bot run jobbot mcp
```

HTTP (local clients only): `uv run jobbot mcp --http --port 8765` listens on 127.0.0.1 only. If
`~/.config/job-bot/mcp_token` exists, every request must carry `Authorization: Bearer <token>`.

### Browsing the server as files (mcpfs, development demo)

OpenAI's `mcpfs` mounts an MCP server's tools, resources and skills as a read-only directory. Use it only with servers
you trust, for demonstration and debugging: the mount shows adverts and email subjects, so the untrusted-text rules
still apply to anything you read through it. Tool names are lowercase snake_case and arguments are simple named values,
so they also work from a shell. Resource URIs are stable and return `text/markdown`.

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

The evaluation of the MCP tool surface lives in `tests/eval_mcp.py` (collected by pytest).

## Not built yet

- Bronze raw store, cross-source deduplication, `rebuild` and `migrate-legacy` (planned on a separate branch).
- MCP skills, task-based `jobs_run`, elicitation confirmations, file uploads (planned; see docs/architecture.md).
- Submitting applications (no tool exists by design; the contract is in `resource_access/application_access.py`).
