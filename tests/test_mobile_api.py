from __future__ import annotations

import base64
import sqlite3
import threading
import time

import httpx
import pytest

from conftest import SmartFakeLLM
from island.config import Settings
from island.mobile.secret_store import FileSecretStore
from island.mobile.server import MobileRuntime, make_server
from island.mobile.worker import MobileWorker


TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9Z3i0AAAAASUVORK5CYII="
)
PNG_B64 = base64.b64encode(TINY_PNG).decode("ascii")


def _wait(predicate, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.08)
    raise AssertionError("timed out waiting for mobile backend state")


@pytest.fixture()
def mobile(tmp_path):
    fake = SmartFakeLLM()
    runtime = MobileRuntime.create(
        tmp_path / "island-mobile",
        client_factory=lambda settings, key: fake,
        start_worker=False,
    )
    runtime.ctx.save_settings(
        Settings(
            auto_reply_enabled=True,
            auto_reply_avg_minutes=0.0,
            auto_stub_enabled=False,
            warm_stub_enabled=False,
            rss_poll_minutes=1440,
        )
    )
    runtime.ctx.secrets.set_api_key("sk-mobile-test")
    runtime.worker = MobileWorker(runtime.ctx, tick_seconds=0.08)
    runtime.worker.start()
    server = make_server(runtime, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with httpx.Client(base_url=base_url, timeout=15.0) as client:
            yield client, runtime, fake
    finally:
        server.shutdown()
        server.server_close()
        if runtime.worker is not None:
            runtime.worker.stop()
            runtime.worker._thread.join(timeout=3.0)


def test_file_secret_store_roundtrip(tmp_path, monkeypatch):
    monkeypatch.delenv("ISLAND_API_KEY", raising=False)
    store = FileSecretStore(tmp_path)
    assert store.get_api_key() is None
    store.set_api_key("sk-local-test")
    assert store.get_api_key() == "sk-local-test"
    assert (tmp_path / "api_key.txt").read_text(encoding="utf-8") == "sk-local-test"


def test_mobile_api_content_images_thread_features_reports_and_settings(mobile):
    client, runtime, fake = mobile
    health = client.get("/api/health")
    assert health.status_code == 200 and health.json()["has_key"] is True
    boards = client.get("/api/boards").json()["boards"]
    assert len(boards) == 12

    # New thread with an image through the same API the web UI calls.
    created = client.post(
        "/api/threads",
        json={
            "board_id": "brd_general",
            "title": "手机端测试串",
            "body": "这是手机发的第一楼。",
            "image_base64": PNG_B64,
            "image_filename": "phone.png",
        },
    )
    assert created.status_code == 201, created.text
    thread_id = created.json()["thread_id"]

    # Opening a thread is the same "click to open" moment as the TUI: initial replies queue.
    _wait(lambda: len(client.get(f"/api/threads/{thread_id}").json()["posts"]) >= 3)
    payload = client.get(f"/api/threads/{thread_id}").json()
    thread = payload["thread"]
    posts = payload["posts"]
    assert len(thread["code"]) == 8 and thread["author_kind"] == "owner"
    assert thread["title"] == "手机端测试串" and thread["reply_count"] >= 2
    op_image = posts[0]["images"][0]
    assert op_image["filename"] == "phone.png"
    raw_image = client.get(op_image["url"])
    assert raw_image.status_code == 200 and raw_image.content == TINY_PNG
    assert raw_image.headers["content-type"] == "image/png"
    assert client.get("/api/lookup", params={"code": thread["code"].lower()}).json()["thread"]["id"] == thread_id

    # Owner reply with a floor target + image.
    reply = client.post(
        f"/api/threads/{thread_id}/reply",
        json={"body": "手机回复并附图。", "reply_to_no": 1, "image_base64": PNG_B64, "image_filename": "phone2.png"},
    )
    assert reply.status_code == 201, reply.text
    assert reply.json()["no"] >= 4
    # Wait for the auto "after my reply" batch to finish before taking a snapshot
    # for the edit/delete assertions below (the worker runs concurrently).
    _wait(lambda: not client.get(f"/api/threads/{thread_id}").json()["state"]["active"])
    payload = client.get(f"/api/threads/{thread_id}").json()
    owner_reply = next(post for post in payload["posts"] if post["no"] == reply.json()["no"])
    assert owner_reply["author_kind"] == "owner" and owner_reply["reply_to_no"] == 1
    assert owner_reply["images"][0]["filename"] == "phone2.png"
    # Edit one AI post, then delete another floor; floor numbers are not renumbered.
    ai_post = next(post for post in payload["posts"] if post["author_kind"] == "ephemeral" and not post["is_op"])
    edited = client.put(f"/api/posts/{ai_post['id']}", json={"body": "被手机端编辑过的回复。"})
    assert edited.status_code == 200, edited.text
    payload = client.get(f"/api/threads/{thread_id}").json()
    changed = next(post for post in payload["posts"] if post["id"] == ai_post["id"])
    assert changed["body"] == "被手机端编辑过的回复。" and changed["edited_at"]
    another = next(post for post in payload["posts"] if post["author_kind"] == "ephemeral" and not post["is_op"] and post["id"] != ai_post["id"])
    deleted = client.delete(f"/api/posts/{another['id']}")
    assert deleted.status_code == 200
    after_delete = client.get(f"/api/threads/{thread_id}").json()["posts"]
    assert all(post["id"] != another["id"] for post in after_delete)
    assert len(after_delete) == len(payload["posts"]) - 1

    # AI-authored thread via "岛民起头" -> open the draft -> 楼主开始写.
    ideas = client.post("/api/boards/brd_creation/ideas", json={"count": 1})
    assert ideas.status_code == 200, ideas.text

    def _stub_ready():
        threads = client.get("/api/boards/brd_creation/threads").json()["threads"]
        return next((item["id"] for item in threads if item["is_stub"]), None)

    ai_thread_id = _wait(_stub_ready)

    def _ai_opened():
        data = client.get(f"/api/threads/{ai_thread_id}").json()
        if data["thread"]["is_stub"] or len(data["posts"]) < 3:
            return None
        return data

    ai_payload = _wait(_ai_opened)
    ai_thread = ai_payload["thread"]
    assert ai_thread["author_kind"] == "ephemeral"
    ai_op = ai_thread["author_id"]
    op_job = client.post(f"/api/threads/{ai_thread_id}/op_continue", json={})
    assert op_job.status_code == 200, op_job.text

    def _ai_continued():
        data = client.get(f"/api/threads/{ai_thread_id}").json()
        if data["thread"]["op_persona"] and any(
            post["author_id"] == ai_op and post["no"] > 1 for post in data["posts"]
        ):
            return data
        return None

    ai_payload = _wait(_ai_continued)
    continuation = next(post for post in ai_payload["posts"] if post["author_id"] == ai_op and post["no"] > 1)
    assert continuation["is_op"] is True and "楼主接着" in continuation["body"]
    assert "同一个谨慎" in ai_payload["thread"]["op_persona"]

    # Styles: list + create + per-thread style override.
    styles = client.get("/api/styles").json()["styles"]
    assert len(styles) >= 4
    made = client.post("/api/styles", json={"name": "手机测试文风", "instructions": "短句，具体，不写套话。"})
    assert made.status_code == 201, made.text
    style_id = made.json()["style"]["id"]
    assigned = client.put(f"/api/threads/{thread_id}/style", json={"style_id": style_id, "style_prompt": "多质疑，少比喻。"})
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["thread"]["style_id"] == style_id
    assert assigned.json()["thread"]["style_prompt"] == "多质疑，少比喻。"

    # Manual weekly report: POST creates a job; worker saves it; body contains clickable >>codes.
    report_job = client.post("/api/reports", json={})
    assert report_job.status_code == 200, report_job.text
    def _report_ready():
        data = client.get("/api/reports").json()
        return data if data["reports"] else None

    reports_payload = _wait(_report_ready)
    report = reports_payload["reports"][0]
    assert report["title"] == "测试周报 · 本周回声" and report["scope_name"] == "全岛"
    assert ">>" in report["body"] and report["stats"]["posts"] >= 3
    scoped = client.post("/api/reports", json={"board_id": "brd_general"})
    assert scoped.status_code == 200
    _wait(lambda: any(r["scope_board_id"] == "brd_general" for r in client.get("/api/reports", params={"board_id": "brd_general"}).json()["reports"]))

    # Settings persist into the app-private file store; key is never returned by read APIs.
    settings_payload = client.get("/api/settings").json()
    assert settings_payload["has_key"] is True
    assert "sk-mobile-test" not in str(settings_payload)
    save = client.put("/api/settings", json={"model": "mobile-model", "auto_reply_avg_minutes": 1.5, "api_key": "sk-new-mobile"})
    assert save.status_code == 200, save.text
    assert save.json()["settings"]["model"] == "mobile-model"
    assert runtime.ctx.secrets.get_api_key() == "sk-new-mobile"
    assert "sk-new-mobile" not in str(save.json())
    me = client.get("/api/me").json()
    assert me["stats"]["threads"] >= 1 and me["owner_bio"] == ""


def test_mobile_api_board_management_merge_and_validation(mobile):
    client, runtime, fake = mobile
    a = client.post("/api/boards", json={"name": "手机测试A", "brief": "A 简介"})
    b = client.post("/api/boards", json={"name": "手机测试B", "brief": "B 简介"})
    assert a.status_code == 201 and b.status_code == 201
    aid, bid = a.json()["board"]["id"], b.json()["board"]["id"]
    ta = client.post("/api/threads", json={"board_id": aid, "title": "A 的串", "body": "A 一楼"}).json()["thread_id"]
    tb = client.post("/api/threads", json={"board_id": bid, "title": "B 的串", "body": "B 一楼"}).json()["thread_id"]

    # Default merge keeps threads the owner is involved in (both, since both are owner posts).
    merged = client.post(
        f"/api/boards/{aid}/merge",
        json={"other_id": bid, "new_name": "手机合并结果", "new_brief": "合并后的简介"},
    )
    assert merged.status_code == 201, merged.text
    new_id = merged.json()["board"]["id"]
    board_payload = client.get(f"/api/boards/{new_id}").json()
    assert board_payload["board"]["name"] == "手机合并结果"
    assert {thread["id"] for thread in board_payload["threads"]} == {ta, tb}
    assert all(board["id"] not in (aid, bid) for board in client.get("/api/boards").json()["boards"])

    # Bad settings and missing resources return a JSON error, not an HTML traceback.
    bad = client.put("/api/settings", json={"auto_reply_enabled": "yes"})
    assert bad.status_code == 400 and "true/false" in bad.json()["error"]
    missing = client.get("/api/threads/th_missing")
    assert missing.status_code == 400 and "error" in missing.json()
    assert client.post("/api/threads", json={"board_id": new_id, "title": "", "body": "x"}).status_code == 400
    assert client.put("/api/posts/pst_missing", json={"body": "x"}).status_code == 400


def test_mobile_api_v05_cast_pending_continue_draft_count_and_report_code(mobile):
    client, runtime, fake = mobile
    created = client.post(
        "/api/threads",
        json={"board_id": "brd_general", "title": "手机 v0.5 测试串", "body": "手机版一楼正文。"},
    )
    assert created.status_code == 201, created.text
    thread_id = created.json()["thread_id"]

    def _settled():
        data = client.get(f"/api/threads/{thread_id}").json()
        return data if len(data["posts"]) >= 3 and not data["state"]["active"] else None

    data = _wait(_settled)
    posts = data["posts"]
    assert len(posts) == 3
    islander_one, islander_two = posts[1], posts[2]
    cast = {member["code"]: member for member in data["cast"]}
    assert set(cast) == {islander_one["author_code"], islander_two["author_code"]}
    assert all(not member["pending"] for member in cast.values())
    assert cast[islander_one["author_code"]]["post_count"] == 1

    # POST reply without reply_to_no = a new direct floor (not attached to any post).
    direct = client.post(f"/api/threads/{thread_id}/reply", json={"body": "我不挂楼，直接说一楼。"})
    assert direct.status_code == 201, direct.text
    direct_no = direct.json()["no"]
    _wait(lambda: not client.get(f"/api/threads/{thread_id}").json()["state"]["active"])
    data = client.get(f"/api/threads/{thread_id}").json()
    direct_post = next(post for post in data["posts"] if post["no"] == direct_no)
    assert direct_post["author_kind"] == "owner" and direct_post["reply_to_no"] is None

    # Per-post speaker_continue: same islander, anchored to the same floor, memory updated.
    before = len(data["posts"])
    continued = client.post(
        f"/api/threads/{thread_id}/speaker_continue", json={"post_no": islander_one["no"]}
    )
    assert continued.status_code == 200, continued.text

    def _continued():
        payload = client.get(f"/api/threads/{thread_id}").json()
        if len(payload["posts"]) <= before or payload["state"]["active"]:
            return None
        return payload if any(
            post["author_id"] == islander_one["author_id"]
            and post["reply_to_no"] == islander_one["no"]
            and post["no"] > before
            for post in payload["posts"]
        ) else None

    data = _wait(_continued)
    new_post = next(post for post in data["posts"] if post["no"] > before)
    assert new_post["author_code"] == islander_one["author_code"] and new_post["reply_to_no"] == 2
    cast = {member["code"]: member for member in data["cast"]}
    assert cast[islander_one["author_code"]]["memory"] == "同一个会接着自己话往下写的人。"

    # Replying to the other islander creates a pending mandate; the next auto batch must answer it.
    reply = client.post(
        f"/api/threads/{thread_id}/reply",
        json={"body": "想请第二位回答一下。", "reply_to_no": islander_two["no"]},
    )
    assert reply.status_code == 201, reply.text
    owner_no = reply.json()["no"]
    before = len(client.get(f"/api/threads/{thread_id}").json()["posts"])

    def _answered():
        payload = client.get(f"/api/threads/{thread_id}").json()
        if payload["state"]["active"]:
            return None
        return payload if any(
            post["author_id"] == islander_two["author_id"]
            and post["reply_to_no"] == owner_no
            and post["no"] > before
            for post in payload["posts"]
        ) else None

    data = _wait(_answered)
    assert any(post["author_id"] == islander_two["author_id"] for post in data["posts"][before:])
    assert all(not member["pending"] for member in data["cast"])
    assert not any(
        member.pending
        for member in runtime.ctx.service.list_thread_cast(thread_id)
    )

    # Manual "让岛民写" accepts the chosen count and validates 1..30.
    summoned = client.post(f"/api/threads/{thread_id}/summon", json={"count": 4})
    assert summoned.status_code == 200, summoned.text
    job_id = summoned.json()["job_id"]
    _wait(lambda: runtime.ctx.service.get_job(job_id).status == "done")
    job = runtime.ctx.service.get_job(job_id)
    assert job.kind == "manual_summon" and '"count": 4' in job.payload_json
    assert client.post(f"/api/threads/{thread_id}/summon", json={"count": 0}).status_code == 400
    assert client.post(f"/api/threads/{thread_id}/summon", json={"count": 31}).status_code == 400

    # Draft continuation uses the input text + short thread context, and does not post.
    _wait(lambda: not client.get(f"/api/threads/{thread_id}").json()["state"]["active"])
    count_before = len(client.get(f"/api/threads/{thread_id}").json()["posts"])
    draft = client.post(
        "/api/draft_continue",
        json={"text": "我想先写一个没说完的想法", "thread_id": thread_id, "reply_to_no": owner_no},
    )
    assert draft.status_code == 200, draft.text
    assert draft.json()["continuation"] == "接着刚才写到的地方，再补一句具体的话。"
    prompt = str(fake.calls[-1][-1]["content"])
    assert "我想先写一个没说完的想法" in prompt
    assert "手机 v0.5 测试串" in prompt and "想请第二位回答一下" in prompt
    assert len(client.get(f"/api/threads/{thread_id}").json()["posts"]) == count_before
    assert client.post("/api/draft_continue", json={"text": "   "}).status_code == 400
    assert client.post("/api/draft_continue", json={"text": "x", "reply_to_no": "no"}).status_code == 400

    # Weekly reports get a code, can be looked up, and use the configured template.
    report_job = client.post("/api/reports", json={})
    assert report_job.status_code == 200, report_job.text
    reports_payload = _wait(lambda: client.get("/api/reports").json()["reports"] and client.get("/api/reports").json())
    report = reports_payload["reports"][0]
    assert report["code"].startswith("W") and len(report["code"]) == 8
    assert "每个看点都要尽量落到具体串或楼层" in str(fake.calls[-1][-1]["content"])
    looked_up = client.get("/api/lookup", params={"code": report["code"].lower()})
    assert looked_up.status_code == 200
    assert looked_up.json()["kind"] == "report" and looked_up.json()["report"]["id"] == report["id"]
    saved = client.put(
        "/api/settings",
        json={"weekly_report_template": "手机自定义模板：{scope} / {period}，必须引用具体串。"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["settings"]["weekly_report_template"].startswith("手机自定义模板")
    assert client.put("/api/settings", json={"weekly_report_template": "x" * 6001}).status_code == 400
    second_job = client.post("/api/reports", json={})
    assert second_job.status_code == 200, second_job.text
    _wait(lambda: len(client.get("/api/reports").json()["reports"]) >= 2)
    custom_prompt = _wait(
        lambda: next(
            (
                str(call[-1]["content"])
                for call in reversed(fake.calls)
                if "手机自定义模板" in str(call[-1]["content"])
            ),
            None,
        )
    )
    assert "手机自定义模板：全岛 /" in custom_prompt and "必须引用具体串" in custom_prompt

    # A post can cite the archived report code through the same AI/reply validation path.
    new_thread = client.post(
        "/api/threads", json={"board_id": "brd_music", "title": "手机引用周报", "body": "刚看了周报。"}
    ).json()["thread_id"]
    _wait(lambda: len(client.get(f"/api/threads/{new_thread}").json()["posts"]) >= 3 and not client.get(f"/api/threads/{new_thread}").json()["state"]["active"])
    cited = client.post(
        f"/api/threads/{new_thread}/reply",
        json={"body": f"我读了周报 >>{report['code']}，里面说的具体经验很有用。"},
    )
    assert cited.status_code == 201, cited.text
    with sqlite3.connect(runtime.ctx.db.path) as conn:
        n = conn.execute(
            "SELECT COUNT(*) FROM report_citations rc JOIN posts p ON p.id = rc.post_id "
            "WHERE p.thread_id = ? AND rc.report_id = ?",
            (new_thread, report["id"]),
        ).fetchone()[0]
    assert n == 1
