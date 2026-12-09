"""ResourceAccess slot for the future apply step. NOT IMPLEMENTED.

Contract (to implement later, in this module only):

    submit(job: StoredJob, answers: dict[str, str], cv_pdf: Path) -> ApplicationReceipt

  - `answers` come from config.toml [answers] (truthful answer bank only).
  - Must respect the LinkedIn caps and the read-only mail rule (nothing marked read or sent from the mailbox).
  - Returns a receipt (submitted_at, channel, reference) that the tracking manager can store as an application.

Nothing imports this module yet. Adding a channel (LinkedIn Easy Apply, company ATS forms, email) means a new
adapter here and no change to managers or engines.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from jobbot.contracts import StoredJob


class ApplicationReceipt(Protocol):
    submitted_at: str
    channel: str
    reference: str


class ApplicationAccess(Protocol):
    def submit(self, job: StoredJob, answers: dict[str, str], cv_pdf: Path) -> ApplicationReceipt: ...
