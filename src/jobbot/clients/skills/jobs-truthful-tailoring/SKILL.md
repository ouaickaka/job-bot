---
name: jobs-truthful-tailoring
description: Tailor the candidate's CV, or draft an application answer, for one job using only experience the evidence supports, without changing experience, numbers or dates. Use when the user asks to tailor my CV for a job, adapt the CV for a role, or draft an answer for an application form.
---

# Truthful tailoring

**Goal:** a CV or answer that fits the role, where every claim traces to a line in the candidate's own CV.

**Why it matters:** the candidate's record is the only thing an employer can check. Recruiters and interviewers test claims, so an invented skill or a changed date is found out at interview and costs the application.

**Rules**

- Terms may be added only when the CV or the screening evidence supports them. The pipeline fact-checks each added term and keeps it at 0.9 or higher.
- Experience text, numbers, dates and job titles stay exactly as written.
- Known gaps, such as Kubernetes or Azure, are not claimed. Say they are gaps.

**How**

1. For a CV, call `jobs_tailor_cv(job_id)`. It returns the tailored markdown, the terms added, and the match score before and after. It writes a PDF under `data/cvs`. It takes seconds, and running it again gives the same result.
2. For a free-text application answer, use only the CV. Quote the line each claim rests on, and keep to the length the form allows.
3. Check each added term against a CV line. Remove any term with no line behind it.

**Done when:** the user has the tailored CV or the answer, the terms added are listed, each added term points to a CV line, and no number, date or title has changed.
