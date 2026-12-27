"""LINE 待取箱：回复令牌用不了时不推送，把这次要发的消息存起来，等本人下一次在 LINE 里有动作时用那次的回复令牌回（多产品共用：
ERP、Cowork、DMS 都经 `pearnly_core.line` 的发送出口落到这里，产品不直接调）。

为什么（用户 12-18）：「按不产生额度做，就是尽量做成触发式」——系统不再自己回头找人（推送计费），结果没赶上回复令牌（约 1 分钟、只能用
一次）就等人来取。例外只有 `pearnly_core.line.PUSH_ALLOWED` 登记的两类（保存后结论晚到的失败 / 结果不明、DMS 订车回执）。

- **存哪、存多久**（主会话 12-18：别处看不到的结果不许悄悄过期）：不淘汰的 Redis（`execution.state`，键按站点加前缀），一个 LINE
  用户一份，按到达先后排。每条单独定期限：
  - **默认留 90 天**（``lasting=True``，:data:`LASTING_SECONDS`，用户 12-26；原来不过期）：从第一次放进算，留到被取走（下次有动作时补在
    回话前面 / 点【查看结果】）、作废（换绑 / 解绑）或到期，例如 ERP 识别完
    还没保存的 LINE 收单（没有网页列表，只能从卡片打开；识别已扣费）、收款下一步、DMS 慢动作的结果、令牌被拒 / 不确定送达时的回话。
  - **网页列表里看得到同一结果的才过期**（``lasting=False``）：:data:`KEEP_SECONDS`（7 天，同 `line_ui.receipt` 欠条）。只有
    Cowork 识别的结果（识别出的票与网页上传同一条链、在网页录入列表里；识别不成 / 看不出发票 / 额度不足 / 排队满的回话是「请重发」，
    没有要人处理的结果）
    与保存后的结论（单据已在采购 / 销售 / 收款列表）。过期没取走的不再回 LINE，网页上照样有这一条。
  - 整份的 Redis 期限就是最晚到期的那条，到点 Redis 自己清掉，不用定时任务；已过期的条放出 / 计数时跳过，再放新的时顺手去掉。
  - **不设条数上限**：每一条都对应本人自己的一次动作（发一张票、点一次保存），条数由本人的动作量决定，不会被别人或系统灌满；
    下次有动作就补出最多 5 条、点【查看结果】按页全放出（每页「还有 N 张」+【继续】）。设上限就得丢旧的或拒新的，两样都违背「不悄悄丢」。
- **什么时候放出**：本人下一次在 LINE 里有动作（发消息、点任何按钮、点菜单）：
  1. 那次反应本来就要回话时，回话前面按先后补上放得下的几整条（:func:`take`，`pearnly_core.line.batch` 退出时补；ERP、Cowork、DMS
     的 webhook 都整段在 ``line.batch`` 里，三产品放出时机一致，主会话 12-18；一次回复最多 5 条，回话本身排最后，它的按钮才看得见；
     以按钮收尾的一条——题、【继续】——不补在前面，留给 2；箱子里还有补不出来的、回话最后一条又没带快捷按钮时，那一条挂上
     【查看结果】，入口看得见，`pearnly_core.line._offer_view`）；
  2. 点【查看结果】（:func:`button`，``a=line_outbox``，共用层在产品之前接，`pearnly_core.line._dispatch`）：按先后翻页放出
     （`line_ui.more.fill`，一次放不下末尾「还有 N 张」+【继续】）；箱子空、还有在做的（:func:`expect` 登记的）回「录入中」+【查看结果】；
     都没有回「没有可显示的内容」。
- **题不在问了就不出**（D-133）：放出前先看箱子里带着题按钮的（「排队中」、没赶上回复的题、【继续】），那道题已经答完、取消或会话过期的，
  把那一条消息去掉，同一次存的卡、结论照留（:func:`_drop_answered`）。点【查看结果】时此刻在问的题接在最后。
- **按人核对**：每条记下放进时的操作账号（产品已切成绑定的账号）；放出时这个 LINE 号此刻绑定的不是它（换绑 / 解绑）的那几条作废，
  不给别人看。
- 慢动作开始时 :func:`expect` 登记「在做」（`line_ui.receipt.start` 的 ``expect``），结果回出或放进箱子时 :func:`done` 销掉；
  「在做」最多留 :data:`EXPECT_SECONDS`（做不完的不会一直显示「录入中」）。
"""
import json
import logging
import math
import time

