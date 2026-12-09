"""Test doubles. Offline: no browser, no network, no real employer form.

FakeRoute follows the RouteAdapter protocol in resource_access/application_access.py and records every call, so a test can
check what the apply manager did (and in particular that a dry run never reached submit()).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from jobbot.contracts import Answer, FormQuestion, StoredJob


class FakeRoute:
    def __init__(
        self,
        name: str = "fake",
        *,
        host: str = "form.example.test",
        questions: list[FormQuestion] | None = None,
        submit_button: bool = True,
        fail_on: str | None = None,
        evidence: dict[str, Any] | None = None,
        apply_types: tuple[str, ...] = (),
        with_login: bool = False,
        refuse: tuple[str, ...] = (),
    ) -> None:
        self.name = name
        self.host = host
        self.questions = list(questions or [])
        self.submit_button = submit_button
        self.fail_on = fail_on  # name of a method that raises RuntimeError when called
        self.evidence = evidence if evidence is not None else {"reference": "REF-1", "confirmation": "Thanks for applying"}
        self.apply_types = apply_types
        self.refuse = tuple(refuse)  # question ids the form will not take: fill() hands them back
        self.calls: list[str] = []
        self.filled: list[Answer] | None = None
        self.cv_path: Path | None = None
        self.submitted = 0
        self.closed = 0
        self.logins = 0
        if with_login:
            self.login = self._login  # only present when asked for, so a missing login step is testable

    def _note(self, method: str) -> None:
        self.calls.append(method)
        if self.fail_on == method:
            raise RuntimeError(f"{method} failed on purpose")

    def detect(self, url: str) -> bool:
        return url.startswith(f"https://{self.host}/")

    def open(self, job: StoredJob) -> None:
        self._note("open")

    def read_questions(self) -> list[FormQuestion]:
        self._note("read_questions")
        return list(self.questions)

    def fill(self, answers: list[Answer], cv_path: Path | None) -> list[FormQuestion]:
        self._note("fill")
        self.filled = list(answers)
        self.cv_path = cv_path
        return [question for question in self.questions if question.id in self.refuse]

    def screenshot(self, path: Path) -> None:
        self._note("screenshot")
        path.write_bytes(b"\x89PNG fake")

    def submit_button_found(self) -> bool:
        self._note("submit_button_found")
        return self.submit_button

    def submit(self) -> dict[str, Any]:
        self._note("submit")
        self.submitted += 1
        return dict(self.evidence)

    def close(self) -> None:
        self._note("close")
        self.closed += 1

    def _login(self) -> None:
        self._note("login")
        self.logins += 1
