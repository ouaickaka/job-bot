"""Form reading and filling on small pages written inline (page.set_content): the required mark on every path a site uses, the
stable handle that addresses a field after the page changes, and the typeahead and upload behaviour. Browser tests: skipped
when Chromium is not installed for Playwright (`uv run playwright install chromium`)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from jobbot.contracts import Answer, JobBotError
from jobbot.resource_access.applications.shared import Form


@pytest.fixture(scope="module")
def page() -> Iterator[object]:
    sync_api = pytest.importorskip("playwright.sync_api")
    try:
        playwright = sync_api.sync_playwright().start()
    except Exception as exc:
        pytest.skip(f"Playwright is not available: {str(exc).splitlines()[0][:150]}")
    try:
        browser = playwright.chromium.launch(headless=True)
    except Exception as exc:  # the first line says what is missing
        playwright.stop()
        pytest.skip(
            f"Chromium is not installed for Playwright (run `uv run playwright install chromium`): {str(exc).splitlines()[0][:150]}"
        )
    context = browser.new_page()
    yield context
    context.close()
    browser.close()
    playwright.stop()


def _read(page, html: str) -> tuple[Form, dict[str, object]]:
    page.set_content(f"<!doctype html><html><body><form>{html}</form></body></html>")
    form = Form()
    questions = form.read(page.locator("form"))
    return form, {question.id: question for question in questions}


# --- required marks (Ashby: 'Where are you located?*' was read as optional) -----------------------------------

REQUIRED_CASES = {
    # the star is in the label's text, next to the field
    "text_star": '<label for="loc">Where are you located?<span>*</span></label><input id="loc" type="text">',
    # the label that names the field has no star; another label for the same field does
    "labelledby_without_star": (
        '<div id="lbl">Where are you located?</div><label for="loc2">Where are you located? *</label>'
        '<input id="loc2" type="text" aria-labelledby="lbl">'
    ),
    # the star is drawn with CSS, so it is not in the text at all
    "css_after_star": (
        '<style>label.req::after { content: " *"; }</style>'
        '<label class="req" for="loc3">Current location</label><input id="loc3" type="text">'
    ),
    # a required element beside the label, in the same single-field container
    "sibling_mark": ('<div><label for="loc4">Pronouns</label><span class="ashby-required-mark"></span><input id="loc4" type="text"></div>'),
    "aria_required": '<label for="loc5">Notice period</label><input id="loc5" type="text" aria-required="true">',
    "native_required": '<label for="loc6">Notice period</label><input id="loc6" type="text" required>',
}


@pytest.mark.parametrize("name", sorted(REQUIRED_CASES))
def test_a_required_mark_on_any_path_makes_the_question_required(page, name):
    _, questions = _read(page, REQUIRED_CASES[name])
    assert len(questions) == 1
    (question,) = questions.values()
    assert question.required is True, name


def test_a_field_with_no_mark_anywhere_is_optional(page):
    _, questions = _read(page, '<label for="m">Middle name</label><input id="m" type="text">')
    (question,) = questions.values()
    assert question.required is False


def test_a_mark_that_could_belong_to_two_fields_is_not_taken_for_either(page):
    html = (
        '<div><label for="a">Email</label><input id="a" type="text"></div>'
        '<div><span class="required-mark">*</span><label for="b">Middle name</label><input id="b" type="text">'
        '<input id="c" type="text"></div>'
    )
    _, questions = _read(page, html)
    assert questions["a"].required is False and questions["b"].required is False


# --- stable handles: a field is addressed by its id, name, or a marker set at read time --------------------


def test_a_field_is_still_found_after_an_element_is_inserted_before_it(page, tmp_path: Path):
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF test")
    html = (
        '<label for="first">First name</label><input id="first" type="text" required>'
        '<label for="resume">Resume</label><input id="resume" type="file" required>'
        '<label for="linkedin">LinkedIn profile</label><input id="linkedin" name="linkedin" type="text">'
        '<label>Nickname<input type="text" class="nick"></label>'
    )
    form, questions = _read(page, html)
    assert set(questions) == {"first", "resume", "linkedin", "nickname"}
    # the page re-renders between the read and the fill: an input appears before the file input and the nickname
    page.evaluate(
        "() => { const extra = document.createElement('input'); extra.type = 'text'; extra.id = 'injected';"
        " document.querySelector('#resume').before(extra); }"
    )
    answers = [
        Answer("first", "Kaka", "bank", 1.0),
        Answer("resume", str(cv), "cv", 1.0),
        Answer("linkedin", "https://linkedin.com/in/kakapatel", "bank", 1.0),
        Answer("nickname", "Kaka", "bank", 1.0),
    ]

    unfilled = form.fill(answers, cv)

    assert unfilled == []
    assert page.locator("#resume").evaluate("element => element.files.length") == 1
    assert page.locator("#injected").input_value() == ""
    assert page.locator("#linkedin").input_value() == "https://linkedin.com/in/kakapatel"
    assert page.locator("input.nick").input_value() == "Kaka"


def test_a_field_that_disappears_after_the_read_is_an_error_not_a_guess(page, tmp_path: Path):
    form, _ = _read(page, '<label for="first">First name</label><input id="first" type="text" required>')
    page.evaluate("() => document.querySelector('#first').remove()")
    with pytest.raises(JobBotError, match="no longer on the page"):
        form.fill([Answer("first", "Kaka", "bank", 1.0)], None)
