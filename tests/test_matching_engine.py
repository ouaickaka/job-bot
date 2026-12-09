"""Engine tests: ATS matching and truthful tailoring. Pure, offline."""

from jobbot.engines import matching_engine as me
from jobbot.utilities import config

BASE_CV = """# Kaka Patel

**Head of AI and Digital Transformation | AI Engineer**

## Skills

- Python, Terraform

## Experience

### Head of AI
- Led a team of 4 and shipped LLM agents in Python.
"""


def test_extract_splits_required_from_nice_to_have():
    required, nice = me.extract("Required: Python and Terraform. Nice to have: Kubernetes")
    assert set(required) == {"python", "terraform"}
    assert nice == ["kubernetes"]


def test_a_synonym_matches_its_canonical_term():
    assert me.term_present("postgres", me.norm("We run PostgreSQL in production"))


def test_an_absent_term_does_not_match():
    assert not me.term_present("kubernetes", me.norm("Python and Terraform"))


def test_required_terms_count_double_in_the_score():
    percent, required_hits, nice_hits = me.score(["Python", "Kubernetes"], [], "Python developer")
    assert percent == 50
    assert required_hits == ["Python"] and nice_hits == []


def test_known_gaps_are_reported_and_never_claimed():
    plan = me.analyse(["Kubernetes", "Python"], [], "Python developer")
    assert plan.gaps == ["Kubernetes"]
    assert plan.candidates == []  # the only missing term is a known gap, so nothing to fact-check


def test_tailoring_never_changes_the_experience_section():
    tailored, family = me.tailor(BASE_CV, "Forward Deployed Engineer", ["Docker"], ["Python"])
    experience = BASE_CV.split("## Experience")[1]
    assert tailored.split("## Experience")[1] == experience
    assert family == "Forward Deployed AI Engineer | Head of the AI Team"
    assert "**Forward Deployed AI Engineer | Head of the AI Team**" in tailored
    assert "**Core skills for this role:** Docker, Python  " in tailored


def test_headline_is_kept_when_no_family_matches():
    tailored, family = me.tailor(BASE_CV, "Data Scientist", [], [])
    assert family is None
    assert tailored == BASE_CV


def test_page_fit_drops_skills_then_shortens_the_core_line():
    core = ", ".join(f"Skill{i}" for i in range(10))
    markdown = f"**Core skills for this role:** {core}  \n**Data and marketing technology:** Klaviyo\n"
    first, second, third = list(me.page_fit_variants(markdown))
    assert first == markdown
    assert "Data and marketing technology" not in second
    assert "Skill7" in third and "Skill8" not in third


def test_fact_check_keeps_only_terms_above_the_threshold():
    answers = {"t0": {"noul": 0.95}, "t1": {"noul": 0.5}}
    assert me.supported_terms(answers, ["Terraform", "Docker"]) == ["Terraform"]


def test_fact_check_state_carries_the_evidence():
    questions, state = me.fact_check_request(["Terraform"])
    assert state == {"evidence": config.EVIDENCE}
    assert list(questions) == ["t0"]
