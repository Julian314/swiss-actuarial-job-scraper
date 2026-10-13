"""Optional second opinion from a *local* LLM for borderline jobs.

Disabled by default. Supports Ollama (``/api/chat``) and any OpenAI-compatible local server
(llama.cpp ``llama-server``, LM Studio, vLLM: ``/v1/chat/completions``). Nothing is sent to a
cloud service unless you point ``base_url`` at one yourself.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from actjobs.config import LLMSettings
from actjobs.models import Category, Seniority

log = logging.getLogger(__name__)

# Part of the llm_cache key: bump it whenever SYSTEM_PROMPT or VERDICT_SCHEMA changes.
PROMPT_VERSION = "1"

VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "relevant": {"type": "boolean"},
        "category": {"type": "string", "enum": [c.value for c in Category]},
        "seniority": {"type": "string", "enum": [s.value for s in Seniority]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "reason": {"type": "string"},
    },
    "required": ["relevant", "category", "seniority", "confidence", "reason"],
}

SYSTEM_PROMPT = """You screen Swiss job postings for an actuarial science student/graduate.
RELEVANT: actuarial work (pricing, reserving, valuation, ALM, capital/solvency modelling, SST,
IFRS 17), underwriting, quantitative risk management (market/credit/insurance/model risk,
model validation), quantitative finance, pension-fund analytics, insurance data science/pricing.
NOT RELEVANT: sales/advisory, customer service, claims handling, pure IT/security, HR, marketing,
accounting/bookkeeping, apprenticeships (Lehrstelle/EFZ/CFC), unrelated professions.
Answer only with JSON matching the schema. Postings may be German, French, Italian or English."""


@dataclass(frozen=True, slots=True)
class LLMVerdict:
    """A parsed model answer; enum fields are already clamped to valid values."""

    relevant: bool
    category: str
    seniority: str
    confidence: float
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "relevant": self.relevant,
            "category": self.category,
            "seniority": self.seniority,
            "confidence": self.confidence,
            "reason": self.reason,
        }


class LLMAdjudicator(Protocol):
    """Anything that can give a second opinion on a borderline job.

    ``model_id`` is part of the cache key. ``adjudicate`` returns None when no verdict is
    available (disabled, failed, over the per-run limit, unparseable output).
    """

    model_id: str

    def adjudicate(
        self, title: str, company: str | None, description: str | None
    ) -> LLMVerdict | None: ...


class NullAdjudicator:
    """Used when the LLM is disabled: never returns a verdict."""

    model_id = "none"

    def adjudicate(
        self, title: str, company: str | None, description: str | None
    ) -> LLMVerdict | None:
        return None


def _parse_verdict(content: str) -> LLMVerdict | None:
    """Extract the JSON object from model output (tolerating code fences); None if invalid."""
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text.split("\n", 1)[1] if "\n" in text else text
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        return None
    try:
        data = json.loads(text[start : end + 1])
        category = str(data.get("category", "other"))
        seniority = str(data.get("seniority", "unspecified"))
        return LLMVerdict(
            relevant=bool(data["relevant"]),
            category=category if category in Category._value2member_map_ else "other",
            seniority=seniority if seniority in Seniority._value2member_map_ else "unspecified",
            confidence=float(data.get("confidence", 0.5)),
            reason=str(data.get("reason", ""))[:300],
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


class LocalLLMAdjudicator:
    """Talks to a local model server. Any failure disables it for the rest of the run."""

    def __init__(self, settings: LLMSettings, *, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        self.model_id = f"{settings.backend}:{settings.model}"
        headers = {"Authorization": f"Bearer {settings.api_key}"} if settings.api_key else {}
        self._client = httpx.Client(
            base_url=settings.base_url.rstrip("/"),
            timeout=settings.timeout_seconds,
            headers=headers,
            transport=transport,
        )
        self.available = True
        self.calls = 0

    def close(self) -> None:
        self._client.close()

    def _user_prompt(self, title: str, company: str | None, description: str | None) -> str:
        desc = (description or "(no description)")[:4000]
        return f"Title: {title}\nCompany: {company or 'unknown'}\n\nDescription:\n{desc}"

    def adjudicate(
        self, title: str, company: str | None, description: str | None
    ) -> LLMVerdict | None:
        if not self.available or self.calls >= self.settings.max_jobs_per_run:
            return None
        self.calls += 1
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": self._user_prompt(title, company, description)},
        ]
        try:
            if self.settings.backend == "ollama":
                resp = self._client.post(
                    "/api/chat",
                    json={
                        "model": self.settings.model,
                        "messages": messages,
                        "stream": False,
                        "format": VERDICT_SCHEMA,
                        "options": {"temperature": 0},
                    },
                )
                resp.raise_for_status()
                content = resp.json()["message"]["content"]
            else:
                resp = self._client.post(
                    "/v1/chat/completions",
                    json={
                        "model": self.settings.model,
                        "messages": messages,
                        "temperature": 0,
                        "response_format": {
                            "type": "json_schema",
                            "json_schema": {"name": "verdict", "schema": VERDICT_SCHEMA},
                        },
                    },
                )
                resp.raise_for_status()
                content = resp.json()["choices"][0]["message"]["content"]
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as e:
            log.warning("local LLM unavailable (%s); continuing with rule-based verdicts", e)
            self.available = False
            return None
        verdict = _parse_verdict(content)
        if verdict is None:
            log.warning("local LLM returned unparseable output for %r", title)
        return verdict


def build_adjudicator(settings: LLMSettings) -> LLMAdjudicator:
    """A ``LocalLLMAdjudicator`` if ``[llm] enabled``, else a ``NullAdjudicator``."""
    return LocalLLMAdjudicator(settings) if settings.enabled else NullAdjudicator()
