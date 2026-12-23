from __future__ import annotations

import json
from typing import Any, Callable

from pydantic import ValidationError

from .contract import parse_bundle
from .prompts import PROMPT_VERSION, build_messages
from .service import BundleError, IslandService


class GenerationError(RuntimeError):
    pass


def _summarize_validation_error(exc: BaseException) -> str:
    if isinstance(exc, ValidationError):
        parts: list[str] = []
        for err in exc.errors(include_url=False)[:10]:
            location = ".".join(str(item) for item in err.get("loc", ()))
            parts.append(f"{location}: {err.get('msg')}")
        return "; ".join(parts)[:1400]
    return str(exc)[:1400]


def _friendly_error(exc: BaseException) -> str:
    message = str(exc).strip() or exc.__class__.__name__
    if isinstance(exc, GenerationError):
        return message[:3000]
    return message[:3000]


class GenerationRunner:
    """One worker invocation: prompt -> model -> validate -> atomic write."""

    def __init__(self, service: IslandService, client: Any, max_repairs: int = 2):
        self.service = service
        self.client = client
        self.max_repairs = max_repairs

    def run(self, job) -> bool:
        try:
            self._run(job)
            return True
        except Exception as exc:  # noqa: BLE001 - the job table is the error boundary
            self.service.fail_job(job.id, _friendly_error(exc))
            return False

    def _run(self, job) -> None:
        messages = build_messages(self.service, job)
        last_reason = ""
        for attempt in range(self.max_repairs + 1):
            result = self.client.complete(messages)
            raw = result.content
            try:
                bundle = parse_bundle(raw)
                self.service.apply_bundle(
                    job,
                    bundle,
                    usage=result.usage,
                    model=getattr(self.client, "model", None),
                    prompt_version=PROMPT_VERSION,
                )
                return
            except (json.JSONDecodeError, ValidationError, BundleError) as exc:
                last_reason = _summarize_validation_error(exc)
                if attempt >= self.max_repairs:
                    raise GenerationError(
                        f"AI 输出连续 {attempt + 1} 次没有通过内容校验：{last_reason}"
                    ) from exc
                messages.append({"role": "assistant", "content": raw[:12000]})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"上一次输出没有通过校验：{last_reason}\n"
                            "请修正后重新输出一个完整、合法的 JSON 对象；保持同样的 schema，"
                            "只输出 JSON 本身，不要解释或代码围栏。"
                        ),
                    }
                )
        raise GenerationError(last_reason or "生成失败。")


def drain_jobs(service: IslandService, client: Any, *, rss_fetch: Callable[[str], bytes] | None = None) -> int:
    """Process queued jobs synchronously. Used by tests and small scripts."""
    runner = GenerationRunner(service, client)
    count = 0
    while True:
        job = service.claim_next_job()
        if job is None:
            return count
        if job.kind == "rss_fetch":
            from .rss import run_feed_fetch_job

            run_feed_fetch_job(service, job, fetch=rss_fetch)
        else:
            runner.run(job)
        count += 1
