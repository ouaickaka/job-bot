"""Manager: search use cases. discover -> screen -> tailor -> pick, plus a single-job tailor for the MCP client.

Each function is a use case a client can run on its own. Engines decide, resource access moves data. A manager never
calls another manager; sequencing across use cases is the client's job.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from jobbot.contracts import JobBotError, Match, OfflineError, Pick, StoredJob, TailoredCv, is_applied
from jobbot.engines import filtering_engine, matching_engine, screening_engine, selection_engine
from jobbot.resource_access import (
    advert_access,
    apply_links,
    decision_access,
    document_access,
    job_store,
    postings_access,
    report_access,
)
from jobbot.resource_access.document_access import RenderError
from jobbot.utilities import config, http

log = logging.getLogger(__name__)
FACT_CHECK_COST = 0.00002  # USD per fact-check call: the planning estimate the project has always used
JEV_COST_PER_JOB = FACT_CHECK_COST  # USD per screened job at the same planning figure (screening is one Jev call per job)
SCREEN_LIMIT = 400  # the default of screen(); a search screens at most this many jobs
CV_PAGE_LIMIT = 2
RESOLVE_LIMIT = 100  # the default of resolve_links(): jobs followed per run
RESOLVE_RETRY_DAYS = 7  # a blocked, link-less or failed attempt is tried again after this long


def source_names() -> list[str]:
    """Every source adapter that exists (for the CLI and MCP validation)."""
    return postings_access.known_sources()


def _store(store: job_store.JobStore | None) -> job_store.JobStore:
    return store if store is not None else job_store.JobStore()


def estimate_search_spend(*, store: job_store.JobStore | None = None) -> dict[str, float | int]:
    """What a search would spend on Jev screening before it runs: unscreened shortlisted jobs x the per-job planning cost.

    Discovery can add new jobs during the run, so this is a floor for the number of calls, not a ceiling.
    """
    count = len(_store(store).unscreened_shortlist(SCREEN_LIMIT))
    return {
        "unscreened_jobs": count,
        "screen_limit": SCREEN_LIMIT,
        "per_job_usd": JEV_COST_PER_JOB,
        "estimated_usd": round(count * JEV_COST_PER_JOB, 5),
    }


def discover(
    only: list[str] | None = None,
    rescore: bool = False,
    *,
    store: job_store.JobStore | None = None,
    postings=postings_access,
    reports=report_access,
    now: datetime | None = None,
) -> int:
    """Fetch postings (or re-score stored ones), record them, and write the shortlist. Returns the ranked count."""
    now = now or datetime.now(UTC)
    db = _store(store)
    if rescore:
        found, failed = db.load_rescore_postings(), []
    else:
        names = only or list(config.SEARCH["sources"])
        batch = http.run(lambda gateway: postings.fetch_postings(gateway, names, now))
        found, failed = batch.postings, batch.failed_sources

    scored = []
    new = 0
    with db.transaction():
        for posting in found:
            assessment = filtering_engine.assess(posting)
            existing = db.find_job(posting.key)
            if existing is None:
                db.insert_job(posting, assessment, now)
                new += 1
            elif filtering_engine.may_rescore(existing):
                db.update_assessment(posting.key, assessment.score, assessment.status)
            applied = existing is not None and is_applied(existing.status)
            if assessment.score and not applied:
                scored.append((assessment.score, posting, assessment))
    ranked = filtering_engine.dedupe_roles(scored)
    reports.write_shortlist(ranked, new, now)
    log.info("shortlist: %d roles -> data/shortlist.md (%d new rows)", len(ranked), new)
    if failed:
        raise JobBotError(f"sources failed: {', '.join(failed)} (the other sources were saved)")
    return len(ranked)


def screen(
    limit: int = 400,
    *,
    store: job_store.JobStore | None = None,
    adverts=advert_access,
    decisions=decision_access,
    reports=report_access,
    rescreen: bool = False,
) -> int:
    """Fetch full adverts, ask Jev about each shortlisted job, and store the screening. Returns jobs saved.

    rescreen=True (rebuild) covers every job that passed the filter gate, screened or not, and overwrites a screening only
    when a fresh answer exists. A job whose answer is missing keeps its stored screening.
    """
    db = _store(store)
    rows = db.shortlist_for_rescreen(limit) if rescreen else db.unscreened_shortlist(limit)
    fetched = http.run(lambda gateway: adverts.fetch_adverts(gateway, rows)) if rows else []

    requests: list[tuple[dict, dict]] = []
    kept: list[StoredJob] = []
    with db.transaction():
        for job, advert in zip(rows, fetched, strict=True):
            if advert.apply_type is not None:
                db.set_apply_link(job.key, advert.url, advert.apply_type)
            if advert.description and advert.description != job.description:
                db.set_description(job.key, advert.description)
            kept.append(job)
            requests.append((screening_engine.QUESTIONS, screening_engine.build_state(job, advert.description)))

    results = http.run(lambda gateway: decisions.decide_many(gateway, requests)) if requests else []
    total_cost = 0.0
    saved = 0
    not_in_bronze = 0
    with db.transaction():
        for job, result in zip(kept, results, strict=True):
            if isinstance(result, OfflineError):
                not_in_bronze += 1
                continue
            if isinstance(result, BaseException):
                log.warning("jev error %s: %s", job.title, str(result)[:120])
                continue
            answers, cost = result
            total_cost += cost
            db.save_screening(job.key, screening_engine.combine(job.score, answers))
            saved += 1
    log.info("screened %d of %d jobs, Jev cost $%.4f", saved, len(rows), total_cost)
    if not_in_bronze:
        log.info("%d screenings have no recorded answer in bronze and kept their stored result", not_in_bronze)

    screened = db.screened_shortlist()
    reports.write_screened(screening_engine.dedupe_screened(screened), total_screened=len(screened))
    return saved


def resolve_links(
    limit: int = RESOLVE_LIMIT,
    *,
    store: job_store.JobStore | None = None,
    links=apply_links,
    now: datetime | None = None,
) -> dict[str, int]:
    """Find the employer's apply address for screened, shortlisted jobs that came from an aggregator (Adzuna, Jooble).

    Only those jobs are followed, never every posting. The outcome is stored on the posting (apply_url when it resolved,
    always apply_status and apply_checked), so a job is not asked again: resolved and gone are final, blocked, no_link and
    error are tried again after RESOLVE_RETRY_DAYS. Returns how many jobs ended in each status.
    """
    now = now or datetime.now(UTC)
    db = _store(store)
    rows = db.links_to_resolve(tuple(links.AGGREGATORS), (now - timedelta(days=RESOLVE_RETRY_DAYS)).isoformat(), limit)
    if not rows:
        return {}

    async def follow(gateway: http.Gateway):
        async def one(job: StoredJob):
            try:
                return await links.resolve(gateway, job, now)
            except Exception as exc:  # an offline run or one failed job must not stop the others
                return exc

        return await asyncio.gather(*(one(job) for job in rows))

    outcomes = http.run(follow)
    counts: dict[str, int] = {}
    with db.transaction():
        for job, result in zip(rows, outcomes, strict=True):
            if isinstance(result, BaseException):
                if not isinstance(result, OfflineError):
                    log.warning("apply link %s/%s not followed: %s", job.source, job.ext_id, str(result)[:120])
                continue
            db.set_apply_resolution(job.key, result.url, result.status, now.isoformat())
            counts[result.status] = counts.get(result.status, 0) + 1
    log.info("apply links: %s", ", ".join(f"{n} {status}" for status, n in sorted(counts.items())) or "none followed")
    return counts


def tailor(
    limit: int = 1000,
    *,
    store: job_store.JobStore | None = None,
    documents=document_access,
    decisions=decision_access,
    reports=report_access,
    rescreen: bool = False,
) -> int:
    """Match every unmatched shortlisted advert to the base CV and render tailored PDFs. Returns the number matched.

    rescreen=True (rebuild) re-matches every shortlisted job. A job whose fact-check is missing keeps its stored match.
    """
    documents.check_assets()
    base = documents.read_base_cv()
    db = _store(store)
    candidates = db.rematch_candidates(limit) if rescreen else db.unmatched_shortlist(limit)
    produced = _tailor_jobs(db, candidates, base, documents, decisions, skip_on_failure=rescreen)
    reports.write_ats(db.matched_shortlist())
    return len(produced)


def tailor_job(
    key: tuple[str, str],
    *,
    store: job_store.JobStore | None = None,
    documents=document_access,
    decisions=decision_access,
    reports=report_access,
) -> TailoredCv:
    """One job's tailored CV (the MCP tool jobs_tailor_cv). Truthful-terms rules are the same as tailor()."""
    documents.check_assets()
    base = documents.read_base_cv()
    db = _store(store)
    job = db.find_job(key)
    if job is None:
        raise JobBotError(f"no job with id {key[0]}:{key[1]}; use jobs_search to find valid ids")
    if job.status != "shortlist" or not job.screened:
        raise JobBotError(
            f"job {key[0]}:{key[1]} is not on the screened shortlist (status: {job.status}); only shortlisted jobs can be tailored"
        )
    produced = _tailor_jobs(db, [job], base, documents, decisions)
    reports.write_ats(db.matched_shortlist())
    if key not in produced:
        raise JobBotError("no CV-relevant terms were found in this advert, so there is nothing to tailor")
    return produced[key]


