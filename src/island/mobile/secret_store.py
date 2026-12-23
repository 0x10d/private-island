"""API-key storage for the Android shell (app-private file, never in Git/SQLite)."""

from __future__ import annotations

import os
from pathlib import Path


class FileSecretStore:
    """Store the API key in the app's private files directory.

    Desktop uses Keyring (Windows Credential Manager). On Android the app's
    private data directory is sandboxed by the OS; this is the simplest portable
    secret store. ``ISLAND_API_KEY`` still works as a fallback.
    """

    def __init__(self, home: Path):
        self.path = Path(home) / "api_key.txt"

    def get_api_key(self) -> str | None:
        try:
            value = self.path.read_text(encoding="utf-8").strip()
        except OSError:
            value = ""
        if value:
            return value
        env = (os.environ.get("ISLAND_API_KEY") or "").strip()
        return env or None

    def set_api_key(self, value: str) -> None:
        value = (value or "").strip()
        if not value:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(value, encoding="utf-8")
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def describe(self) -> str:
        return "应用私有数据目录（或 ISLAND_API_KEY 环境变量）"

