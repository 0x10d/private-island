from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .config import Settings, SettingsStore, SecretStore, KeyringSecretStore, default_home
from .db import Database
from .llm import LLMClient, OpenAICompatibleClient
from .service import IslandService


ClientFactory = Callable[[Settings, str], LLMClient]


@dataclass
class AppContext:
    home: Path
    settings_store: SettingsStore
    secrets: SecretStore
    db: Database
    service: IslandService
    client_factory: ClientFactory | None = None

    @classmethod
    def create(
        cls,
        home: str | Path | None = None,
        *,
        secrets: SecretStore | None = None,
        client_factory: ClientFactory | None = None,
    ) -> "AppContext":
        home_path = Path(home).expanduser().resolve() if home else default_home()
        settings_store = SettingsStore(home_path)
        db = Database(home_path / "island.db")
        db.initialize()
        service = IslandService(db)
        service.recover_interrupted_jobs()
        return cls(
            home=home_path,
            settings_store=settings_store,
            secrets=secrets or KeyringSecretStore(),
            db=db,
            service=service,
            client_factory=client_factory,
        )

    def settings(self) -> Settings:
        return self.settings_store.load()

    def save_settings(self, settings: Settings) -> None:
        self.settings_store.save(settings)

    def api_key(self) -> str | None:
        return self.secrets.get_api_key()

    def ai_ready(self) -> bool:
        try:
            return bool(self.api_key())
        except Exception:  # noqa: BLE001 - UI shows the detail when it opens settings
            return False

    def make_client(self) -> LLMClient:
        key = self.api_key()
        if not key:
            raise RuntimeError("还没有设置 API Key。请按 s 打开设置，填好 API Key 和接口信息。")
        settings = self.settings()
        if self.client_factory is not None:
            return self.client_factory(settings, key)
        return OpenAICompatibleClient(
            base_url=settings.base_url,
            model=settings.model,
            api_key=key,
        )

    def status_line(self) -> str:
        settings = self.settings()
        try:
            has_key = bool(self.api_key())
        except Exception:
            has_key = False
        if has_key:
            return f"AI 已就绪 · {settings.model}"
        return "尚未设置 API Key · 按 s 设置"