def _tailor_jobs(
    db, jobs: list[StoredJob], base: str, documents, decisions, *, skip_on_failure: bool = False
) -> dict[tuple[str, str], TailoredCv]:
    plans = []
    for job in jobs:
        required, nice = matching_engine.extract(screening_engine.with_spec(job.description, job.spec_text))
        if required or nice:
            plans.append((job, required, nice, matching_engine.analyse(required, nice, base)))

    # One concurrent batch: every candidate term of every job is fact-checked against the evidence.
    checks = [(job, plan) for job, _, _, plan in plans if plan.candidates]
    requests = [matching_engine.fact_check_request(plan.candidates) for _, plan in checks]
    results = http.run(lambda gateway: decisions.decide_many(gateway, requests)) if requests else []
    supported: dict[tuple[str, str], list[str]] = {}
    skipped: set[tuple[str, str]] = set()
    cost = 0.0
    for (job, plan), result in zip(checks, results, strict=True):
        if isinstance(result, BaseException):
            if skip_on_failure:
                skipped.add(job.key)  # keep the stored match rather than overwrite it with one that lacks its terms
                continue
            log.warning("jev failed: %s", str(result)[:100])
            supported[job.key] = []
            continue
        answers, _ = result
        cost += FACT_CHECK_COST
        supported[job.key] = matching_engine.supported_terms(answers, plan.candidates)

    produced: dict[tuple[str, str], TailoredCv] = {}
    plans = [entry for entry in plans if entry[0].key not in skipped]
    for index, (job, required, nice, plan) in enumerate(plans, 1):
        added = supported.get(job.key, [])
        markdown, _family = matching_engine.tailor(base, job.title, added, plan.wanted)
        tailored_score = matching_engine.score(required, nice, markdown)[0]
        pdf, final_markdown = _render_fitting(documents, markdown, documents.pdf_path_for(job.company, job.title))
        match = Match(
            base_score=plan.base_score,
            tailored_score=tailored_score,
            added_terms=added,
            gaps=plan.gaps,
            required=required,
            nice=nice,
            pdf_path=str(pdf) if pdf else None,
        )
        with db.transaction():
            db.save_match(job.key, match)
        log.info(
            "%d/%d %3d%% -> %3d%%  %s | %s  +%d true terms, %d gaps",
            index, len(plans), plan.base_score, tailored_score, job.title[:55], job.company, len(added), len(plan.gaps),
        )  # fmt: skip
        produced[job.key] = TailoredCv(job_key=job.key, markdown=final_markdown, match=match, pdf_path=match.pdf_path)
    log.info("tailor done, Jev cost $%.4f", cost)
    return produced


