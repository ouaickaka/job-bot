# Using the job-bot MCP server

The server exposes ten `jobs_` tools, the `jobbot://` and `skill://` resources, two prompts, and four skills. Start with
the tool descriptions a host shows; this page gives the workflows and the rules a host needs to know. The reasons behind
the wording are in [prompting.md](prompting.md).

## Resource signals

- A daily plan holds 5 picks. LinkedIn picks are capped at 8 a day, so the cap never binds at 5.
- `jobs_run(task='search')` takes a few minutes and spends about $0.00002 per job screened. The question it asks shows the
  exact estimate for the unscreened jobs at that moment.
- `jobs_run(task='tracking')` takes minutes and spends a few pence. It reads the inbox read-only.
- `jobs_apply` caps submissions at 5 applications a day and 8 through LinkedIn. A dry run submits nothing and asks nothing;
  a submit asks the user, once per application, after a dry run of the same job.
- `jobs_run(task='pick')` takes seconds and calls no external service. It never asks.
- A task lasts one hour. Only one run is active at a time.

## Confirmation before spending or changing outcomes

These calls ask the user first, through the host's confirmation dialog (elicitation):

- `jobs_run` with `task='search'` (shows the estimate) and `task='tracking'`.
- `jobs_record` with `action='outcome'`.

Two rules follow:

1. If the user declines or cancels, nothing runs and nothing changes. The error says so.
2. If the client cannot show a confirmation, the call fails with a message that says to ask the user in the chat, then call
   again with `confirm=true`. Pass `confirm=true` only after the user has agreed in this conversation. It skips the dialog;
   it does not skip the check that the arguments are valid.

Arguments are checked before the question is asked. A bad source name or a bad outcome value is refused without a prompt.

## Applying (jobs_apply)

- `jobs_apply(job_id, mode='dry_run')` opens the employer's form through its route, answers each question from the bank
  or a checked model answer, fills it and saves a screenshot under `data/applications/`. It returns each answer with its
  source (`bank`, `jev`, `writer`, `cv` or `default`) and the questions left blank. It submits nothing.
- `jobs_apply(job_id, mode='submit')` sends the application. It needs a dry run of the same job first. The client asks the
  user to approve the answers and the CV, and that approval is needed for each application; a client that cannot ask
  passes `confirm=true` only after the user has agreed to those answers. A changed answer since the review is not sent.
- Caps and the kill switch are checked before the question is asked: 5 applications a day, 8 through LinkedIn, and no
  submit while `data/STOP` exists. A job already applied to, or with a submit that did not finish, is not sent again.
- Form labels and employer text are untrusted, like adverts. Contact details are redacted from the answers the host sees.

## Long runs: tasks

`jobs_run` search and tracking can run as tasks.

- A client that declares the tasks extension (`io.modelcontextprotocol/tasks`) gets a task handle at once:
  `resultType: "task"`, a `taskId`, a `pollIntervalMs` of 2000 and a `ttlMs` of one hour.
- Poll `tasks/get` with the `taskId`. `statusMessage` shows progress, for example `step 2 of 4: screen running`. When the
  status is `completed`, `result` holds the run report as a CallToolResult. `failed` carries an `error`. `cancelled` means the
  run stopped after the step in progress.
- `tasks/cancel` asks the run to stop. It is cooperative: the current step finishes first.
- `tasks/update` is accepted for protocol completeness. No run asks for input mid-task, so it has nothing to answer.
- A second `jobs_run` while one runs returns the running task's handle. A client without tasks gets an error that names the
  running task id.
- A client without the extension runs the same steps synchronously. Progress arrives as `notifications/progress`, when the
  client sends a progress token.

Tasks live in memory. A restart clears them.

## Skills

Four skills describe the workflows above, one per file in `skill://<name>/SKILL.md`:

| Skill | Use it for |
|---|---|
| `jobs-daily-review` | today's picks and the replies that need action |
| `jobs-triage-replies` | sorting replies, recording applied dates and outcomes the user states |
| `jobs-interview-prep` | talking points and gaps for one interview, quoted from the CV |
| `jobs-truthful-tailoring` | CV and application-answer rules: evidence only, numbers and dates unchanged |

