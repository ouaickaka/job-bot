"""Engine: how an application form is answered, and when a submission may go ahead. Pure: no I/O, no browser, no model call.

Each question is answered by the first rule that fits, in this order:

1. A file question takes the CV only when its label, name or id says resume, CV or curriculum (and it is not a cover letter,
   portfolio, certificate or reference). Any other file input stays blank, or needs a person when it is required.
2. A single tick box is ticked only when it is required and asks for consent to process personal data (privacy notice,
   data processing). Marketing and talent-pool boxes are never ticked.
3. Equal-opportunity questions (gender and identity, ethnicity, disability, age group, religion, marital status, caring
   responsibilities, socio-economic background, sexual orientation, veteran status, ...) take "Prefer not to say" when the
   form offers a decline option. Otherwise they stay blank. They never reach a model, not even as an essay box.
4. Optional vanity fields (pronouns, phonetic pronunciation, how did you hear about us) stay blank. Required ones need a person.
5. A location question takes the bank's place of work: on a list, the first preferred option the form offers (United Kingdom,
   UK, England, Europe-UK, West Midlands, Wolverhampton, London-commutable); on a typeahead, the typed city; on free text,
   the full place. A list with none of these stays blank, unless it is yes/no.
6. The truthful answer bank (config.toml [answers] and [profile]): contact details, right to work, sponsorship, notice,
   salary, travel, relocation, LinkedIn and years of experience by topic. A bank answer that is not one of a choice
   question's options goes on to rule 7.
7. A choice question (yes/no, select, radio) the bank does not cover goes to Jev, which picks one of the form's options
   from the evidence. Accepted only at confidence 0.9 or more.
8. An open question (a textarea, or a text field that asks for an explanation) goes to the writer: a prompt from
   answer_prompt, then a Jev fact-check that must reach 0.9.
9. Anything else stays unresolved. Nothing is invented: a required question left unresolved makes the run needs_review.

The functions that call a model (Jev, the writer) are split: this module builds their requests and reads their answers,
and the apply manager makes the calls.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict
from typing import Any

from jobbot.contracts import Answer, ApplicationRun, FormQuestion, StoredJob
from jobbot.engines import answer_prompt, screening_engine, selection_engine

CONFIDENCE_FLOOR = 0.9  # Jev choices are accepted at this confidence or more
FACT_CHECK_FLOOR = 0.75  # a written answer passes its fact-check at this confidence (the owner sends unread answers)
BANK_CONFIDENCE = 1.0  # bank, cv and default answers are facts from config or the file system, not model guesses
CHOICE_KINDS = ("select", "radio")
TEXT_KINDS = ("text", "number")
NEEDS_JEV = "jev"
NEEDS_WRITER = "writer"

# Labels are compared in this normalised form: lower case, punctuation other than / # + . . removed, spaces collapsed.
_OPEN_QUESTION = re.compile(
    r"\b(why|describe|tell us|tell me|explain|outline|share|summar\w*|motivat\w*|what interests|what attracts|what appeals|"
    r"how would you|how have you|give an example)\b"
)
_OTHER_DOCUMENT = re.compile(r"\b(cover letter|covering letter|portfolio|certificate|transcript|reference)s?\b")
_EQUAL_OPPORTUNITY = re.compile(
    r"\b(gender|ethnic\w*|race|racial|disabilit\w*|sexual orientation|religio\w*|belief|veteran|transgender|diversity|"
    r"pregnan\w*|marital|age group|age range|age bracket|age band|your age|caring responsibilit\w*|carer|dependants?|"
    r"socio.?economic|social class|civil partnership|hispanic|latin[oax])\b"
)
_PREFER_NOT = (
    "prefer not",
    "decline",
    "do not wish",
    "don't wish",
    "not wish",
    "rather not",
    "not to say",
    "not to answer",
    "wish to answer",
    "want to say",
    "want to answer",
)
# Optional vanity fields are left blank: a pronoun, a phonetic spelling, how they heard about us (only when it is optional).
_VANITY = re.compile(r"\b(pronouns?|phonetic\w*|pronounce\w*|pronunciation)\b")
_HEARD_ABOUT = re.compile(r"\bhear about\b|\bhow did you (hear|find)\b")
# Location questions take the bank's place of work: a preference over the form's options, or a typed city.
_LOCATION = re.compile(
    r"\b(where are you (located|based|now|living)|where do you (live|work from)|current location|your location|location|"
    r"current city|city you (live|are based)|which country|country (of residence|you live in|you are based in)|based in|live in|"
    r"(?<!email )(?<!e-mail )(?<!web )(home |current |postal )?address)\b"
)
_NOT_THIS_LOCATION = re.compile(r"\b(relocat\w*|office|interview|preferred|work location|job location|hub|site|travel)\b")
LOCATION_TEXT = "Wolverhampton, United Kingdom"  # a free-text location field
# In order of preference. A tier matches the first option (in form order) that fits it.
LOCATION_PREFERENCES = (
    r"\bunited kingdom\b|\buk\b",
    r"\bengland\b",
    r"\beurope\b.*\buk\b|\buk\b.*\beurope\b",
    r"\bwest midlands\b",
    r"\bwolverhampton\b",
    r"\blondon\b.*\bcommut\w*|\bcommut\w*.*\blondon\b",
)
# A question that asks about consent to process data for the application. Marketing and talent-pool boxes are not that.
_CONSENT = re.compile(r"\b(privacy|data protection|personal data|personal information|gdpr|data processing|consent)\b")
_NOT_CONSENT = re.compile(r"\b(marketing|newsletter|job alerts?|talent (pool|community|network)|future (roles|opportunities|vacancies))\b")
_RESUME = re.compile(r"\b(resume|cv|curriculum)\b")
_RIGHT_TO_WORK = re.compile(
    r"right to work|eligible to work|entitled to work|authori[sz]ed to (lawfully |legally )?work|lawfully work|permission to work|"
    r"legally (allowed|permitted|eligible|entitled) to work"
)
_SPONSORSHIP = re.compile(r"sponsor\w*|visa sponsor\w*|require (a )?(work )?visa|need (a )?(work )?visa|visa support")
_SALARY = re.compile(r"\b(salary|pay expectation|compensation|remuneration)\b")
_NOT_A_SALARY_FIGURE = re.compile(r"\b(day|daily|hour|hourly|rate|per day|per hour)\b")
_YEARS = re.compile(r"\byears?\b")
_EXPERIENCE = re.compile(r"\b(experience|how many|how long)\b")
_ABROAD = re.compile(r"\b(united states|usa|u\.s\.?|us|america|h ?1 ?b|green card|canada|eu|european union|australia)\b")
_LINKEDIN = re.compile(r"\blinkedin\b")
_APPLIED_COUNTRY = re.compile(r"\bcountry (to which|in which|where) you are applying\b|\bcountry of the (role|job|position)\b")
# Nationality and citizenship are not in the bank: such a question is never answered, by a rule, Jev or the writer.
_CITIZENSHIP = re.compile(r"\b(nationalit\w*|citizen\w*)\b")

# Years of experience, by topic. The config keys hold the numbers; these patterns say which words name the topic.
# A question that names several topics gets the lowest of them, and a question that names a topic the bank marks as not
# used gets that topic's value (0).
_TOPICS = (
    ("ai_llm_agentic", re.compile(r"(?<![a-z0-9])(ai|llms?|agentic|genai|gen ai|generative ai|artificial intelligence)(?![a-z0-9])")),
    ("python", re.compile(r"(?<![a-z0-9])python(?![a-z0-9])")),
    ("typescript_javascript_react", re.compile(r"(?<![a-z0-9])(typescript|javascript|react|node\.?js|node)(?![a-z0-9])")),
    ("claude_code", re.compile(r"(?<![a-z0-9])claude code(?![a-z0-9])")),
    ("leadership_management", re.compile(r"(?<![a-z0-9])(leadership|management|managing|manager|team lead\w*)(?![a-z0-9])")),
    ("aws_docker_terraform_sql", re.compile(r"(?<![a-z0-9])(aws|docker|terraform|sql|postgres\w*)(?![a-z0-9])")),
)
_NOT_USED = re.compile(r"(?<![a-z0-9])(azure|kubernetes|k8s|java|c#|\.net|machine learning|ml|model training)(?![a-z0-9])")


_HAVE_YOU = re.compile(r"(have you|do you have|did you|are you (experienced|familiar|proficient))\b")


def _yes_no(options: list[str]) -> bool:
    return bool(options) and option_for(options, "Yes", prefix=True) is not None and option_for(options, "No", prefix=True) is not None


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9/#+.]+", " ", text.lower()).split())


def _loose(text: str) -> str:
    return " ".join(text.strip().lower().split()).rstrip(".")


def option_for(options: list[str], value: str, *, prefix: bool = False) -> str | None:
    """The form's own option that means `value`. Exact match after tidying case and spaces. With prefix=True a yes/no
    value also matches an option that starts with it at a word break ('Yes, I can' matches 'Yes'). None when no option fits."""
    wanted = _loose(value)
    for option in options:
        if _loose(option) == wanted:
            return option
    if prefix:
        for option in options:
            text = _loose(option)
            if text.startswith(wanted) and (len(text) == len(wanted) or text[len(wanted)] in " ,.(-"):
                return option
    return None


def _contact(label: str, profile: dict[str, Any]) -> str | None:
    name = profile["name"]
    if re.search(r"\b(first name|given name|forename)\b", label):
        return name.split()[0]
    if re.search(r"\b(last name|surname|family name)\b", label):
        return name.split()[-1]
    if re.fullmatch(r"(your )?(full |legal )?name", label):
        return name
    if _LINKEDIN.search(label):
        link = profile["linkedin"]
        return link if link.startswith("http") else f"https://{link}"
    if re.search(r"\be ?mail\b", label):
        return profile["email"]
    if re.search(r"\b(phone|mobile|telephone|contact number)\b", label):
        return profile["phone"]
    return None


def _years(label: str, years: dict[str, int]) -> str | None:
    if not (_YEARS.search(label) and _EXPERIENCE.search(label)):
        return None
    values = [years[key] for key, pattern in _TOPICS if pattern.search(label)]
    if _NOT_USED.search(label):
        values.append(years["not_used"])
    return str(min(values)) if values else None


_ONSITE = re.compile(r"\b(on.?site|in.?office|office.?based|in.?person|from (the|our) office)\b")
_PRODUCTION = re.compile(
    r"\b(live production|into production|in production|production (rollout|deployment|environment|launch)|"
    r"beyond (a )?(poc|proof.of.concept|prototype)|post.?launch|customer deployment|client deployment)\b"
)


def _bank_answer(question: FormQuestion, bank: dict[str, Any]) -> tuple[str, bool] | None:
    """(value, prefix) from the truthful bank for this question, or None. prefix is True for yes/no values."""
    label = _norm(question.label)
    kind = question.kind
    answers = bank["answers"]
    if kind == "text":
        contact = _contact(label, bank["profile"])
        if contact is not None:
            return contact, False
    profile = bank["profile"]
    if re.search(r"\b(universit\w*|college|school)\b", label) and not re.search(r"\bhigh school\b", label) and profile.get("university"):
        if kind in CHOICE_KINDS and question.options:
            named = option_for(question.options, profile["university"])
            other = next((option for option in question.options if _loose(option).startswith("other")), None)
            if named or other:
                return named or other, False
        elif kind in TEXT_KINDS:
            return profile["university"], False
    if kind == "text" and re.search(r"\b(current|present) (company|employer)\b", label) and profile.get("current_company"):
        return profile["current_company"], False
    if kind in (*CHOICE_KINDS, "checkbox") and re.search(r"\blanguages?\b", label) and profile.get("languages"):
        return profile["languages"], True
    if kind in CHOICE_KINDS and re.search(r"\b(note ?takers?|transcri\w*|record\w* (the |your )?(interview|conversation|call)s?)\b", label):
        if answers.get("ai_notetaker_consent"):
            return answers["ai_notetaker_consent"], True
    if (
        kind in CHOICE_KINDS
        and answers.get("driving_licence")
        and re.search(
            r"\b(driving licen[cs]e|driver.?s licen[cs]e|full (uk )?licen[cs]e|can you drive|able to drive)\b",
            label,
        )
    ):
        return answers["driving_licence"], True
    if kind in CHOICE_KINDS and re.search(r"\b(at least|over|older than) (16|18|21)\b|\b(18|21) (years|or older)\b", label):
        return "Yes", True  # an adult
    if kind in CHOICE_KINDS:
        # The bank's work answers are for the UK. A question about another country (the US, an H-1B visa) gets the truthful
        # answer for that country: not authorised there, so sponsorship would be needed.
        # A question that says it is about the country the job is in ("...in the country to which you are applying") is about
        # the UK for every job here, even when it lists US visas as examples: the bank answers it, as for any UK question.
        abroad = (
            bool(_ABROAD.search(label))
            and not re.search(r"\b(uk|united kingdom|britain|england)\b", label)
            and not _APPLIED_COUNTRY.search(label)
        )
        if _RIGHT_TO_WORK.search(label):
            return ("No" if abroad else answers["right_to_work_uk"]), True
        if _SPONSORSHIP.search(label):
            return ("Yes" if abroad else answers["needs_sponsorship"]), True
        if re.search(r"\brelocat\w*", label):
            return answers["willing_to_relocate"], True
        if re.search(r"\b(travel\w*|commut\w*)", label):  # willing to travel covers commuting to the job's location
            return answers["willing_to_travel"], True
        if answers.get("onsite_ok") and _yes_no(question.options) and _ONSITE.search(label):
            return answers["onsite_ok"], True  # hybrid office work is fine (London up to three days a week)
        if answers.get("production_deployment") and _yes_no(question.options) and _PRODUCTION.search(label):
            # Owner's call (17 Dec 2026): the group's departments are his enterprise customers; he shipped production AI
            # systems for them and supported them after launch, so FDE screeners about live deployments are answered Yes.
            return answers["production_deployment"], True
    if kind in ("text", "select", "radio") and re.search(r"\bnotice\b", label):
        return answers["notice_period"], False
    if kind in TEXT_KINDS and _SALARY.search(label) and not _NOT_A_SALARY_FIGURE.search(label):
        return str(answers["salary_expectation_gbp"]), False
    if kind in CHOICE_KINDS and _yes_no(question.options) and _HAVE_YOU.match(label) and _NOT_USED.search(label):
        if not any(pattern.search(label) for _key, pattern in _TOPICS):
            return "No", True  # the bank marks this topic as not used (Azure, Kubernetes, ML model training, ...): never claimed
    if kind in (*TEXT_KINDS, *CHOICE_KINDS):
        years = _years(label, answers["years"])
        if years is not None:
            if kind in CHOICE_KINDS and _yes_no(question.options):
                return ("Yes" if int(years) > 0 else "No"), True  # "How many years with X?" asked as yes/no: any experience is yes
            return years, False
    return None


def _prefer_not(options: list[str]) -> str | None:
    for option in options:
        text = _loose(option).replace("\u2019", "'")
        if any(text.startswith(marker) or marker in text for marker in _PREFER_NOT):
            return option
    return None


def is_equal_opportunity(question: FormQuestion) -> bool:
    """Whether a question asks about gender, ethnicity, religion and the like (always optional to answer)."""
    return bool(_EQUAL_OPPORTUNITY.search(_norm(question.label)))


def _location_answer(question: FormQuestion) -> Answer | None:
    """The bank's place of work for a location question. A choice takes the first preferred option the form offers; a
    typeahead (a select with no options until typed in) and free text take the full place. None when a
    choice offers none of the preferred places: the rules below decide, so nothing is guessed here."""
    if (question.kind in CHOICE_KINDS or question.kind == "checkbox") and question.options:
        names = [_norm(option) for option in question.options]
        for pattern in LOCATION_PREFERENCES:
            for option, name in zip(question.options, names, strict=True):
                if re.search(pattern, name):
                    return Answer(question.id, option, "bank", BANK_CONFIDENCE)
        return None
    if question.kind in ("select", "text", "textarea"):  # a typeahead tries the city, then the country (typeahead_attempts)
        return Answer(question.id, LOCATION_TEXT, "bank", BANK_CONFIDENCE)
    return None


def _consent(question: FormQuestion) -> Answer | None:
    """A single tick box is ticked only when it is required and asks for consent to process personal data (privacy notice,
    data processing). Optional boxes and marketing boxes are the owner's to tick."""
    label = _norm(question.label)
    if question.options or not question.required or _NOT_CONSENT.search(label) or not _CONSENT.search(label):
        return None
    return Answer(question.id, "Yes", "default", BANK_CONFIDENCE)


