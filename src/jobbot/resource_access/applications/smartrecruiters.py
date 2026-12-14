"""SmartRecruiters hosted application form: jobs.smartrecruiters.com/<company>/<job-id>-<slug>.

Some advert pages show the form only after an 'Apply' button is pressed, so the route presses it when no field is shown yet.
Submit: 'Submit application' (or 'Submit').
"""

from __future__ import annotations

from jobbot.contracts import JobBotError
from jobbot.resource_access.applications.shared import FIELD_SELECTOR, FormRoute, settle, visible_control

BLOCKED = "Access is temporarily restricted"  # SmartRecruiters' bot block page: the advert is applied to by hand


class SmartRecruitersRoute(FormRoute):
    name = "smartrecruiters"
    hosts = ("jobs.smartrecruiters.com",)
    submit_names = ("Submit application", "Submit")

    def navigate(self, url: str) -> None:
        super().navigate(url)
        # The advert page may hold an unrelated field (a search box), so the form is looked for, not any field.
        if self.page.locator("form " + FIELD_SELECTOR.replace(", ", ", form ")).count() <= 1:
            button = visible_control(self.page, ("Apply", "Apply now", "I'm interested"), roles=("button", "link"))
            if button is not None:
                button.click()
                settle(self.page)
        for _ in range(20):  # the application page loads late: wait up to ten seconds for its form or the block page
            if BLOCKED in self.page.inner_text("body"):
                raise JobBotError("smartrecruiters: the site blocks automated browsers on this advert: apply by hand")
            if self.page.locator(FIELD_SELECTOR).count() > 1:
                return
            self.page.wait_for_timeout(500)
