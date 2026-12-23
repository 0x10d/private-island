"""One background worker for the mobile API: scheduler tick + job generation."""

from __future__ import annotations

import random
import threading
import time
import traceback
from typing import Any

from .. import activity
from ..generation import GenerationRunner


class MobileWorker:
    """Runs the same scheduler/generation logic the TUI runs in the background.

    The Android process keeps this daemon thread alive while the app is open.
    If Android kills the process, pending jobs remain in SQLite and are picked
    up again on the next start (AppContext recovers interrupted jobs).
    """

    def __init__(self, ctx: Any, *, tick_seconds: float = 1.5):
        self.ctx = ctx
        self.tick_seconds = tick_seconds
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._rng = random.Random()
        self._thread = threading.Thread(
            target=self._run,
            name="island-mobile-worker",
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _tick(self) -> None:
        try:
            settings = self.ctx.settings()
            activity.scheduler_tick(
                self.ctx.service,
                settings,
                rng=self._rng,
                ai_ready=self.ctx.ai_ready(),
            )
        except Exception:  # noqa: BLE001 - a tick failure must not kill the worker
            traceback.print_exc()

    def _process_one(self) -> bool:
        # Without a key the TUI leaves queued AI jobs waiting rather than failing
        # them. Do the same: after the owner adds a key, wake() picks them up.
        if not self.ctx.ai_ready():
            return False
        job = self.ctx.service.claim_next_job()
        if job is None:
            return False
        if job.kind == "rss_fetch":
            from ..rss import run_feed_fetch_job

            try:
                run_feed_fetch_job(self.ctx.service, job)
            except Exception as exc:  # noqa: BLE001
                # run_feed_fetch_job normally records its own failure; this is a last resort.
                try:
                    self.ctx.service.fail_job(job.id, str(exc) or exc.__class__.__name__)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
            return True
        try:
            client = self.ctx.make_client()
        except Exception as exc:  # noqa: BLE001
            self.ctx.service.fail_job(job.id, str(exc) or exc.__class__.__name__)
            return True
        GenerationRunner(self.ctx.service, client).run(job)
        return True

    def _run(self) -> None:
        last_tick = 0.0
        while not self._stop.is_set():
            now = time.monotonic()
            if now - last_tick >= self.tick_seconds:
                last_tick = now
                self._tick()
            try:
                while not self._stop.is_set() and self._process_one():
                    pass
            except Exception:  # noqa: BLE001 - claim failure, DB busy, etc.
                traceback.print_exc()
                self._stop.wait(2.0)
            self._wake.wait(1.0)
            self._wake.clear()