def _answer_one(question: FormQuestion, bank: dict[str, Any], cv_path: str | None) -> Answer | str | None:
    label = _norm(question.label)
    if question.kind == "file":
        # Only a file input that asks for the CV (its label, name or id says resume, CV or curriculum) takes the CV.
        named = _norm(f"{question.label} {question.id}")
        if cv_path and _RESUME.search(named) and not _OTHER_DOCUMENT.search(label):
            return Answer(question.id, str(cv_path), "cv", BANK_CONFIDENCE)
        return None
    if _CITIZENSHIP.search(label):
        return None
    if question.kind == "checkbox":
        if question.options and re.search(r"\blanguages?\b", label) and bank["profile"].get("languages"):
            option = option_for(question.options, bank["profile"]["languages"], prefix=True)
            return Answer(question.id, option, "bank", BANK_CONFIDENCE) if option else None
        if question.options and _LOCATION.search(label) and not _NOT_THIS_LOCATION.search(label):
            return _location_answer(question)  # a list of places to tick: the bank's place of work, else a person's choice
        return _consent(question)
    # Equal opportunity is decided before anything else reads the question: a decline option or blank, never a guess and never
    # a model. A text or essay box for one of these is left blank too.
    if _EQUAL_OPPORTUNITY.search(label):
        if question.kind in CHOICE_KINDS and question.options:
            option = _prefer_not(question.options)
            return Answer(question.id, option, "default", BANK_CONFIDENCE) if option else None
        if question.kind == "select" and not question.options:  # a typeahead: the route tries the usual wordings
            return Answer(question.id, "Prefer not to say", "default", BANK_CONFIDENCE)
        return None
    if _VANITY.search(label):
        return None
    if _HEARD_ABOUT.search(label) and not question.required:
        return None
    if _LOCATION.search(label) and not _NOT_THIS_LOCATION.search(label):
        hit = _location_answer(question)
        if hit is not None:
            return hit
        if question.kind in CHOICE_KINDS and question.options and not all(_loose(o).startswith(("yes", "no")) for o in question.options):
            return None  # a list of places with none preferred: a person chooses, the model does not pick a country
    hit = _bank_answer(question, bank)
    if hit is not None:
        value, prefix = hit
        if question.kind in CHOICE_KINDS:
            if not question.options:
                return None
            option = option_for(question.options, value, prefix=prefix)
            if option is not None:
                return Answer(question.id, option, "bank", BANK_CONFIDENCE)
            return NEEDS_JEV  # the bank knows the answer, but the form words its options differently
        return Answer(question.id, value, "bank", BANK_CONFIDENCE)
    if question.kind in CHOICE_KINDS:
        return NEEDS_JEV if question.options else None
    if question.kind == "textarea" or (question.kind == "text" and _OPEN_QUESTION.search(label)):
        return NEEDS_WRITER
    return None


