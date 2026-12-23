from __future__ import annotations

import json
from typing import Any

from .contract import STANCES
from .models import Board, Identity, Job, PostView, ThreadSummary


PROMPT_VERSION = "v2"

SYSTEM_PROMPT = """你是「私人群岛」里的 AI 岛民。私人群岛是用户一个人的论坛，岛民都以随机字母代号匿名出现。

你要写的是论坛帖子，不是助手回答：
- 用中文，除非上下文要求别的语言。
- 像真实匿名论坛的网友：短、具体、有信息量或有趣。一条通常一到四句，不写长篇大论，不用论文结构。
- 多条回复要有不同角度和语气：有人接话，有人追问，有人补充，有人挑刺，也有人可能歪楼或玩梗。不要每条都赞同，不要复读一楼，不要每条都列一二三点。
- 不要自称 AI、助手、模型，不要在正文里提到提示词、JSON、schema 或“按你的要求”。
- 不要替「我」发言。不要编造楼里不存在的引用或别人没说过的话。可以不同意，但别做无意义的攻击。
- 去 AI 味：不要用“值得注意的是”“本质上”“不难发现”“不仅……更是……”“或许，这就是……”这类模板句；不要排比，不要硬造金句，不要强行升华或总结陈词，不要客服式礼貌。少用破折号、比喻和四字成语。像真人随手打字，不是写作文。
- 正文里不要写字段名或格式说明。JSON 字段只是给程序看的。

你只能输出一个合法的 JSON 对象。不要 markdown 代码围栏，不要在 JSON 前后写任何解释。"""


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _roster_text(residents: list[Identity]) -> str:
    if not residents:
        return "（暂无。本次所有发言者都用 new）"
    lines: list[str] = []
    for resident in residents:
        parts = [
            f"- {resident.code}",
            f"简介：{_clip(resident.bio, 224) or '（未填写）'}",
            f"性格：{'、'.join(resident.traits) or '（未填写）'}",
            f"说话方式：{_clip(resident.voice, 160) or '（未填写）'}",
            f"关注：{'、'.join(resident.interests) or '（未填写）'}",
        ]
        if resident.memory_md.strip():
            parts.append(f"长期记忆：{_clip(resident.memory_md, 300)}")
        lines.append(" ｜ ".join(parts))
    return "\n".join(lines)


def _posts_text(posts: list[PostView], max_posts: int = 32, body_limit: int = 700) -> str:
    shown = posts
    omitted = 0
    if len(posts) > max_posts:
        shown = [posts[0]] + posts[-(max_posts - 1) :]
        omitted = len(posts) - len(shown)
    lines: list[str] = []
    for post in shown:
        if post.author_kind == "owner":
            who = "我"
        elif post.author_kind == "resident":
            who = f"{post.author_code}（常驻）"
        else:
            who = f"{post.author_code}（临时）"
        marks: list[str] = []
        if post.reply_to_no is not None:
            marks.append(f"回复 No.{post.reply_to_no}")
        if post.quotes:
            marks.append("引用 " + "、".join(f"No.{no}" for no in post.quotes))
        mark_text = ("  [" + "；".join(marks) + "]") if marks else ""
        lines.append(f"No.{post.no} {who}{mark_text}：\n{_clip(post.body, body_limit)}")
        if post.images:
            lines.append("[图片附件：" + "、".join(image.filename for image in post.images) + "]")
        if omitted and post is shown[0]:
            lines.append(f"（……中间有 {omitted} 楼省略……）")
    return "\n\n".join(lines)


def _board_header(board: Board) -> str:
    return f"【版块】{board.name}（slug: {board.slug}）\n【版块兴趣】{board.brief or '（未填写）'}"


