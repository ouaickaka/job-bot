"""LinkedIn Easy Apply: www.linkedin.com/jobs/view/<id>, in its own browser profile (data/browser/linkedin/).

The owner signs in once with `jobbot apply --login linkedin`. An apply run then opens the advert, presses 'Easy Apply' and
walks the modal. Each step is read, and every answer whose question id is on that step is filled in. The walk moves on with
'Next' or 'Review' and stops at the step with 'Submit application', which is only clicked by submit().

Limit: the apply manager reads the questions once, on the first step. A question on a later step can be answered only when
the run already has an answer for its id. A required one without an answer stops the run before the submit step, so nothing
is sent. The manager would need a read-answer-fill loop to answer later steps from the engine (see docs/architecture.md).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import ParseResult, urlparse

from jobbot.contracts import Answer, FormQuestion, JobBotError
from jobbot.resource_access.applications.shared import (
    ACTION_TIMEOUT_MS,
    SETTLE_MS,
    FormRoute,
    refuse_if_signed_out,
    settle,
    sign_in,
    visible_control,
)

SIGN_IN_URL = "https://www.linkedin.com/login"
SIGN_IN_MARKS = ("/login", "/authwall", "/checkpoint", "/uas/")
JOB_PATH = re.compile(r"^/jobs/view/\d+")
# The Easy Apply modal: a native <dialog> (or a role="dialog" element) headed "Apply to <company>". LinkedIn's message
# bubbles are role="dialog" too, so the heading is what picks the right one.
DIALOG = 'dialog[open], [role="dialog"]'
DIALOG_HEADING = re.compile(r"^\s*Apply to\b", re.IGNORECASE)
EASY_APPLY = ("Easy Apply.*",)
NEXT_STEP = ("Next", "Continue( to next step)?", "Review( your application)?")
DISMISS = ("Dismiss",)
DISCARD = ("Discard",)
MAX_STEPS = 8
CV_FILE = re.compile(r"\.(pdf|docx?|rtf|txt)\s*$", re.IGNORECASE)


def _signed_in(url: str) -> bool:
    return urlparse(url).path.startswith("/feed")


class LinkedInRoute(FormRoute):
    name = "linkedin"
    hosts = ("linkedin.com",)
    apply_types = ("linkedin_easy_apply",)
    persistent = True
    submit_names = ("Submit application",)
    # Set by the apply manager before fill: answers for questions that appear on a later step (list in, list out).
    answerer: Callable[[list[FormQuestion]], list[Answer]] | None = None

    def accepts(self, parts: ParseResult) -> bool:
        return JOB_PATH.match(parts.path) is not None

    def navigate(self, url: str) -> None:
        super().navigate(url)
        refuse_if_signed_out(self.name, self.page.url, SIGN_IN_MARKS)
        button = visible_control(self.page, EASY_APPLY, roles=("button", "link"))
        if button is None:
            raise JobBotError("linkedin: no Easy Apply button on this advert: apply by hand")
        button.click()
        self.scope().wait_for(state="visible", timeout=ACTION_TIMEOUT_MS)
        # The modal is drawn first and its form a moment later: wait for a field or a step button inside it.
        content = self.scope().locator("input, select, textarea, footer button")
        content.first.wait_for(state="visible", timeout=ACTION_TIMEOUT_MS)

    def scope(self) -> Any:
        """The Easy Apply modal, found by what it says rather than by position: LinkedIn's message bubbles are dialogs too,
        and their place in the page changes, so a position would later point at a bubble."""
        headed = self.page.locator(DIALOG).filter(has=self.page.get_by_role("heading", name=DIALOG_HEADING))
        labelled = self.page.locator('[role="dialog"][aria-label^="Apply to" i], dialog[aria-label^="Apply to" i]')
        return headed.or_(labelled).last

    def fill(self, answers: list[Answer], cv_path: Path | None) -> None:
        """Fill the first step, then walk the modal: each step's answers, then Next or Review, until Submit application shows.
        Nothing here clicks the submit button."""
        pending = list(answers)
        self.extra_questions, self.extra_answers = [], []
        self._seen = set(self.form.controls)
        self._fill_step(pending, cv_path)
        previous = set(self.form.controls)
        for step in range(1, MAX_STEPS + 1):
            if self.submit_button() is not None:
                return
            move = visible_control(self.scope(), NEXT_STEP)
            if move is None:
                raise JobBotError(f"linkedin: Easy Apply stopped at step {step}: no Next, Review or Submit button; nothing was sent")
            move.click()
            settle(self.page)
            questions = self.form.read(self.scope())
            ids = {question.id for question in questions}
            if ids and ids == previous:
                raise JobBotError(f"linkedin: Easy Apply did not move past step {step}: a required answer is missing; nothing was sent")
            self._answer_new(questions, pending)
            self._fill_step(pending, cv_path)
            blank = [question.label for question in questions if self._blank(question)]
            if blank:
                raise JobBotError(f"linkedin: step {step + 1} asks for {'; '.join(blank)[:200]}, with no answer; nothing was sent")
            previous = ids
        raise JobBotError(f"linkedin: Easy Apply has more than {MAX_STEPS} steps; nothing was sent")

    def _answer_new(self, questions: list[FormQuestion], pending: list[Answer]) -> None:
        """A later step's questions were not on the form when the answers were made: ask the manager's answerer for them
        (the same rules, bank and models), and keep both so the run record lists every question and answer."""
        # The resume step lists the CVs already on the profile as radio buttons, newest picked: that choice is kept.
        questions = [q for q in questions if not (q.options and all(CV_FILE.search(option) for option in q.options))]
        answered = {answer.question_id for answer in [*pending, *self.extra_answers]}
        new = [q for q in questions if q.id not in answered and not self.form.controls[q.id].filled and q.id not in self._seen]
        self._seen.update(q.id for q in questions)
        if not new or self.answerer is None:
            return
        self.extra_questions.extend(new)
        answers = list(self.answerer(new))
        self.extra_answers.extend(answers)
        pending.extend(answers)

    def _fill_step(self, pending: list[Answer], cv_path: Path | None) -> None:
        ready = [answer for answer in pending if answer.question_id in self.form.controls]
        if not ready:
            return
        self.form.fill(ready, cv_path)
        done = {answer.question_id for answer in ready}
        pending[:] = [answer for answer in pending if answer.question_id not in done]

    def _blank(self, question: FormQuestion) -> bool:
        return question.required and not self.form.controls[question.id].filled

    def leave(self) -> None:
        """Dismiss the modal and discard the draft, so a dry run leaves nothing behind. Never presses submit."""
        dismiss = visible_control(self.scope(), DISMISS)
        if dismiss is None:
            return
        dismiss.click()
        self.page.wait_for_timeout(SETTLE_MS)
        discard = visible_control(self.page, DISCARD)
        if discard is not None:
            discard.click()

    def login(self, *, start_url: str = SIGN_IN_URL, headless: bool = False) -> None:
        """Open LinkedIn's sign-in page in a visible browser; return once the feed loads (the owner has signed in)."""
        sign_in(self.name, start_url, _signed_in, headless=headless)
