from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timezone


def now_iso() -> str:
    """UTC timestamp, sortable as text."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def parse_iso(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)


def format_time(value: str | None) -> str:
    """Local wall-clock time for the TUI."""
    if not value:
        return ""
    dt = parse_iso(value).astimezone()
    now = datetime.now().astimezone()
    if dt.date() == now.date():
        return dt.strftime("%H:%M")
    return dt.strftime("%m-%d %H:%M")


def short_code(value: str, limit: int = 8) -> str:
    return value if len(value) <= limit else value[:limit]


THREAD_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def new_thread_code() -> str:
    """8-character, human-readable thread code used in >>CODE references."""
    return "".join(secrets.choice(THREAD_CODE_ALPHABET) for _ in range(8))


def new_report_code() -> str:
    """8-character id for saved weekly reports (starts with W for readability)."""
    return "W" + "".join(secrets.choice(THREAD_CODE_ALPHABET) for _ in range(7))
