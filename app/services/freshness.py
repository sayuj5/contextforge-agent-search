"""Freshness parsing, age calculation, filtering, and decay scoring."""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from app.models.document import WarningItem

_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_SLASH_DATE_RE = re.compile(r"\b(\d{4}/\d{2}/\d{2})\b")


def parse_date(value: str | None) -> datetime | None:
    """Parse common ISO-8601, HTTP-date, or slash-formatted date strings into UTC datetime."""
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None

    try:
        iso_candidate = raw.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except ValueError:
        pass

    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except (TypeError, ValueError):
        pass

    for regex, fmt in ((_ISO_DATE_RE, "%Y-%m-%d"), (_SLASH_DATE_RE, "%Y/%m/%d")):
        match = regex.search(raw)
        if match:
            try:
                return datetime.strptime(match.group(1), fmt).replace(tzinfo=UTC)
            except ValueError:
                pass

    return None


def normalize_date_str(value: str | None) -> str | None:
    """Return canonical YYYY-MM-DD string if parseable, else None."""
    dt = parse_date(value)
    return dt.strftime("%Y-%m-%d") if dt is not None else None


def signed_age_in_days(value: str | None, *, now: datetime | None = None) -> float | None:
    """Compute signed age in days relative to now (UTC). Negative means future date."""
    dt = parse_date(value)
    if dt is None:
        return None
    ref = now or datetime.now(UTC)
    return (ref - dt).total_seconds() / 86400.0


def age_in_days(value: str | None, *, now: datetime | None = None) -> float | None:
    """Compute non-negative age in days for past dates; returns None for unparseable dates."""
    signed = signed_age_in_days(value, now=now)
    if signed is None:
        return None
    return max(0.0, signed)


def is_future_date(value: str | None, *, now: datetime | None = None, skew_days: float = 1.0) -> bool:
    """Return True if value is more than skew_days in the future."""
    signed = signed_age_in_days(value, now=now)
    return signed is not None and signed < -skew_days


def freshness_score(
    date_str: str | None,
    *,
    max_age_days: int | None = None,
    now: datetime | None = None,
) -> float:
    """Compute a deterministic freshness score in [0.0, 1.0].

    Future dates beyond 1 day of clock skew are penalized (0.20) rather than treated as fresh.
    """
    signed = signed_age_in_days(date_str, now=now)
    if signed is None:
        return 0.35 if max_age_days is not None else 0.45
    if signed < -1.0:
        return 0.20

    days = max(0.0, signed)
    half_life = float(max_age_days) if max_age_days is not None else 180.0
    half_life = max(1.0, half_life)
    score = math.exp(-math.log(2.0) * (days / half_life))
    return round(max(0.0, min(1.0, score)), 4)


def is_within_max_age(
    date_str: str | None,
    *,
    max_age_days: int | None,
    now: datetime | None = None,
    allow_unknown: bool = True,
) -> bool:
    """Return True if date_str satisfies max_age_days and is not a far-future date."""
    if max_age_days is None:
        return True
    signed = signed_age_in_days(date_str, now=now)
    if signed is None:
        return allow_unknown
    if signed < -1.0:
        return False
    return max(0.0, signed) <= float(max_age_days)


def check_outdated_warning(
    date_str: str | None,
    *,
    max_age_days: int | None = None,
    stale_threshold_days: int = 365,
    now: datetime | None = None,
) -> WarningItem | None:
    """Return a WarningItem if the content is older than max_age_days or stale_threshold_days."""
    days = age_in_days(date_str, now=now)
    if days is None:
        return None
    limit = max_age_days if max_age_days is not None else stale_threshold_days
    if days > float(limit):
        return {
            "code": "outdated",
            "detail": f"Document date ({normalize_date_str(date_str)}) is {int(days)} days old.",
        }
    return None