from frappe import _

logger = logging.getLogger(__name__)

LASTING_SECONDS = 90 * 86400  # 默认留多久（网页列表里看不到的结果，用户 12-26）
KEEP_SECONDS = 7 * 86400  # 会过期的那几类留多久（``lasting=False``，网页列表里看得到；同 `line_ui.receipt.OWED_SECONDS`）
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


def _entry(raw):
    try:
        return json.loads(raw.decode() if isinstance(raw, bytes) else raw)
    except ValueError:
        return None


def _until(entry) -> float:
    """这条到什么时候为止。12-26 之前放进的没写期限（``until`` 为空）：从放进那一刻算 90 天。"""
    if not entry:
        return 0
    until = entry.get("until")
    return float(until) if until is not None else float(entry.get("at") or 0) + LASTING_SECONDS


def _live(entry, now) -> bool:
    """这条还算不算数：到点作废。"""
    return _until(entry) > now


def _settle(client, full) -> None:
    """整份的 Redis 期限 = 最晚到期的那条；已经到期的条去掉（全到期就整份没了）。"""
    now, last = time.time(), 0
    for raw in client.execute_command("LRANGE", full, 0, -1) or ():
        until = _until(_entry(raw))
        if until > now:
            last = max(last, until)
        else:
            client.execute_command("LREM", full, 1, raw)
    if last:
        client.execute_command("EXPIRE", full, math.ceil(last - now))


def expire_existing() -> int:
    """给本站已有的箱子按 :func:`_settle` 补上期限（补丁 `v0_0_14_line_outbox_expiry` 用，重跑不延长）；回看了几份。"""
    client, cursor, seen = _store(), 0, 0
    while True:
        cursor, keys = client.execute_command("SCAN", cursor, "MATCH", client.make_key(_BOX + "*"), "COUNT", 500)
        for full in keys:
            _settle(client, full)
            seen += 1
        if not int(cursor):
            return seen


def hold(line_user_id, messages, *, lasting=True) -> bool:
    """存进本人的待取箱（按到达先后）。``lasting=False``：同一结果在网页列表里看得到，:data:`KEEP_SECONDS` 后没取走就不再回 LINE；
    默认 :data:`LASTING_SECONDS`（见文件头）。记不下回 False。"""
    messages = [message for message in (messages or ()) if message]
    if not line_user_id:
        return False
    if not messages:
        return True
    try:
        client = _store()
        full = client.make_key(_BOX + line_user_id)
        now = time.time()
        client.execute_command("RPUSH", full, json.dumps({"messages": messages, "by": _acting(), "at": now,
                                                          "until": now + (LASTING_SECONDS if lasting else KEEP_SECONDS)},
                                                         ensure_ascii=False, default=str))
        _settle(client, full)
        return True
    except Exception:  # noqa: BLE001
        logger.warning("[line outbox] could not hold", exc_info=True)
        return False


def _pop(line_user_id):
    """取出最早的一条（已过期的、绑定已换的作废，接着取下一条）。没有回 None。"""
    client = _store()
    full = client.make_key(_BOX + line_user_id)
    account = None
    now = time.time()
    while True:
        raw = client.execute_command("LPOP", full)
        if raw is None:
            return None
        entry = _entry(raw)
        if not _live(entry, now):
            continue  # 会过期的到点了：网页列表里有同一结果
        if account is None:
            account = _account(line_user_id)  # loop-query: 只在取到第一条时查一次本人绑定
        if entry.get("by") and entry["by"] != account:
            continue  # 换绑 / 解绑之后：原账号的结果不给这个 LINE 号的新主人
        return entry


def _push_back(line_user_id, entry) -> None:
    client = _store()
    full = client.make_key(_BOX + line_user_id)
    client.execute_command("LPUSH", full, json.dumps(entry, ensure_ascii=False, default=str))
    _settle(client, full)


