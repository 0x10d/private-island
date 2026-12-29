from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"
KEYRING_SERVICE = "private-island"
KEYRING_USER = "api-key"


def default_home() -> Path:
    """Where the database and non-secret settings live.

    Editable installs keep their data in the project's data/ directory, so the
    whole island is easy to find and back up. A regular install falls back to
    the user's local app data directory.
    """
    env = os.environ.get("ISLAND_HOME")
    if env:
        return Path(env).expanduser().resolve()
    package = Path(__file__).resolve()
    candidate = package.parents[2]
    if (candidate / "pyproject.toml").exists():
        return candidate / "data"
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "PrivateIsland"
    return Path.home() / ".private-island"


@dataclass(slots=True)
class Settings:
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    # How the island feels alive. All times are for automatic generation only;
    # manual summoning (g) is always immediate.
    auto_reply_enabled: bool = True
    auto_reply_avg_minutes: float = 5.0
    auto_stub_enabled: bool = True
    stub_target: int = 3
    stub_fill_interval_minutes: int = 120
    warm_stub_enabled: bool = True
    warm_stub_probability: float = 0.25
    rss_poll_minutes: int = 30
    owner_bio: str = ""
    # Empty means the built-in weekly report template in prompts.py.
    weekly_report_template: str = ""


class SettingsStore:
    def __init__(self, home: Path):
        self.path = home / "config.toml"

    def load(self) -> Settings:
        if not self.path.exists():
            return Settings()
        try:
            data = tomllib.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return Settings()
        defaults = Settings()

        def text(key: str, default: str) -> str:
            value = data.get(key, default)
            return value.strip() if isinstance(value, str) else default

        def boolean(key: str, default: bool) -> bool:
            value = data.get(key, default)
            return value if isinstance(value, bool) else default

        def number(key: str, default: float, low: float, high: float) -> float:
            value = data.get(key, default)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return default
            return max(low, min(high, float(value)))

        return Settings(
            base_url=text("base_url", DEFAULT_BASE_URL) or DEFAULT_BASE_URL,
            model=text("model", DEFAULT_MODEL) or DEFAULT_MODEL,
            auto_reply_enabled=boolean("auto_reply_enabled", defaults.auto_reply_enabled),
            auto_reply_avg_minutes=number(
                "auto_reply_avg_minutes", defaults.auto_reply_avg_minutes, 0.0, 1440.0
            ),
            auto_stub_enabled=boolean("auto_stub_enabled", defaults.auto_stub_enabled),
            stub_target=int(number("stub_target", defaults.stub_target, 0, 8)),
            stub_fill_interval_minutes=int(
                number("stub_fill_interval_minutes", defaults.stub_fill_interval_minutes, 1, 1440)
            ),
            warm_stub_enabled=boolean("warm_stub_enabled", defaults.warm_stub_enabled),
            warm_stub_probability=number(
                "warm_stub_probability", defaults.warm_stub_probability, 0.0, 1.0
            ),
            rss_poll_minutes=int(number("rss_poll_minutes", defaults.rss_poll_minutes, 5, 1440)),
            owner_bio=text("owner_bio", defaults.owner_bio)[:800],
            weekly_report_template=text(
                "weekly_report_template", defaults.weekly_report_template
            )[:6000],
        )

    def save(self, settings: Settings) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = (
            "# 私人群岛的非敏感配置。API Key 不在这里，它保存在系统凭据管理器或 ISLAND_API_KEY 环境变量中。\n"
            "# 下面这些设置都可以在程序里改；手改也有效。\n"
            f"base_url = {json.dumps(settings.base_url.strip())}\n"
            f"model = {json.dumps(settings.model.strip())}\n"
            f"auto_reply_enabled = {json.dumps(bool(settings.auto_reply_enabled))}\n"
            f"auto_reply_avg_minutes = {float(settings.auto_reply_avg_minutes)!r}\n"
            f"auto_stub_enabled = {json.dumps(bool(settings.auto_stub_enabled))}\n"
            f"stub_target = {int(settings.stub_target)}\n"
            f"stub_fill_interval_minutes = {int(settings.stub_fill_interval_minutes)}\n"
            f"warm_stub_enabled = {json.dumps(bool(settings.warm_stub_enabled))}\n"
            f"warm_stub_probability = {float(settings.warm_stub_probability)!r}\n"
            f"rss_poll_minutes = {int(settings.rss_poll_minutes)}\n"
            f"owner_bio = {json.dumps(settings.owner_bio.strip(), ensure_ascii=False)}\n"
            f"weekly_report_template = {json.dumps(settings.weekly_report_template.strip(), ensure_ascii=False)}\n"
        )
        self.path.write_text(text, encoding="utf-8")


class SecretStoreError(RuntimeError):
    pass


class SecretStore(Protocol):
    def get_api_key(self) -> str | None: ...
    def set_api_key(self, value: str) -> None: ...
    def describe(self) -> str: ...


class KeyringSecretStore:
    """API Key in the OS credential vault (Windows Credential Manager here)."""

    def get_api_key(self) -> str | None:
        try:
            import keyring

            value = keyring.get_password(KEYRING_SERVICE, KEYRING_USER)
        except Exception as exc:  # noqa: BLE001 - keyring backends fail in many ways
            raise SecretStoreError(f"系统密钥存储不可用：{exc}") from exc
        if value and value.strip():
            return value.strip()
        env = os.environ.get("ISLAND_API_KEY")
        return env.strip() if env and env.strip() else None

    def set_api_key(self, value: str) -> None:
        try:
            import keyring

            keyring.set_password(KEYRING_SERVICE, KEYRING_USER, value.strip())
        except Exception as exc:  # noqa: BLE001
            raise SecretStoreError(f"无法把 API Key 写入系统密钥存储：{exc}") from exc

    def describe(self) -> str:
        env = os.environ.get("ISLAND_API_KEY", "").strip()
        if env:
            return "系统凭据管理器（界面保存的优先）或环境变量 ISLAND_API_KEY"
        return "系统凭据管理器"


class MemorySecretStore:
    """For tests and in-process previews only."""

    def __init__(self, value: str | None = None):
        self.value = value

    def get_api_key(self) -> str | None:
        return self.value

    def set_api_key(self, value: str) -> None:
        self.value = value

    def describe(self) -> str:
        return "内存（仅本次运行）"
