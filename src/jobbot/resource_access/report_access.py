"""ResourceAccess: writes the markdown reports under data/. Output formats live here, not in the engines."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from jobbot.contracts import ArmRow, Assessment, Pick, Posting, Reply, StoredJob
from jobbot.utilities import config

SHORTLIST_LIMIT = 150


def _write(name: str, lines: list[str]) -> Path:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = config.DATA_DIR / name
    path.write_text("\n".join(lines) + "\n")
    return path


def write_shortlist(ranked: list[tuple[int, Posting, Assessment]], new_count: int, now: datetime) -> Path:
    lines = [
        f"# Shortlist — {now:%d %b %Y %H:%M}",
        "",
        f"{len(ranked)} roles pass the filters ({new_count} new rows this run).",
        "",
        "| Score | Role | Company | Location | Pay | Apply via |",
        "|---|---|---|---|---|---|",
    ]
    for score, posting, assessment in ranked[:SHORTLIST_LIMIT]:
        if posting.salary_text:
            pay = posting.salary_text
        elif assessment.salary_hi:
            pay = f"£{assessment.salary_lo:,.0f}–£{assessment.salary_hi:,.0f}"
        else:
            pay = ""
        lines.append(
            f"| {score} | [{posting.title}]({posting.url}) | {posting.company} | {posting.location} | {pay} | {posting.apply_type} |"
        )
    return _write("shortlist.md", lines)


def write_screened(rows: list[StoredJob], total_screened: int) -> Path:
    lines = [
        f"# Screened shortlist — {total_screened} roles",
        "",
        "Location = can do it from Wolverhampton without relocating (0–1). Fit = 0–3.",
        "",
        "| Score | Role | Company | Location | Pay | Seniority | Fit | Loc | Apply via |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r.final_score:.0f} | [{r.title}]({r.url}) | {r.company} | {r.location} | {r.salary_text or ''} | "
            f"{r.jev_seniority} | {r.jev_fit:.1f} | {r.jev_location:.2f} | {r.apply_type} |"
        )
    return _write("screened.md", lines)


def write_ats(rows: list[StoredJob]) -> Path:
    lines = [
        f"# ATS match — {len(rows)} roles",
        "",
        "Base = your current CV. Tailored = headline + skills order only (experience never changed). Apply automatically only at >= 70%.",
        "",
        "| Tailored | Base | Role | Company | Added (true) | Real gaps | CV |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        cv_name = Path(r.tailored_cv).name if r.tailored_cv else ""
        lines.append(
            f"| {r.ats_score_tailored}% | {r.ats_score}% | [{r.title}]({r.url}) | {r.company} | "
            f"{', '.join(r.ats_missing_true)} | {', '.join(r.ats_gaps)} | {cv_name} |"
        )
    return _write("ats.md", lines)


def write_today(today: str, picks: list[Pick], exploit_count: int, explore_count: int) -> Path:
    lines = [
        f"# Today's applications — {today}",
        "",
        f"{len(picks)} picked by Thompson sampling from {exploit_count} best matches and {explore_count} pot-luck candidates.",
        "",
        "| Pool | Role | Company | Arm | Draw | ATS | Tailored CV |",
        "|---|---|---|---|---|---|---|",
    ]
    for p in picks:
        cv_name = Path(p.job.tailored_cv).name if p.job.tailored_cv else "base CV"
        lines.append(
            f"| {p.pool} | [{p.job.title}]({p.job.url}) | {p.job.company} | {p.arm} | {p.theta:.3f} | "
            f"{p.job.ats_score_tailored or '–'}% | {cv_name} |"
        )
    return _write("today.md", lines)


def write_learning(rows: list[ArmRow]) -> Path:
    lines = [
        "# What the bandit has learned",
        "",
        "Positive = recruiter interest, interview, assessment or offer. Prior: 5% reply rate.",
        "",
        "| Arm (family / seniority / channel) | Applied with outcome | Positive | Posterior mean reply rate |",
        "|---|---|---|---|",
    ]
    for row in rows:
        lines.append(f"| {row.arm} | {row.applied} | {row.positive} | {row.posterior:.1%} |")
    return _write("learning.md", lines)


def write_replies(rows: list[Reply]) -> Path:
    lines = [
        "# Job replies",
        "",
        "| Date | Type | From | Subject | Company / role | Salary | Interview | Terms | Reply needed |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        role = f" / {r.role}" if r.role else ""
        terms = "; ".join(
            f"{label} {value}" for label, value in (("bonus", r.bonus), ("notice", r.notice_period), ("start", r.start_date)) if value
        )
        lines.append(
            f"| {r.received[:10]} | {r.kind} | {r.sender} | {r.subject[:60]} | {r.company or ''}{role} | {r.salary or ''} | "
            f"{r.interview_when or ''} | {terms} | {'YES' if (r.needs_reply or 0) > 0.6 else ''} |"
        )
    return _write("replies.md", lines)


RUN_STATUS_FILE = "last_run.json"


def read_report(name: str) -> str | None:
    path = config.DATA_DIR / f"{name}.md"
    return path.read_text() if path.exists() else None


def write_run_status(status: dict) -> Path:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = config.DATA_DIR / RUN_STATUS_FILE
    path.write_text(json.dumps(status, indent=1, ensure_ascii=False))
    return path


def read_run_status() -> dict | None:
    path = config.DATA_DIR / RUN_STATUS_FILE
    return json.loads(path.read_text()) if path.exists() else None