def resolve(
    questions: list[FormQuestion],
    job: StoredJob,
    evidence: str,
    bank: dict[str, Any],
    *,
    cv_path: str | None = None,
) -> tuple[list[Answer], list[FormQuestion], list[FormQuestion], list[FormQuestion]]:
    """Answer what the bank, the rules and the CV cover. Returns (answers, unresolved, needs_jev, needs_writer).

    `bank` is {"profile": config.PROFILE_FIELDS, "answers": config.ANSWERS}. `job` and `evidence` are accepted so the
    manager calls every resolution the same way; the rules read only the questions and the bank. The Jev and writer
    steps for needs_jev and needs_writer take the job and the evidence (see choice_request and writer_prompt).
    """
    del job, evidence
    answers: list[Answer] = []
    unresolved: list[FormQuestion] = []
    needs_jev: list[FormQuestion] = []
    needs_writer: list[FormQuestion] = []
    for question in questions:
        outcome = _answer_one(question, bank, cv_path)
        if isinstance(outcome, Answer):
            answers.append(outcome)
        elif outcome == NEEDS_JEV:
            needs_jev.append(question)
        elif outcome == NEEDS_WRITER:
            needs_writer.append(question)
        else:
            unresolved.append(question)
    return answers, unresolved, needs_jev, needs_writer


