"""Browser helpers for the apply routes (Playwright's sync API). Only this package imports playwright.

What every route shares: a browser session (headless for an apply run, or a persistent profile in data/browser/<route>/ for a
route that keeps a login), a reader that turns the fields of a form into FormQuestion, a filler keyed by question id, a
full-page screenshot and the submit button lookup. A route module says where its form is, which buttons move it on and
which button submits it, and nothing else.

Nothing here submits. FormRoute.submit() is called by the apply manager alone, after its gates pass.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import ParseResult, urlparse, urlunparse

from playwright.sync_api import Locator, Page, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from jobbot.contracts import Answer, FormQuestion, JobBotError, StoredJob
from jobbot.utilities import config

log = logging.getLogger(__name__)

VIEWPORT = {"width": 1280, "height": 900}
LOCALE = "en-GB"
TIMEZONE = "Europe/London"
# A desktop Chrome user agent without "HeadlessChrome". The Chromium that Playwright 1.65.3 bundles is 159.
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
ACTION_TIMEOUT_MS = 15_000
NAVIGATION_TIMEOUT_MS = 30_000
SETTLE_MS = 500  # a pause after a click, for a page that changes in place
SETTLE_NETWORK_MS = 5_000
LOGIN_STEADY_S = 5  # seconds on a signed-in address before the sign-in window closes
LOGIN_TIMEOUT_MS = 10 * 60 * 1000  # a person signs in by hand: ten minutes
FIELD_SELECTOR = "input, select, textarea"
MAX_LABEL = 300
MAX_CANDIDATES = 5
EMAIL_CODE = re.compile(r"\b(security|verification) code\b|code (was|has been) sent to your email|enter the code", re.I)
CONFIRMATION = re.compile(r"\b(thank(s| you)[^.]{0,40}appl|application (was )?(submitted|sent|received)|we.ve received)", re.I)
EVIDENCE_TEXT = 6000  # enough to hold a thank-you message below the advert text
INSTALL_HINT = "Chromium is not installed for Playwright: run `uv run playwright install chromium` in the project"

# Runs in the browser, once per read. `root` is the form element (a Locator scope) or undefined (a page or frame).
# It returns every visible field in document order; the index is the field's position in querySelectorAll, which is the
# position Playwright's locator("input, select, textarea").nth() uses too.
OPTION = '[role="option"]'
OPTION_WAIT_MS = 4000  # a list that opens on a click, or on typing, is given this long to appear (lookups can be slow)
TYPEAHEAD_PAUSE_MS = 800  # after typing, so the list shows this search's results, not the last one's
# Typeahead picks: a location typeahead holds the bank's place of work, so the preferred words are the ones it is most likely to show.
TYPEAHEAD_PREFERENCES = ("Wolverhampton", "West Midlands", "United Kingdom")

# What a combobox shows: its own value and the text of the widget box around it. The box is the outermost ancestor (up to
# five levels) that still holds only this one field, so a neighbouring question's text is never read as this one's.
SHOWN_TEXT = r"""(element) => {
  let box = element.parentElement, best = box;
  for (let depth = 0; box && depth < 5; depth += 1, box = box.parentElement) {
    if (box.querySelectorAll('input:not([aria-hidden="true"]), select, textarea').length > 1) break;
    best = box;
  }
  return (element.value || '') + ' ' + (best ? best.innerText : '');
}"""

READ_FIELDS = r"""(root) => {
  const scope = root || document;
  const FIELD = 'input, select, textarea';
  const MARK = '[class*="required" i], [class*="asterisk" i], [class*="mandatory" i]';
  const token = Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
  const clean = (text) => (text || '').replace(/\s+/g, ' ').trim();
  const textOf = (node) => {
    if (!node) return '';
    const copy = node.cloneNode(true);
    copy.querySelectorAll('input, select, textarea, option, script, style').forEach((n) => n.remove());
    return clean(copy.textContent);
  };
  const labelledNodes = (el) => (el.getAttribute('aria-labelledby') || '')
    .split(/\s+/).filter(Boolean).map((id) => document.getElementById(id)).filter(Boolean);
  const labelledBy = (el) => labelledNodes(el).map(textOf).join(' ').trim();
  const ownLabel = (el) => {
    const named = labelledBy(el) || clean(el.getAttribute('aria-label'));
    if (named) return named;
    if (el.id) {
      const label = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (label) return textOf(label);
    }
    const wrapper = el.closest('label');
    return wrapper ? textOf(wrapper) : '';
  };
  const groupNode = (el) => {
    const legend = el.closest('fieldset') && el.closest('fieldset').querySelector('legend');
    return legend || el.closest('[role="radiogroup"], [role="group"]');
  };
  const groupOf = (el) => {
    const group = groupNode(el);
    if (!group) return '';
    return group.tagName === 'LEGEND' ? textOf(group) : (labelledBy(group) || clean(group.getAttribute('aria-label')));
  };
  // The box that holds one question's choices: its legend or radiogroup, else the plain fieldset around them.
  const choiceBox = (el) => (el.type === 'radio' || el.type === 'checkbox') ? (groupNode(el) || el.closest('fieldset')) : null;
  // A question label that sits beside the field rather than on it (a div above the options, say). The nearest label that
  // comes before the field, in the nearest container that has one.
  // A choice (radio or checkbox) sits deeper, inside its own label and list (Lever: label > li > ul > div), so it looks further up.
  const nearbyNode = (el) => {
    let box = el.parentElement;
    const reach = (el.type === 'radio' || el.type === 'checkbox') ? 6 : 3;
    for (let depth = 0; box && depth < reach; depth += 1, box = box.parentElement) {
      let found = null;
      for (const cand of box.querySelectorAll('label, legend, h1, h2, h3, h4, [class*="label"]')) {
        if (cand.contains(el) || cand.querySelector(FIELD)) continue;
        if (!(cand.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
        if (textOf(cand)) found = cand;
      }
      if (found) return found;
    }
    return null;
  };
  // A required mark: a star or asterisk in the text of a label, a required or asterisk element inside it, or a star drawn
  // with CSS (::before / ::after). The label may be any of the field's labels, not only the one that names it.
  const hasMark = (node) => {
    if (!node) return false;
    if (/[*\u2731]/.test(node.textContent || '') || node.querySelector(MARK)) return true;
    return ['::before', '::after'].some((pseudo) => {
      const content = getComputedStyle(node, pseudo).content;
      return !!content && content !== 'none' && content !== 'normal' && /[*\u2731]/.test(content);
    });
  };
  const siblingMark = (el) => {
    const box = el.parentElement;
    if (!box || box.querySelectorAll(FIELD).length !== 1) return false;
    return Array.from(box.querySelectorAll(MARK)).some((node) => !node.contains(el));
  };
  // A group of choices whose question is a plain text node drawn above it (LinkedIn: a <p> before the fieldset, with no
  // <legend>): the nearest earlier sibling of the group, or of the box around it, that holds no field of its own.
  const questionAbove = (el) => {
    let box = choiceBox(el);
    if (!box || box.tagName === 'LEGEND') return null;
    for (let depth = 0; box && depth < 2; depth += 1, box = box.parentElement) {
      const before = box.previousElementSibling;
      if (before && !before.matches(FIELD) && !before.querySelector(FIELD) && textOf(before)) return before;
    }
    return null;
  };
  const requiredMarked = (el, nearby) => {
    const nodes = [...Array.from(el.labels || []), ...labelledNodes(el), nearby, groupNode(el), questionAbove(el)];
    return nodes.some(hasMark) || siblingMark(el);
  };
  // A selector that finds this field and no other, captured now. Positions drift when a page re-renders, so the apply
  // routes never address a field by its index. An id or name when either is unique; else a marker set on the element.
  const countOf = (css) => { try { return document.querySelectorAll(css).length; } catch (e) { return -1; } };
  const handleOf = (el, tag, type, i) => {
    if (el.id && countOf('#' + CSS.escape(el.id)) === 1) return '#' + CSS.escape(el.id);
    const name = el.getAttribute('name');
    if (name) {
      let css = tag + '[name="' + CSS.escape(name) + '"]';
      if (type === 'radio' || type === 'checkbox') {
        const value = el.getAttribute('value');
        if (value !== null) css += '[value="' + CSS.escape(value) + '"]';
      }
      if (countOf(css) === 1) return css;
    }
    const attr = token + '-' + i;
    el.setAttribute('data-jobbot-field', attr);
    return '[data-jobbot-field="' + attr + '"]';
  };
  const comboRequired = (el) => {
    if (el.getAttribute('role') !== 'combobox') return false;
    let box = el.parentElement;
    for (let depth = 0; box && depth < 5; depth += 1, box = box.parentElement) {
      const companion = box.querySelector('input[aria-hidden="true"][tabindex="-1"]');
      if (companion) return companion.required;
      if (box.querySelectorAll('[role="combobox"]').length > 1) return false;
    }
    return false;
  };
  // The visible text of a choice (radio or checkbox): its <label> text, else the text in the box around it that holds no
  // other field (LinkedIn puts "Yes" in a <p> beside the input, and the question in the input's aria-label).
  const shownText = (el, type) => {
    if (type !== 'radio' && type !== 'checkbox') return '';
    const labelled = Array.from(el.labels || []).map(textOf).join(' ').trim();
    if (labelled) return labelled;
    let box = el.parentElement, best = '';
    for (let depth = 0; box && depth < 3; depth += 1, box = box.parentElement) {
      if (box.querySelectorAll(FIELD).length > 1) break;
      best = textOf(box) || best;
    }
    return best;
  };
  // Checkboxes with no name and no label of their own, each followed by its text (LinkedIn): the ones inside one box are one
  // question. The box carries a marker for this read, so group_controls can put them together.
  const groupKey = (el, type, own) => {
    if (type !== 'checkbox' || el.getAttribute('name') || own) return '';
    const box = choiceBox(el);
    if (!box) return '';
    if (!box.getAttribute('data-jobbot-group')) box.setAttribute('data-jobbot-group', token + '-g' + out.length);
    return box.getAttribute('data-jobbot-group');
  };
  const skip = new Set(['hidden', 'submit', 'button', 'reset', 'image']);
  const out = [];
  Array.from(scope.querySelectorAll(FIELD)).forEach((el, i) => {
    const tag = el.tagName.toLowerCase();
    const type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : tag;
    if (skip.has(type) || el.disabled) return;
    // A react-select's hidden companion (aria-hidden, out of the tab order) only carries the widget's `required` flag for
    // the browser; it is not a question of its own. Its flag is read from the combobox beside it (comboRequired).
    if (type !== 'file' && el.getAttribute('aria-hidden') === 'true' && el.tabIndex < 0) return;
    // A visually hidden file input (the page shows an 'Upload' button instead) still counts when its own container is drawn.
    // A file input inside a hidden step does not: its container is not drawn either.
    const drawn = (node) => node.getClientRects().length > 0;
    if (!drawn(el) && !(type === 'file' && el.parentElement && drawn(el.parentElement))) return;
    const own = ownLabel(el);
    const above = questionAbove(el);
    const group = groupOf(el) || textOf(above);
    const nearby = nearbyNode(el);
    const nearbyText = textOf(nearby);
    let filled;
    if (type === 'checkbox' || type === 'radio') filled = el.checked;
    else if (type === 'file') filled = el.files.length > 0;
    else if (tag === 'select') filled = el.selectedIndex >= 0 && el.options[el.selectedIndex].value !== '';
    else filled = el.value.trim() !== '';
    out.push({
      i, tag, type, role: el.getAttribute('role') || (el.getAttribute('aria-autocomplete') ? 'combobox' : ''),
      name: el.getAttribute('name') || '', id: el.id || '',
      value: el.value || '', label: own, shown: shownText(el, type), group, nearby: nearbyText, filled, sel: handleOf(el, tag, type, i),
      gkey: groupKey(el, type, own),
      required: el.required || el.getAttribute('aria-required') === 'true' || comboRequired(el) || requiredMarked(el, nearby)
        || /[*\u2731]/.test([own, group, nearbyText].join(' ')),
      options: tag === 'select' ? Array.from(el.options).filter((o) => o.value !== '' && !o.disabled).map((o) => clean(o.textContent)) : [],
    });
  });
  return out;
}"""


# --- the browser session ---------------------------------------------------------------------------


def profile_dir(route: str) -> Path:
    """The persistent profile of a route that keeps a login: data/browser/<route>/. Resolved at call time."""
    return config.DATA_DIR / "browser" / route


def state_file(route: str) -> Path:
    """The cookies saved at the end of a sign-in, session cookies included: data/browser/<route>.state.json."""
    return config.DATA_DIR / "browser" / f"{route}.state.json"


def save_state(route: str, context: Any) -> None:
    """Save the context's cookies, so the next run starts signed in even where the site uses session cookies."""
    path = state_file(route)
    path.parent.mkdir(parents=True, exist_ok=True)
    context.storage_state(path=str(path))
    path.chmod(0o600)


class Session:
    """One browser for one route. persistent=True keeps cookies and sign-ins in the route's profile folder."""

    def __init__(self, route: str, *, persistent: bool, headless: bool = True) -> None:
        self.route = route
        self.persistent = persistent
        self.headless = headless
        self.page: Page | None = None
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None

    def start(self) -> Page:
        options = {"headless": self.headless, "locale": LOCALE, "timezone_id": TIMEZONE, "viewport": VIEWPORT, "user_agent": USER_AGENT}
        try:
            self._playwright = sync_playwright().start()
            if self.persistent:
                folder = profile_dir(self.route)
                folder.mkdir(parents=True, exist_ok=True)
                self._context = self._playwright.chromium.launch_persistent_context(str(folder), **options)
                saved = state_file(self.route)
                if saved.exists():  # session cookies (Reed's sign-in) are not kept by the profile itself
                    with contextlib.suppress(Exception):
                        self._context.add_cookies(json.loads(saved.read_text())["cookies"])
            else:
                self._browser = self._playwright.chromium.launch(headless=self.headless)
                self._context = self._browser.new_context(**{key: value for key, value in options.items() if key != "headless"})
        except Exception as exc:
            self.close()
            raise JobBotError(f"{self.route}: the browser did not start ({INSTALL_HINT}): {str(exc).splitlines()[0][:200]}") from exc
        self._context.set_default_timeout(ACTION_TIMEOUT_MS)
        self._context.set_default_navigation_timeout(NAVIGATION_TIMEOUT_MS)
        self.page = self._context.pages[0] if self._context.pages else self._context.new_page()
        return self.page

    def close(self) -> None:
        """Close the window and the browser, first saving a persistent route's cookies. Safe to call twice, and after a
        failed start."""
        if self.persistent and self._context is not None:
            with contextlib.suppress(Exception):
                save_state(self.route, self._context)
        for closing in (self._context, self._browser):
            if closing is not None:
                with contextlib.suppress(Exception):
                    closing.close()
        if self._playwright is not None:
            with contextlib.suppress(Exception):
                self._playwright.stop()
        self.page = self._context = self._browser = self._playwright = None


# Cookie banners that sit over the form and take its clicks. Only an accept button is pressed, never "manage" or
# "settings", so no consent screen with more choices is opened.
COOKIE_ACCEPT = (
    "#onetrust-accept-btn-handler",
    "#truste-consent-button",
    "button#accept-recommended-btn-handler",
    "[data-testid='uc-accept-all-button']",
    "#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll",
    "#CybotCookiebotDialogBodyButtonAccept",
)
COOKIE_ACCEPT_TEXT = re.compile(r"^\s*(accept( all)?( cookies)?|allow all( cookies)?|i accept|agree|got it)\s*$", re.IGNORECASE)


def dismiss_cookie_banner(page: Page) -> bool:
    """Press a visible cookie banner's accept button, if there is one. True when one was pressed."""
    for selector in COOKIE_ACCEPT:
        button = page.locator(selector).first
        with contextlib.suppress(Exception):
            if button.count() and button.is_visible():
                button.click(timeout=2000)
                return True
    with contextlib.suppress(Exception):
        banner = "[id*='cookie' i] button, [class*='cookie' i] button, [id*='consent' i] button, [class*='consent' i] button"
        button = page.locator(banner).filter(has_text=COOKIE_ACCEPT_TEXT).first
        if button.count() and button.is_visible():
            button.click(timeout=2000)
            return True
    return False


def settle(page: Page) -> None:
    """Wait for the page to go quiet after a navigation or a click, then clear a cookie banner that would take the
    form's clicks. A page that never goes quiet is not an error here."""
    with contextlib.suppress(PlaywrightTimeout):
        page.wait_for_load_state("networkidle", timeout=SETTLE_NETWORK_MS)
    page.wait_for_timeout(SETTLE_MS)
    if dismiss_cookie_banner(page):
        page.wait_for_timeout(SETTLE_MS)


def screenshot_page(page: Page, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(path), full_page=True)


def page_evidence(page: Page) -> dict[str, Any]:
    """What the page says after a submit: its address, title and the start of its text. Plain data for the run record."""
    try:
        text = page.inner_text("body", timeout=ACTION_TIMEOUT_MS)
    except PlaywrightTimeout:
        text = ""
    return {"url": page.url, "title": page.title()[:200], "text": " ".join(text.split())[:EVIDENCE_TEXT]}


def sign_in(route: str, start_url: str, done: Callable[[str], bool], *, headless: bool = False) -> None:
    """Open the site's sign-in page in a visible browser for the owner to sign in by hand, once. Finished when the page has
    stayed on a signed-in address (`done(url)`) for a few seconds, so the site has stored its session, or when the owner
    closes the window. The address is polled rather than awaited: sign-in pages redirect several times, which interrupts
    a navigation wait."""
    session = Session(route, persistent=True, headless=headless)
    try:
        page = session.start()
        with contextlib.suppress(PlaywrightTimeout):  # a slow or redirecting sign-in page still opens for the owner
            page.goto(start_url, wait_until="commit")
        steady = 0
        for _ in range(LOGIN_TIMEOUT_MS // 1000):
            if page.is_closed():
                return  # the owner closed the window: the profile keeps whatever the site stored
            try:
                page.wait_for_timeout(1000)
                steady = steady + 1 if done(page.url) else 0
            except Exception:
                if page.is_closed():
                    return
                steady = 0
            if steady >= LOGIN_STEADY_S:
                return
        raise JobBotError(f"{route}: sign-in was not finished within ten minutes; run `jobbot apply --login {route}` again")
    except JobBotError:
        raise
    except Exception as exc:
        raise JobBotError(f"{route}: the sign-in window failed: {str(exc).splitlines()[0][:200]}") from exc
    finally:
        if session._context is not None:
            with contextlib.suppress(Exception):
                save_state(route, session._context)
        session.close()


# --- finding things on a page ----------------------------------------------------------------------


def host_is(url: str, hosts: Iterable[str]) -> bool:
    """True when the URL's host is one of `hosts` or a subdomain of one. Matched on the host only, never on a substring."""
    host = (urlparse(url).hostname or "").lower()
    return any(host == name or host.endswith("." + name) for name in hosts)


def with_path_suffix(url: str, segment: str) -> str:
    """The URL with `segment` appended to its path (a trailing slash in `segment` is kept), unless the path already ends there."""
    parts: ParseResult = urlparse(url)
    path = parts.path.rstrip("/")
    if path.split("/")[-1] == segment.strip("/"):
        return url
    return urlunparse(parts._replace(path=f"{path}/{segment}"))


def name_pattern(names: Iterable[str]) -> re.Pattern[str]:
    """An accessible name matched whole and without case. Each name is a regular expression fragment."""
    return re.compile("^(?:" + "|".join(names) + ")$", re.IGNORECASE)


def visible_control(scope: Any, names: Iterable[str], roles: Iterable[str] = ("button",)) -> Locator | None:
    """The first visible button (or link, for roles that include it) whose name matches, or None."""
    pattern = name_pattern(names)
    for role in roles:
        found = scope.get_by_role(role, name=pattern)
        for index in range(min(found.count(), MAX_CANDIDATES)):
            if found.nth(index).is_visible():
                return found.nth(index)
    return None


def refuse_if_signed_out(route: str, url: str, marks: Iterable[str]) -> None:
    """Raise when the page we landed on is a sign-in page (its path holds one of `marks`), with the one command that fixes it."""
    path = urlparse(url).path.lower()  # Reed writes /account/SignIn
    if any(mark.lower() in path for mark in marks):
        raise JobBotError(f"{route}: the site asks for a sign-in: run `jobbot apply --login {route}` once, then retry")


def narrowed(root: Any, selector: str) -> Any:
    """The first element matching `selector` inside `root`, or `root` itself when there is none yet."""
    found = root.locator(selector)
    return found.first if found.count() else root


# --- reading and filling a form --------------------------------------------------------------------

_TRAILING_MARK = re.compile(r"\s*(\*|\u2731|\(required\)|\(optional\))\s*$", re.IGNORECASE)


def clean_label(text: str | None) -> str:
    """A question as a person reads it: white space collapsed, a trailing required mark removed, bounded."""
    label = " ".join((text or "").split())
    previous = None
    while label != previous:
        previous, label = label, _TRAILING_MARK.sub("", label).strip()
    return label[:MAX_LABEL]


def _compact(text: str) -> str:
    """Only the letters and digits, lower case: "United Kingdom +44" and "United Kingdom+44" are the same option."""
    return re.sub(r"[^0-9a-z]", "", text.lower())


def _tick(box: Locator) -> None:
    """Tick a radio button or checkbox. Many sites hide the real input under a styled label, which takes the click: then
    the input's label is clicked instead, and the input is checked to be ticked."""
    try:
        box.check(timeout=4000)
        return
    except PlaywrightTimeout:
        pass
    box_id = box.get_attribute("id")
    label = box.page.locator(f'label[for="{box_id}"]') if box_id else box.locator("xpath=ancestor::label[1]")
    if label.count():
        label.first.click()
    else:
        box.check(force=True)
    # The site may redraw the input after the click (a new id), so the old locator can no longer answer. A route that walks
    # steps re-reads the page and stops on a required answer that is still blank, so a lost locator is not an error here.
    with contextlib.suppress(PlaywrightTimeout):
        if not box.is_checked(timeout=2000):
            box.check(force=True, timeout=2000)


def _loose(text: str) -> str:
    return " ".join(text.strip().lower().split()).rstrip(".")


def kind_of(field: dict[str, Any]) -> str:
    """The FormQuestion kind of one raw field. A combobox widget lists its options only when it is open, so it reads as a
    select with no options: the engine leaves it for a person rather than typing into it."""
    if field["tag"] == "select":
        return "select"
    if field["tag"] == "textarea":
        return "textarea"
    if field["role"] == "combobox":
        return "select"
    if field["type"] == "file":
        return "file"
    if field["type"] in ("radio", "checkbox", "number", "date"):
        return field["type"]
    return "text"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60]


@dataclass
class Control:
    """One question on the page and the field(s) that answer it. `selectors` are the stable handles of those fields (see
    READ_FIELDS): one per field, and for a radio group or a checkbox list one per option, in option order."""

    question: FormQuestion
    selectors: list[str]
    filled: bool = False
    combobox: bool = False  # a typeahead or a react-select style widget: opened, then an option is clicked or picked by typing


def group_controls(fields: list[dict[str, Any]]) -> list[Control]:
    """Pure: raw fields (from READ_FIELDS) grouped into questions. Radio buttons and checkboxes sharing a name are one question."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for field in fields:
        if field["type"] in ("radio", "checkbox") and field["name"]:
            key = f"{field['type']}:{field['name']}"
        elif field["type"] == "checkbox" and field.get("gkey"):
            key = f"checkbox:box:{field['gkey']}"
        else:
            key = f"field:{field['i']}"
        groups.setdefault(key, []).append(field)
    taken: set[str] = set()
    controls = []
    for members in groups.values():
        question = _question(members, taken)
        controls.append(
            Control(
                question,
                [member["sel"] for member in members],
                any(member["filled"] for member in members),
                combobox=members[0]["role"] == "combobox",
            )
        )
    return controls


def _question(members: list[dict[str, Any]], taken: set[str]) -> FormQuestion:
    first = members[0]
    kind = kind_of(first)
    grouped = kind == "radio" or (kind == "checkbox" and len(members) > 1)
    options: list[str] = []
    if kind == "select":
        options = [clean_label(option) for option in first["options"]]
    elif grouped:
        options = [clean_label(member["label"] or member["value"]) for member in members]
        shown = [clean_label(member.get("shown") or "") for member in members]
        if len(members) > 1 and len(set(options)) == 1 and all(shown) and len(set(shown)) == len(shown):
            # Every input carries the question as its label (LinkedIn): the options are the texts shown beside them,
            # and the shared label is the question.
            options = shown
            first = {**first, "group": first["group"] or first["label"]}
    order = (first["group"], first["nearby"], first["label"]) if grouped else (first["label"], first["nearby"], first["group"])
    asked = next((text for text in order if text), "")
    label = clean_label(asked or first["name"] or first["id"] or "question")
    base = first["name"] or first["id"] or _slug(label if asked else "") or f"field-{first['i']}"
    question_id, number = base, 2
    while question_id in taken:  # two fields may share a name: keep the id unique within the form
        question_id, number = f"{base}-{number}", number + 1
    taken.add(question_id)
    return FormQuestion(question_id, label, kind, options, any(member["required"] for member in members))


def _option_position(question: FormQuestion, value: str) -> int:
    for position, option in enumerate(question.options):
        if _loose(option) == _loose(value):
            return position
    raise JobBotError(f"{question.label[:80]!r}: {value!r} is not one of the form's options")


def _truthy(value: str) -> bool:
    return _loose(value) in ("yes", "true", "on", "1", "agree", "i agree")


def typeahead_choice(texts: list[str], typed: str, preferred: tuple[str, ...] = TYPEAHEAD_PREFERENCES) -> int | None:
    """The position of the option to pick from a typeahead's list: the first one that holds a preferred word (in preference
    order), else the first one that holds what was typed, else None. Pure, so the choice is tested without a browser."""
    for word in preferred:
        for position, text in enumerate(texts):
            if word.lower() in text.lower():
                return position
    for position, text in enumerate(texts):
        if typed and typed.lower() in text.lower():
            return position
    return None


def typeahead_attempts(value: str) -> list[str]:
    """What to type into a typeahead, in order: the whole value, then each comma part from the narrowest (first) one, so
    a list of cities finds the city and a list that holds only countries still finds "United Kingdom". A "prefer not to say" answer is also
    tried as its first two words, since sites word it differently."""
    attempts = [value.strip()]
    parts = [part.strip() for part in value.split(",") if part.strip()]
    if len(parts) > 1:
        attempts += parts
    if re.match(r"(?i)(prefer not|i don.t wish|decline)", value.strip()):
        attempts += ["Prefer not", "Decline", "I don't wish"]
    return list(dict.fromkeys(attempts))


class Form:
    """The fields of one form, or one step of it. read() finds them; fill() puts answers into them by question id."""

    def __init__(self) -> None:
        self.scope: Any = None
        self.controls: dict[str, Control] = {}

    def read(self, scope: Any) -> list[FormQuestion]:
        """The questions in `scope` (a page, a frame or a form element), in document order. A combobox's options are read by
        opening it; a typeahead lists none until something is typed, so its question has no options and is filled by typing."""
        self.scope = scope
        self.controls = {control.question.id: control for control in group_controls(scope.evaluate(READ_FIELDS))}
        for control in self.controls.values():
            if control.combobox and control.question.kind == "select":
                control.question.options = self._read_options(control)
        return [control.question for control in self.controls.values()]

    def fill(self, answers: list[Answer], cv_path: Path | None) -> list[FormQuestion]:
        """Put each answer into the field of its question. Returns the questions whose answer did not go in, so the caller
        can leave them for a person. An answer for a question this form does not have is an error."""
        unfilled: list[FormQuestion] = []
        for answer in answers:
            control = self.controls.get(answer.question_id)
            if control is None:
                raise JobBotError(f"the form has no field for question {answer.question_id!r}")
            if self._fill_one(control, answer.value, cv_path):
                control.filled = True
            else:
                unfilled.append(control.question)
        return unfilled

    def _field(self, control: Control, position: int = 0) -> Locator:
        """The field behind one selector. Exactly one must match: a handle that finds nothing means the form changed."""
        found = self.scope.locator(control.selectors[position])
        if found.count() != 1:
            raise JobBotError(f"{control.question.label[:80]!r}: its field is no longer on the page, so nothing was sent")
        return found.first

    def _fill_one(self, control: Control, value: str, cv_path: Path | None) -> bool:
        question = control.question
        if question.kind == "file":
            if cv_path is None:
                return False
            field = self._field(control)
            if field.evaluate("element => element.tagName === 'INPUT' && element.type === 'file'") is not True:
                raise JobBotError(f"{question.label[:80]!r}: the field found for this file question is not a file input")
            field.set_input_files(str(cv_path))
        elif question.kind in ("text", "textarea", "number", "date"):
            self._field(control).fill(value)
        elif question.kind == "select" and control.combobox:
            return self._fill_combobox(control, value)
        elif question.kind == "select":
            if not question.options:
                raise JobBotError(f"{question.label[:80]!r}: this drop-down has no options the route can pick from")
            position = _option_position(question, value)
            self._field(control).select_option(label=question.options[position])
        elif question.kind == "radio" or (question.kind == "checkbox" and question.options):
            _tick(self._field(control, _option_position(question, value)))
        elif question.kind == "checkbox":
            if not _truthy(value):
                return False
            _tick(self._field(control))
        return True

    # --- comboboxes: react-select style (options read by opening) and typeahead (options found by typing) ---

    def _option_roots(self) -> list[Any]:
        """Where an open list may be: inside the form, or (a list drawn in a portal, as Ashby does) anywhere on its page."""
        page = getattr(self.scope, "page", None)
        return [self.scope] + ([page] if page is not None and page is not self.scope else [])

    def _visible_options(self) -> list[Locator]:
        for root in self._option_roots():
            found = root.locator(OPTION)
            shown = [found.nth(position) for position in range(found.count()) if found.nth(position).is_visible()]
            if shown:
                return shown
        return []

    def _wait_for_options(self) -> list[Locator]:
        """The visible options, waiting briefly for a list that is still opening. Empty when none appear."""
        root = self._option_roots()[-1]
        with contextlib.suppress(PlaywrightTimeout):
            root.locator(OPTION).first.wait_for(state="visible", timeout=OPTION_WAIT_MS)
        return self._visible_options()

    def _read_options(self, control: Control) -> list[str]:
        """Open the widget, read its option list, and close it with Escape. Escape only when a list opened: on a page with a
        modal, Escape with nothing open would close the modal."""
        field = self._field(control)
        field.click()
        texts: list[str] = []
        options = self._wait_for_options()
        for option in options:
            text = clean_label(option.inner_text())
            if text and text not in texts:
                texts.append(text)
        if options:
            field.press("Escape")
        return texts

    def _shows(self, field: Locator, text: str) -> bool:
        """Whether the widget now shows `text`: its input value, or the visible text of its container."""
        shown = field.evaluate(SHOWN_TEXT)
        if _loose(text) in _loose(shown) or _compact(text) in _compact(shown):
            return True
        # A widget that shows a short form of the pick (a phone country shows "+44" for "United Kingdom +44").
        brief = _compact(shown)
        return len(brief) >= 2 and brief in _compact(text)

    def _fill_combobox(self, control: Control, value: str) -> bool:
        """Put one option into a combobox. With known options, click the one that matches. Without (a typeahead), type the
        value, wait for the list, pick the best option, and check that the widget shows it. False when that cannot be done."""
        question = control.question
        field = self._field(control)
        field.click()
        if question.options:
            # A long list draws only the options that fit, so when the one wanted is not shown, type to narrow it and look again.
            for narrow in (None, value, value.split("+")[0].strip()):
                if narrow:
                    field.fill("")
                    field.press_sequentially(narrow, delay=20)
                    self._wait_for_options()
                for option in self._visible_options():
                    text = clean_label(option.inner_text())
                    if _loose(text) == _loose(value) or _compact(text) == _compact(value):
                        option.click()
                        return self._shows(field, text)
            field.press("Escape")
            field.fill("")
            return False
        for typed in typeahead_attempts(value):
            field.fill("")
            field.press_sequentially(typed, delay=30)
            field.page.wait_for_timeout(TYPEAHEAD_PAUSE_MS)
            options = self._wait_for_options()
            texts = [clean_label(option.inner_text()) for option in options]
            position = typeahead_choice(texts, typed)
            if position is not None:
                options[position].click()
                return self._shows(field, texts[position])
        field.press("Escape")
        field.fill("")  # the typed text is not an answer: take it back out of the field
        return False


# --- the route base class --------------------------------------------------------------------------


class FormRoute:
    """A route that drives one application form in Chromium. Subclasses set `name`, `hosts` and `submit_names`, and override
    `navigate()`, `scope()`, `accepts()` or `leave()` where their flow differs.

    The apply manager calls open, read_questions, fill, screenshot, submit_button_found, submit (after its gates) and close.
    """

    name = ""
    hosts: tuple[str, ...] = ()
    apply_types: tuple[str, ...] = ()
    persistent = False  # True keeps the browser profile in data/browser/<name>/ (a route whose site needs a sign-in)
    submit_names: tuple[str, ...] = ("Submit application",)  # regular expression fragments for the whole button name

    def __init__(self, *, hosts: tuple[str, ...] | None = None) -> None:
        if hosts is not None:
            self.hosts = tuple(hosts)  # a test points a route at a local server through this
        self.session: Session | None = None
        self.form = Form()

    # detection

    def detect(self, url: str) -> bool:
        return host_is(url, self.hosts) and self.accepts(urlparse(url))

    def accepts(self, parts: ParseResult) -> bool:
        """Path rules on top of the host: a job board serves more than its advert pages on the same host."""
        return True

    # the page

    @property
    def page(self) -> Page:
        if self.session is None or self.session.page is None:
            raise JobBotError(f"{self.name}: the browser is not open")
        return self.session.page

    def open(self, job: StoredJob) -> None:
        self.session = Session(self.name, persistent=self.persistent)  # headless: only the sign-in step shows a window
        self.session.start()
        self.navigate(job.route_url or "")

    def navigate(self, url: str) -> None:
        """Go to the form. Routes override this to add the URL suffix or the click that opens the form."""
        self.page.goto(url, wait_until="commit")  # a slow page still opens; its content is waited for below
        with contextlib.suppress(PlaywrightTimeout):
            self.page.wait_for_load_state("domcontentloaded", timeout=NAVIGATION_TIMEOUT_MS * 2)
        settle(self.page)

    def scope(self) -> Any:
        """Where the form's fields are: the page, a frame or a form element. Routes narrow it when a page has other fields."""
        return self.page

    def read_questions(self) -> list[FormQuestion]:
        return self.form.read(self.scope())

    def fill(self, answers: list[Answer], cv_path: Path | None) -> list[FormQuestion]:
        unfilled = self.form.fill(answers, cv_path)
        if self.submit_button() is None:
            raise JobBotError(f"{self.name}: no submit button ({' / '.join(self.submit_names)}) on the form: nothing was sent")
        return unfilled

    _last_shot: Path | None = None

    def screenshot(self, path: Path) -> None:
        screenshot_page(self.page, path)
        self._last_shot = path

    # submitting

    def submit_scope(self) -> Any:
        return self.scope()

    def submit_button(self) -> Locator | None:
        return visible_control(self.submit_scope(), self.submit_names)

    def submit_button_found(self) -> bool:
        return self.submit_button() is not None

    def submit(self) -> dict[str, Any]:
        """Click the submit button once and return what the page says. Only the apply manager calls this, after its gates."""
        button = self.submit_button()
        if button is None:
            raise JobBotError(f"{self.name}: no submit button on the form: nothing was sent")
        button.click()
        settle(self.page)
        self.page.wait_for_timeout(3000)  # a thank-you message is often drawn after the network goes quiet
        evidence = page_evidence(self.page)
        confirmed = CONFIRMATION.search(evidence["text"])
        evidence["confirmed"] = bool(confirmed)
        challenge = self.page.locator('iframe[title*="challenge" i], iframe[src*="recaptcha/api2/bframe"], iframe[src*="hcaptcha"]')
        evidence["captcha"] = any(challenge.nth(i).is_visible() for i in range(challenge.count()))
        # Greenhouse (and others) may email a security code and wait for it before the application counts.
        evidence["email_code"] = bool(EMAIL_CODE.search(evidence["text"])) and not evidence["confirmed"]
        try:
            evidence["form_still_open"] = self.submit_button() is not None  # the site refused it (a required field, say)
        except Exception:
            evidence["form_still_open"] = False
        evidence["confirmation"] = confirmed.group(0) if confirmed else ""
        if self._last_shot is not None:
            with contextlib.suppress(Exception):
                after = self._last_shot.with_name("after-submit.png")
                screenshot_page(self.page, after)
                evidence["screenshot"] = str(after)
        return evidence

    # closing

    def leave(self) -> None:
        """Back out of the form without sending it (a dialog to dismiss). The base route has nothing to back out of."""

    def close(self) -> None:
        try:
            if self.session is not None and self.session.page is not None:
                self.leave()
        except Exception as exc:  # cleanup only: a dialog that will not close must not hide the run's result
            log.debug("%s: leaving the form failed: %s", self.name, str(exc)[:120])
        finally:
            if self.session is not None:
                self.session.close()
                self.session = None