def _render_fitting(documents, markdown: str, pdf_path: Path) -> tuple[Path | None, str]:
    """Render the first variant that fits the page limit. Returns (pdf or None, the markdown that was rendered last)."""
    final = markdown
    try:
        for variant in matching_engine.page_fit_variants(markdown):
            final = variant
            pages = documents.render_pdf(variant, pdf_path)
            if pages <= CV_PAGE_LIMIT:
                break
        else:
            log.warning("still >%d pages: %s", CV_PAGE_LIMIT, pdf_path.name)
        if not documents.extract_text(pdf_path).strip():
            log.warning("ATS self-check: no extractable text in %s", pdf_path.name)
        return pdf_path, final
    except RenderError as exc:
        log.warning("render failed: %s", exc)
        return None, final


def pick(
    today: str | None = None,
    *,
    store: job_store.JobStore | None = None,
    reports=report_access,
) -> list[Pick]:
    """Choose today's applications from the eligible pools and record them.

    Idempotent per day: once a day's plan exists, a rerun returns that plan and adds nothing. Without this a rerun after a new
    search would draw five more picks, because the first five are now applications and are no longer candidates.
    """
    today = today or date.today().isoformat()
    db = _store(store)
    if db.plan_exists(today):
        picks = db.planned_picks(today)
        counts = db.plan_counts(today)
        if counts is not None:
            reports.write_today(today, picks, *counts)
        log.info("plan for %s already exists: %d picks kept, nothing added", today, len(picks))
        return picks
    exploit, explore = selection_engine.eligible(db.load_all_jobs(), db.application_keys())
    stats = selection_engine.arm_stats(db.outcomes_by_arm())
    picks = selection_engine.draw(exploit, explore, stats, today)
    with db.transaction():
        db.insert_picks(picks, today)
        db.record_plan(today, len(exploit), len(explore))
    reports.write_today(today, picks, len(exploit), len(explore))
    pools = {name: sum(1 for p in picks if p.pool == name) for name in (selection_engine.POOL_BEST, selection_engine.POOL_POT_LUCK)}
    log.info(
        "picked %d: %s | candidates: %d best, %d pot luck | arms with data: %d",
        len(picks), pools, len(exploit), len(explore), len(stats),
    )  # fmt: skip
    return picks
