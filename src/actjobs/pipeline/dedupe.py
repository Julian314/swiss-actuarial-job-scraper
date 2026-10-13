"""Cross-source identity of a posting."""

from __future__ import annotations

import hashlib

from actjobs.pipeline.normalize import fold


def fingerprint(company_key: str, title_key: str, canton: str | None, city: str | None) -> str:
    """Stable ID for "the same job" across jobs.ch, jobup.ch and the employer's own site.

    Company + cleaned title + canton (falls back to city). Two genuinely separate openings
    with identical title at the same employer and canton collapse into one job; that is the
    desired behavior for reposts and acceptable for trend analysis.

    Args:
        company_key: Registry key of the resolved company, or the normalized raw name.
        title_key: ``normalize.title_key`` of the title.
        canton: Two-letter canton code, if known.
        city: Used only when the canton is unknown.

    Returns:
        20 hex characters (truncated SHA-1), stored in ``jobs.fingerprint``.
    """
    place = (canton or fold(city or "")).lower()
    basis = f"{company_key}|{title_key}|{place}"
    return hashlib.sha1(basis.encode("utf-8")).hexdigest()[:20]
