"""Config-driven adapter for simple server-rendered career pages.

Config example::

    careers:
      type: html
      list_url: https://www.example-pk.ch/jobs
      item: "li.job"                # CSS selector for one posting
      title: "a"                     # selector inside the item (text = title)
      link: "a"                      # selector whose href is the posting URL (default: title)
      location: ".location"          # optional
      date: ".date"                  # optional
      detail: ".job-description"     # optional selector on the detail page
      default_location: "Zürich"     # used when the page shows no location
      swiss_only: true
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from typing import Any
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from actjobs.config import Company
from actjobs.http import BlockedError, FetchError
from actjobs.models import RawJob
from actjobs.pipeline.normalize import html_to_text, parse_human_date
from actjobs.sources.base import Source, SourceContext, json_ld_description


class GenericHtmlSource(Source):
    """CSS-selector scraper; the posting ID is a hash of its link (or title)."""

    def __init__(self, company: Company, cfg: dict[str, Any]) -> None:
        self.company = company
        self.name = f"company:{company.key}"
        urls = cfg.get("list_urls") or [cfg["list_url"]]
        self.list_urls = [str(u) for u in urls]
        self.item = str(cfg["item"])
        self.title = str(cfg.get("title", "a"))
        self.link = str(cfg.get("link", self.title))
        self.location = cfg.get("location")
        self.date = cfg.get("date")
        self.detail = cfg.get("detail")
        self.default_location = cfg.get("default_location")
        self.default_country = "CH" if cfg.get("swiss_only") else None
        self.supports_detail = True

    def fetch(self, ctx: SourceContext) -> Iterator[RawJob]:
        for list_url in self.list_urls:
            try:
                resp = ctx.http.get_ok(list_url)
            except BlockedError:
                raise
            except FetchError as e:
                ctx.error(f"{self.name}: {e}")
                continue
            yield from self.parse(resp.text, list_url)

    def parse(self, html: str, page_url: str) -> Iterator[RawJob]:
        """Yield one RawJob per ``item`` match.

        Raises:
            FetchError: ``item`` matched nothing (layout change).
        """
        tree = LexborHTMLParser(html)
        items = tree.css(self.item)
        if not items:
            raise FetchError(f"{self.name}: selector {self.item!r} matched nothing at {page_url}")
        for item in items:
            title_node = item.css_first(self.title)
            link_node = item.css_first(self.link) or title_node
            if not title_node:
                continue
            title = title_node.text(strip=True)
            href = (link_node.attributes.get("href") if link_node else None) or ""
            url = urljoin(page_url, href) if href else page_url
            loc_node = item.css_first(self.location) if self.location else None
            date_node = item.css_first(self.date) if self.date else None
            ident = href or title
            yield RawJob(
                source=self.name,
                source_job_id=hashlib.sha1(ident.encode()).hexdigest()[:16],
                url=url,
                title=title,
                company=self.company.name,
                location_text=(loc_node.text(strip=True) if loc_node else None)
                or self.default_location,
                posted_at=parse_human_date(date_node.text(strip=True)) if date_node else None,
                raw={"href": href},
            )

    def fetch_detail(self, ctx: SourceContext, job: RawJob) -> None:
        """Description from the ``detail`` selector, else from JSON-LD."""
        if job.url in self.list_urls:
            return
        resp = ctx.http.get_ok(job.url)
        if self.detail:
            node = LexborHTMLParser(resp.text).css_first(self.detail)
            if node:
                job.description = html_to_text(node.html or "") or None
                return
        job.description = json_ld_description(resp.text)
