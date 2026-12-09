"""Ashby hosted application form: jobs.ashbyhq.com/<org>/<job-id>/application.

Ashby's form is one page. The job advert and the form share a URL, so the route goes straight to the /application page
(the advert's 'Apply for this Job' button leads there too).
"""

from __future__ import annotations

from jobbot.resource_access.applications.shared import FormRoute, with_path_suffix


class AshbyRoute(FormRoute):
    name = "ashby"
    hosts = ("jobs.ashbyhq.com",)
    submit_names = ("Submit Application",)

    def navigate(self, url: str) -> None:
        super().navigate(with_path_suffix(url, "application"))
