"""Grace-period rules shared by the airing UI and download monitor."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from models.config import settings

__all__ = [
    "is_monitor_eligible",
    "is_within_grace_period",
    "parse_end_date",
]


def parse_end_date(end_date: dict | None) -> datetime | None:
    """Parse an AniList endDate object using the conservative fallback."""
    if not isinstance(end_date, dict):
        return None

    year = end_date.get("year")
    if not isinstance(year, int) or isinstance(year, bool) or not year:
        return None

    month = end_date.get("month") or 1
    day = end_date.get("day") or 1
    if not isinstance(month, int) or not isinstance(day, int):
        return None

    try:
        return datetime(year, month, day, tzinfo=UTC)
    except ValueError:
        return None


def _as_utc_datetime(now: datetime | float | int | None) -> datetime:
    if now is None:
        return datetime.now(tz=UTC)
    if isinstance(now, datetime):
        return now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    return datetime.fromtimestamp(float(now), tz=UTC)


def is_within_grace_period(
    end_date: dict | None,
    *,
    now: datetime | float | int | None = None,
    grace_period_days: int | None = None,
) -> bool:
    """Return True when an anime ended less than the configured grace period ago."""
    end_dt = parse_end_date(end_date)
    if end_dt is None:
        return False

    days = settings.airing.grace_period_days if grace_period_days is None else grace_period_days
    delta = _as_utc_datetime(now) - end_dt
    return delta.days < days


def is_monitor_eligible(
    media: Any,
    *,
    now: datetime | float | int | None = None,
) -> bool:
    """Return True for releasing anime and recently finished anime in grace."""
    if not isinstance(media, dict):
        return False
    status = str(media.get("status") or "").upper()
    if status == "RELEASING":
        return True
    return status == "FINISHED" and is_within_grace_period(media.get("endDate"), now=now)
