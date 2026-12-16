"""Form reading and filling on small pages written inline (page.set_content): the required mark on every path a site uses, the
stable handle that addresses a field after the page changes, and the typeahead and upload behaviour. Browser tests: skipped
when Chromium is not installed for Playwright (`uv run playwright install chromium`)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from jobbot.contracts import Answer, JobBotError
from jobbot.resource_access.applications.shared import Form, typeahead_choice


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


# --- typeahead: options appear only when something is typed (Ashby and LinkedIn location fields) -------------

CITIES = ["Birmingham, West Midlands, United Kingdom", "Wolverhampton, England, United Kingdom", "London, United Kingdom"]


@pytest.mark.parametrize(
    ("texts", "typed", "expected"),
    [
        (["London, UK", "Wolverhampton, West Midlands", "West Midlands, UK"], "Wolverhampton", 1),  # Wolverhampton beats the region
        (["West Midlands, UK", "Birmingham, UK"], "Wolverhampton", 0),  # no Wolverhampton: the region is next
        (["Scotland", "United Kingdom"], "Wolverhampton", 1),  # the country is the last preference
        (["Edinburgh", "Glasgow"], "Glasgow", 1),  # nothing preferred: the typed text decides
        (["Edinburgh"], "Wolverhampton", None),  # nothing fits: no pick, so the question needs a person
        ([], "Wolverhampton", None),
    ],
)
def test_the_typeahead_choice_prefers_wolverhampton_then_the_region_then_the_country(texts, typed, expected):
    assert typeahead_choice(texts, typed) == expected


def _typeahead(page, cities: list[str], *, ignores_click: bool = False) -> str:
    """A typeahead: options are listed only for what is typed, and clicking one fills the input (unless it ignores the click)."""
    data = "|".join(cities).replace('"', "&quot;")
    ignore = "true" if ignores_click else "false"
    return (
        f'<label for="place">Where are you located?<span>*</span></label>'
        f'<div class="select__container"><input id="place" role="combobox" aria-autocomplete="list" type="text" required '
        f'data-cities="{data}" data-ignores="{ignore}" autocomplete="off">'
        f'<div class="select__menu" role="listbox"></div></div>'
        "<script>(function () {"
        "  var input = document.getElementById('place'); var menu = input.parentNode.querySelector('.select__menu');"
        "  var cities = input.dataset.cities ? input.dataset.cities.split('|') : [];"
        "  function show() {"
        "    menu.innerHTML = '';"
        "    var typed = input.value.trim().toLowerCase();"
        "    cities.filter(function (c) { return typed && c.toLowerCase().indexOf(typed) === 0; }).forEach(function (c) {"
        "      var o = document.createElement('div'); o.setAttribute('role', 'option'); o.textContent = c;"
        "      o.addEventListener('click', function () { if (input.dataset.ignores !== 'true') input.value = c; menu.innerHTML = ''; });"
        "      menu.appendChild(o);"
        "    });"
        "  }"
        "  input.addEventListener('input', show);"
        "  input.addEventListener('keydown', function (e) { if (e.key === 'Escape') menu.innerHTML = ''; });"
        "})();</script>"
    )


def test_a_typeahead_is_typed_and_the_preferred_option_picked_and_checked(page):
    form, questions = _read(page, _typeahead(page, CITIES))
    assert questions["place"].kind == "select" and questions["place"].options == []  # nothing listed until something is typed

    unfilled = form.fill([Answer("place", "Wolverhampton", "bank", 1.0)], None)

    assert unfilled == []
    assert page.locator("#place").input_value() == "Wolverhampton, England, United Kingdom"


def test_a_typeahead_with_no_matching_option_is_left_for_a_person(page):
    form, _ = _read(page, _typeahead(page, ["Birmingham, UK"]))

    unfilled = form.fill([Answer("place", "Wolverhampton", "bank", 1.0)], None)

    assert [question.id for question in unfilled] == ["place"]
    assert page.locator("#place").input_value() == ""


def test_a_typeahead_whose_pick_does_not_show_is_not_reported_as_filled(page):
    form, _ = _read(page, _typeahead(page, CITIES, ignores_click=True))

    unfilled = form.fill([Answer("place", "Wolverhampton", "bank", 1.0)], None)

    assert [question.id for question in unfilled] == ["place"]


def test_a_cookie_banner_over_the_form_is_accepted_and_manage_settings_is_never_pressed(page):
    from jobbot.resource_access.applications.shared import dismiss_cookie_banner

    page.set_content(
        """<div id="onetrust-banner-sdk"><button id="onetrust-pc-btn-handler" onclick="document.body.dataset.manage=1">Manage</button>
        <button id="onetrust-accept-btn-handler" onclick="this.parentElement.remove()">Accept All</button></div>
        <button id="apply">Apply now</button>"""
    )
    assert dismiss_cookie_banner(page) is True
    assert page.locator("#onetrust-banner-sdk").count() == 0
    assert page.evaluate("document.body.dataset.manage") is None
    assert dismiss_cookie_banner(page) is False


def test_typeahead_attempts_fall_back_from_the_city_to_the_country_and_to_other_prefer_not_wordings():
    from jobbot.resource_access.applications.shared import typeahead_attempts

    assert typeahead_attempts("Wolverhampton, United Kingdom") == ["Wolverhampton, United Kingdom", "Wolverhampton", "United Kingdom"]
    assert typeahead_attempts("Wolverhampton") == ["Wolverhampton"]
    assert typeahead_attempts("I don't wish to answer")[1:] == ["Prefer not", "Decline", "I don't wish"]


def test_a_lever_style_choice_takes_its_question_from_the_label_above_the_list_not_its_option(page):
    page.set_content(
        """<form><div><div class="application-label">
        <div class="text">Do you hold an active US security clearance?<span class="required">✱</span></div></div>
        <div class="application-field"><ul><li><label><input type="radio" name="c[f0]" value="Yes" required><span>Yes</span></label></li>
        <li><label><input type="radio" name="c[f0]" value="No" required><span>No</span></label></li></ul></div></div></form>"""
    )
    (question,) = Form().read(page.locator("form"))
    assert question.label == "Do you hold an active US security clearance?"
    assert question.kind == "radio" and question.options == ["Yes", "No"] and question.required


def test_a_linkedin_style_choice_takes_its_options_from_the_text_beside_each_input(page):
    question_text = "Will you now or in the future require sponsorship for employment visa status?"
    row = '<div><div><input id="{i}" aria-label="{q}" type="radio" name="g1"><label for="{i}"></label></div><div><p>{t}</p></div></div>'
    page.set_content("<form>" + row.format(i="a", q=question_text, t="Yes") + row.format(i="b", q=question_text, t="No") + "</form>")
    (question,) = Form().read(page.locator("form"))
    assert question.options == ["Yes", "No"]
    assert question.label == question_text


# --- LinkedIn Easy Apply markup: the question is a <p> above the choices, the choices have no usable label or name ---------


def _choice(kind: str, ident: str, text: str, *, name: str = "", aria: str = "") -> str:
    attrs = f' name="{name}"' if name else ""
    attrs += f' aria-label="{aria}"' if aria else ""
    return f'<div><div><div><input id="{ident}" type="{kind}"{attrs}><label for="{ident}"></label></div><p>{text}</p></div></div>'


def test_a_radio_group_whose_question_is_a_paragraph_above_it_is_required_when_that_text_has_a_star(page):
    question = "Are you comfortable working in an onsite setting?"
    html = (
        f"<div><p>{question}*</p>"
        f'<fieldset role="radiogroup">{_choice("radio", "_r_a_", "Yes", name="radio-group-1", aria=question)}'
        f"{_choice('radio', '_r_b_', 'No', name='radio-group-1', aria=question)}</fieldset></div>"
    )
    _, questions = _read(page, html)
    (found,) = questions.values()
    assert found.label == question and found.kind == "radio" and found.options == ["Yes", "No"]
    assert found.required is True


def test_the_same_group_without_a_star_stays_optional(page):
    question = "Open to travel"
    html = (
        f"<div><p>{question}</p>"
        f'<fieldset role="radiogroup">{_choice("radio", "_r_a_", "Yes", name="g", aria=question)}'
        f"{_choice('radio', '_r_b_', 'No', name='g', aria=question)}</fieldset></div>"
    )
    _, questions = _read(page, html)
    (found,) = questions.values()
    assert found.required is False


def _checkbox_group(question: str, texts: list[str], start: int = 1) -> str:
    boxes = "".join(_choice("checkbox", f"_r_{start + number}_", text) for number, text in enumerate(texts))
    return f"<div><p>{question}</p><fieldset>{boxes}</fieldset></div>"


def test_checkboxes_with_no_name_and_no_label_are_one_question_whose_options_are_the_texts_beside_them(page):
    html = _checkbox_group("What is your primary work location?*", ["USA", "United Kingdom", "Serbia"])
    form, questions = _read(page, html)
    (found,) = questions.values()
    assert found.label == "What is your primary work location?"
    assert found.kind == "checkbox" and found.options == ["USA", "United Kingdom", "Serbia"] and found.required is True

    assert form.fill([Answer(found.id, "United Kingdom", "bank", 1.0)], None) == []
    assert [page.locator(f"#_r_{n}_").is_checked() for n in (1, 2, 3)] == [False, True, False]


def test_two_checkbox_groups_on_one_step_stay_two_questions(page):
    html = _checkbox_group("Where do you work?*", ["UK", "USA"]) + _checkbox_group("Tools you use", ["Python", "Excel"], start=10)
    _, questions = _read(page, html)
    assert [(q.label, q.options, q.required) for q in questions.values()] == [
        ("Where do you work?", ["UK", "USA"], True),
        ("Tools you use", ["Python", "Excel"], False),
    ]


def test_labelled_checkboxes_in_one_fieldset_are_not_merged_into_one_question(page):
    html = (
        '<fieldset><label for="c1">I agree to the privacy notice *</label><input id="c1" type="checkbox">'
        '<label for="c2">Send me job alerts</label><input id="c2" type="checkbox"></fieldset>'
    )
    _, questions = _read(page, html)
    assert {q.label: q.required for q in questions.values()} == {"I agree to the privacy notice": True, "Send me job alerts": False}
