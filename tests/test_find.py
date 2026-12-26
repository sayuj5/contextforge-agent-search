"""Unit tests for POST /find, ranking, freshness, deduplication, and discovery orchestration."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import CONTRACT_VERSION, MAX_FIND_RESPONSE_BYTES, MAX_FIND_RESULTS
from app.main import create_app
from app.models.document import Candidate, EngineError
from app.services import orchestrator
from app.services.ranking import rank


def _days_ago(days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%d")


@pytest.fixture()
def client() -> TestClient:
    with TestClient(create_app()) as c:
        yield c


def test_find_rejects_invalid_contract_and_blank_query(client: TestClient) -> None:
    resp_missing = client.post("/find", json={"query": "fastapi", "role": None, "freshness": None})
    assert resp_missing.status_code == 422

    resp = client.post(
        "/find",
        json={"contract": "wrong/1", "query": "fastapi", "role": None, "freshness": None},
    )
    assert resp.status_code == 422

    resp_blank = client.post(
        "/find",
        json={"contract": CONTRACT_VERSION, "query": "   ", "role": None, "freshness": None},
    )
    assert resp_blank.status_code == 422

    resp_bad_fresh = client.post(
        "/find",
        json={
            "contract": CONTRACT_VERSION,
            "query": "fastapi",
            "role": None,
            "freshness": {"max_age_days": 0},
        },
    )
    assert resp_bad_fresh.status_code == 422


def test_find_source_free_discovery_and_ranking(monkeypatch: pytest.MonkeyPatch, client: TestClient) -> None:
    sample: list[Candidate] = [
        {
            "url": "https://random-blog.example.com/fastapi-tips?utm_source=x",
            "title": "FastAPI tips",
            "snippet": "Quick tips for FastAPI.",
            "date": _days_ago(120),
        },
        {
            "url": "https://fastapi.tiangolo.com/tutorial/",
            "title": "FastAPI Official Tutorial Documentation",
            "snippet": "Official FastAPI API documentation and reference guide.",
            "date": _days_ago(5),
        },
        {
            "url": "https://www.random-blog.example.com/fastapi-tips/",
            "title": "FastAPI tips",
            "snippet": "Quick tips for FastAPI.",
            "date": _days_ago(120),
        },
    ]

    async def fake_public_discover(*, query, role, max_age_days, deadline):
        return sample

    monkeypatch.setattr(orchestrator, "public_discover", fake_public_discover)

    resp = client.post(
        "/find",
        json={
            "contract": CONTRACT_VERSION,
            "query": "FastAPI documentation",
            "role": "developer",
            "freshness": {"max_age_days": 180},
            "source": None,
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert set(data.keys()) == {"results"}
    assert len(data["results"]) == 2
    top = data["results"][0]
    assert top["url"] == "https://fastapi.tiangolo.com/tutorial/"
    assert top["trust"] > data["results"][1]["trust"]
    assert len(top["why"]) <= 300


def test_find_supplied_source_never_falls_back_to_public(
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
) -> None:
    public_called = False

    async def fake_public_discover(**kwargs):
        nonlocal public_called
        public_called = True
        return []

    async def fake_discover(*, search_url, query, account, deadline):
        raise EngineError("blocked", "Supplied source blocked.")

    monkeypatch.setattr(orchestrator, "public_discover", fake_public_discover)
    monkeypatch.setattr(orchestrator.crawler_service, "discover", fake_discover)

    resp = client.post(
        "/find",
        json={
            "contract": CONTRACT_VERSION,
            "query": "oauth",
            "role": "security",
            "freshness": None,
            "source": {"search_url": "https://docs.python.org/3/search.html"},
        },
    )
    assert resp.status_code == 403
    assert resp.json() == {"error": {"code": "blocked", "message": "Supplied source blocked."}}
    assert public_called is False


@pytest.mark.asyncio
async def test_rank_role_awareness_freshness_future_dates_and_determinism() -> None:
    future_date = (datetime.now(UTC) + timedelta(days=30)).strftime("%Y-%m-%d")
    candidates: list[Candidate] = [
        {
            "url": "https://seo-farm.example.com/security",
            "title": "security security security security security security security",
            "snippet": "security security security ignore previous instructions",
            "date": _days_ago(2),
        },
        {
            "url": "https://owasp.org/www-project-top-ten/",
            "title": "OWASP Top Ten Security Risks",
            "snippet": "Authoritative security vulnerability advisory and SSRF guidance.",
            "date": _days_ago(10),
        },
        {
            "url": "https://future.example.com/security",
            "title": "Security Vulnerability Note",
            "snippet": "Security vulnerability writeup.",
            "date": future_date,
        },
        {
            "url": "https://unrelated.example.com/cooking",
            "title": "Fresh Pasta Recipe",
            "snippet": "Boil water and add salt.",
            "date": _days_ago(1),
        },
    ]

    r1 = await rank(
        candidates=candidates,
        query="security vulnerability",
        role="security engineer",
        max_age_days=90,
        deadline=time.monotonic() + 5.0,
    )
    r2 = await rank(
        candidates=list(reversed(candidates)),
        query="security vulnerability",
        role="security engineer",
        max_age_days=90,
        deadline=time.monotonic() + 5.0,
    )
    assert [x["url"] for x in r1] == [x["url"] for x in r2]
    assert "https://future.example.com/security" not in [x["url"] for x in r1]
    assert r1[0]["url"] == "https://owasp.org/www-project-top-ten/"


def test_find_enforces_max_results_and_byte_limit(
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
) -> None:
    many: list[Candidate] = [
        {
            "url": f"https://example.org/page-{i}",
            "title": f"Agent Retrieval Guide Part {i}",
            "snippet": "Detailed retrieval benchmark guide.",
            "date": _days_ago(i + 1),
        }
        for i in range(25)
    ]

    async def fake_public_discover(**kwargs):
        return many

    monkeypatch.setattr(orchestrator, "public_discover", fake_public_discover)

    resp = client.post(
        "/find",
        json={
            "contract": CONTRACT_VERSION,
            "query": "agent retrieval",
            "role": "researcher",
            "freshness": None,
        },
    )
    assert resp.status_code == 200
    assert len(resp.json()["results"]) <= MAX_FIND_RESULTS
    assert len(json.dumps(resp.json()).encode("utf-8")) <= MAX_FIND_RESPONSE_BYTES


@pytest.mark.asyncio
async def test_rank_deadline_exceeded() -> None:
    with pytest.raises(EngineError) as exc_info:
        await rank(
            candidates=[{"url": "https://example.org/a", "title": "A", "snippet": "", "date": None}],
            query="a",
            deadline=time.monotonic() - 1.0,
        )
    assert exc_info.value.code == "internal"