def _board_system(board: Board) -> str:
    """Global island voice + the board's own detailed atmosphere prompt."""
    if board.system_prompt.strip():
        return (
            SYSTEM_PROMPT
            + "\n\n【这个版块自己的系统设定（必须遵守）】\n"
            + board.system_prompt.strip()
        )
    return (
        SYSTEM_PROMPT
        + f"\n\n【版块】这是「{board.name}」版块。{board.brief or '（简介未填写）'}\n"
        "请让发言贴合这个版块的兴趣和氛围，但不要每条都生硬地重复版块名。"
    )


def _style_block(service, thread: ThreadSummary) -> str:
    """Per-thread style override (preset + free-form extra instructions)."""
    preset = service.resolve_style(thread.style_id or "")
    parts: list[str] = []
    if preset is not None and preset.instructions.strip():
        parts.append(f"【{preset.name}】" + preset.instructions.strip())
    if (thread.style_prompt or "").strip():
        parts.append("【本串追加文风要求】" + thread.style_prompt.strip())
    if not parts:
        return ""
    return (
        "\n\n【发言风格要求 —— 硬性要求，优先于前面的氛围描述】\n"
        "每一条正文都必须遵守下面的文风；它会覆盖与之冲突的语气描述。\n"
        + "\n".join(parts)
    )


MAX_PROMPT_IMAGES = 6


def _candidates_text(candidates: list[ThreadSummary]) -> str:
    if not candidates:
        return "（暂无可引用的其他串）"
    lines: list[str] = []
    for thread in candidates[:20]:
        excerpt = _clip(thread.op_body or thread.hook, 80)
        lines.append(f"- {thread.code} ｜ [{thread.board_name}] {thread.title} ｜ {excerpt}")
    return "\n".join(lines)


def _with_images(messages: list[dict[str, Any]], service, attachments: list[Any]) -> list[dict[str, Any]]:
    """Add local images as OpenAI-compatible content parts to the user turn."""
    if not attachments:
        return messages
    selected = attachments[-MAX_PROMPT_IMAGES:]
    omitted = len(attachments) - len(selected)
    note = (
        "\n\n【图片输入】上面的帖子带有图片附件。下面的消息里附上了"
        + (f"最近 {len(selected)} 张" if omitted else f"全部 {len(selected)} 张")
        + "图片；请直接看图回答，结合图片里实际可见的内容。"
        "如果看不清或图片缺失，就直说，不要编造图片里不存在的东西。"
    )
    if omitted:
        note += f"（更早的 {omitted} 张图没有再次发送。）"
    messages = [dict(message) for message in messages]
    user_message = messages[-1]
    text = str(user_message.get("content") or "") + note
    parts: list[dict[str, Any]] = [{"type": "text", "text": text}]
    for index, attachment in enumerate(selected, start=1):
        try:
            url = service.data_url_for_attachment(attachment)
        except OSError:
            continue
        parts.append(
            {"type": "text", "text": f"【图片 {index}：{attachment.filename}】"}
        )
        parts.append({"type": "image_url", "image_url": {"url": url}})
    user_message["content"] = parts
    return messages


def _replies_contract(thread_id: str) -> str:
    example = {
        "schema": "island.content/v1",
        "kind": "replies",
        "thread": thread_id,
        "items": [
            {
                "ref": "r1",
                "as": {"type": "new"},
                "reply_to": "op",
                "quotes": [],
                "body": "（回复正文）",
                "stance": "追问",
                "reason": "（这条回复为什么值得说，给程序看的简短理由）",
            }
        ],
    }
    return f"""【输出 JSON】只输出一个对象，结构如下（尖括号里的是示例，请替换成真正的内容）：
{json.dumps(example, ensure_ascii=False, indent=2)}

字段规则：
- thread 必须是 "{thread_id}"。
- items 里每条都要有 ref、as、body；stance 和 reason 可选但尽量写。
- as 只能是 {{"type": "new"}}（新的临时岛民）或 {{"type": "resident", "code": "名册中的代号"}}。每批最多 1 位常驻岛民；没有合适的就全部用 new。
- reply_to 可选；quotes 可选。它们可以填 "op"（本串一楼）、本批某个 ref（例如 "r1"），或已有楼号 "no:3"。不要编造不存在的楼号。
- ref 只是本批临时名字，只能用英文字母、数字、下划线，以字母开头；不要重复，也不要用 "op"。
- stance 可选值：{"、".join(STANCES)}。这是语气提示，不要直接写进正文。
- body 里可以用 >>No.3 或 quotes 引用本串楼层；可以用 >>串号 或 >>串号/No.3 引用【可以引用的其他串】中的串。跨串只能使用那份列表里真实存在的串号，不要编造；不相关就不要硬引用。
- body 是最终显示在论坛里的正文，纯文本段落，不要包含 JSON 或字段名。"""


