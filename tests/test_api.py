"""Unit tests for security, validation, cache isolation, and /inspect /open limits."""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from app.config import CONTRACT_VERSION
from app.main import create_app
from app.models.document import EngineError, Page
from app.security import redact_secrets, sanitize_headers_for_log, validate_url, validate_url_async
from app.services import orchestrator
from app.services.cache import document_cache


@pytest.fixture(autouse=True)
async def _clear_cache() -> None:
    await document_cache.clear()


@pytest.fixture()
def client() -> TestClient:
    with TestClient(create_app()) as c:
        yield c


def test_health_endpoint(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "contract": CONTRACT_VERSION}


def test_ssrf_and_url_validation() -> None:
    assert validate_url("HTTPS://Example.COM/docs#frag") == "https://example.com/docs"

    for bad_url in (
        "file:///etc/passwd",
        "http://127.0.0.1:8787/health",
        "http://localhost/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
        "http://[::ffff:127.0.0.1]/admin",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "https://user:secret@example.com/private",
    ):
        with pytest.raises(EngineError):
            validate_url(bad_url)


@pytest.mark.asyncio
async def test_validate_url_async_blocks_private_dns_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    loop = asyncio.get_running_loop()

    async def fake_getaddrinfo(host, port, *args, **kwargs):
        return [(2, 1, 6, "", ("10.20.30.40", 443))]

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(EngineError) as exc_info:
        await validate_url_async("https://rebind.example.com/data")
    assert exc_info.value.code == "blocked"


def test_inspect_and_open_require_contract_field(client: TestClient) -> None:
    insp = client.post("/inspect", json={"url": "https://example.org/doc", "query": ""})
    assert insp.status_code == 422
    assert insp.json()["error"]["code"] == "unsupported"

    opened = client.post("/open", json={"url": "https://example.org/doc", "slice_id": "sec_123"})
    assert opened.status_code == 422
    assert opened.json()["error"]["code"] == "unsupported"


def test_credential_safe_redaction() -> None:
    assert "[REDACTED]" in redact_secrets("Authorization: Bearer super-secret-token-123")
    masked = sanitize_headers_for_log({"Authorization": "Bearer abc", "Accept": "text/html"})
    assert masked["Authorization"] == "[REDACTED]"
    assert masked["Accept"] == "text/html"


def test_inspect_oversized_warnings_raises_internal_error(
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
) -> None:
    async def fake_fetch_page(*, url, account, deadline):
        return Page(
            url=url,
            final_url=url,
            html="<h1>Title</h1><p>Body</p>",
            text="Title Body",
            date=None,
            rendered=False,
            warnings=[{"code": "other", "detail": "X" * 70_000}],
        )

    async def fake_make_outline(*, document, query, deadline):
        return {"outline": [], "warnings": [{"code": "other", "detail": "X" * 70_000}]}

    monkeypatch.setattr(orchestrator.crawler_service, "fetch_page", fake_fetch_page)
    monkeypatch.setattr(orchestrator.inspection_service, "make_outline", fake_make_outline)

    resp = client.post(
        "/inspect",
        json={"contract": CONTRACT_VERSION, "url": "https://example.org/warn", "query": ""},
    )
    assert resp.status_code == 500
    assert resp.json()["error"]["code"] == "internal"