def count(line_user_id) -> int:
    """还没取走、没过期的条数（翻页「还有 N 张」用）。"""
    try:
        client = _store()
        rows = client.execute_command("LRANGE", client.make_key(_BOX + line_user_id), 0, -1) or ()
    except Exception:  # noqa: BLE001
        return 0
    now = time.time()
    return sum(1 for raw in rows if _live(_entry(raw), now))


def _ends_with_buttons(messages) -> bool:
    last = messages[-1] if messages else None
    return isinstance(last, dict) and bool(last.get("quickReply"))


def _asked(messages) -> list:
    """收尾那一条上的 postback 按钮（按钮数据带着题号：两条的按钮一样，就是同一道题）；不是以按钮收尾的回空。"""
    last = messages[-1] if messages else None
    items = ((last if isinstance(last, dict) else {}).get("quickReply") or {}).get("items") or ()
    return [action["data"] for action in ((item or {}).get("action") or {} for item in items)
            if action.get("type") == "postback" and action.get("data")]


def _same_queued(messages, reply) -> bool:
    """存着的只是一句「排队中」（`line_ui.question.queued`），而这次回话末尾就是它挂着按钮的那道题：不用再出。只认这一句——别的消息带着
    一样的按钮（如通用的菜单按钮）也不能当已告诉。"""
    from pearnly_core.line_ui import question

    return len(messages) == 1 and messages[0].get("text") == question.queued_text() and bool(_asked(messages)) \
        and _asked(messages) == _asked(reply)


def _drop_answered(line_user_id, reply=(), since=None) -> None:
    """去掉箱子里已经不在问的题（按钮点了只回「该选项已失效」，还让人以为有票没办完，D-133）：只去掉挂着那道题按钮的那一条，同一次存的别的
    消息原位留下。此刻在问的是哪道：这次回话 ``reply`` 里已带着的那道，没有就问产品（`line_ui.question.open_message`）。
    ``since``（这次事件开始的时刻）之后才放进来的不判：后台刚存的题，这边的事务可能还读不到它的会话。查不出来就都留着。"""
    from pearnly_core.line_ui import question

    try:
        client = _store()
        full = client.make_key(_BOX + line_user_id)
        held = []
        for raw in client.execute_command("LRANGE", full, 0, -1) or ():
            entry = _entry(raw) or {}
            steps = [question.step(message) for message in entry.get("messages") or ()]
            if any(steps) and (since is None or float(entry.get("at") or 0) < since):
                held.append((raw, entry, steps))
        if not held:
            return
        current = next((step for step in map(question.step, reversed(list(reply))) if step), None)
        if current is None:
            user = _account(line_user_id)
            if not user:
                return  # 换绑 / 解绑：:func:`_pop` 按账号作废
            current = question.step(question.open_message(line_user_id, user))
        for raw, entry, steps in held:
            kept = [message for message, step in zip(entry["messages"], steps) if not step or step == current]
            if len(kept) == len(steps):
                continue
            if kept:  # 按值原位替换：后台同时放进新的、取走别的都不影响
                client.execute_command("LINSERT", full, "BEFORE", raw,
                                       json.dumps({**entry, "messages": kept}, ensure_ascii=False, default=str))
            client.execute_command("LREM", full, 1, raw)
    except Exception:  # noqa: BLE001 —— 判不了就当都还在问，箱子里的留着
        logger.warning("[line outbox] could not drop answered questions", exc_info=True)


def withdraw(line_user_id, question) -> list:
    """箱子里还存着的这一道题（按钮与 ``question`` 一样的那条，本人还没看见）：取出来、回那条的全部消息；没有回空列表。
    调用方接着把它发出去或再放回来，所以同一道题在箱子里最多一份。"""
    wanted = _asked([question])
    if not line_user_id or not wanted:
        return []
    try:
        client = _store()
        full = client.make_key(_BOX + line_user_id)
        now, acting = time.time(), _acting()
        for raw in client.execute_command("LRANGE", full, 0, -1) or ():
            entry = _entry(raw)
            if not _live(entry, now) or (entry.get("by") and entry["by"] != acting) or _asked(entry.get("messages")) != wanted:
                continue
            if client.execute_command("LREM", full, 1, raw):  # 取不到：本人恰好点了【查看结果】，已经看见了
                return list(entry["messages"])
    except Exception:  # noqa: BLE001 —— 看不了箱子就当没有：照常回这次的话，箱子里的留着
        logger.warning("[line outbox] could not withdraw", exc_info=True)
    return []