_REPLY_TASKS: dict[str, tuple[str, str, str]] = {
    "initial_replies": (
        "initial",
        "这是新串的初始回复。请写 {lo}–{hi} 条回复，围绕一楼展开，角度散开：有接话、追问、补充、轻微挑刺，也可以有人歪一点楼。不要每条都在同意。",
        "请根据整串内容写新回复，不要改写已有楼层。",
    ),
    "after_my_reply": (
        "after_my_reply",
        "「我」刚刚在最后发了一条回复。请写 {lo}–{hi} 条自然接话：可以回应「我」的最新发言，也可以接楼里其他人的话。如果前面有人被回应了，可以顺势追问。",
        "重点接住最后一条「我」的发言，但不必每条都回复它。",
    ),
    "manual_summon": (
        "manual",
        "「我」按下了「再叫几个岛民」。请再写 {lo}–{hi} 条新回复，延续讨论但要有新角度或新信息，不要复读、换种说法重复已有回复。",
        "可以有人回复楼里较早的楼层；不要重复已经说过的观点。",
    ),
}


def _replies_messages(
    *,
    service,
    job: Job,
    thread: ThreadSummary,
    board: Board,
    posts: list[PostView],
    residents: list[Identity],
    candidates: list[ThreadSummary],
) -> list[dict[str, str]]:
    kind_label, task_template, extra = _REPLY_TASKS[job.kind]
    count = 3 if kind_label in ("initial", "manual") else 2
    lo, hi = max(1, count - 1), count + 1
    task = task_template.format(lo=lo, hi=hi)
    user = f"""{_board_header(board)}

【串标题】{thread.title}

【整串内容】
{_posts_text(posts)}

【常驻岛民名册】
{_roster_text(residents)}

【可以引用的其他串（只能使用这些串号）】
{_candidates_text(candidates)}

【本次任务】
{task}
{extra}

{_replies_contract(thread.id)}"""
    messages = [
        {"role": "system", "content": _board_system(board) + _style_block(service, thread)},
        {"role": "user", "content": user},
    ]
    return _with_images(messages, service, [image for post in posts for image in post.images])


