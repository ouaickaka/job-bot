"""Lever hosted application form: jobs.lever.co/<company>/<job-id>/apply.

Fields: name, email, phone, urls[LinkedIn] and the resume file input, then custom questions (cards). Submit: 'Submit application'.
The location box is a lookup: typed text only counts once a suggestion is picked (it fills the hidden selectedLocation).
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

from jobbot.contracts import Answer, FormQuestion
from jobbot.resource_access.applications.shared import FormRoute, narrowed, typeahead_choice, with_path_suffix

LOCATION_INPUT = "#location-input"
LOCATION_PICKED = "#selected-location"
LOCATION_OPTION = ".dropdown-location"
LOCATION_TYPED = "Wolverhampton"  # typed into the lookup; typeahead_choice then prefers the West Midlands, England entry


class LeverRoute(FormRoute):
    name = "lever"
    hosts = ("jobs.lever.co",)
    submit_names = ("Submit application",)

    def navigate(self, url: str) -> None:
        super().navigate(with_path_suffix(url, "apply"))

    def scope(self) -> Any:
        return narrowed(self.page, "form#application-form")

    def fill(self, answers: list[Answer], cv_path: Path | None) -> list[FormQuestion]:
        unfilled = super().fill(answers, cv_path)
        self._pick_location()
        return unfilled

    def _pick_location(self) -> None:
        """Type the city into Lever's location lookup and pick the best suggestion. Left as typed when none appears."""
        box = self.page.locator(LOCATION_INPUT)
        if not box.count() or self.page.locator(LOCATION_PICKED).input_value():
            return
        box.fill("")
        box.press_sequentially(LOCATION_TYPED, delay=40)
        options = self.page.locator(LOCATION_OPTION)
        with contextlib.suppress(Exception):
            options.first.wait_for(state="visible", timeout=5000)
        texts = [options.nth(i).inner_text().strip() for i in range(options.count())]
        position = typeahead_choice(texts, LOCATION_TYPED, ("West Midlands, England", "England, GBR", "GBR"))
        if position is not None:
            options.nth(position).click()
