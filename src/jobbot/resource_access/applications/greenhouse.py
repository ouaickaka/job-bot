"""Greenhouse hosted application form, and Greenhouse embedded in a company's own careers page.

Hosted: boards.greenhouse.io, job-boards.greenhouse.io (and the EU host), or the grnh.se short link. The form is on the
advert's page. Embedded: a company page holds an iframe with id grnhse_iframe; the form is inside that frame. A company page
that embeds a Greenhouse job is recognised by the gh_jid query parameter.

Resume: the file input (id resume). Submit: 'Submit application'.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Frame

from jobbot.resource_access.applications.shared import FormRoute, narrowed

EMBED_FRAME = "#grnhse_iframe"
EMBED_PARAM = "gh_jid"
FORM = "form#application_form"
FIELDS = "form input, form textarea, form select"


class GreenhouseRoute(FormRoute):
    name = "greenhouse"
    hosts = ("boards.greenhouse.io", "job-boards.greenhouse.io", "job-boards.eu.greenhouse.io", "grnh.se")
    submit_names = ("Submit application",)

    def __init__(self, *, hosts: tuple[str, ...] | None = None) -> None:
        super().__init__(hosts=hosts)
        self._frame: Frame | None = None

    def detect(self, url: str) -> bool:
        return super().detect(url) or EMBED_PARAM in parse_qs(urlparse(url).query)

    def navigate(self, url: str) -> None:
        self._frame = None
        super().navigate(url)
        embed = self.page.locator(EMBED_FRAME)
        if embed.count():
            self._frame = embed.first.element_handle().content_frame()
            if self._frame is not None:
                self._frame.wait_for_selector(FIELDS, state="attached")

    def scope(self) -> Any:
        return narrowed(self._frame or self.page, FORM)
