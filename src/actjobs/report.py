"""Daily digest rendering (console + Markdown) and data export."""

from __future__ import annotations

import csv
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from rich.console import Console
from rich.table import Table

from actjobs.models import JobRecord

if TYPE_CHECKING:
    from actjobs.pipeline.runner import RunResult

CATEGORY_LABELS = {
    "actuarial": "Actuarial",
    "underwriting": "Underwriting",
    "insurance_finance": "Insurance finance / Solvency / Reinsurance",
    "quant_alm": "Quant / ALM",
    "risk_management": "Risk management",
    "pension": "Pensions",
    "data_analytics": "Pricing / Data / Statistics",
    "other": "Other",
}
SENIORITY_LABELS = {
    "intern": "Internship",
    "working_student": "Working student",
    "trainee": "Trainee / Graduate programme",
    "graduate": "Graduate / Entry",
    "junior": "Junior",
    "unspecified": "—",
    "senior": "Senior",
    "lead": "Lead",
}


@dataclass
class Digest:
    """What notifiers receive after a run.

    Attributes:
        generated_at: UTC creation time.
        run: The run it summarizes (None when built without a run).
        jobs: New jobs of this run that pass the output filter.
        hidden_new: New relevant jobs the output filter hid (e.g. senior roles).
        stats: ``Repository.stats()`` at digest time.
        warnings: Source-health warnings of the run.
    """

    generated_at: datetime
    run: RunResult | None
    jobs: list[JobRecord]  # new jobs passing the output filter
    hidden_new: int  # relevant new jobs filtered out (e.g. senior)
    stats: dict[str, Any]
    warnings: list[str] = field(default_factory=list)


def workload(j: JobRecord) -> str:
    """'80–100%', '100%' or '' when unknown."""
    if j.workload_min is None:
        return ""
    if j.workload_min == j.workload_max:
        return f"{j.workload_min}%"
    return f"{j.workload_min}–{j.workload_max}%"


def place(j: JobRecord) -> str:
    """'Zürich (ZH)', the canton alone, or 'Switzerland' when unknown."""
    if j.city and j.canton and j.canton not in j.city:
        return f"{j.city} ({j.canton})"
    return j.city or j.canton or "Switzerland"


def _grouped(jobs: list[JobRecord]) -> dict[str, list[JobRecord]]:
    """Jobs grouped by category, in ``CATEGORY_LABELS`` order, empty groups omitted."""
    out: dict[str, list[JobRecord]] = {}
    for key in CATEGORY_LABELS:
        group = [j for j in jobs if j.category == key]
        if group:
            out[key] = group
    return out


def render_markdown(d: Digest, tz: str = "Europe/Zurich") -> str:
    """The daily Markdown report: jobs by category, source-health warnings, run footer."""
    local = d.generated_at.astimezone(ZoneInfo(tz))
    lines = [f"# Actuarial & risk jobs in Switzerland — {local:%A %d.%m.%Y}", ""]
    s = d.stats
    lines.append(
        f"**{len(d.jobs)} new** matching your filters"
        + (f" (+{d.hidden_new} hidden by seniority/filters)" if d.hidden_new else "")
        + f" · {s.get('active_relevant', 0)} relevant jobs currently open"
    )
    lines.append("")
    if not d.jobs:
        lines.append("_No new matching jobs today._")
    for cat, jobs in _grouped(d.jobs).items():
        lines += [f"## {CATEGORY_LABELS[cat]} ({len(jobs)})", ""]
        for j in jobs:
            bits = [place(j)]
            if workload(j):
                bits.append(workload(j))
            if j.seniority != "unspecified":
                bits.append(SENIORITY_LABELS.get(j.seniority, j.seniority))
            if j.languages_required:
                bits.append("/".join(x.upper() for x in j.languages_required))
            title = f"[{j.title}]({j.url})" if j.url else j.title
            lines.append(f"- **{title}** — {j.company or '?'} · {' · '.join(bits)}")
        lines.append("")
    if d.warnings:
        lines += ["## Source health", ""]
        lines += [f"- ⚠️ {w}" for w in d.warnings]
        lines.append("")
    if d.run:
        total_req = sum(r.requests for r in d.run.sources)
        lines.append(
            f"<sub>Run #{d.run.run_id} · {d.run.status} · {len(d.run.sources)} sources · "
            f"{total_req} requests · {d.run.closed} postings closed</sub>"
        )
    return "\n".join(lines).rstrip() + "\n"


def render_console(d: Digest, console: Console | None = None) -> None:
    """Print the digest as a Rich table."""
    console = console or Console()
    s = d.stats
    console.rule(f"[bold]{len(d.jobs)} new matching jobs[/]  ·  {s.get('active_relevant', 0)} open")
    if d.jobs:
        table = Table(show_lines=False, expand=True)
        table.add_column("Category", style="cyan", no_wrap=True)
        table.add_column("Title", style="bold", ratio=3)
        table.add_column("Company", ratio=2)
        table.add_column("Place", ratio=1)
        table.add_column("%", no_wrap=True)
        table.add_column("Level", no_wrap=True)
        for j in sorted(d.jobs, key=lambda x: (list(CATEGORY_LABELS).index(x.category), x.title)):
            title = f"[link={j.url}]{j.title}[/link]" if j.url else j.title
            table.add_row(
                CATEGORY_LABELS.get(j.category, j.category).split(" /")[0],
                title,
                j.company or "?",
                place(j),
                workload(j),
                SENIORITY_LABELS.get(j.seniority, j.seniority),
            )
        console.print(table)
    if d.hidden_new:
        console.print(f"[dim]{d.hidden_new} more relevant new job(s) hidden by output filters[/]")
    for w in d.warnings:
        console.print(f"[yellow]⚠ {w}[/]")


def export_jobs(jobs: list[JobRecord], path: Path, fmt: str) -> Path:
    """Write jobs as ``csv``, ``jsonl`` or ``parquet``; list fields become comma-joined.

    Raises:
        RuntimeError: Parquet requested without the ``analysis`` extra installed.
        ValueError: Unknown format.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [asdict(j) for j in jobs]
    for r in rows:
        r["languages_required"] = ",".join(r["languages_required"])
        r["sources"] = ",".join(r["sources"])
    if fmt == "csv":
        with path.open("w", newline="", encoding="utf-8") as f:
            fields = list(JobRecord.__dataclass_fields__)
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)
    elif fmt == "jsonl":
        with path.open("w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    elif fmt == "parquet":
        try:
            import pandas as pd
        except ImportError as e:  # pragma: no cover - optional dependency
            raise RuntimeError("parquet export needs: uv sync --extra analysis") from e
        pd.DataFrame(rows).to_parquet(path, index=False)
    else:
        raise ValueError(f"unknown export format {fmt!r}")
    return path
