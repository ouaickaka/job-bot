"""SmartRecruiters hosted application form: jobs.smartrecruiters.com/<company>/<job-id>-<slug>.

Some advert pages show the form only after an 'Apply' button is pressed, so the route presses it when no field is shown yet.
Submit: 'Submit application' (or 'Submit').
"""

from __future__ import annotations

from jobbot.resource_access.applications.shared import FIELD_SELECTOR, FormRoute, settle, visible_control


class SmartRecruitersRoute(FormRoute):
    name = "smartrecruiters"
    hosts = ("jobs.smartrecruiters.com",)
    submit_names = ("Submit application", "Submit")

    def navigate(self, url: str) -> None:
        super().navigate(url)
        if self.page.locator(FIELD_SELECTOR).count() == 0:
            button = visible_control(self.page, ("Apply", "Apply now", "I'm interested"), roles=("button", "link"))
            if button is not None:
                button.click()
                settle(self.page)
