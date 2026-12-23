"""The island's rhythm: board prompts, fresh drafts, random pre-opening, RSS polls."""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

from . import rss
from .config import Settings
from .service import IslandService
from .util import now_iso


@dataclass(slots=True)
class TickResult:
    prompts: list[str] = field(default_factory=list)
    stubs: list[str] = field(default_factory=list)
    warmed: list[str] = field(default_factory=list)
    feeds: list[str] = field(default_factory=list)

    @property
    def queued(self) -> list[str]:
        return self.prompts + self.stubs + self.warmed + self.feeds


def sample_delay_seconds(avg_minutes: float, rng: Any | None = None) -> float:
    """Random wait with mean equal to avg_minutes (uniform 0.5x–1.5x)."""
    avg = max(0.0, float(avg_minutes)) * 60.0
    if avg <= 0:
        return 0.0
    rng = rng or random.SystemRandom()
    return avg * rng.uniform(0.5, 1.5)


def scheduler_tick(
    service: IslandService,
    settings: Settings,
    *,
    now: str | None = None,
    rng: Any | None = None,
    ai_ready: bool = True,
) -> TickResult:
    """Enqueue anything the rhythm says is due.

    This only writes small job rows; all costly model/RSS work happens later in
    the background worker. Repeating the tick is safe and idempotent.
    """
    now = now or now_iso()
    result = TickResult()

    if ai_ready:
        boards = service.list_boards()
        # Prompts first, so draft generation uses the freshly written board voice.
        for board in boards:
            job_id = service.request_board_prompt(board.id)
            if job_id:
                result.prompts.append(job_id)
        if settings.auto_stub_enabled and settings.stub_target > 0:
            for board in boards:
                job_id = service.ensure_auto_stub_fill(
                    board.id,
                    target=settings.stub_target,
                    cooldown_minutes=settings.stub_fill_interval_minutes,
                    now=now,
                )
                if job_id:
                    result.stubs.append(job_id)
        if settings.warm_stub_enabled and settings.warm_stub_probability > 0:
            result.warmed = service.warm_some_stubs(
                probability=settings.warm_stub_probability, now=now, rng=rng
            )

    # RSS fetching does not need an AI key. AI comments are generated later.
    if settings.rss_poll_minutes > 0:
        result.feeds = rss.enqueue_due_feeds(service, poll_minutes=settings.rss_poll_minutes, now=now)
    return result
