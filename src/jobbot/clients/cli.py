"""Client: the command line. Parses arguments, calls managers through shared steps, sets the exit code.

Exit codes: 0 success, 1 failure (a step or the whole command failed), 2 bad usage, 130 interrupted.
"""

from __future__ import annotations

import argparse
import logging
from datetime import date

from jobbot.clients import steps
from jobbot.contracts import JobBotError
from jobbot.managers import apply_manager, ops_manager, query_manager, search_manager, tracking_manager
from jobbot.utilities import config, http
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

    resolve = commands.add_parser("resolve", help="find the employer's apply address for shortlisted Adzuna and Jooble jobs")
    resolve.add_argument("--limit", type=int, default=search_manager.RESOLVE_LIMIT, help="most jobs to follow this run (default 100)")

    ats = commands.add_parser("ats", help="ATS match and truthful CV tailoring")
    ats.add_argument("--limit", type=int, default=1000, help="most jobs to tailor this run (default 1000)")

    pick = commands.add_parser("pick", help="choose today's applications (Thompson sampling)")
    pick.add_argument("--date", metavar="YYYY-MM-DD", help="plan for this date (default today)")

    replies = commands.add_parser("replies", help="read-only iCloud reply monitor")
    replies.add_argument("--days", type=int, default=14, help="look back this many days (default 14)")
    replies.add_argument("--dry", action="store_true", help="list job-related mail without classifying or storing it")

    commands.add_parser("daily", help="discover, screen, ats, pick, then replies, outcomes and learning")

    rebuild = commands.add_parser("rebuild", help="recompute silver and gold offline from bronze (no network)")
    rebuild.add_argument("--from", dest="layer", choices=("bronze", "silver"), default="bronze",
                         help="bronze: replay the raw store into silver first (default); silver: start from silver")  # fmt: skip
    rebuild.add_argument(
        "--refresh-decisions",
        action="store_true",
        help="ignore the decision cache and ask Jev again (the only network call a rebuild makes; costs money)",
    )

    commands.add_parser("migrate-legacy", help="convert a pre-medallion data/jobs.db into the warehouse (read-only on the old file)")

    apply = commands.add_parser("apply", help="fill application forms (dry run, the default) or submit them through a route")
    mode = apply.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="fill each form and save a screenshot; never submit (the default)")
    mode.add_argument(
        "--submit", action="store_true", help="submit each application that passes every gate (caps, kill switch, no repeats)"
    )
    apply.add_argument("--route", metavar="R", help="only the jobs this route can apply to")
    apply.add_argument("--job", metavar="ID", help="one job, as source:ext_id (default: today's picks)")
    apply.add_argument("--check-routes", action="store_true", help="one dry run per route on one shortlisted job: PASS or FAIL per route")
    apply.add_argument("--auto", action="store_true", help="apply unattended to the best route-able jobs until today's cap")
    apply.add_argument("--max", type=int, default=None, metavar="N", help="with --auto: send at most N this run")
    apply.add_argument("--url", metavar="URL", help="one dry run on any live advert, by its address (never submits)")
    apply.add_argument("--login", metavar="ROUTE", help="run a route's login step, for routes that keep a session")

    prune = commands.add_parser("prune", help="delete bronze payloads older than N days (linked emails and attachments are kept)")
    prune.add_argument("--days", type=int, default=None,
                       help=f"keep this many days (default {config.STORAGE['bronze_retention_days']}, from config.toml)")  # fmt: skip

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
    elif args.command == "resolve":
        search_manager.resolve_links(args.limit)
    elif args.command == "ats":
        search_manager.tailor(args.limit)
    elif args.command == "pick":
        return _run("pick", steps.pick_steps(args.date or date.today().isoformat()))
    elif args.command == "replies":
        tracking_manager.ingest_replies(args.days, args.dry)
    elif args.command == "daily":
        return _daily()
    elif args.command == "rebuild":
        return _rebuild(args.layer, args.refresh_decisions)
    elif args.command == "migrate-legacy":
        report = ops_manager.migrate_legacy()
        _print_migration(report)
    elif args.command == "prune":
        report = ops_manager.prune_bronze(args.days)
        log.info("prune: %s", report)
    elif args.command == "apply":
        return _apply(parser, args)
    elif args.command == "mcp":
        from jobbot.clients import mcp_server

        mcp_server.serve(http=args.http, port=args.port)
    return 0


