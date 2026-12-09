"""Manager test: the search use cases wired to fake resource access and the REAL engines, on a temporary database.

No network. The fakes return what a source, the advert page, the AI provider and the CV renderer would return.
"""

from pathlib import Path

from jobbot.contracts import Advert, PostingBatch
from jobbot.managers import search_manager
from jobbot.resource_access.job_store import JobStore
from tests.conftest import NOW, posting

BASE_CV = """# Kaka Patel

**Head of AI and Digital Transformation | AI Engineer**

## Skills

- Python, Terraform, LLM agents

## Experience

### Head of AI
- Led a team of 4 and shipped production LLM agents in Python.
"""
GOOD_DESCRIPTION = (
    "We need a senior engineer with Python and Terraform experience to build LLM agents at scale. "
    "Kubernetes is nice to have. Remote working across the UK. "
) * 3


class FakePostings:
    def __init__(self, postings):
        self.postings = postings

    async def fetch_postings(self, gateway, names, now):
        return PostingBatch(postings=list(self.postings), failed_sources=[])


class FakeAdverts:
    async def fetch_adverts(self, gateway, jobs):
        return [Advert(job.description) for job in jobs]


class FakeDecisions:
    """Answers screening questions (red flag when the title says 'Hard') and fact-check questions (all supported)."""

    async def decide_many(self, gateway, requests):
        return [self._answer(questions, state) for questions, state in requests]

    @staticmethod
    def _answer(questions, state):
        if "location_ok" in questions:
            red_flag = 0.9 if "Hard" in state["job_title"] else 0.1
            return (
                {
                    "location_ok": {"noul": 0.9},
                    "seniority": {"choice": "senior"},
                    "fit": {"score": 3.0},
                    "red_flag": {"noul": red_flag},
                },
                0.0,
            )
        return ({key: {"noul": 0.95} for key in questions}, 0.0)


class FakeDocuments:
    def __init__(self, out_dir: Path):
        self.out_dir = out_dir

    def check_assets(self):
        return None

    def read_base_cv(self):
        return BASE_CV

    def pdf_path_for(self, company, title):
        return self.out_dir / f"{company}-{title}.pdf".replace(" ", "_")

    def render_pdf(self, markdown, pdf_path):
        pdf_path.write_bytes(b"%PDF-fake")
        return 1  # the fake always fits on two pages

    def extract_text(self, pdf_path):
        return "Kaka Patel"


def test_search_use_cases_end_to_end(store: JobStore, data_dir: Path):
    good = posting(ext_id="good", title="Senior AI Engineer", location="Remote UK", description=GOOD_DESCRIPTION)
    hard = posting(ext_id="hard", title="Hard AI Engineer", location="Remote UK", description=GOOD_DESCRIPTION)
    accountant = posting(ext_id="acc", title="Accountant", location="Remote UK")

    search_manager.discover(store=store, postings=FakePostings([good, hard, accountant]), now=NOW)
    assert store.find_job(good.key).status == "shortlist"
    assert store.find_job(accountant.key).status == "filtered:title"

    search_manager.screen(store=store, adverts=FakeAdverts(), decisions=FakeDecisions())
    assert store.find_job(good.key).status == "shortlist"
    assert store.find_job(hard.key).status == "filtered:jev_redflag"

    search_manager.tailor(store=store, documents=FakeDocuments(data_dir), decisions=FakeDecisions())
    matched = {job.ext_id: job for job in store.matched_shortlist()}
    assert set(matched) == {"good"}
    assert matched["good"].ats_score_tailored >= 70
    assert matched["good"].ats_gaps == ["kubernetes"]  # reported (lowercase vocabulary term), never claimed
    assert (data_dir / "ats.md").exists()

    picks = search_manager.pick("2026-05-10", store=store)
    assert [p.job.ext_id for p in picks] == ["good"]
    assert store.application_keys() == {good.key}  # the red-flag job is never picked
    assert "Senior AI Engineer" in (data_dir / "today.md").read_text()


def test_pick_on_an_empty_database_writes_empty_reports(store: JobStore, data_dir: Path):
    assert search_manager.pick("2026-05-10", store=store) == []
    assert "0 picked" in (data_dir / "today.md").read_text()
