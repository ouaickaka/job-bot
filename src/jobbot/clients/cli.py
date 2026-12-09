"""Client: the command line. Parses arguments, calls managers through shared steps, sets the exit code.

Exit codes: 0 success, 1 failure (a step or the whole command failed), 2 bad usage, 130 interrupted.
"""

from __future__ import annotations

import argparse
import logging
from datetime import date

from jobbot.clients import steps
from jobbot.contracts import JobBotError
from jobbot.managers import ops_manager, search_manager, tracking_manager
from jobbot.utilities.logging import configure

log = logging.getLogger("jobbot")


def build_parser() -> argparse.ArgumentParser:
    sources = ", ".join(search_manager.source_names())
    parser = argparse.ArgumentParser(prog="jobbot", description="Find, screen, tailor and track job applications.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    discover = commands.add_parser("discover", help="fetch postings and write the shortlist")
    discover.add_argument("--only", metavar="a,b", help=f"comma-separated sources: {sources}")
    discover.add_argument("--rescore", action="store_true", help="re-score stored jobs without fetching anything")

    screen = commands.add_parser("screen", help="Jev screening of shortlisted jobs")
    screen.add_argument("--limit", type=int, default=400, help="most jobs to screen this run (default 400)")

    ats = commands.add_parser("ats", help="ATS match and truthful CV tailoring")
    ats.add_argument("--limit", type=int, default=1000, help="most jobs to tailor this run (default 1000)")

    pick = commands.add_parser("pick", help="choose today's applications (Thompson sampling)")
    pick.add_argument("--date", metavar="YYYY-MM-DD", help="plan for this date (default today)")

    replies = commands.add_parser("replies", help="read-only iCloud reply monitor")
    replies.add_argument("--days", type=int, default=14, help="look back this many days (default 14)")
    replies.add_argument("--dry", action="store_true", help="list job-related mail without classifying or storing it")

    commands.add_parser("daily", help="discover, screen, ats, pick, then replies, outcomes and learning")

    mcp = commands.add_parser("mcp", help="run the MCP server for AI hosts (stdio by default)")
    mcp.add_argument("--http", action="store_true", help="Streamable HTTP on 127.0.0.1 instead of stdio")
    mcp.add_argument("--port", type=int, default=8765, help="HTTP port (default 8765)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    configure()
    try:
        return _dispatch(parser, args)
    except KeyboardInterrupt:
        return 130
    except JobBotError as exc:
        log.error("%s", exc)
        return 1
    except Exception:
        log.exception("%s failed", args.command)
        return 1


def _dispatch(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    if args.command == "discover":
        search_manager.discover(_sources(parser, args.only), args.rescore)
    elif args.command == "screen":
        search_manager.screen(args.limit)
    elif args.command == "ats":
        search_manager.tailor(args.limit)
    elif args.command == "pick":
        return _run("pick", steps.pick_steps(args.date or date.today().isoformat()))
    elif args.command == "replies":
        tracking_manager.ingest_replies(args.days, args.dry)
    elif args.command == "daily":
        return _daily()
    elif args.command == "mcp":
        from jobbot.clients import mcp_server

        mcp_server.serve(http=args.http, port=args.port)
    return 0


def _sources(parser: argparse.ArgumentParser, value: str | None) -> list[str] | None:
    if value is None:
        return None
    names = [name.strip() for name in value.split(",") if name.strip()]
    known = search_manager.source_names()
    unknown = [name for name in names if name not in known]
    if unknown:
        parser.error(f"unknown source(s): {', '.join(unknown)} (known: {', '.join(known)})")
    return names


def _run(name: str, plan: list[steps.Step]) -> int:
    report = steps.run_steps(name, plan)
    ops_manager.record_run(report.as_dict())
    log.info("%s timings: %s", name, ", ".join(f"{k} {v:.1f}s" for k, v in report.timings.items()))
    if not report.ok:
        log.error("%s finished with failures: %s", name, ", ".join(report.failures))
        return 1
    log.info("%s finished", name)
    return 0


def _daily() -> int:
    return _run("daily", steps.daily_steps())