def _apply(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    """Dry run by default. Exit 1 when a run failed (or a route check failed), 0 otherwise. needs_review is not a failure."""
    if args.auto and (args.url or args.login or args.check_routes or args.submit or args.dry_run or args.job or args.route):
        parser.error("--auto runs on its own")
    if args.auto:
        runs = apply_manager.auto(max_sent=args.max)
        _print_runs(runs)
        return 1 if any(run.status == "failed" and "Error" in (run.error or "") for run in runs) else 0
    if args.url and (args.login or args.check_routes or args.submit or args.job or args.route):
        parser.error("--url is a dry run on its own; it never submits")
    if args.login and (args.check_routes or args.submit or args.dry_run or args.job or args.route):
        parser.error("--login runs on its own")
    if args.check_routes and (args.submit or args.dry_run or args.job or args.route):
        parser.error("--check-routes runs its own dry runs; give it no other apply option")
    if args.login:
        apply_manager.login(args.login)
        log.info("login step for %s finished", args.login)
        return 0
    if args.url:
        row = apply_manager.check_url(args.url)
        _print_checks([row])
        return 0 if row.result == "PASS" else 1
    if args.check_routes:
        rows = apply_manager.check_routes()
        _print_checks(rows)
        return 0 if all(row.result == "PASS" for row in rows) else 1
    keys = [query_manager.key_from_id(args.job)] if args.job else None
    if args.submit:
        runs = apply_manager.submit(keys, route=args.route)
    else:
        runs = apply_manager.dry_run(keys, route=args.route)
    _print_runs(runs)
    return 1 if any(run.status == "failed" for run in runs) else 0


def _print_runs(runs) -> None:
    if not runs:
        print("no jobs to apply to: today's picks are empty for this route, or no --job was given and no plan exists")
        return
    print(f"{'job':<26} {'route':<12} {'status':<13} {'answered':>8} {'blank':>5}  note")
    for run in runs:
        job = f"{run.job_key[0]}:{run.job_key[1]}"
        note = run.error or (f"screenshot {run.screenshots[0]}" if run.screenshots else "")
        print(f"{job:<26} {run.route:<12} {run.status:<13} {len(run.answers):>8} {len(run.unresolved):>5}  {note}")
        if run.unresolved:
            print(f"{'':<26} blank: {'; '.join(question.label[:60] for question in run.unresolved)}")


def _print_checks(rows) -> None:
    if not rows:
        print("no route adapters are registered yet, so every advert is applied to by hand (status manual)")
        return
    print("route | job | questions | answered | unresolved | screenshot | result | note")
    for row in rows:
        cells = (row.route, row.job_id, row.questions, row.answered, row.unresolved, row.screenshot, row.result, row.note)
        print(" | ".join(str(cell) for cell in cells))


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


def _rebuild(layer: str, refresh_decisions: bool) -> int:
    """Offline by policy: only Jev may be called, and only with --refresh-decisions. Everything else reads bronze."""
    policy = http.Policy(
        offline=True,
        allow=frozenset({"openrouter"}) if refresh_decisions else frozenset(),
        refresh_decisions=refresh_decisions,
    )
    with http.use_policy(policy):
        return _run("rebuild", steps.rebuild_steps(layer))


def _print_migration(report: dict) -> None:
    legacy, warehouse = report["legacy"], report["warehouse"]
    log.info(
        "legacy: %d jobs (%d shortlisted), %d applications, %d replies | warehouse: %d canonical jobs from %d sources "
        "(%d shortlisted), %d applications, %d replies",
        legacy["jobs"], legacy["shortlisted"], legacy["applications"], legacy["replies"],
        warehouse["jobs"], warehouse["sources"], warehouse["shortlisted"], warehouse["applications"], warehouse["replies"],
    )  # fmt: skip
    if report["applications_without_a_posting"]:
        log.warning("%d applications had no matching posting and were not carried over", report["applications_without_a_posting"])
