"""Check the distinction between annotation syntax and runtime support."""

import time

import pytest

from app.services.inspection_service import build_document
from app.services.source_extracts import select_extract


@pytest.mark.asyncio
async def test_separate_annotation_and_runtime_requirements():
    page = dict(
        url="https://peps.python.org/pep-9999/",
        html="""<main><h1>Generic containers</h1>
            <p>For annotations, the future-import works in earlier interpreters.</p>
            <p>Starting with Python 4.1, when from __future__ import
            annotations is used, type arguments can appear in annotations.</p>
            <p>Runtime support for generic containers requires Python 4.6.</p></main>""",
        text="",
        date=None,
        warnings=[],
    )
    doc = await build_document(page=page, deadline=time.monotonic() + 10)
    view = select_extract(doc, "generic runtime versus annotations")
    assert "from __future__ import annotations" in view["content"]
    assert "Python 4.1" in view["content"] and "Python 4.6" in view["content"]
    assert select_extract(doc, requested_id=view["slice_id"]) == view
