"""Configuration, paths, the personal profile and secret lookup.

Secrets live in ~/.config/job-bot and are read at the point of use, never copied into the repo or tests.
Personal details are hardcoded on purpose: this is a personal project.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

from jobbot.contracts import JobBotError

PACKAGE_DIR = Path(__file__).resolve().parents[1]  # src/jobbot
REPO_ROOT = Path(__file__).resolve().parents[3]  # repository root (src layout)
ASSETS_DIR = PACKAGE_DIR / "assets"
CV_CSS = ASSETS_DIR / "cv.css"
CONFIG_FILE = REPO_ROOT / "config.toml"
DATA_DIR = REPO_ROOT / "data"
CVS_DIR = DATA_DIR / "cvs"
ATTACHMENTS_DIR = DATA_DIR / "attachments"
LEGACY_DB_NAME = "jobs.db"  # pre-medallion database, read only by `jobbot migrate-legacy`
WAREHOUSE_DB_NAME = "warehouse.db"  # silver and gold tables
SECRETS_DIR = Path.home() / ".config" / "job-bot"
CV_MARKDOWN = Path(os.environ.get("JOBBOT_CV_MARKDOWN", Path.home() / "Documents" / "Finances" / "Kaka_Patel_CV_2026_2page.md"))
MANUAL_APPLICATION_LOG = Path.home() / "Documents" / "Finances" / "Job_applications_2026.md"
MAILBOX_HOST = "imap.mail.me.com"
MAILBOX_PORT = 993
OWNER_EMAIL = "ouaickaka@icloud.com"
OWNER_PHONE = "07739049134"
MAILBOX_USER = OWNER_EMAIL
MCP_TOKEN_FILE_NAME = "mcp_token"
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024

PROFILE = """Kaka Patel. Head of the AI Team (AI Process Implementation Manager) at a UK regulated consumer-claims group, Wolverhampton.
Self-taught, ~2 years building production AI: LLM assistants and agents, agentic workflows, Claude Code / AI-assisted engineering,
MCP connectors, data pipelines (medallion, Python, PostgreSQL), customer journeys and CRM (TypeScript, React), Cloudflare Workers,
Terraform, GitLab CI. Leads a team of 4, hiring, engineering standards, vendor and cost control, director reporting.
Not experienced in: ML model training/research, Azure, Kubernetes, Java/.NET. Degree in Accounting. UK right to work. Notice 6 months.
Lives in Wolverhampton; happy to travel within reason (hybrid), will not relocate."""

# Evidence for the CV fact-check: the profile plus the concrete things built.
EVIDENCE = (
    PROFILE
    + "\n"
    + """Built: LLM assistants and agents in production; MCP connectors giving Claude/ChatGPT read-only access to company data (retrieval over CRM, emails, tickets);
business-wide email search; Medallion email/document data pipeline (Python, PostgreSQL, S3, Docker); AI code reviewer (TypeScript, Cloudflare Workers, Claude API);
self-serve app platform (Cloudflare Workers, React, MCP, Entra ID SSO); validated a claim-decision rules engine against live cases; measured AI over-flagging
(LLM output evaluation); customer sign-up journeys (React, TypeScript, Node.js, identity checks); CRM build; Terraform infrastructure; GitLab CI; Playwright tests;
AWS SES and Lambda; Klaviyo, Zammad, Figma, Microsoft Clarity; line-manages 4, hiring, engineering standards, vendor and cost control, regulated FCA/SRA business."""
)

with CONFIG_FILE.open("rb") as _fh:
    _RAW = tomllib.load(_fh)

SEARCH: dict = _RAW["search"]
COMPANY_SLUGS: list[str] = _RAW["companies"]["slugs"]
STORAGE: dict = _RAW["storage"]
APPLY: dict = _RAW["apply"]
ANSWERS: dict = _RAW["answers"]
BASE_CV_PDF: Path = Path(_RAW["profile"]["cv_pdf"]).expanduser()
LINKEDIN_URL = "https://" + _RAW["profile"]["linkedin"]
STOP_FILE_NAME = "STOP"  # data/STOP: while it exists, nothing is submitted
PROFILE_FIELDS: dict = _RAW["profile"]  # contact details and CV path for the apply step (see config.toml [profile])


def bronze_dir() -> Path:
    """Raw layer: content-addressed gzip payloads and their manifest. Resolved at call time so tests can redirect it."""
    return DATA_DIR / "bronze"


def warehouse_path() -> Path:
    return DATA_DIR / WAREHOUSE_DB_NAME


def legacy_db_path() -> Path:
    return DATA_DIR / LEGACY_DB_NAME


def applications_dir() -> Path:
    """Apply step: one folder per job (run record, evidence, screenshots). Resolved at call time so tests can redirect it."""
    return DATA_DIR / "applications"


def stop_file() -> Path:
    """The kill switch: while this file exists, the apply step submits nothing."""
    return DATA_DIR / STOP_FILE_NAME


class MissingSecret(JobBotError):
    """A secret file under ~/.config/job-bot does not exist."""


def secret_path(name: str) -> Path:
    return SECRETS_DIR / name


def read_secret(name: str) -> str | None:
    """Stripped contents of a secret file, or None when the file is absent."""
    path = secret_path(name)
    return path.read_text().strip() if path.exists() else None


def require_secret(name: str) -> str:
    value = read_secret(name)
    if value is None:
        raise MissingSecret(f"missing secret: create ~/.config/job-bot/{name}")
    return value
