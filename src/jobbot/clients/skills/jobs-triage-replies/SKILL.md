---
name: jobs-triage-replies
description: Sort recruiter and employer replies to job applications into what needs an answer and what does not, and record the applied dates and outcomes the user states. Use when a recruiter replied, the user asks about replies or interview invites, or says they applied, got a rejection, or got an offer.
---

# Triage replies

**Goal:** for each job reply, say whether the user must answer it and by when, and record only the facts the user has stated.

**Why it matters:** a missed interview invite costs more than a slow answer. The recorded outcomes also feed the learning table that chooses future picks,
so a guessed outcome teaches the wrong lesson.

**How**

1. Call `jobs_today()` and read the replies with `needs_reply` set. Note the company, the kind, the subject and `interview_when`.
2. If the user mentions a mail that is not in the server, `jobs_run(task='tracking', days=14)` reads the inbox read-only and stores job-related mail.
   It spends a few pence of OpenRouter credit and reads mail, so ask the user to confirm first. Pass `confirm=true` only when the user has already agreed in this conversation.
   It takes minutes: say in one line what you started, then check the task with `tasks/get` before you read the replies.
3. Record only what the user says:
   - `jobs_record(job_id, action='applied', value='YYYY-MM-DD')` when they say they applied on a date.
   - `jobs_record(job_id, action='outcome', value='success')` or `'failure'` when they say how it went. The tool asks the user to confirm this change.
4. If the wording of a reply does not settle the outcome, ask the user. Do not infer a result from it.

**Done when:** every reply is listed as needs an answer or not, with its date. Each fact the user stated is recorded, and anything not recorded is said so. Nothing else has changed.
