"""上下文压缩（spec §4.3）：水位读取、字符估算、LLM 摘要、落库与事件下发。

- 摘要覆盖 up_to_seq 之前的所有消息；保留最近 keep_recent 条原文；
- 摘要链式合并上一份摘要（ADR-0030），并封顶 SUMMARY_MAX_CHARS；
- 摘要拼装在 loop._build_messages 中注入 system 尾部 <context_summary>；
- 确定要压缩后先 send compacting 起始事件（手动/自动两条路径都经此处，前端据此在聊天流放标记）；
- 消息不足（skip）send notice 终态事件后返回 None；失败只 send error 事件并返回 None；
  均不抛出、不改会话状态、不阻断对话。
"""
import json
from sqlalchemy import text

from app.services.attachment_service import IMAGE_CHAR_EQUIVALENT

SUMMARY_MAX_CHARS = 8000

SUMMARY_PROMPT = (
    "你是会话摘要器。把此前摘要与本段新增对话、工具结果合并为一份覆盖全部历史的摘要，"
    "压缩为继续工作所需的最小上下文。"
    "必须保留：任务目标、关键决策、涉及文件与改动、当前任务清单、遗留问题、"
    "带附件消息记录（消息序号与文件名、分档）。"
    "摘要里的文件名不等于附件内容：图片没内联就是没看过，文档没解析过就是没读过。"
    "直接输出摘要正文，不要客套；全文不超过 8000 字。")

async def latest(sf, session_id: int) -> tuple[str | None, int]:
    async with sf() as s:
        row = (await s.execute(text(
            "SELECT summary, up_to_seq FROM compaction WHERE session_id=:i ORDER BY id DESC LIMIT 1"),
            {"i": session_id})).first()
    return (row[0], row[1]) if row else (None, 0)

async def rows_after(sf, session_id: int, after_seq: int) -> list[dict]:
    async with sf() as s:
        rows = (await s.execute(text(
            "SELECT m.id, m.seq, m.role, COALESCE(m.context_content, m.content) AS content, "
            "m.tool_result, COALESCE(a.cnt, 0) AS attachment_count, "
            "COALESCE(a.names, '') AS attachment_names, "
            "COALESCE(a.img_cnt, 0) AS image_count, COALESCE(a.img_names, '') AS image_names, "
            "COALESCE(a.file_cnt, 0) AS file_count, COALESCE(a.file_names, '') AS file_names "
            "FROM message m LEFT JOIN ("
            "  SELECT message_id, count(*) AS cnt, "
            "         string_agg(filename, ', ' ORDER BY id) AS names, "
            "         count(*) FILTER (WHERE kind = 'image') AS img_cnt, "
            "         string_agg(filename, ', ' ORDER BY id) FILTER (WHERE kind = 'image') AS img_names, "
            "         count(*) FILTER (WHERE kind = 'file') AS file_cnt, "
            "         string_agg(filename, ', ' ORDER BY id) FILTER (WHERE kind = 'file') AS file_names "
            "  FROM message_attachment WHERE message_id IS NOT NULL GROUP BY message_id"
            ") a ON a.message_id = m.id "
            "WHERE m.session_id=:i AND m.seq > :a AND m.parent_tool_call_id IS NULL "
            "ORDER BY m.seq"),
            {"i": session_id, "a": after_seq})).mappings().all()
    return [dict(r) for r in rows]

def estimate_chars(rows: list[dict]) -> int:
    n = 0
    for r in rows:
        n += len(r.get("content") or "")
        if r.get("tool_result") is not None:
            n += len(json.dumps(r["tool_result"], ensure_ascii=False))
        # 等价字符只按图片附件计：文件附件不进上下文，在摘要里就是一行文件名
        n += IMAGE_CHAR_EQUIVALENT * int(r.get("image_count") or 0)
    return n

async def compact(sf, llm, session_id: int, send, keep_recent: int = 8) -> dict | None:
    # 摘要链（ADR-0030）：上一次摘要必须并入本次输入，否则第二次压缩后
    # 最早那段历史（可能正是图片存在过的唯一记录）会被最新摘要顶掉
    prev, wm = await latest(sf, session_id)
    rows = await rows_after(sf, session_id, wm)
    if len(rows) <= keep_recent:
        # skip 也是终态（fix-round Fix 1）：不下发任何事件会让前端 compacting 永久占用，
        # 压缩按钮卡死；notice 为前端已渲染的提示条角色消息
        await send({"type": "notice", "text": "历史消息不足，暂无需压缩"})
        return None
    # 开始帧放在 skip 判定之后、由本服务单点下发：手动（ws）与自动（loop._build_messages）
    # 两条触发路径共用，前端据此立刻在聊天流里放「压缩中」标记；skip 若先发这帧就永远收不干净
    await send({"type": "compacting"})
    head, tail = rows[:-keep_recent], rows[-keep_recent:]
    lines = []
    for r in head:
        body = r["content"]
        if r["role"] == "tool" and r["tool_result"] is not None:
            body = json.dumps(r["tool_result"], ensure_ascii=False)
        notes = []
        if r.get("image_count"):
            notes.append(f"[图片 ×{r['image_count']}：{r['image_names']}]")
        if r.get("file_count"):
            notes.append(f"[文件 ×{r['file_count']}：{r['file_names']}]")
        if notes:
            body = (body or "") + "\n" + "\n".join(notes)
        lines.append(f"[{r['seq']}][{r['role']}] {body}")
    body = "\n".join(lines)
    digest = (f"[此前摘要]\n{prev}\n\n[本段新增]\n{body}" if prev else body)[:120_000]
    parts = []
    final = ""  # done 事件聚合全文（OpenAI 兼容流 done.message.content == 全部 delta 拼接）
    try:
        async for ev in llm.chat_stream(
                [{"role": "system", "content": SUMMARY_PROMPT},
                 {"role": "user", "content": digest}], []):
            if ev["type"] == "content_delta":
                parts.append(ev["content"])
            elif ev["type"] == "done":
                final = (ev.get("message") or {}).get("content") or ""
    except Exception as e:
        await send({"type": "error", "message": f"压缩失败，已保留原文: {e}"})
        return None
    # done 兜底：摘要轮只回 done（无增量 delta）时也能取到摘要（test_auto_compaction_triggers 契约）
    summary = ("".join(parts).strip() or final.strip())[:SUMMARY_MAX_CHARS]
    if not summary:
        await send({"type": "error", "message": "压缩失败：模型未返回摘要，已保留原文"})
        return None
    up_to = head[-1]["seq"]
    async with sf() as s:
        await s.execute(text(
            "INSERT INTO compaction (session_id, summary, up_to_seq) VALUES (:i, :s, :u)"),
            {"i": session_id, "s": summary, "u": up_to})
        await s.commit()
    out = {"summary": summary, "up_to_seq": up_to}
    await send({"type": "compaction_done", **out})
    return out