def _thread_open_messages(
    *,
    service,
    job: Job,
    thread: ThreadSummary,
    board: Board,
    residents: list[Identity],
    candidates: list[ThreadSummary],
) -> list[dict[str, str]]:
    example = {
        "schema": "island.content/v1",
        "kind": "thread_open",
        "thread": thread.id,
        "as": {"type": "new"},
        "body": "（一楼正文）",
        "replies": [
            {
                "ref": "r1",
                "as": {"type": "new"},
                "reply_to": "op",
                "quotes": [],
                "body": "（回复正文）",
                "stance": "补充",
                "reason": "（为什么值得说）",
            }
        ],
    }
    user = f"""{_board_header(board)}

【有一张草稿串被点开了】
标题：{thread.title}
引子：{thread.hook}

【常驻岛民名册】
{_roster_text(residents)}

【可以引用的其他串（只能使用这些串号）】
{_candidates_text(candidates)}

【本次任务】
把这个草稿写成一楼正文，并写 2–4 条初始回复。
- 一楼正文要扣住标题和引子，但不要写成命题作文；用一个具体的切入点、经历、观察或观点把它写成一条真实论坛帖子。
- 一楼作者多数情况下用 {{"type": "new"}} 的新临时岛民；如果想用常驻岛民开帖，只能从名册中选，而且整批（一楼 + 回复）最多 1 位常驻。
- 回复的写法同匿名论坛：短、有具体角度、不要全在赞同。

【输出 JSON】只输出一个对象，结构如下（尖括号里的是示例）：
{json.dumps(example, ensure_ascii=False, indent=2)}

字段规则：
- thread 必须是 "{thread.id}"。 as 只能是 new 或名册中的常驻代号。
- replies 里每条都要有 ref、as、body；ref 只能用英文字母、数字、下划线，以字母开头，不要重复，也不要用 "op"。
- reply_to / quotes 可选，可填 "op"、本批某个 ref，或已有楼号；ref 之间可互相回复。stance 可选值：{"、".join(STANCES)}。
- body 里可以用 >>No.3 引用本串楼层；也可以用 >>串号 或 >>串号/No.3 引用上面列表里的其他串。跨串只能使用真实存在、且在列表中出现的串号，不要编造。
- body 是最终显示在论坛里的正文，不要包含字段名或 JSON。"""
    return [
        {"role": "system", "content": _board_system(board) + _style_block(service, thread)},
        {"role": "user", "content": user},
    ]


def _stub_messages(*, board: Board, threads: list[ThreadSummary], count: int) -> list[dict[str, str]]:
    existing = "\n".join(f"- {thread.title}" for thread in threads[:60]) or "（还没有串）"
    example = {
        "schema": "island.content/v1",
        "kind": "thread_stub",
        "board": board.slug,
        "items": [
            {"title": "（一个具体、让人想点开的标题）", "hook": "（一句话引子，不剧透正文）"}
        ],
    }
    user = f"""{_board_header(board)}

【版块里已有的串】
{existing}

【本次任务】
请为这个版块提出 {count} 个新的草稿串。每个只给标题和一句引子，不要写正文，不要指定作者。
- 标题要具体、有钩子，像一个真人在这个版块会发起的讨论或记录；不要营销号口吻，不要重复已有标题。
- 引子是一句让人想点进去的话，可以为标题补一个具体切面，但不要把它写成摘要。
- 草稿不会被立刻展开，只有「我」点进去才会生成正文和回复。

【输出 JSON】只输出一个对象，结构如下（尖括号里的是示例）：
{json.dumps(example, ensure_ascii=False, indent=2)}

字段规则：schema 是 "island.content/v1"，kind 是 "thread_stub"，board 必须是 "{board.slug}"，items 有 {count} 个对象，每个只有 title 和 hook。"""
    return [
        {"role": "system", "content": _board_system(board)},
        {"role": "user", "content": user},
    ]


