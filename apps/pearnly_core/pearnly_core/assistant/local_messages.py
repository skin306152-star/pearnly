"""交给引导卡、没交给模型的用户消息（12-04 B2，主会话定：输入框交票一旦开了引导卡，这条消息就不再交给模型）。

原来交票既开引导卡、又把这条消息交给模型（只附一句「别问」），模型照样用提问卡问「采购还是销售」；卡按票面改投后那张提问卡
不收、挡住写入按钮。现在这条消息只存在本站（表 `Pearnly Assistant Local Message`，只插入）：
- 页面：存下当场推一条与引擎同形的 ``user.message``（编号 ``local-`` 开头，页面按本站事件认），接替发出时的乐观气泡；发送的回应带
  ``handed_to_guide``，页面据此收起「在回复」（这条消息没开模型的一轮）。刷新、换设备时从 `feed` 并进对话。
- 模型：用户下次发话交给模型时，没带过的随系统消息带上一次（`carry_note`，同提醒的带法），带过记 ``carried``。
删对话时一起删（`forget`）。
"""
import frappe

from pearnly_core.assistant import contracts

DOCTYPE = "Pearnly Assistant Local Message"
TEXT_MAX = contracts.TEXT_MAX + contracts.ATTACHMENT_NOTE_MAX  # 同收消息的上限：截在附件说明中间，页面就认不出附件
KEEP = 200          # 一段对话最多回放这么多条（只交文件的消息，远少于这个数）
CARRY_MAX = 20      # 一次最多带给模型这么多条（旧的先舍）
FIELDS = ["name", "text", "creation"]
CARRY_INTRO = ("<earlier_on_card>Earlier in this conversation the user sent these messages. Their files went straight to a guide "
               "card on the page and the messages were not given to you then; the card handles those files (recognising, "
               "answering, reviewing, confirming), so do not hand them in again or ask which business they are. Use the "
               "words only as context:\n{lines}</earlier_on_card>")


def event(row) -> dict:
    return {"id": f"local-msg-{row.name}", "type": "user.message", "content": [{"type": "text", "text": row.text}],
            "processed_at": contracts.utc_iso(row.creation, frappe.utils.get_system_timezone())}


def record(conversation: str, user: str, text: str) -> dict | None:
    """记一条交给引导卡的用户消息，推给本人开着的页面（这条气泡），回它的本站事件。空的不记。"""
    from pearnly_core.assistant import relay

    text = str(text or "")
    if not conversation or not text.strip():
        return None
    doc = frappe.get_doc({"doctype": DOCTYPE, "session_id": conversation, "user": user, "text": text[:TEXT_MAX],
                          "carried": 0}).insert(ignore_permissions=True)
    shown = event(doc)
    frappe.publish_realtime(relay.EVENT, {"session_id": conversation, "event": shown}, user=user, after_commit=True)
    return shown


def feed(conversation: str, since=None) -> list[dict]:
    """这段对话交给引导卡的用户消息，旧 → 新（整段重放给全部，增量补拉给锚点之后的，前推几分钟由页面按编号去重）。"""
    if not conversation:
        return []
    filters = {"session_id": conversation}
    if since is not None:
        from pearnly_core.assistant import notices

        filters["creation"] = [">=", contracts.local_time(since, frappe.utils.get_system_timezone()) - notices.FEED_SLACK]
    rows = frappe.get_all(DOCTYPE, filters=filters, fields=FIELDS, order_by="creation asc, name asc", limit_page_length=KEEP)
    return [event(row) for row in rows]


def uncarried(conversation: str) -> list[dict]:
    """还没带给模型的几条（旧 → 新，最多 `CARRY_MAX` 条最新的）。"""
    if not conversation:
        return []
    rows = frappe.get_all(DOCTYPE, filters={"session_id": conversation, "carried": 0}, fields=["name", "text"],
                          order_by="creation desc, name desc", limit_page_length=CARRY_MAX)
    return list(reversed(rows))


def carry_note(rows) -> str:
    """系统消息里的一段：没带过的这几条消息原文；没有回空。文件已在卡上办，很长的附件名单带到 `contracts.TEXT_MAX` 字为止。"""
    lines = [str(row.get("text") or "").strip()[:contracts.TEXT_MAX] for row in rows or ()]
    lines = [line for line in lines if line]
    return CARRY_INTRO.format(lines="\n".join(f"- {line}" for line in lines)) if lines else ""


def mark_carried(names, conversation: str = "") -> None:
    """交给模型成功才算带过（这次真带上的几条）；给了 ``conversation`` 时比它们更早、超出 `CARRY_MAX` 没带上的也一并记带过
    （太旧了，不在下一句里倒着补）。"""
    names = [name for name in names or () if name]
    if not names:
        return
    frappe.db.set_value(DOCTYPE, {"name": ["in", names]}, "carried", 1, update_modified=False)
    if conversation:
        # 字段里不能写字符串 SQL 函数（锁定的 Frappe 拒收「min(creation)」，12-04 拼车代录对话页报错）：按时间取最早一条
        found = frappe.get_all(DOCTYPE, filters={"name": ["in", names]}, pluck="creation", order_by="creation asc",
                               limit_page_length=1)
        oldest = found[0] if found else None
        if oldest:
            # overwrite-ok: 只把「没带过」置成「带过」，并发时谁先写都一样（不是读出再写回算好的值）
            frappe.db.set_value(DOCTYPE, {"session_id": conversation, "carried": 0, "creation": ["<", oldest]}, "carried", 1,
                                update_modified=False)


def forget(conversation: str) -> None:
    """删对话时一起删。"""
    if conversation:
        frappe.db.delete(DOCTYPE, {"session_id": conversation})
