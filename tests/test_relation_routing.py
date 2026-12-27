"""Offline routing and evidence checks using fictional subjects."""

import time

import pytest

from app.services import catalogs, discovery
from app.services.source_extracts import select_extract
from tests.test_linked_evidence import document


@pytest.mark.parametrize(
    "query,expected",
    [
        ("latest series", [3]),
        ("previous to latest series", [2]),
        ("edition before the most recent", [2]),
        ("most recent conference", [3]),
        ("two newest releases", [3, 2]),
        ("newest and the one before it", [3, 2]),
    ],
)
def test_relative_edition(query, expected):
    assert catalogs._edition([3, 2], query) == expected
    assert catalogs._edition([], query) == []


@pytest.mark.asyncio
async def test_find_biography_via_explicit_attribution(monkeypatch):
    query = "biography birth year of the engineer the Stone Tower is named for"
    assert discovery._entity_title(query) == "Stone Tower"
    source = dict(url="https://en.wikipedia.org/wiki/Stone_Tower", title="Stone Tower", date=None, snippet="")

    async def catalog(url, deadline):
        return '<p>The tower is named after <a href="/wiki/Red_Alder_(engineer)">Red Alder</a>.</p>'

    monkeypatch.setattr(catalogs, "_catalog", catalog)
    result = await discovery._with_biography([source], query, time.monotonic() + 5)
    assert len(result) == 1 and result[0]["url"].endswith("/Red_Alder_(engineer)")
    assert await discovery._with_biography([source], "Stone Tower namesake", time.monotonic() + 5) == [source]
    html = (await catalog("", 0)).replace("/wiki/", "//foreign.example/wiki/")
    assert discovery._biography_link(html, source["url"], False) is None


@pytest.mark.asyncio
async def test_select_event_over_construction():
    doc = await document(
        "<p>The station was built in 1912. The museum was officially opened in May 1975.</p>",
        "https://en.wikipedia.org/wiki/Stone_Museum",
    )
    view = select_extract(doc, "Stone Museum officially opened")
    assert "1975" in view["content"] and "1912" not in view["content"]
    assert select_extract(doc, requested_id=view["slice_id"]) == view


@pytest.mark.asyncio
async def test_keep_measurement_with_setup():
    doc = await document(
        "<h1>Tasks</h1><p>One machine queues 12 jobs per day.</p><h2>Results</h2><p>The median was 16 ms.</p>"
    )
    view = select_extract(doc, "jobs latency")
    assert "12 jobs" in view["content"] and "16 ms" in view["content"]
    assert select_extract(doc, requested_id=view["slice_id"]) == view


@pytest.mark.asyncio
async def test_later_award_match(monkeypatch):
    import json

    def prize(year, topic, names):
        return dict(
            awardYear=year,
            category={"en": "Physics"},
            laureates=[dict(id=name, fullName={"en": name}, motivation={"en": topic}) for name in names],
        )

    data = [
        prize("1921", "spectroscopy", ["Ira Lane", "Tim Sky"]),
        prize("1940", "magnetism", ["Tim Sky", "Ami Brook"]),
    ]

    async def catalog(url, deadline):
        if "nobelPrizes?" in url:
            return json.dumps({"nobelPrizes": data})
        year = url.split("/")[-3]
        people = next(p["laureates"] for p in data if p["awardYear"] == year)
        return "".join(
            f'<a href="/prizes/physics/{year}/{i}/facts/">{p["id"]}</a>' for i, p in enumerate(people)
        )

    monkeypatch.setattr(catalogs, "_catalog", catalog)
    results = await catalogs._awards(
        "Nobel spectroscopy co-laureate later Physics prize magnetism", time.monotonic() + 8
    )
    assert len(results) == 1 and "Tim Sky" in results[0]["title"] and "1940" in results[0]["title"]
