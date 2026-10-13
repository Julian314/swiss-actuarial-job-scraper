"""Command-line interface: ``actjobs --help``."""

from __future__ import annotations

import contextlib
import json
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from actjobs.db.repository import JobFilter
from actjobs.logging_setup import setup_logging
from actjobs.models import Category, Seniority
from actjobs.report import CATEGORY_LABELS, SENIORITY_LABELS, export_jobs, place, workload
from actjobs.service import JobService, RunInProgressError, output_filter

app = typer.Typer(
    help="Scrape actuarial, underwriting and risk jobs in Switzerland into SQLite.",
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,
)
sources_app = typer.Typer(help="Inspect and test job sources.", no_args_is_help=True)
db_app = typer.Typer(help="Database maintenance.", no_args_is_help=True)
app.add_typer(sources_app, name="sources")
app.add_typer(db_app, name="db")

console = Console()
log = logging.getLogger("actjobs")

ConfigOpt = Annotated[
    Path | None,
    typer.Option("--config", "-c", help="Path to settings.toml (default: ./config/settings.toml)"),
]
VerboseOpt = Annotated[bool, typer.Option("--verbose", "-v", help="Show debug logs")]


def _service(config: Path | None, verbose: bool = False) -> JobService:
    """Load the service and set up logging; exit with code 2 if the config is missing."""
    try:
        svc = JobService(config)
    except FileNotFoundError as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(2) from e
    setup_logging(svc.cfg.path(svc.cfg.settings.general.log_dir), verbose)
    return svc


@app.command()
def run(
    config: ConfigOpt = None,
    verbose: VerboseOpt = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Scrape, but write to a throw-away DB copy")
    ] = False,
    source: Annotated[
        list[str] | None, typer.Option("--source", "-s", help="Only this source (repeatable)")
    ] = None,
    trigger: Annotated[str, typer.Option(help="Recorded in scrape_runs.trigger")] = "manual",
    quiet: Annotated[bool, typer.Option("--quiet", "-q", help="No console digest")] = False,
) -> None:
    """Run one scrape now and print the digest of new matching jobs."""
    svc = _service(config, verbose)
    notifiers = None
    if quiet:
        notifiers = [n for n in svc.default_notifiers(dry_run=dry_run) if n.channel != "console"]
    try:
        with console.status("Scraping…", spinner="dots") if not quiet else _null():
            result, _digest = svc.run_scrape(
                dry_run=dry_run, only=source or None, trigger=trigger, notifiers=notifiers
            )
    except RunInProgressError as e:
        console.print(f"[yellow]{e}[/]")
        raise typer.Exit(3) from e
    except ValueError as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(2) from e
    if not quiet:
        _print_source_table(result)
        if dry_run:
            console.print("[dim]Dry run: nothing was written to the database.[/]")
    raise typer.Exit(0 if result.status in ("ok", "partial") else 1)


