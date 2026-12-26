"""Extract text from a bounded PDF in a short-lived worker process."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from html import escape
from time import monotonic

from app.models.document import EngineError

MAX_PDF_BYTES = 16 * 1024 * 1024
_WORKERS = asyncio.Semaphore(2)


def _extract(data: bytes) -> str:
    import pypdfium2 as pdf

    output = []
    size = 0
    with pdf.PdfDocument(data) as document:
        if len(document) > 600:
            raise ValueError("Too many pages")
        for i, page in enumerate(document, 1):
            text_page = page.get_textpage()
            text = text_page.get_text_bounded().replace("\r", "")
            text_page.close()
            page.close()
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            if not lines:
                continue
            # Keep page boundaries and column order. Never infer missing values.
            headings = [s for s in lines[:6] if s.isupper() and 9 <= len(s) <= 95]
            # Title case is common in reports. Prefer the longest descriptive
            # heading when the large print at the top is just the issuer name.
            for line in lines[:7]:
                if 10 <= len(line) <= 95 and line.istitle():
                    headings.append(line)
            heading = max(headings, key=len, default="")
            body = escape("\n".join(lines))
            fragment = f"<h2>Page {i} {escape(heading)}</h2><pre>{body}</pre>"
            size += len(fragment)
            if size > 3_000_000:
                raise ValueError("Too much text")
            output.append(fragment)
    if not output:
        raise ValueError("No text layer")
    return "<main>" + "".join(output) + "</main>"


async def extract_pdf(data: bytes, deadline: float) -> str:
    if not data.startswith(b"%PDF-") or len(data) > MAX_PDF_BYTES:
        raise EngineError("unsupported", "Invalid or oversized PDF.")
    async with _WORKERS:
        # A separate process protects the event loop from slow or malformed files.
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-B",
            "-m",
            "app.services.pdf_reader",
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            async with asyncio.timeout(min(8, deadline - monotonic() - 0.5)):
                output, _ = await proc.communicate(data)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode or not output:
            raise EngineError("unsupported", "PDF has no usable text or exceeds extraction limits.")
        return output.decode("utf-8")


if __name__ == "__main__":
    sys.stdout.buffer.write(_extract(sys.stdin.buffer.read(MAX_PDF_BYTES)).encode("utf-8"))
