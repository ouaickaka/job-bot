"""ResourceAccess: job postings from every source.

Contract: fetch_postings(gateway, names, now) -> PostingBatch; parse_recorded(...) replays bronze (rebuild).
Adding or removing a source means adding or removing a module in postings/ and listing it in config.toml; nothing else
changes.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import pkgutil
from datetime import datetime
from types import ModuleType

from jobbot.contracts import JobBotError, Posting, PostingBatch
from jobbot.resource_access import postings as postings_package
from jobbot.utilities.http import Gateway

log = logging.getLogger(__name__)


def adapters() -> dict[str, ModuleType]:
    """Every adapter module in postings/, keyed by its NAME."""
    found: dict[str, ModuleType] = {}
    for info in pkgutil.iter_modules(postings_package.__path__):
        module = importlib.import_module(f"{postings_package.__name__}.{info.name}")
        found[module.NAME] = module
    return found


def known_sources() -> list[str]:
    return sorted(adapters())


def parse_recorded(source: str, body: bytes, query: dict, status: int | None, now: datetime) -> list[Posting]:
    """Replay of one recorded response (rebuild): the postings the adapter would have produced from it."""
    registry = adapters()
    if source not in registry:
        return []
    return registry[source].parse_recorded(body, query, status, now)


async def fetch_postings(gateway: Gateway, names: list[str], now: datetime) -> PostingBatch:
    """Fetch every named source concurrently. A failing source is reported in failed_sources, not raised."""
    registry = adapters()
    unknown = [name for name in names if name not in registry]
    if unknown:
        raise JobBotError(f"unknown source(s): {', '.join(unknown)} (known: {', '.join(sorted(registry))})")
    results = await asyncio.gather(*(registry[name].fetch(gateway, now) for name in names), return_exceptions=True)
    postings: list[Posting] = []
    failed: list[str] = []
    for name, result in zip(names, results, strict=True):
        if isinstance(result, BaseException):
            log.error("%s failed: %s", name, result, exc_info=result)
            failed.append(name)
        else:
            postings.extend(result)
    return PostingBatch(postings=postings, failed_sources=failed)
