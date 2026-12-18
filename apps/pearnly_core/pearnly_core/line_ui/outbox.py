"""LINE 待取箱：回复令牌用不了时不推送，把这次要发的消息存起来，等本人下一次在 LINE 里有动作时用那次的回复令牌回（多产品共用：
ERP、Cowork、DMS 都经 `pearnly_core.line` 的发送出口落到这里，产品不直接调）。

为什么（用户 12-18）：「按不产生额度做，就是尽量做成触发式」——系统不再自己回头找人（推送计费），结果没赶上回复令牌（约 1 分钟、只能用
一次）就等人来取。例外只有 `pearnly_core.line.PUSH_ALLOWED` 登记的两类（保存后结论晚到的失败 / 结果不明、DMS 订车回执）。

- **存哪、存多久**：不淘汰的 Redis（`execution.state`，键按站点加前缀），一个 LINE 用户一份，按到达先后排，留 :data:`KEEP_SECONDS`
  （7 天，同 `line_ui.receipt` 欠条的期限；每放进一条重新计时）。过期没取走的不再回 LINE；结果本身都还在网页上（单据、收单记录、
  收款列表照常有这一条），不是丢了，是只能在网页上看。
- **什么时候放出**：本人下一次在 LINE 里有动作（发消息、点任何按钮、点菜单）：
  1. 那次反应本来就要回话时，回话前面按先后补上放得下的几整条（:func:`take`；一次回复最多 5 条，回话本身排最后，它的按钮才看得见；
     以按钮收尾的一条——题、【继续】——不补在前面，留给 2）；
  2. 点【查看结果】（:func:`button`，``a=line_outbox``，共用层在产品之前接，`pearnly_core.line._dispatch`）：按先后翻页放出
     （`line_ui.more.fill`，一次放不下末尾「还有 N 张」+【继续】）；箱子空、还有在做的（:func:`expect` 登记的）回「录入中」+【查看结果】；
     都没有回「没有可显示的内容」。
- **按人核对**：每条记下放进时的操作账号（产品已切成绑定的账号）；放出时这个 LINE 号此刻绑定的不是它（换绑 / 解绑）的那几条作废，
  不给别人看。
- 慢动作开始时 :func:`expect` 登记「在做」（`line_ui.receipt.start` 的 ``expect``），结果回出或放进箱子时 :func:`done` 销掉；
  「在做」最多留 :data:`EXPECT_SECONDS`（做不完的不会一直显示「录入中」）。
"""
import json
import logging
import time

from frappe import _

logger = logging.getLogger(__name__)

KEEP_SECONDS = 7 * 86400  # 待取箱留多久（同 `line_ui.receipt.OWED_SECONDS`）
EXPECT_SECONDS = 30 * 60  # 「在做」的登记最多留多久（识别、取图都在这之内；过了就当做完了）
ACTION = "line_outbox"  # 【查看结果】的 postback 动作（共用层接，``a=line_outbox``）
_BOX = "pearnly:line:outbox:"
_WAIT = "pearnly:line:outbox-wait:"


def _store():
    from pearnly_core.execution import state

    return state.store()


def _account(line_user_id) -> str:
    try:
        from pearnly_core import line_binding

        return str(line_binding.user_of(line_user_id) or "")
    except Exception:  # noqa: BLE001
        return ""


def _acting() -> str:
    """放进箱子时的操作账号（webhook 与后台任务都已切成绑定的这个账号；Guest / 系统账号记空、放出时不核对）。不查库：发送出口常在
    产品的逐条循环里被调用。"""
    import frappe

    user = str(getattr(getattr(frappe, "session", None), "user", "") or "")
    return "" if user in ("", "Guest", "Administrator") else user


def hold(line_user_id, messages) -> bool:
    """存进本人的待取箱（按到达先后）。记不下回 False。"""
    messages = [message for message in (messages or ()) if message]
    if not line_user_id:
        return False
    if not messages:
        return True
    try:
        client = _store()
        full = client.make_key(_BOX + line_user_id)
        client.execute_command("RPUSH", full, json.dumps({"messages": messages, "by": _acting(),
                                                          "at": time.time()}, ensure_ascii=False, default=str))
        client.execute_command("EXPIRE", full, KEEP_SECONDS)
        return True
    except Exception:  # noqa: BLE001
        logger.warning("[line outbox] could not hold", exc_info=True)
        return False


def _pop(line_user_id):
    """取出最早的一条（绑定已换的作废、接着取下一条）。没有回 None。"""
    client = _store()
    full = client.make_key(_BOX + line_user_id)
    account = None
    while True:
        raw = client.execute_command("LPOP", full)
        if raw is None:
            return None
        try:
            entry = json.loads(raw.decode() if isinstance(raw, bytes) else raw)
        except ValueError:
            continue
        if account is None:
            account = _account(line_user_id)  # loop-query: 只在取到第一条时查一次本人绑定
        if entry.get("by") and entry["by"] != account:
            continue  # 换绑 / 解绑之后：原账号的结果不给这个 LINE 号的新主人
        return entry