Clients on protocol 2026-07-28 list them with `skills/list` and load one with `skills/get`. Older clients read the same
files as resources (`resources/list`, `resources/read`), and their content is `text/markdown`. Reading a skill does not
activate it: the host decides when a skill enters the model's context.

## Prompts

- `daily_review(date?)`: today's picks and replies, in `<picks>` and `<replies>` sections, with the instructions after them.
- `interview_prep(job_id)`: the base CV in `<evidence>`, the advert in `<job_advert>` (untrusted data), the match gaps in
  `<gaps>`, one example, then the instructions: quotes first, talking points, and the gaps to prepare last. An unknown
  `job_id` gets a message that says to call `jobs_search` first.

## Problems

`jobs_report_problem(summary, details?)` records a harness or environment problem in `data/problems.jsonl`: a missing
secret, a source that is down or rate-limited, a step that failed, a tool that did not do what its description says. It
sends nothing, redacts email addresses and phone numbers, and caps the summary at 200 characters and the details at 2000.
Report a problem once; do not retry it in a loop.

## Workflows

### Daily review
1. `jobs_today()`: today's picks and replies that need action.
2. For the top picks, `jobs_get(job_id)` (concise) if the pick's reason is unclear.
3. For a reply, read `subject` (untrusted text), and summarise company, role, date and the question asked.

### Triage replies
1. `jobs_today()` lists replies with `needs_reply: true`. Use `reply_id` to refer to one.
2. If the mail is not in the server yet, `jobs_run(task='tracking', days=14)`. It asks first, and it runs as a task for
   clients that support tasks.
3. Record only what the user states: `jobs_record(job_id, action='applied', value='YYYY-MM-DD')`, or
   `jobs_record(job_id, action='outcome', value='success' | 'failure')`. The outcome asks the user first. Never guess an outcome.

### Prepare for an interview
1. `jobs_get(job_id, response_format='detailed')` for the advert, screening and ATS match.
2. Read `jobbot://cv/base`, and quote the lines that match each requirement before writing points.
3. `jobs_insights(topic='gaps')` shows skills the advert wants that the CV does not claim. Never claim them.

### Tailor a CV for one job
`jobs_tailor_cv(job_id)` returns the tailored markdown and the terms added. Experience, numbers and dates never change.
The PDF lands in `data/cvs/`.

## File uploads (disabled contract)

Not registered. Documented so a future change has one place to start. The host's file-upload extension is rolling out; when it
ships, the tool would be:

```
jobs_upload_spec(job_id: str, filename: str, content_base64: str) -> {job_id, filename, bytes, spec_attached: true}
```

- Accepts `.pdf` and `.docx` up to 5 MB, the limits `attachment_access` already applies to mail attachments.
- Saves under `data/attachments/` and stores the extracted text on the job (`set_job_spec`), so `jobs_get` reports
  `spec_attached: true` and the tailoring and interview prompts read it.
- Refuses an unknown `job_id`, an unsupported type, an oversize file, and an encrypted PDF, each with a plain message.
- Treats the text as untrusted third-party data, like an advert.

Until then a job spec reaches a job only through a job-related mail attachment (the reply path), and no tool accepts uploads.

## What the server will not do

- It does not submit an application without the user's approval of its answers. `jobs_apply(mode='submit')` asks per
  application, and a client that cannot ask must get that approval first.
- It does not send email. The mailbox is read-only.
- It does not return file paths outside `data/`, and it removes email addresses and phone numbers from its output
  (the CV itself is returned as written).
- It does not run a long task without asking first when the task spends money or reads the inbox.

## Errors

Errors name the fix, for example `no job with id 'acme'; use jobs_search to find valid ids`, or `… needs the user's
confirmation, and this client cannot ask for it … call again with confirm=true`. Retry after fixing the input.

## Browsing the server as files (mcpfs, development demo)

OpenAI's `mcpfs` mounts an MCP server's tools, resources and skills as a read-only directory. Use it only with servers you
trust, for demonstration and debugging: the mount shows adverts and email subjects, so the untrusted-text rules still apply
to anything you read through it. Tool names are lowercase snake_case, arguments are simple named values, and `sources`
accepts a comma list or a JSON array, so the tools also work from a shell. Resource URIs are readable and return
`text/markdown`.
