"""Digest delivery. The future Discord bot can reuse DiscordWebhookNotifier or the service API."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

import httpx
from rich.console import Console

from actjobs.report import CATEGORY_LABELS, Digest, place, render_console, render_markdown, workload

log = logging.getLogger(__name__)


class Notifier(Protocol):
    """Digest delivery target. ``channel`` is the key used in the ``notifications`` table."""

    channel: str

    def send(self, digest: Digest) -> list[int]:
        """Deliver the digest; return the IDs of jobs that were actually delivered."""
        ...


class ConsoleNotifier:
    """Prints the digest with Rich; never marks jobs as notified."""

    channel = "console"

    def __init__(self, console: Console | None = None) -> None:
        self.console = console or Console()

    def send(self, digest: Digest) -> list[int]:
        render_console(digest, self.console)
        return []  # console output does not count as "notified"


class MarkdownFileNotifier:
    """Writes ``<report_dir>/YYYY-MM-DD.md`` (``-run<id>`` suffix if that file exists)."""

    channel = "markdown"

    def __init__(self, report_dir: Path, tz: str = "Europe/Zurich") -> None:
        self.report_dir = report_dir
        self.tz = tz
        self.last_path: Path | None = None

    def send(self, digest: Digest) -> list[int]:
        self.report_dir.mkdir(parents=True, exist_ok=True)
        local = digest.generated_at.astimezone(ZoneInfo(self.tz))
        path = self.report_dir / f"{local:%Y-%m-%d}.md"
        if path.exists() and digest.run:  # several runs on one day
            path = self.report_dir / f"{local:%Y-%m-%d}-run{digest.run.run_id}.md"
        path.write_text(render_markdown(digest, self.tz), encoding="utf-8")
        self.last_path = path
        log.info("digest written to %s", path)
        return [j.id for j in digest.jobs]


class DiscordWebhookNotifier:
    """Posts the digest to a Discord channel webhook (messages are split at 2000 chars)."""

    def __init__(self, webhook_url: str, channel: str = "discord-webhook") -> None:
        self.webhook_url = webhook_url
        self.channel = channel

    def _messages(self, digest: Digest) -> list[str]:
        """Render the digest as Discord messages of at most ~1900 characters each."""
        header = f"**{len(digest.jobs)} new actuarial/risk jobs in Switzerland**"
        lines = [header]
        for cat in CATEGORY_LABELS:
            jobs = [j for j in digest.jobs if j.category == cat]
            if not jobs:
                continue
            lines.append(f"\n__{CATEGORY_LABELS[cat]}__")
            for j in jobs:
                extra = " · ".join(x for x in [place(j), workload(j)] if x)
                link = f"<{j.url}>" if j.url else ""
                lines.append(f"• **{j.title}** — {j.company or '?'} · {extra} {link}".rstrip())
        for w in digest.warnings:
            lines.append(f"⚠️ {w}")
        chunks: list[str] = []
        current = ""
        for line in lines:
            line = line[:1900]
            if len(current) + len(line) + 1 > 1900:
                chunks.append(current)
                current = ""
            current += line + "\n"
        if current.strip():
            chunks.append(current)
        return chunks

    def send(self, digest: Digest) -> list[int]:
        """Post the digest; silent when there are neither jobs nor warnings."""
        if not digest.jobs and not digest.warnings:
            return []
        with httpx.Client(timeout=20) as client:
            for msg in self._messages(digest):
                resp = client.post(
                    self.webhook_url, json={"content": msg, "allowed_mentions": {"parse": []}}
                )
                resp.raise_for_status()
        return [j.id for j in digest.jobs]


def discord_webhook_url(configured: str) -> str:
    """``$ACTJOBS_DISCORD_WEBHOOK`` if set, else the configured URL (may be empty)."""
    return os.environ.get("ACTJOBS_DISCORD_WEBHOOK") or configured
