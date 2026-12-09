"""Shared helpers for the apply tests: a seeded job, a plan, a fake model and the standard form. Offline."""

from __future__ import annotations

from datetime import datetime

from jobbot.contracts import Assessment, FormQuestion, Match, Pick, Posting, Screening
from jobbot.engines import selection_engine
from jobbot.managers import apply_manager
from jobbot.resource_access import application_access
from tests.conftest import NOW

TODAY = "2026-05-10"


def CLOCK() -> datetime:
    return datetime(2026, 5, 10, 9, 0)


FORM = [
    FormQuestion("first", "First name", "text", [], True),
    FormQuestion("email", "Email", "text", [], True),
    FormQuestion("rtw", "Do you have the right to work in the UK?", "radio", ["Yes", "No"], True),
    FormQuestion("spon", "Will you require sponsorship?", "radio", ["Yes", "No"], True),
]


class FakeModel:
    """Stands in for decision_access: a Jev choice, a fact-check and a writer answer, all configurable."""

    def __init__(
        self, *, choice: str = "Referral", confidence: float = 0.95, fact: float = 0.95, text: str | None = None, fail: bool = False
    ):
        self.choice, self.confidence, self.fact = choice, confidence, fact
        self.text = text if text is not None else "<evidence_note>Led a team of 4.</evidence_note><answer>I led a team of four.</answer>"
        self.fail = fail
        self.calls: list = []

    def decide(self, questions, state):
        self.calls.append(sorted(questions))
        if self.fail:
            raise RuntimeError("openrouter unavailable")
        if "choice" in questions:
            return {"choice": {"choice": self.choice, "confidence": self.confidence}}, 0.0
        return {"supported": {"noul": self.fact}}, 0.0

    def write(self, prompt):
        self.calls.append("write")
        if self.fail:
            raise RuntimeError("openrouter unavailable")
        return self.text


def add_job(store, ext_id: str, *, host: str = "form.example.test", apply_type: str = "external", tailored=None):
    """One job per call. Each gets its own company: jobs with the same title, company and place are one job in the warehouse."""
    posting = Posting(
        "reed", ext_id, "Lead AI Engineer", f"Company {ext_id}", "Remote UK", f"https://{host}/{ext_id}", apply_type,
        description="Python and LLM agents.",
    )  # fmt: skip
    with store.transaction():
        store.insert_job(posting, Assessment(80, "ok"), NOW)
        store.save_screening(("reed", ext_id), Screening(0.9, "senior", 3.0, 0.1, 100, "shortlist"))
        if tailored is not None:
            store.save_match(("reed", ext_id), Match(50, 60, [], [], [], [], str(tailored)))
    return store.find_job(("reed", ext_id))


def plan(store, *jobs) -> None:
    with store.transaction():
        store.insert_picks([Pick(0.5, job, "best_match", selection_engine.arm_of(job)) for job in jobs], TODAY)
        store.record_plan(TODAY, len(jobs), 0)


def routes(monkeypatch, *adapters):
    monkeypatch.setattr(application_access, "ROUTES", list(adapters))
    return list(adapters)


def run_submit(store, model, sleeps, *keys, expect=None, route=None):
    return apply_manager.submit(
        list(keys) if keys else None,
        store=store,
        decisions=model,
        clock=CLOCK,
        sleep=sleeps.append,
        jitter=lambda: 45.0,
        expect=expect,
        route=route,
    )


def run_dry(store, model, *keys, route=None):
    return apply_manager.dry_run(list(keys) if keys else None, store=store, decisions=model, clock=CLOCK, route=route)