def _push_back(line_user_id, entry) -> None:
    client = _store()
    full = client.make_key(_BOX + line_user_id)
    client.execute_command("LPUSH", full, json.dumps(entry, ensure_ascii=False, default=str))
    client.execute_command("EXPIRE", full, KEEP_SECONDS)


def count(line_user_id) -> int:
    try:
        client = _store()
        return int(client.execute_command("LLEN", client.make_key(_BOX + line_user_id)) or 0)
    except Exception:  # noqa: BLE001
        return 0


def _ends_with_buttons(messages) -> bool:
    last = messages[-1] if messages else None
    return isinstance(last, dict) and bool(last.get("quickReply"))


def take(line_user_id, room, skip=()) -> list:
    """本人这次反应要回话时，补在回话前面的：按先后取放得下 ``room`` 条的几整条；以按钮收尾的一条停住（留给【查看结果】）。
    ``skip``：这次回话本身；箱子里一模一样的那条（如点【查看结果】时产品回的同一句结论）当已告诉，取走不补。"""
    out = []
    if not line_user_id or room <= 0:
        return out
    try:
        while True:
            entry = _pop(line_user_id)  # loop-query: 取到放不下为止（一次回复最多 5 条）；绑定只在第一条时查一次
            if entry is None:
                return out
            messages = list(entry.get("messages") or ())
            if skip and all(message in skip for message in messages):
                continue
            if len(out) + len(messages) > room or _ends_with_buttons(messages):
                _push_back(line_user_id, entry)
                return out
            out += messages
    except Exception:  # noqa: BLE001 —— 取不出就这次不补，箱子里的留着
        logger.warning("[line outbox] could not take", exc_info=True)
        return out


def expect(line_user_id, key) -> None:
    """登记一件慢动作在做（它的结果之后回出或放进箱子）：期间点【查看结果】回「录入中」。"""
    if not line_user_id or not key:
        return
    try:
        client = _store()
        full = client.make_key(_WAIT + line_user_id)
        client.execute_command("HSET", full, key, int(time.time()) + EXPECT_SECONDS)
        client.execute_command("EXPIRE", full, EXPECT_SECONDS)
    except Exception:  # noqa: BLE001
        logger.warning("[line outbox] could not note the wait", exc_info=True)


def done(line_user_id, key) -> None:
    if not line_user_id or not key:
        return
    try:
        client = _store()
        client.execute_command("HDEL", client.make_key(_WAIT + line_user_id), key)
    except Exception:  # noqa: BLE001
        pass


def expecting(line_user_id) -> bool:
    try:
        client = _store()
        rows = client.execute_command("HGETALL", client.make_key(_WAIT + line_user_id)) or {}
    except Exception:  # noqa: BLE001
        return False
    if isinstance(rows, (list, tuple)):
        rows = dict(zip(rows[0::2], rows[1::2]))
    now = time.time()
    return any(float(value) > now for value in rows.values())


def button() -> dict:
    """快捷回复【查看结果】（``a=line_outbox``）。"""
    label = _("View result")[:20]
    return {"items": [{"type": "action", "action": {"type": "postback", "label": label, "displayText": label,
                                                     "data": "a=" + ACTION}}]}


def waiting_messages() -> list:
    """慢动作到点还没好（`line_ui.receipt.start` 的兜底）、或点【查看结果】时还在做：「录入中」+【查看结果】。"""
    return [{"type": "text", "text": _("Entering"), "quickReply": button()}]


def is_view(data) -> bool:
    return str(data or "").split("&", 1)[0] == "a=" + ACTION


def view(line_user_id) -> list:
    """点了【查看结果】（或它翻页的【继续】）：按先后翻页放出待取箱；空了还有在做的回「录入中」+【查看结果】，都没有回「没有可显示的内容」。"""
    from pearnly_core.line_ui import more

    shown = []

    def start_next():
        entry = _pop(line_user_id)
        shown[:] = list((entry or {}).get("messages") or ())
        return list(shown)

    try:
        page, carry = more.fill([], start_next, lambda: _ends_with_buttons(shown),
                                lambda: count(line_user_id), lambda n: f"a={ACTION}&n={n}")
        if carry:
            _push_back(line_user_id, {"messages": carry, "by": _account(line_user_id), "at": time.time()})
    except Exception:  # noqa: BLE001
        logger.warning("[line outbox] could not view", exc_info=True)
        page = []
    if page:
        return page
    if expecting(line_user_id):
        return waiting_messages()
    return [{"type": "text", "text": _("Nothing to show")}]


__all__ = ["ACTION", "EXPECT_SECONDS", "KEEP_SECONDS", "button", "count", "done", "expect", "expecting", "hold",
           "is_view", "take", "view", "waiting_messages"]
