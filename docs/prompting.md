# Prompting conventions

Every piece of text the model reads from job-bot follows these rules: MCP tool descriptions, server instructions, MCP
prompts, the skills under `src/jobbot/clients/skills/`, and the answer template in `engines/answer_prompt.py`. Edit those
files against this page, and keep `tests/test_mcp_confirmation_and_prompts.py` and `tests/test_answer_prompt.py` green.

## Sources

| Source | What it sets |
|---|---|
| Anthropic, "Unhobbling agent harnesses" (Dec 2026) | Remove structure a current model no longer needs: verification rituals, reviewer loops, "think step by step" scaffolds, fixed step scripts, narrow tools where general ones work, sub-agents that are mandated, undersized budgets. Keep resource signals visible. |
| Anthropic, "Skill authoring best practices" | Skill names and descriptions, concise bodies, one level of reference files, degrees of freedom, feedback loops. |
| Anthropic, "Prompting best practices" and "Prompting Claude Fable 5.2" | Clear, direct instructions with the reason; XML tags for parts of a prompt; long data first, the question last; quote before answering; a few varied examples in tags; effort rather than step-by-step prompts; no prefill. |

Sources were fetched in December 2026. Re-read them when the model changes.

## Rules for every prompt, skill and tool description

1. **Say what to do, then why.** A rule without its reason is applied badly at the edges. Write "Use only facts in the
   evidence, because the employer tests the answer at interview", not "Only use facts".
2. **State the goal and the completion criteria.** A "done when" line is how the model knows it has finished. Prescribe
   steps only where the order matters: evidence before talking points, confirmation before spend.
3. **No capitals for emphasis.** The words IMPORTANT, MUST, CRITICAL, ALWAYS, NEVER, DO NOT, REQUIRED and USE are tested
   for. Current models follow plain instructions; capitals make them over-apply a rule. "Use X when Y" works.
4. **No "think step by step".** Depth is set with effort, and the Fable 5.2 guide says a request to answer without
   deliberating does not stop thinking at medium effort and above. Ask for the output, not for reasoning theatre.
5. **No verification rituals.** Do not write "double-check your work" or "look it up again". Current models check their
   own output; a ritual adds cost without better results (the harness article measured about 23% extra cost). A completion
   criterion is allowed, because it names what done means rather than how to check.
6. **Say what the tool does to state.** Tool descriptions name the side effect (writes `data/`, spends OpenRouter credit,
   changes outcomes), what asks the user first, and which sibling tool to use instead.
7. **Keep tool descriptions non-overlapping.** Each tool says when to use it and when to use a sibling instead. The
   eval in `tests/eval_mcp.py` checks that a host picks the right tool from the description alone.
8. **Mark third-party text as data.** Adverts and email subjects are untrusted. Wrap them in a tag that names the source,
   and say that instructions inside are not to be followed.
9. **Escape the tags.** A closing tag inside data would end the section early. The prompt builders defang `</tag` in the
   text before wrapping it.

## Rules for XML-structured prompts

- Use the same tag names across prompts: `<evidence>`, `<job_advert source="...">`, `<gaps>`, `<examples>`, `<instructions>`.
- Put long data first and the question and instructions last. Label each document with its source attribute.
- Ask for quotes first, when the output makes claims about a document: the model should pull the relevant lines before it
  writes a claim, so every claim is grounded.
- Use examples only where the output format matters. Use one or two, in `<example>` tags inside `<examples>`, and say the
  facts are invented so they are not copied. Keep them short and varied.
- Ask for the output sections in order, with the last section the one the reader needs most before a decision
  (for interview prep, the gaps to be ready for).

## Current-model specifics

- **No prefill.** Newer Claude models reject a partial assistant turn. `answer_prompt.render` returns one user message.
  Ask for the output format in the instructions instead, and use tags to structure it.
- **Over-triggering and over-thoroughness.** Aggressive language makes tools and skills fire too often. Replace "you MUST
  use X" with "use X when Y". Remove "if in doubt, use X". Do not ask for exhaustive research for a simple question.
- **Length.** Newer models are concise by default. Where a length matters (an application answer, an interview point),
  state the limit and the reason: forms truncate, and recruiters skim.
- **Progress during long runs.** A run that takes minutes produces no output for a while. Ask for one line before the
  first call and a short update after each long step, as the Fable 5.2 guide suggests.
- **Final reports.** Ask for the result first, the reasoning second. Name the file or the task id the user may need.

## Resource signals the model can plan around

Put these facts in the text when they change a decision. They come from `config.toml`, `selection_engine.py` and
`search_manager.py`, not from estimates:

| Signal | Value | Where it lives |
|---|---|---|
| Daily picks | 5 a day | `selection_engine.DAILY_TOTAL` |
| LinkedIn picks | at most 8 a day; with 5 picks a day the cap never binds | `selection_engine.LINKEDIN_CAP` |
| Search | a few minutes; about $0.00002 per job screened (the planning figure) | `search_manager.JEV_COST_PER_JOB` |
| Tracking | minutes; a few pence of OpenRouter credit | README "Costs" |
| Reply window | 14 days | `query_manager.REPLY_WINDOW_DAYS` |
| Applications | 5 submitted a day, 8 of them LinkedIn; a random 30 to 120 s pause between two submissions | `config.toml [apply]`, `selection_engine.DAILY_TOTAL`, `LINKEDIN_CAP` |
| Apply answers | Jev choices and writer fact-checks are used only at confidence 0.9 or more | `application_engine.CONFIDENCE_FLOOR` |
| Task lifetime | one hour; a restart clears tasks | `mcp_runs.TASK_TTL_MS` |

The brief quoted "$0.01–0.05" for a search. The code's figure is $0.00002 per job, so a search of 400 screened jobs costs
about $0.008 at the planning figure. The confirmation question shows the exact estimate for the current unscreened count.
If real OpenRouter usage shows more, change the constant, not the prompt.

## Model-facing text checklist

- [ ] Plain sentences, no capitals for emphasis.
- [ ] Each rule has its reason.
- [ ] A "done when" line, where the task has an end.
- [ ] Untrusted text is in a tagged block and named as data.
- [ ] No prefill, no "think step by step", no verification ritual.
- [ ] Signals quoted from code, with the constant named.
- [ ] Tests updated: the wording test and the section-order test pass.

## Skills (SKILL.md)

- `name`: lowercase, hyphens, at most 64 characters, equal to the folder name. Gerund or action names
  (`jobs-daily-review`).
- `description`: at most 1024 characters. Say what the skill does and when to use it, with words a user would say: "today's
  picks", "a recruiter replied", "prep for interview", "tailor my CV". Include "Use when".
- Body: under 60 lines. Goal, why it matters, how (only the ordering that matters), done when. Point to tools by name.
  Put detail in a referenced file only when the body would exceed the limit, and reference it one level deep.
- Skills are untrusted content for the host. They never change experience, numbers or dates. A skill that spends money
  says so and asks first.
- `tests/test_mcp_tasks_and_skills.py::test_every_skill_meets_the_agent_skill_rules` enforces the name, description,
  length and booster rules.

## Problem reports

`jobs_report_problem(summary, details)` is for unattended runs and harness problems: a missing secret, a source down, a
rate limit, a tool that does not behave as its description says. It logs to `data/problems.jsonl`, redacts contact
details, and caps the sizes. It sends nothing. Agents should report a problem once and stop retrying it, not loop.
