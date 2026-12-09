"""Lever hosted application form: jobs.lever.co/<company>/<job-id>/apply.

Fields: name, email, phone, urls[LinkedIn] and the resume file input, then custom questions (cards). Submit: 'Submit application'.
"""

from __future__ import annotations

from typing import Any

from jobbot.resource_access.applications.shared import FormRoute, narrowed, with_path_suffix


class LeverRoute(FormRoute):
    name = "lever"
    hosts = ("jobs.lever.co",)
    submit_names = ("Submit application",)

    def navigate(self, url: str) -> None:
        super().navigate(with_path_suffix(url, "apply"))

    def scope(self) -> Any:
        return narrowed(self.page, "form#application-form")
