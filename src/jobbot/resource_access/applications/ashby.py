"""Ashby hosted application form: jobs.ashbyhq.com/<org>/<job-id>/application.

Ashby's form is one page. The job advert and the form share a URL, so the route goes straight to the /application page
(the advert's 'Apply for this Job' button leads there too).

Yes/No questions are two buttons over a hidden checkbox (.ashby-application-form-input-yesno), which the field reader does
not see, so this route reads them as radio questions (id: the checkbox's name) and answers them by pressing the button.
"""

from __future__ import annotations

from pathlib import Path

from jobbot.contracts import Answer, FormQuestion
from jobbot.resource_access.applications.shared import FormRoute, clean_label, with_path_suffix

YESNO = ".ashby-application-form-input-yesno"


class AshbyRoute(FormRoute):
    name = "ashby"
    hosts = ("jobs.ashbyhq.com",)
    submit_names = ("Submit Application",)

    def navigate(self, url: str) -> None:
        super().navigate(with_path_suffix(url, "application"))

    def read_questions(self) -> list[FormQuestion]:
        questions = list(super().read_questions())
        known = {question.id for question in questions}
        self._yesno: dict[str, object] = {}
        groups = self.page.locator(YESNO)
        for position in range(groups.count()):
            group = groups.nth(position)
            name = group.locator("input").first.get_attribute("name") or f"yesno-{position}"
            if name in known:
                continue
            entry = group.locator("xpath=ancestor::*[contains(@class,'ashby-application-form-field-entry')][1]")
            label_node = entry.locator("label").first
            label = clean_label(label_node.inner_text()) if label_node.count() else ""
            required = "_required" in (label_node.get_attribute("class") or "") if label_node.count() else False
            questions.append(FormQuestion(name, label, "radio", ["Yes", "No"], required))
            self._yesno[name] = group
        return questions

    def fill(self, answers: list[Answer], cv_path: Path | None) -> list[FormQuestion]:
        yesno = getattr(self, "_yesno", {})
        own = [answer for answer in answers if answer.question_id in yesno]
        unfilled = list(super().fill([answer for answer in answers if answer.question_id not in yesno], cv_path))
        for answer in own:
            group = yesno[answer.question_id]
            option = "yes" if str(answer.value).strip().lower().startswith("y") else "no"
            button = group.locator(f'button[data-option="{option}"]')
            button.click()
            if button.get_attribute("aria-pressed") != "true":
                unfilled.append(FormQuestion(answer.question_id, answer.question_id, "radio", ["Yes", "No"], True))
        return unfilled
