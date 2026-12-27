"""Extract text from a bounded PDF in a short-lived worker process."""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys
from html import escape
from time import monotonic

from app.models.document import EngineError

MAX_PDF_BYTES = 32 * 1024 * 1024
_WORKERS = asyncio.Semaphore(2)


_STATEMENT = re.compile(
    r"(?:consolidated\s*)?(?:balance\s*sheets?|statements?\s*of\s*financial\s*position)\b", re.I
)
_AMOUNT = r"(?:[$€£]?\s*\(?\d[\d,]*(?:\.\d+)?\)?|[—–-])"
_ROW = re.compile(rf"^(.+?[^\d\s])\s+({_AMOUNT}(?:\s+{_AMOUNT}){{1,3}})\s*$")


def _statement_heading(lines: list[str]) -> str | None:
    # In some PDF reading orders the running title follows the page body.
    return next((s for s in [*lines[:8], *lines[-4:]] if len(s) < 125 and _STATEMENT.search(s)), None)


def _statement(lines: list[str]) -> str | None:
    """Recognize annual statements with explicit dates and aligned numeric rows."""
    heading = _statement_heading(lines)
    if not heading:
        return None
    start = next(
        (i for i, s in enumerate(lines[:20]) if re.fullmatch(r"(?:current\s*)?assets:?", s, re.I)), None
    )
    if not start:
        return None
    preamble = " ".join(lines[:start])
    if heading not in lines[:start]:
        preamble = f"{heading} {preamble}"
    years = re.findall(r"\b(?:19|20)\d{2}\b", preamble)
    if not 2 <= len(years) <= 4 or len(set(years)) != len(years):
        return None
    rows = []
    matches = 0
    for line in lines[start:]:
        cleaned = re.sub(r"(?:\s*\.){3,}", " ", line)
        match = _ROW.fullmatch(cleaned)
        values = re.findall(_AMOUNT, match[2]) if match else []
        if match and len(values) == len(years):
            cells = [match[1], *values]
            row = "".join(f"<td>{escape(cell.strip())}</td>" for cell in cells)
            matches += 1
        else:
            # Keep long lines or uncertain amounts verbatim without inventing alignment.
            row = f"<td>{escape(line)}</td>" + "<td></td>" * len(years)
        rows.append(f"<tr>{row}</tr>")
    if matches < 5:
        return None
    columns = "".join(f"<th>{y}</th>" for y in years)
    return (
        f"<table><caption>{escape(preamble)}</caption>"
        f"<thead><tr><th>Item</th>{columns}</tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
    )


def _page_lines(text: str) -> list[str]:
    """Handle PDF subsets with sequential printable ASCII glyph IDs and no Unicode map."""
    if "\x01" not in text:
        return [s.strip() for s in text.replace("\r", "").splitlines() if s.strip()]
    # PDFium inserts CRLF at line breaks and spaces at column boundaries.
    # In this subset, position 1 represents space and 2..95 represent ! through ~.
    # Reject ambiguous pages rather than guess values from unrecognized text.
    if text.count("\x01") < 8 or "\r\n" not in text:
        return []
    rows = []
    for line in text.split("\r\n"):
        chars = [" " if c == " " else chr(ord(c) + 31) if 1 <= ord(c) <= 95 else "\ufffd" for c in line]
        if row := "".join(chars).strip():
            rows.append(row)
    if not _statement(rows) or not any(
        s.casefold() == "total assets" or s.casefold().startswith("total assets ") for s in rows
    ):
        return []
    return rows


def _extract(data: bytes) -> str:
    import pypdfium2 as pdf

    output = []
    size = 0
    with pdf.PdfDocument(data) as document:
        if len(document) > 600:
            raise ValueError("Too many pages")
        for i, page in enumerate(document, 1):
            text_page = page.get_textpage()
            text = text_page.get_text_bounded()
            text_page.close()
            page.close()
            lines = _page_lines(text)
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
            statement = _statement(lines)
            if statement:
                heading = _statement_heading(lines) or heading
            fragment = f"<h2>Page {i} {escape(heading)}</h2>" + (statement or f"<pre>{body}</pre>")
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