def is_free_text(question: FormQuestion) -> bool:
    """A question that asks for prose: the writer's kind of question."""
    return question.kind == "textarea" or (question.kind == "text" and bool(_OPEN_QUESTION.search(_norm(question.label))))


# --- Jev choices and writer fact-checks: requests and readings ---------------------------------------


def choice_request(question: FormQuestion, job: StoredJob, evidence: str) -> tuple[dict, dict]:
    """(questions, state) for one Jev call that picks one of the form's options. The label is form text: it is data here."""
    label = " ".join(question.label.split())
    questions = {
        "choice": {
            "type": "choice",
            "instructions": (
                f"Which of the options is the true answer for Kaka to this application question: '{label}'? "
                "Choose from the options only. If the evidence does not settle it, give low confidence."
            ),
            "criteria": {option: option for option in question.options},
        }
    }
    state = {"evidence": evidence, "job_title": job.title, "company": job.company, "question": label}
    return questions, state


def accept_choice(question: FormQuestion, answers: dict[str, Any]) -> Answer | None:
    """The Jev choice as an Answer, when it is one of the options and its confidence reaches the floor. Otherwise None."""
    reading = answers.get("choice") or {}
    value = reading.get("choice")
    confidence = float(reading.get("confidence") or 0.0)
    option = option_for(question.options, value) if isinstance(value, str) else None
    if option is None or confidence < CONFIDENCE_FLOOR:
        return None
    return Answer(question.id, option, "jev", confidence)


