"""Logging: Rich console handler plus a daily-rotated file in ``log_dir``."""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

from rich.logging import RichHandler


def setup_logging(log_dir: Path | None, verbose: bool = False) -> None:
    """Configure the root logger once per process (later calls are no-ops).

    The console shows WARNING and above (DEBUG with ``verbose``); ``log_dir/actjobs.log``
    gets INFO and above, rotated at midnight, 30 days kept.
    """
    root = logging.getLogger()
    if getattr(root, "_actjobs_configured", False):
        return
    root.setLevel(logging.DEBUG)
    console = RichHandler(level=logging.DEBUG if verbose else logging.WARNING, show_path=False)
    root.addHandler(console)
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.TimedRotatingFileHandler(
            log_dir / "actjobs.log", when="midnight", backupCount=30, encoding="utf-8"
        )
        fh.setLevel(logging.INFO)
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(fh)
    for noisy in ("httpx", "httpcore", "apscheduler"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    root._actjobs_configured = True  # type: ignore[attr-defined]