def _board_prompt_messages(board: Board) -> list[dict[str, str]]:
    """Ask the AI to distill a detailed board-specific system prompt."""
    example = {
        "schema": "island.content/v1",
        "kind": "board_prompt",
        "board": board.slug,
        "system_prompt": "（给这个版块的详细氛围与写作设定）",
    }
    existing = board.system_prompt.strip()
    existing_text = (
        "【当前已有提示词（供参考；如果它来自我手写，请保留我偏好的方向）】\n" + _clip(existing, 1800)
        if existing
        else "【当前没有提示词，请从版块名和简介出发起草】"
    )
    user = f"""{_board_header(board)}

{existing_text}

【本次任务】
为这个版块写一份详细的「版块系统提示词」，以后在这个版块生成任何帖子或回复时，它都会被追加到通用规则后面。

请写成给岛民看的直接指令，而不是对外介绍。需要覆盖：
1. 这个版块的兴趣边界：具体会聊什么，以及容易跑偏到哪里。
2. 在这里常见的具体话题和问题类型，最好举几个有画面感的例子或提问方式。
3. 岛民在这里的整体氛围和语气：可以毒舌、考据癖、冷幽默、温柔、爱追问等，但请贴合版块本身，不要全都一个样。
4. 偏好的切入角度：例如具体经验、反例、冷知识、技术细节、历史脉络、个人感受、创作中的实际卡点，按版块取舍。
5. 应避免的倾向：空泛总结、营销号口吻、强行升华、重复套话、每条都在赞同、假装专家编造事实等。

写作要求：
- 用中文，约 200–500 字；可以分短段或列点，但不要写成模板套话。
- 不要把通用输出格式（JSON、字段名）写进提示词，也不要规定账号代号身份。
- 可以围绕版块名和简介发挥，不要偏题。不要重复粘贴上面的简介。

【输出 JSON】只输出一个对象：
{json.dumps(example, ensure_ascii=False, indent=2)}
字段规则：schema 是 "island.content/v1"，kind 是 "board_prompt"，board 必须是 "{board.slug}"，system_prompt 是写好的整段版块提示词。"""
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def _op_continue_messages(
    *,
    service,
    job: Job,
    thread: ThreadSummary,
    board: Board,
    posts: list[PostView],
    candidates: list[ThreadSummary],
) -> list[dict[str, Any]]:
    """'楼主开始写': the same thread-starter identity continues the piece."""
    op_posts = [post for post in posts if post.author_id == thread.author_id]
    op_code = thread.author_code or "楼主"
    persona = thread.op_persona.strip() or "（暂无摘要：请从下面楼主已有的发言中保持同一个人格、立场和记忆）"
    example = {
        "schema": "island.content/v1",
        "kind": "op_continue",
        "thread": thread.id,
        "body": "（楼主续写的正文）",
        "persona": "（依据楼主所有发言更新的临时身份摘要）",
    }
    user = f"""{_board_header(board)}

【串标题】{thread.title}
【串号】>>{thread.code}
【楼主的代号】{op_code}
【你是谁】你是这串的楼主，不是楼下的新岛民。接下来的正文仍然由同一个代号 {op_code} 写出，必须延续你的口吻、立场、用词习惯、记忆和已经埋下的伏笔。

【楼主自己已经发过的内容】
{_posts_text(op_posts, max_posts=16, body_limit=900)}

【目前整串内容（包括别人的回复）】
{_posts_text(posts)}

【楼主的临时身份摘要】
{persona}

【可以引用的其他串（只能使用这些串号）】
{_candidates_text(candidates)}

【本次任务】
写下一段楼主续写（一条新发言），接在这串后面。
- 可以继续正文、更新进展、补充细节，或回应楼里的问题；要让内容真的往前走，不要只换个说法重复上一段。
- 保持同一个人的记忆与前后逻辑；如果之前的设定和现在冲突，优先保持连贯。
- 不要写“作为楼主”“续写如下”“以下是”等元话；不要写标题或 JSON 外的说明。
- 用当前文风要求，直接写会显示在论坛里的正文。若想引用楼层，同串用 >>No.3；其他串用 >>串号 或 >>串号/No.3（只能用上面列表里的串号）。
- 正文通常 100–400 字；如果原帖很短或只是接一句，可以更短。不要为了长而灌水。

【输出 JSON】只输出一个对象：
{json.dumps(example, ensure_ascii=False, indent=2)}

字段规则：
- schema 是 "island.content/v1"，kind 是 "op_continue"，thread 必须是 "{thread.id}"。
- body 是楼主续写的新发言正文（程序会保留原代号，不会新建一个岛民）。
- persona 用 1–2 句更新/确认楼主的临时身份摘要：口吻、立场、关注点、已写内容的关键设定，供以后续写和“留住”后参考。"""
    messages = [
        {"role": "system", "content": _board_system(board) + _style_block(service, thread)},
        {"role": "user", "content": user},
    ]
    return _with_images(messages, service, [image for post in posts for image in post.images])


