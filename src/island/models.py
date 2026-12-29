from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class Board:
    id: str
    slug: str
    name: str
    brief: str
    kind: str
    position: int
    created_at: str
    thread_count: int = 0
    stub_count: int = 0
    system_prompt: str = ""
    prompt_source: str = ""
    prompt_updated_at: str | None = None
    last_auto_stub_at: str | None = None


@dataclass(slots=True)
class ThreadSummary:
    id: str
    board_id: str
    board_name: str
    title: str
    hook: str
    author_id: str | None
    author_code: str | None
    author_kind: str | None
    origin: str
    stage: str
    initial_generated: int
    created_at: str
    opened_at: str | None
    last_activity_at: str
    post_count: int
    op_body: str = ""
    owner_involved: bool = False
    style_id: str = ""
    style_prompt: str = ""
    deleted_at: str | None = None
    code: str = ""
    op_persona: str = ""

    @property
    def is_stub(self) -> bool:
        return self.stage == "stub"

    @property
    def reply_count(self) -> int:
        return max(0, self.post_count - 1)


@dataclass(slots=True)
class PostView:
    id: str
    thread_id: str
    no: int
    author_id: str
    author_code: str
    author_kind: str
    body: str
    reply_to_no: int | None
    stance: str | None
    reason: str | None
    created_at: str
    origin: str = "ai"
    quotes: list[int] = field(default_factory=list)
    edited_at: str | None = None
    images: list["Attachment"] = field(default_factory=list)


@dataclass(slots=True)
class Identity:
    id: str
    code: str
    kind: str
    state: str
    created_at: str
    retired_at: str | None
    origin_post_id: str | None
    bio: str = ""
    traits: list[str] = field(default_factory=list)
    voice: str = ""
    interests: list[str] = field(default_factory=list)
    memory_md: str = ""
    has_profile: bool = False
    total_posts: int = 0

    @property
    def is_resident(self) -> bool:
        return self.kind == "resident"

    @property
    def is_owner(self) -> bool:
        return self.kind == "owner"


@dataclass(slots=True)
class HistoryItem:
    thread_id: str
    thread_title: str
    board_name: str
    no: int
    body: str
    created_at: str


@dataclass(slots=True)
class Job:
    id: str
    kind: str
    target_kind: str
    target_id: str
    status: str
    attempts: int
    error: str | None
    model: str | None
    prompt_version: str | None
    usage_json: str | None
    payload_json: str
    created_at: str
    run_after: str | None
    started_at: str | None
    finished_at: str | None

    @property
    def is_active(self) -> bool:
        return self.status in ("queued", "running")


@dataclass(slots=True)
class ThreadJobState:
    running: int = 0
    due: int = 0
    waiting: int = 0
    next_due_at: str | None = None
    failed: Job | None = None

    @property
    def active(self) -> bool:
        return bool(self.running or self.due or self.waiting)


@dataclass(slots=True)
class VisitItem:
    thread_id: str
    thread_title: str
    board_name: str
    visited_at: str
    view_count: int
    reply_count: int


@dataclass(slots=True)
class Feed:
    id: str
    board_id: str
    url: str
    title: str
    site_url: str
    enabled: int
    last_checked_at: str | None
    last_success_at: str | None
    last_error: str | None
    created_at: str
    item_count: int = 0


@dataclass(slots=True)
class StylePreset:
    id: str
    name: str
    instructions: str
    is_default: bool
    builtin: bool
    created_at: str
    updated_at: str


@dataclass(slots=True)
class Attachment:
    id: str
    post_id: str
    filename: str
    stored_name: str
    mime: str
    size: int
    sha256: str
    created_at: str


@dataclass(slots=True)
class Report:
    id: str
    title: str
    body: str
    period_start: str
    period_end: str
    scope_board_id: str | None
    scope_name: str
    stats_json: str
    created_at: str
    job_id: str | None = None
    code: str = ""


@dataclass(slots=True)
class ThreadCastMember:
    """An islander remembered inside one thread (or a resident who posted there)."""

    thread_id: str
    identity_id: str
    code: str
    kind: str
    memory: str
    post_count: int
    first_spoke_at: str
    last_spoke_at: str
    is_op: bool = False
    pending: bool = False
    pending_target_no: int | None = None
