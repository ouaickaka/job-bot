"""Workable hosted application form: apply.workable.com/<company>/j/<shortcode>/apply/.

A standard hosted form: name, email, phone, resume, a few questions. Submit: 'Submit application'.
"""

from __future__ import annotations

from jobbot.resource_access.applications.shared import FormRoute, with_path_suffix


class WorkableRoute(FormRoute):
    name = "workable"
    hosts = ("apply.workable.com",)
    submit_names = ("Submit application", "Submit")

    def navigate(self, url: str) -> None:
        super().navigate(with_path_suffix(url, "apply/"))
