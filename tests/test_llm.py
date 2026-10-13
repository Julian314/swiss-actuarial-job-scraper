import json

import httpx
import respx

from actjobs.config import LLMSettings
from actjobs.pipeline.llm import (
    LocalLLMAdjudicator,
    NullAdjudicator,
    _parse_verdict,
    build_adjudicator,
)

VERDICT = {
    "relevant": True,
    "category": "pension",
    "seniority": "unspecified",
    "confidence": 0.8,
    "reason": "pension fund analytics",
}


def test_disabled_by_default() -> None:
    assert isinstance(build_adjudicator(LLMSettings()), NullAdjudicator)


@respx.mock
def test_ollama_backend() -> None:
    route = respx.post("http://localhost:11434/api/chat").respond(
        200, json={"message": {"role": "assistant", "content": json.dumps(VERDICT)}}
    )
    adj = LocalLLMAdjudicator(LLMSettings(enabled=True))
    v = adj.adjudicate("Product Manager BVG", "Pax", "Analyse der Vorsorgepläne")
    assert v and v.relevant and v.category == "pension"
    body = json.loads(route.calls[0].request.content)
    assert body["format"]["required"] and body["options"]["temperature"] == 0
    assert body["stream"] is False


@respx.mock
def test_openai_compatible_backend() -> None:
    respx.post("http://localhost:8080/v1/chat/completions").respond(
        200,
        json={"choices": [{"message": {"content": "```json\n" + json.dumps(VERDICT) + "\n```"}}]},
    )
    adj = LocalLLMAdjudicator(
        LLMSettings(enabled=True, backend="openai_compatible", base_url="http://localhost:8080")
    )
    assert adj.adjudicate("x", None, None).confidence == 0.8


@respx.mock
def test_unreachable_server_disables_for_run() -> None:
    route = respx.post("http://localhost:11434/api/chat").mock(
        side_effect=httpx.ConnectError("refused")
    )
    adj = LocalLLMAdjudicator(LLMSettings(enabled=True))
    assert adj.adjudicate("a", None, None) is None
    assert adj.adjudicate("b", None, None) is None
    assert route.call_count == 1 and adj.available is False


@respx.mock
def test_max_jobs_per_run() -> None:
    respx.post("http://localhost:11434/api/chat").respond(
        200, json={"message": {"content": json.dumps(VERDICT)}}
    )
    adj = LocalLLMAdjudicator(LLMSettings(enabled=True, max_jobs_per_run=1))
    assert adj.adjudicate("a", None, None) is not None
    assert adj.adjudicate("b", None, None) is None


def test_parse_verdict_rejects_garbage_and_clamps_enums() -> None:
    assert _parse_verdict("no json here") is None
    v = _parse_verdict(
        '{"relevant": false, "category": "nonsense", "seniority": "x", "confidence": 0.1, "reason": ""}'
    )
    assert v and v.category == "other" and v.seniority == "unspecified"


@respx.mock
def test_runner_uses_llm_only_for_borderline_and_caches(app_config) -> None:
    from actjobs.db.migrate import connect, migrate
    from actjobs.db.repository import Repository
    from actjobs.http import HttpClient
    from actjobs.pipeline.classify import Classifier
    from actjobs.pipeline.runner import Runner

    route = respx.post("http://localhost:11434/api/chat").respond(
        200, json={"message": {"content": json.dumps(VERDICT)}}
    )
    conn = connect(app_config.db_path)
    migrate(conn)
    repo = Repository(conn)
    clf = Classifier(app_config.keywords, "t")
    adj = LocalLLMAdjudicator(LLMSettings(enabled=True))
    runner = Runner(app_config, repo, HttpClient(app_config.settings.http), clf, adj)

    clear = runner.classify("fp1", "Junior Aktuar", None, None, None, "X")
    assert clear.is_relevant and clear.llm_verdict is None and route.call_count == 0

    borderline = runner.classify(
        "fp2", "Product Manager Berufliche Vorsorge", None, "insurance", None, "Pax"
    )
    assert borderline.is_relevant and borderline.llm_verdict["model"].startswith("ollama:")
    assert route.call_count == 1
    runner.classify("fp2", "Product Manager Berufliche Vorsorge", None, "insurance", None, "Pax")
    assert route.call_count == 1  # cached