class _null:
    """No-op context manager used instead of the spinner in ``--quiet`` mode."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, *a: object) -> None:
        return None


def _print_source_table(result) -> None:
    """Per-source status table printed after ``actjobs run``."""
    t = Table(title=f"Run #{result.run_id}: {result.status}", title_justify="left")
    for col in ("source", "status", "fetched", "swiss", "new", "reopened", "req", "time"):
        t.add_column(col, justify="right" if col not in ("source", "status") else "left")
    for r in result.sources:
        color = {"ok": "green", "degraded": "yellow"}.get(r.status.value, "red")
        t.add_row(
            r.name,
            f"[{color}]{r.status.value}[/]",
            str(r.fetched),
            str(r.swiss),
            str(r.new),
            str(r.reopened),
            str(r.requests),
            f"{r.duration_s:.0f}s",
        )
    console.print(t)
    if result.closed:
        console.print(f"{result.closed} posting(s) marked closed.")


@app.command()
def schedule(config: ConfigOpt = None, verbose: VerboseOpt = False) -> None:
    """Run as a long-lived daemon that scrapes daily at the configured time (Europe/Zurich)."""
    from apscheduler.schedulers.blocking import BlockingScheduler
    from apscheduler.triggers.cron import CronTrigger

    svc = _service(config, verbose)
    st = svc.cfg.settings
    hour, minute = (int(x) for x in st.schedule.time.split(":"))

    def job() -> None:
        try:
            result, digest = svc.run_scrape(trigger="schedule")
            log.info("scheduled run %s: %s, %d new", result.run_id, result.status, len(digest.jobs))
        except RunInProgressError as e:
            log.warning("%s", e)
        except Exception:
            log.exception("scheduled run crashed")

    scheduler = BlockingScheduler(timezone=st.general.timezone)
    scheduler.add_job(
        job,
        CronTrigger(hour=hour, minute=minute, timezone=st.general.timezone),
        id="daily-scrape",
        misfire_grace_time=6 * 3600,
        coalesce=True,
        max_instances=1,
    )
    console.print(f"Scheduled daily at {st.schedule.time} {st.general.timezone}. Ctrl+C to stop.")
    if st.schedule.run_on_start_if_missed and svc.needs_catch_up():
        console.print("Last successful run is older than 20h, running now.")
        job()
    with contextlib.suppress(KeyboardInterrupt, SystemExit):
        scheduler.start()


@app.command("list")
def list_jobs(
    config: ConfigOpt = None,
    new: Annotated[
        bool, typer.Option("--new", help="Only jobs first seen in the last run")
    ] = False,
    days: Annotated[
        int | None, typer.Option(help="Only jobs first seen in the last N days")
    ] = None,
    category: Annotated[list[Category] | None, typer.Option("--category")] = None,
    seniority: Annotated[list[Seniority] | None, typer.Option("--seniority")] = None,
    canton: Annotated[list[str] | None, typer.Option("--canton")] = None,
    lang: Annotated[
        list[str] | None, typer.Option("--lang", help="Languages you speak (de, fr, it, en)")
    ] = None,
    search: Annotated[str | None, typer.Option("--search", help="Title/company substring")] = None,
    all_levels: Annotated[
        bool, typer.Option("--all-levels", help="Ignore the configured seniority filter")
    ] = False,
    closed: Annotated[bool, typer.Option("--closed", help="Include closed jobs")] = False,
    borderline: Annotated[bool, typer.Option("--borderline", help="Include borderline")] = False,
    limit: Annotated[int, typer.Option()] = 100,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List stored jobs (defaults to open, relevant, entry-level + unspecified)."""
    svc = _service(config)
    out = svc.cfg.settings.output
    f = output_filter(out, limit=limit, search=search, include_borderline=borderline)
    if all_levels:
        f.seniorities = ()
    if seniority:
        f.seniorities = [s.value for s in seniority]
    if category:
        f.categories = [c.value for c in category]
    if canton:
        f.cantons = [c.upper() for c in canton]
    if lang:
        f.languages = [x.lower() for x in lang]
    if closed:
        f.status = None
    if new:
        last = svc.last_run()
        if last:
            f.first_run_id = last["id"]
    if days:
        since = datetime.now(UTC).timestamp() - days * 86400
        f.first_seen_after = datetime.fromtimestamp(since, UTC).isoformat(timespec="seconds")
        f.order = "newest"
    jobs = svc.query_jobs(f)
    if as_json:
        from dataclasses import asdict

        typer.echo(json.dumps([asdict(j) for j in jobs], ensure_ascii=False, indent=2))
        return
    if not jobs:
        console.print("No jobs match.")
        return
    t = Table(expand=True)
    t.add_column("id", justify="right", style="dim")
    t.add_column("Title", ratio=3)
    t.add_column("Company", ratio=2)
    t.add_column("Place", ratio=1)
    t.add_column("%")
    t.add_column("Level")
    t.add_column("Cat.")
    t.add_column("Seen", style="dim")
    for j in jobs:
        title = f"[link={j.url}]{j.title}[/link]" if j.url else j.title
        t.add_row(
            str(j.id),
            title,
            j.company or "?",
            place(j),
            workload(j),
            SENIORITY_LABELS.get(j.seniority, j.seniority),
            CATEGORY_LABELS.get(j.category, j.category).split(" /")[0],
            j.first_seen_at[:10],
        )
    console.print(t)
    console.print(f"[dim]{len(jobs)} job(s)[/]")


@app.command()
def show(job_id: int, config: ConfigOpt = None) -> None:
    """Show one job with its description, classification details and sources."""
    svc = _service(config)
    with svc.repository() as repo:
        row = repo.get_job(job_id)
        if row is None:
            console.print(f"[red]No job {job_id}[/]")
            raise typer.Exit(1)
        listings = repo.job_listings(job_id)
    console.rule(f"[bold]{row['title']}")
    for key in (
        "company", "sector", "city", "canton", "workload_min", "workload_max", "category",
        "seniority", "employment_type", "relevance_score", "is_relevant", "is_borderline",
        "matched_terms", "languages_required", "salary_min", "salary_max", "posted_at",
        "first_seen_at", "last_seen_at", "status", "closed_at", "llm_verdict",
    ):  # fmt: skip
        if row[key] not in (None, "", "[]"):
            console.print(f"[cyan]{key:>18}[/] {row[key]}")
    for listing in listings:
        console.print(f"[cyan]{'source':>18}[/] {listing['source']}: {listing['url']}")
    if row["description"]:
        console.rule()
        console.print(row["description"])