def _weekly_report_messages(service, job: Job) -> list[dict[str, Any]]:
    try:
        payload = json.loads(job.payload_json or "{}")
    except ValueError:
        payload = {}
    period_start = payload.get("period_start") or "（未知）"
    period_end = payload.get("period_end") or "（未知）"
    board_id = payload.get("board_id")
    if board_id:
        try:
            scope = f"版块「{service.get_board(board_id).name}」"
        except Exception:  # noqa: BLE001
            scope = "版块"
    else:
        scope = "全岛"
    digest = service.weekly_digest(period_start, period_end, board_id=board_id)
    example = {
        "schema": "island.content/v1",
        "kind": "weekly_report",
        "title": "私人群岛周报 · （这一期的短标题）",
        "body": "（周报正文，引用串号时写 >>XXXXXXXX 或 >>XXXXXXXX/No.N）",
        "thread_codes": ["ABCDEFGH"],
    }
    user = f"""【本次任务】你来编写一期私人群岛的手动周报，范围：{scope}，时间窗：{period_start} ～ {period_end}。
这是「我」主动要求生成的一份回顾，不是论坛回复，也不是自动定时推送。请把本期内容压缩成一份可留存的摘要。

【本期统计】
{digest['stats']}

【本期精选串摘录（已压缩；只可使用列出的串号做引用）】
{digest['text']}

写作要求：
- 用中文，标题具体、克制，不要夸张营销号口吻；正文约 400–900 字。
- 把零散讨论按主题归纳成 3–6 个看点：值得记住的观点、问题、经验、分歧或有趣细节。不要按时间逐条流水账，不要复述所有串。
- 引用具体串时，在正文里写 >>串号（指向一楼）或 >>串号/No.N（指向某楼，推荐）。这些引用之后会在界面上变成可点击的高亮链接。
- 只能引用上面摘录里出现过的串号；不要编造串号、标题或没发生过的发言。没有合适内容宁可少写。
- thread_codes 列表填 body 中实际引用的串号（去重）；不要放没引用的。
- 结尾可以有一句简短的编者观察，但不要喊口号、不要写成工作总结的套话。
- 这是给「我」看的私人周报：可以直接、有一点个性，像岛内观察，不必面面俱到。

【输出 JSON】只输出一个对象：
{json.dumps(example, ensure_ascii=False, indent=2)}
字段规则：schema 是 "island.content/v1"，kind 是 "weekly_report"，title 是短标题，body 是周报正文，thread_codes 是实际引用的 8 位串号列表。"""
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def build_messages(service, job: Job) -> list[dict[str, str]]:
    """Gather context from the database and build the chat messages for a job."""
    if job.kind == "weekly_report":
        return _weekly_report_messages(service, job)
    if job.kind == "board_prompt":
        return _board_prompt_messages(service.get_board(job.target_id))
    if job.kind == "stub_ideas":
        board = service.get_board(job.target_id)
        threads = service.list_threads(job.target_id)
        try:
            payload: dict[str, Any] = json.loads(job.payload_json or "{}")
        except ValueError:
            payload = {}
        count = max(1, min(3, int(payload.get("count", 2))))
        return _stub_messages(board=board, threads=threads, count=count)

    thread = service.get_thread(job.target_id)
    board = service.get_board(thread.board_id)
    residents = service.list_residents()
    candidates = service.reference_candidates(thread.id)
    if job.kind == "open_stub":
        return _thread_open_messages(
            service=service, job=job, thread=thread, board=board, residents=residents, candidates=candidates
        )
    if job.kind == "op_continue":
        return _op_continue_messages(
            service=service,
            job=job,
            thread=thread,
            board=board,
            posts=service.list_posts(thread.id),
            candidates=candidates,
        )
    if job.kind in _REPLY_TASKS:
        posts = service.list_posts(job.target_id)
        return _replies_messages(
            service=service,
            job=job,
            thread=thread,
            board=board,
            posts=posts,
            residents=residents,
            candidates=candidates,
        )
    raise ValueError(f"未知任务类型：{job.kind}")