def take(line_user_id, room, skip=(), *, entries=None, since=None) -> list:
    """本人这次反应要回话时，补在回话前面的：按先后取放得下 ``room`` 条的几整条；以按钮收尾的一条停住（留给【查看结果】）。
    ``skip``：这次回话本身；箱子里一模一样的那条（如点【查看结果】时产品回的同一句结论）当已告诉，取走不补。
    ``entries``：给一个列表就把取出的原条（带期限、操作账号）按先后放进去——回复没发出去时 :func:`restore` 原样放回。
    ``since``：这次事件开始的时刻（:func:`_drop_answered`）。"""
    out = []
    if not line_user_id or room <= 0:
        return out
    _drop_answered(line_user_id, skip, since)
    try:
        while True:
            entry = _pop(line_user_id)  # loop-query: 取到放不下为止（一次回复最多 5 条）；绑定只在第一条时查一次
            if entry is None:
                return out
            messages = list(entry.get("messages") or ())
            if skip and (all(message in skip for message in messages) or _same_queued(messages, skip)):
                continue
            if len(out) + len(messages) > room or _ends_with_buttons(messages):
                _push_back(line_user_id, entry)
                return out
            out += messages
            if entries is not None:
                entries.append(entry)
    except Exception:  # noqa: BLE001 —— 取不出就这次不补，箱子里的留着
        logger.warning("[line outbox] could not take", exc_info=True)
        return out


def restore(line_user_id, entries) -> bool:
    """:func:`take` 取出补在回话前面、回复却没发出去的那几条：原样（期限、操作账号不变）按原先后放回最前面。"""
    try:
        for entry in reversed(list(entries or ())):
            _push_back(line_user_id, entry)
        return True
    except Exception:  # noqa: BLE001
        logger.warning("[line outbox] could not restore", exc_info=True)
        return False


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


def _open_question(line_user_id):
    """此刻在等答的题（没有回 None）；查不出来当没有，不挡这一页。"""
    from pearnly_core.line_ui import question

    try:
        user = _account(line_user_id)
        return question.open_message(line_user_id, user) if user else None
    except Exception:  # noqa: BLE001
        logger.warning("[line outbox] could not read the open question", exc_info=True)
        return None


def view(line_user_id) -> list:
    """点了【查看结果】（或它翻页的【继续】）：按先后翻页放出待取箱，末尾接上此刻在问的题；空了还有在做的回「录入中」+【查看结果】，
    有题在问的回那道题，都没有回「没有可显示的内容」。"""
    from pearnly_core.line_ui import more, question

    _drop_answered(line_user_id)
    shown, last = [], {}

    def start_next():
        entry = _pop(line_user_id)
        last.clear()
        last.update(entry or {})
        shown[:] = list((entry or {}).get("messages") or ())
        return list(shown)

    try:
        page, carry = more.fill([], start_next, lambda: _ends_with_buttons(shown),
                                lambda: count(line_user_id), lambda n: f"a={ACTION}&n={n}")
        if carry:
            _push_back(line_user_id, {**last, "messages": carry})  # 放不下的那条余下部分：期限、操作账号照原条
    except Exception:  # noqa: BLE001
        logger.warning("[line outbox] could not view", exc_info=True)
        page = []
    if not page and expecting(line_user_id):
        return waiting_messages()
    if len(page) < more.LIMIT and not (page and question.asks(page[-1])):
        asked = _open_question(line_user_id)
        page = [*page, asked] if asked else page
    return page or [{"type": "text", "text": _("Nothing to show")}]


__all__ = ["ACTION", "EXPECT_SECONDS", "KEEP_SECONDS", "LASTING_SECONDS", "button", "count", "done", "expect", "expecting", "expire_existing", "hold",
           "is_view", "restore", "take", "view", "waiting_messages", "withdraw"]