@app.command()
def stats(config: ConfigOpt = None, as_json: Annotated[bool, typer.Option("--json")] = False):
    """Summary statistics for trend analysis."""
    svc = _service(config)
    s = svc.stats()
    if as_json:
        typer.echo(json.dumps(s, ensure_ascii=False, indent=2))
        return
    console.print(
        f"[bold]{s['active_relevant']}[/] relevant open jobs "
        f"({s['active_total']} stored open, {s['all_time_relevant']} relevant all-time); "
        f"avg. days open (closed relevant): {s['avg_days_open_closed'] or '—'}"
    )
    for title, key, cols in (
        ("By category", "by_category", ("category", "active")),
        ("By seniority", "by_seniority", ("seniority", "active")),
        ("By canton", "by_canton", ("canton", "active")),
        ("Top companies", "top_companies", ("company", "sector", "active")),
        ("New relevant jobs per month", "monthly_new", ("month", "new_relevant", "entry_level")),
    ):
        t = Table(title=title, title_justify="left")
        for c in cols:
            t.add_column(c)
        for r in s[key]:
            t.add_row(*(str(r.get(c, "")) for c in cols))
        console.print(t)


@app.command()
def export(
    config: ConfigOpt = None,
    fmt: Annotated[str, typer.Option("--format", "-f", help="csv | jsonl | parquet")] = "csv",
    output: Annotated[Path | None, typer.Option("--output", "-o")] = None,
    everything: Annotated[
        bool, typer.Option("--all", help="All stored jobs incl. closed and non-relevant")
    ] = False,
) -> None:
    """Export jobs for analysis in pandas/Excel/R."""
    svc = _service(config)
    f = (
        JobFilter(status=None, relevant_only=False)
        if everything
        else JobFilter(status=None, relevant_only=True)
    )
    jobs = svc.query_jobs(f)
    stamp = datetime.now(UTC).strftime("%Y%m%d")
    path = output or svc.cfg.path(Path("exports") / f"jobs-{stamp}.{fmt}")
    try:
        export_jobs(jobs, path, fmt)
    except (RuntimeError, ValueError) as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(2) from e
    console.print(f"Exported {len(jobs)} jobs to {path}")


@app.command()
def reclassify(
    config: ConfigOpt = None,
    no_llm: Annotated[bool, typer.Option("--no-llm", help="Skip the local LLM")] = False,
) -> None:
    """Re-apply keywords.yaml to every stored job (no network needed)."""
    svc = _service(config)
    res = svc.reclassify(use_llm=not no_llm)
    console.print(
        f"{res['changed']} job(s) changed: +{res['became_relevant']} now relevant, "
        f"-{res['no_longer_relevant']} no longer relevant."
    )


@sources_app.command("list")
def sources_list(config: ConfigOpt = None) -> None:
    """Show configured sources."""
    from actjobs.sources import build_sources

    svc = _service(config)
    for s in build_sources(svc.cfg):
        console.print(f"• {s.name}  [dim]{type(s).__name__}[/]")
    no_site = [c.name for c in svc.cfg.companies if c.careers is None]
    if no_site:
        console.print(f"[dim]{len(no_site)} registry companies are covered via job boards only.[/]")


@sources_app.command("check")
def sources_check(
    config: ConfigOpt = None,
    source: Annotated[list[str] | None, typer.Option("--source", "-s")] = None,
    sample: Annotated[int, typer.Option(help="Postings to sample per source")] = 25,
    verbose: VerboseOpt = False,
) -> None:
    """Live smoke test of each source (nothing is stored)."""
    svc = _service(config, verbose)
    try:
        checks = svc.check_sources(source or None, sample)
    except ValueError as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(2) from e
    bad = 0
    for c in checks:
        mark = "[green]✔[/]" if c.ok else "[red]✘[/]"
        bad += not c.ok
        console.print(
            f"{mark} {c.name}: {c.swiss}/{c.sampled} Swiss postings sampled, {c.requests} requests"
        )
        for title in c.sample_titles:
            console.print(f"    [dim]{title}[/]")
        if c.ok and c.swiss == 0:
            console.print("    [yellow]no Swiss postings in the sample (may be legitimate)[/]")
        if c.error:
            console.print(f"    [yellow]{c.error}[/]")
    raise typer.Exit(1 if bad else 0)


@db_app.command("migrate")
def db_migrate(config: ConfigOpt = None) -> None:
    """Create or upgrade the database schema."""
    svc = _service(config)
    with svc.repository() as repo:
        repo.sync_companies(svc.cfg.companies)
    console.print(f"Database ready at {svc.cfg.db_path}")


@db_app.command("runs")
def db_runs(config: ConfigOpt = None) -> None:
    """Show the latest run and per-source health."""
    svc = _service(config)
    last = svc.last_run()
    if not last:
        console.print("No runs yet.")
        return
    console.print(
        f"Run #{last['id']} {last['status']} started {last['started_at']} ({last['trigger']})"
    )
    for s in last["sources"]:
        console.print(
            f"  {s['source']}: {s['status']} fetched={s['fetched']} new={s['new']} "
            f"errors={s['errors']} {s['error'] or ''}"
        )


def main() -> None:  # pragma: no cover
    sys.exit(app())


if __name__ == "__main__":  # pragma: no cover
    main()
