"""Days in the words people use."""

from __future__ import annotations

from datetime import datetime


def day(value: str | datetime | None) -> str:
    """``Today 14:05``, ``Yesterday`` or ``3 Dec 2026``."""

    if not value:
        return ""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value
    moment = value.astimezone()
    ago = (datetime.now().astimezone().date() - moment.date()).days
    if ago == 0:
        return f"Today {moment:%H:%M}"
    if ago == 1:
        return "Yesterday"
    return f"{moment.day} {moment:%b %Y}"
