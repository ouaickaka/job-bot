"""Reed advert and application form: www.reed.co.uk/jobs/<slug>/<id>.

Reed asks for a sign-in before it takes an application, so the browser profile is kept in data/browser/reed/ and signing in
is a one-time step: `jobbot apply --login reed`. The route opens the advert, presses 'Apply now', then fills the form that
follows: CV choice (or upload), any screening questions, and the final 'Apply now' button, which is the submit.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import ParseResult, urlparse

from jobbot.contracts import JobBotError
from jobbot.resource_access.applications.shared import (
    FormRoute,
    host_is,
    refuse_if_signed_out,
    settle,
    sign_in,
    visible_control,
)

SIGN_IN_URL = "https://www.reed.co.uk/account/signin?returnUrl=%2F"  # the homepage's "Sign in" link
SIGN_IN_MARKS = ("/login", "/signin", "/sign-in")


class ReedRoute(FormRoute):
    name = "reed"
    hosts = ("reed.co.uk",)
    persistent = True
    submit_names = ("Submit application", "Apply now")

    def accepts(self, parts: ParseResult) -> bool:
        return parts.path.startswith("/jobs/")

    def navigate(self, url: str) -> None:
        super().navigate(url)
        refuse_if_signed_out(self.name, self.page.url, SIGN_IN_MARKS)
        button = visible_control(self.page, ("Apply now",), roles=("button", "link"))
        if button is None:
            raise JobBotError("reed: no 'Apply now' button on this advert: apply by hand")
        button.click()
        settle(self.page)
        refuse_if_signed_out(self.name, self.page.url, SIGN_IN_MARKS)

    def scope(self) -> Any:
        forms = self.page.locator("form")  # the header's search form comes first; the application form is the last one
        return forms.last if forms.count() else self.page

    def login(self, *, start_url: str = SIGN_IN_URL, headless: bool = False) -> None:
        """Open Reed's sign-in page in a visible browser; return once the owner has signed in and left it."""

        def left_sign_in(url: str) -> bool:
            path = urlparse(url).path.lower()  # /authentication/... is the sign-in callback: the session is not saved yet
            return host_is(url, self.hosts) and not any(mark in path for mark in (*SIGN_IN_MARKS, "/authentication"))

        sign_in(self.name, start_url, left_sign_in, headless=headless)