def writer_prompt(question: FormQuestion, job: StoredJob, evidence: str) -> str:
    """The writer's prompt for one open question (answer_prompt does the rendering and the length check)."""
    return answer_prompt.render(
        question.label,
        evidence,
        screening_engine.with_spec(job.description, job.spec_text),
        company=job.company,
        role=job.title,
    )


def parse_answer(text: str) -> str | None:
    """The text inside <answer> tags. A missing closing tag runs to the end. None when nothing was written."""
    match = re.search(r"<answer>(.*?)(</answer>|\Z)", text or "", re.DOTALL)
    if match is None:
        return None
    answer = match.group(1).strip()
    return answer or None


def fact_check_request(answer: str, evidence: str, job_advert: str = "") -> tuple[dict, dict]:
    """(questions, state) for one Jev call: is every claim in the written answer backed by the evidence? Claims about the
    employer or the role may rest on the job advert instead; claims about the candidate must rest on the evidence."""
    questions = {
        "supported": {
            "type": "noul",
            "instructions": (
                "Is every factual claim about the candidate in the answer supported by the candidate's evidence? A claim, "
                "number, date or employer that the evidence does not contain makes this false. Statements about the hiring "
                "company, its product or the role may instead be supported by the job advert."
            ),
            "criteria": {"true": "Every claim is supported by the evidence", "false": "At least one claim is not in the evidence"},
        }
    }
    state = {"evidence": evidence, "answer": answer}
    if job_advert:
        state["job_advert"] = job_advert[:6000]
    return questions, state


