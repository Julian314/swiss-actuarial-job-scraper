"""Source interface and helpers shared by all adapters."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from actjobs.http import BlockedError, FetchError, HttpClient
from actjobs.models import RawJob
from actjobs.pipeline.normalize import html_to_text

log = logging.getLogger(__name__)


@dataclass
class SourceContext:
    """What an adapter may use during ``fetch``: deliberately no database or classifier.

    Attributes:
        http: The run's shared ``HttpClient``.
        title_score: Rough title-only relevance score, used to stop paginating fuzzy searches.
        borderline_score: Score from which a title counts as promising.
        errors: Recoverable problems recorded via ``error()``; any entry makes the source
            ``degraded``.
    """

    http: HttpClient
    # Rough title-only relevance score; adapters use it to stop paginating fuzzy searches.
    title_score: Callable[[str], float] = lambda _t: 0.0
    borderline_score: float = 2.0
    errors: list[str] = field(default_factory=list)

    def error(self, message: str) -> None:
        """Log and record a recoverable problem; the source keeps going."""
        log.warning(message)
        self.errors.append(message)


class Source:
    """Base class for adapters. Subclasses yield ``RawJob`` objects from ``fetch``.

    Error contract: call ``ctx.error()`` for recoverable problems (source ends ``degraded``),
    let ``BlockedError`` propagate (``blocked``), and raise ``FetchError`` when the site can no
    longer be parsed at all (``failed``). None of these let jobs be closed.

    Attributes:
        name: Unique source name, e.g. ``jobs.ch`` or ``company:<key>``.
        default_country: ``"CH"`` for Swiss-only listings, so postings without a readable
            location count as Swiss.
        supports_detail: Whether ``fetch_detail`` does anything; the runner only calls it then.
        expect_results: Whether zero postings in a run should mark the source unhealthy.
    """

    name: str = "source"
    default_country: str | None = None
    supports_detail: bool = False
    expect_results: bool = True

    def fetch(self, ctx: SourceContext) -> Iterator[RawJob]:
        """Yield every current posting, lazily and deduplicated within the run.

        ``source_job_id`` must be stable across runs: it drives dedupe and closing.
        """
        raise NotImplementedError

    def fetch_detail(self, ctx: SourceContext, job: RawJob) -> None:
        """Fill ``job.description`` (and possibly locations) from the detail page.

        Called only for promising postings without a description, and only if
        ``supports_detail`` is true. Leave fields empty rather than raising when nothing is
        found.
        """

    def is_still_open(self, ctx: SourceContext, source_job_id: str, url: str) -> bool | None:
        """Check a posting that disappeared from listings.

        Returns:
            True if clearly still online (keeps the job open), False if clearly gone, None if
            this cannot be determined. Only True prevents closing.
        """
        return None

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.name}>"


_LD_JSON_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S | re.I
)


def find_json_ld(html: str, type_name: str = "JobPosting") -> dict[str, Any] | None:
    """Return the first schema.org object of the given @type embedded in the page."""
    for m in _LD_JSON_RE.finditer(html):
        try:
            data = json.loads(m.group(1).strip())
        except json.JSONDecodeError:
            continue
        stack: list[Any] = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, dict):
                t = item.get("@type")
                if t == type_name or (isinstance(t, list) and type_name in t):
                    return item
                if "@graph" in item:
                    stack.append(item["@graph"])
    return None


def json_ld_description(html: str) -> str | None:
    """Plain-text ``description`` of the page's schema.org JobPosting, if any."""
    posting = find_json_ld(html)
    if posting and posting.get("description"):
        return html_to_text(str(posting["description"])) or None
    return None


def extract_assigned_json(html: str, variable: str) -> dict[str, Any]:
    """Parse ``<variable> = {...}`` embedded in an inline script (e.g. ``__INIT__``).

    Raises:
        BlockedError: The variable is missing and the page looks like a captcha/challenge.
        FetchError: The variable is missing or is not a JSON object (layout change).
    """
    m = re.search(rf"{re.escape(variable)}\s*=\s*", html)
    if not m:
        lowered = html[:20000].lower()
        if "captcha" in lowered or "challenge" in lowered:
            raise BlockedError(f"bot challenge instead of page state ({variable} missing)")
        raise FetchError(f"{variable} not found in page; layout may have changed")
    try:
        obj, _ = json.JSONDecoder().raw_decode(html, m.end())
    except json.JSONDecodeError as e:
        raise FetchError(f"could not parse {variable}: {e}") from e
    if not isinstance(obj, dict):
        raise FetchError(f"{variable} is not an object")
    return obj