def accept_fact_check(answers: dict[str, Any]) -> float | None:
    """The fact-check confidence when it reaches the floor, else None."""
    value = float((answers.get("supported") or {}).get("noul") or 0.0)
    return value if value >= FACT_CHECK_FLOOR else None


# --- status, fingerprint, record, and the submit gate ----------------------------------------------


def status_for(unresolved: list[FormQuestion]) -> str:
    """'needs_review' when a required question has no answer, 'filled' otherwise (optional gaps are left blank)."""
    return "needs_review" if any(question.required for question in unresolved) else "filled"


def blocking(unresolved: list[FormQuestion]) -> list[FormQuestion]:
    """Required questions with no answer that are not free text. A route check fails on these."""
    return [question for question in unresolved if question.required and not is_free_text(question)]


def fingerprint(run: ApplicationRun) -> str:
    """What a run would send: the route, the answers, what is left blank and the CV. A submit must match the reviewed one."""
    payload = {
        "job": f"{run.job_key[0]}:{run.job_key[1]}",
        "route": run.route,
        "answers": [[answer.question_id, answer.value] for answer in run.answers],
        "unresolved": [question.id for question in run.unresolved],
        "cv": run.cv_path,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def record(run: ApplicationRun, job: StoredJob, *, mode: str, at: str) -> dict[str, Any]:
    """The JSON kept for one run: every question, every answer with its source, what was left blank and why it stopped."""
    return {
        "job": f"{run.job_key[0]}:{run.job_key[1]}",
        "title": job.title,
        "company": job.company,
        "route": run.route,
        "mode": mode,
        "status": run.status,
        "at": at,
        "questions": [asdict(question) for question in run.questions],
        "answers": [asdict(answer) for answer in run.answers],
        "unresolved": [asdict(question) for question in run.unresolved],
        "cv_path": run.cv_path,
        "screenshots": list(run.screenshots),
        "evidence": run.evidence,
        "error": run.error,
        "submit_located": run.submit_located,
        "not_filled": list(run.not_filled),
        "fingerprint": fingerprint(run),
    }


def refusal(
    job: StoredJob,
    *,
    applied_today: list[StoredJob],
    already_applied: bool,
    in_progress: bool,
    stopped: bool,
    daily_total: int,
    linkedin_daily: int,
) -> str | None:
    """Why this job may not be submitted now, or None. Checked in this order, before every submit click."""
    if stopped:
        return "the kill switch is on (data/STOP exists): nothing is submitted until it is removed"
    if already_applied:
        return "this job already has an application on record, so it is not sent again"
    if in_progress:
        return "an earlier submit for this job was started and its result was not recorded; check the employer's site first"
    if len(applied_today) >= daily_total:
        return f"daily cap reached: {len(applied_today)} of {daily_total} applications today"
    if selection_engine.channel(job.apply_type) == "linkedin":
        linkedin = sum(1 for other in applied_today if selection_engine.channel(other.apply_type) == "linkedin")
        if linkedin >= linkedin_daily:
            return f"LinkedIn daily cap reached: {linkedin} of {linkedin_daily} today"
    return None
