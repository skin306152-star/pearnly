"""代录事件源（多产品共用，统一对话框架，评估 2026-11-04 第 14 节，主会话 11-04 审定）：代录任务就是一段标准对话会话，
任务记录由这里投影成统一对话事件（Managed Agents 格式 + ``pearnly.progress`` / ``pearnly.tool_run``），``sessions.events``
按时间并进同一段会话，实时推送走对话同一个通道（``contracts.REALTIME_EVENT``，只推会话主人）。

- 不另存事件表：每次读都由任务记录现投影（任务状态、单据子表、上传子表、产品此刻的识别状态），编号由记录推出、固定不变
  （``pop_<任务号>_…``），同一份记录两次投影逐条相同，跨设备、刷新回放一致，页面按编号去重。事件清单见评估 14.10。
- 只读、只转调：不新增写账、推送、扣费、判单的路径。唯一写的是单据子表的两个时间（``stamp``：交进队列 ``queued_at``、
  有结论 ``done_at``，任务保存前按与库里的差别记），事件按它排序。
- 推送三个时刻：任务保存后（``tasks._announce`` → ``publish``，推这次新出现的事件）；产品回执写回后（两个产品登记的只读入口
  ``receipt``：这张单属于哪个还在跑的任务，就提交后排一次以任务主人身份的 ``settle``，它保存时照常推）；上传的识别状态变了
  （共用识别队列已推 ``pearnly_ocr_work``，页面收到即补拉，这里不另推）。推不出去不影响业务，页面下一次补拉照样拿到。
- 报告（``report``）：任务的每张单一行，列同原来页面上的导出报告；服务端按任务记录现生成，只给任务主人。
"""
from __future__ import annotations

import csv
import io
import json
import re
from datetime import datetime, timedelta

import frappe
from frappe import _

from pearnly_core.assistant import contracts as chat
from pearnly_core.express_operator import choice_points, contracts, products, shapes, tasks
from pearnly_core.transaction import queue

PREFIX = "pop_"
SESSION_PREFIX = "op_"  # 补丁补建、新建的代录会话编号：op_<任务号>（远端会话第一次发话时才开）
OPEN = ("pending", "queued")
CONCLUDED = ("saved", "not_done", "cancelled", "skipped")
GROUPS = ("purchase", "sales", "expense", "payment", "skip")
RECEIPT_STATES = ("queued", "running", "attention")  # 回执可能还改得动的任务
RECEIPT_JOB = "pearnly_core.express_operator.feed.refresh"
HANDED_KEPT = 3
PUSH_WINDOW = timedelta(minutes=2)  # 取不到保存前的样子时，推这么久以内的事件（页面按编号去重）
REPORT_URL = "/api/method/pearnly_core.express_operator.feed.report?name="

UPLOAD = "operator_upload"
SOURCES = "operator_sources"
START = "operator_start"
DOCUMENT = "operator_document"
CHOOSE = "operator_choose"
RESUME = "operator_resume"
TOOL_NAMES = (UPLOAD, SOURCES, START, DOCUMENT, CHOOSE, RESUME)


def session_of(task_name) -> str:
    return SESSION_PREFIX + str(task_name)


def is_local(value) -> bool:
    """事件编号是不是代录事件源出的（页面不拿它当补拉锚点，``confirm`` 不转给引擎）。"""
    return str(value or "").startswith(PREFIX)


# ── 时间 ────────────────────────────────────────────────────────────────────
def _moment(value):
    if not value:
        return None
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value).strip())


def _iso(moment, tz: str, bump: int = 0) -> str:
    """站点时区的裸时间（+ bump 微秒）→ RFC3339 UTC，固定带六位小数（字符串先后即时间先后）。同一步的调用、进度、结果靠 bump
    排先后。"""
    utc = chat.instant(chat.utc_iso(moment + timedelta(microseconds=bump), tz))
    return utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


EPOCH = datetime(1970, 1, 1)


def _ms(moment) -> int:
    """编号里的时刻：站点时区的裸时间按毫秒数写（不经本机时区，各台服务器算出同一个数）。"""
    return int((moment.replace(tzinfo=None) - EPOCH).total_seconds() * 1000) if moment else 0


def _get(row, key):
    return row.get(key) if hasattr(row, "get") else getattr(row, key, None)


# ── 原因 ────────────────────────────────────────────────────────────────────
def reason_code(raw) -> str:
    """单据上记的原因 → 代码：CC 回执的 ``[OPERATOR_X] 原文`` 拆成 ``x``，其余（产品的码、结果不明）原样。"""
    text = str(raw or "").strip()
    found = tasks._ACK_REASON.match(text)
    return found.group(1).lower() if found else text[:80]


# 1.12.15 以前的 CC 说明以转人工截图的本机路径开头（``C:\…\need-human.png · ``）：本机路径不给页面
_LOCAL_PATH = re.compile(r"^(?:[A-Za-z]:\\|\\\\)[^·]*?\.png\s*·\s*")
DETAIL_MAX = 2000


def reason_detail(raw) -> str:
    """CC 回执 ``[OPERATOR_X] 说明`` 里能给用户看的那部分：账本自己的话（弹窗原文）与查不到的那个码。模型写的话、固定流程的诊断
    （步骤名、英文说明、本机路径）都不上卡——原因由产品按原因码说（``reason`` / ``reason_text``），停在哪一步由 :func:`stop_at`
    给结构、页面用自己的词（12-20 真机：模型原话与事实不符，且不随用户语言）。不是代录回执的没有说明。"""
    text = str(raw or "").strip()
    found = tasks._ACK_REASON.match(text)
    if not found:
        return ""
    return _user_part(found.group(1).lower(), _LOCAL_PATH.sub("", text[found.end():].strip(), count=1).strip())[:DETAIL_MAX]


# 这几种的说明不是账本的话：候选 / 框的原文已在题里（menu_choice、dialog_choice），其余是「哪一步 · 先前的原因」
_NO_DETAIL = frozenset({"menu_choice", "dialog_choice", "interrupted", "left_open", "partial_saved", "payment_left", "readback_mismatch"})
_MISSING = frozenset({"party_missing", "item_missing", "warehouse_missing", "department_missing", "negative_stock",
                      "unit_missing", "item_tax_mismatch", "qty_decimals"})
_AI = re.compile(r"^ai(?::|\s+(?:not connected|gave no answer|unavailable\b))")
_BOX = re.compile(r"unknown dialog:\s*(.+)$", re.DOTALL)  # 认不出的框：后面是框上的原文
_PART = re.compile(r"^(?:express shows|[a-z_]+:)\s+")   # 说明里几段用「 | 」隔开，段首是 CC 自己的记号
_NOTE = re.compile(r"^(?:wanted|press:|book holders:)\s|\{")   # 这几段是给排查看的，里面的路径、公司名可能也是泰文
_BUTTON_WORDS = re.compile("&?(?:" + "|".join(map(re.escape, choice_points.BUTTON_WORDS)) + r")(?=\s|$)")
_THAI = re.compile(r"[\u0e00-\u0e7f]")
_STEP = re.compile(r"(?:^|\s·\s)(form_menu|form_open|new|header|line|before_save|save|after_save)(\d*)(?:\.[^:]*)?:")
_STEPS = {"form_menu": "menu", "form_open": "menu", "new": "header", "header": "header", "line": "line", "before_save": "save",
          "save": "save", "after_save": "save"}


def _user_part(reason: str, text: str) -> str:
    if reason in _NO_DETAIL:
        return ""
    box = _BOX.search(text)
    if box:
        text = box.group(1)
    elif _AI.match(text):
        return ""
    elif " | " in text and reason not in _MISSING:   # 只留 Express 上写着的那几段；选的哪一行、要的哪本、占用查询这些是给排查看的（D-288，旧版 CC 也这样报）
        text = " | ".join(_PART.sub("", part) for part in text.split(" | ") if _THAI.search(part) and not _NOTE.search(part))
    text = " ".join(_BUTTON_WORDS.sub(" ", text).split())
    # 账本的话是泰文；查不到的码、缺的库存照给；其余没有泰文的是开发诊断
    return text if _THAI.search(text) or reason in _MISSING else ""


def stop_at(raw) -> dict:
    """停在录单的哪一步（CC 桌面版说明里「 · <步骤>: 」那一段）：``{"step": menu / header / line / save, "line"?: 第几行}``；没有回空。"""
    text = str(raw or "").strip()
    found = tasks._ACK_REASON.match(text)
    step = _STEP.search(text[found.end():].strip()) if found else None
    if not step:
        return {}
    out = {"step": _STEPS[step.group(1)]}
    if out["step"] == "line" and step.group(2):
        out["line"] = int(step.group(2))
    return out


# 原因后面再带一句要人去做什么（12-26：Express 存到一半没了，账上是半截单；只说「未存完」会计不知道要去 Express 里核对或作废）
NEXT_STEP = frozenset({"partial_saved"})
_BANK_LEDGER = re.compile(r"^\[OPERATOR_PARTIAL_SAVED\]\s*bank ledger\b")


def next_step(raw) -> str:
    """要人去做的那一句的代码（``operator.report.next.<代码>``、页面 ``op.reasonNext``）；没有回空。付款方式挂着银行户头的半截单（CC
    说明以 ``bank ledger`` 开头）另有一句，带上核对银行流水：流水已写、方式行没写时断掉，Express 作废那张不会带走流水。"""
    code = reason_code(raw)
    return "" if code not in NEXT_STEP else f"{code}_bank" if _BANK_LEDGER.match(str(raw or "").strip()) else code


def wrote_elsewhere(row, translate=None) -> str:
    """结果不明、却录进了另一本账套的那张：录进了哪本、几号（`tasks._refresh` 记的）。人要去那一本作废它（D-252）；别的回空。"""
    noted, say = str(_get(row, "blocked_by") or ""), translate or _
    mark = next((mark for mark in (contracts.WROTE_ONLY_IN, contracts.WROTE_IN) if noted.startswith(mark)), "")
    docnum, _sep, book = noted.removeprefix(mark).partition(" · ") if mark else ("", "", "")
    if not book or _get(row, "state") != "not_done" or not result_unknown(row):
        return ""
    # 所选的那本里没有它也写明：只看「已录入」会去点【已入账】，这张就在没有它的那本里记成功
    absent = [say("operator.not_in_the_selected_book")] if mark == contracts.WROTE_ONLY_IN else []
    return " · ".join([say("operator.wrote_elsewhere").format(docnum, book), *absent])


def left_behind(row) -> str:
    """没录成的这张在账本里留下的那张未存完的单的单号（产品 ``status`` 按回执 ``meta.operator.partial`` 给）；没留下回空。
    不写是哪张，人不知道去账本里处理哪一张（12-23 真机 D-19）。"""
    return str(_get(row, "docnum") or "") if _get(row, "state") == "not_done" else ""


def _said(item) -> dict:
    """停下的这张给人看的说明与留下的单号：单号自成一项 ``docnum``；说明只是同一个单号时不重复。"""
    number, detail = left_behind(item["row"]), reason_detail(item["raw"])
    step = next_step(item["raw"])
    return {"detail": "" if number and detail == number else detail, **({"docnum": number} if number else {}), **({"next": step} if step else {})}


def _resumable(raw) -> bool:
    return tasks._batch_stopped(raw)


# ── 投影 ────────────────────────────────────────────────────────────────────
def _payload(value) -> list:
    return [{"type": "text", "text": json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)}]


class _Out:
    def __init__(self, tz):
        self.tz, self.items, self.closed = tz, [], set()

    def add(self, event, moment, bump=0):
        event["processed_at"] = _iso(moment, self.tz, bump)
        self.items.append(event)
        return event

    def tool(self, eid, name, args, moment, custom=False, bump=0):
        kind = "agent.custom_tool_use" if custom else "agent.tool_use"
        return self.add({"type": kind, "id": eid, "name": name, "input": args}, moment, bump)

    def result(self, eid, use_id, value, moment, is_error=False, bump=0):
        return self.add({"type": "agent.tool_result", "id": eid, "tool_use_id": use_id, "content": _payload(value),
                         "is_error": bool(is_error)}, moment, bump)

    def answer(self, use_id, value, moment, bump=0):
        """卡片答完：自定义工具的结果用 user.custom_tool_result（页面把自定义工具的 agent.tool_result 当成停止时的中断）。
        同一张卡只收一次（同一轮几张单交回时各自指向同一张补问卡）。"""
        if use_id in self.closed:
            return
        self.closed.add(use_id)
        self.add({"type": "user.custom_tool_result", "id": use_id + "_r", "custom_tool_use_id": use_id,
                  "content": _payload(value), "is_error": False}, moment, bump)
        self.run(use_id, "done", moment, bump)

    def run(self, use_id, status, moment, bump=0):
        event = chat.tool_run_event(use_id, status, None)
        return self.add(event, moment, bump)

    def progress(self, eid, use_id, done, total, label, moment, detail="", bump=0):
        return self.add(chat.progress_event(eid, None, use_id, done, total, label, detail), moment, bump)


def _docs(task) -> list:
    """单据子表各行，附上投影要用的时间（R5：旧任务没有时间的按开始时刻加序号排）。"""
    base = _moment(_get(task, "started_at")) or _moment(_get(task, "creation"))
    finished = _moment(_get(task, "finished_at"))
    out = []
    for index, row in enumerate(_get(task, "documents") or [], start=1):
        queued = _moment(_get(row, "queued_at")) or base + timedelta(microseconds=index * 10)
        done = _moment(_get(row, "done_at"))
        if not done and _get(row, "state") in CONCLUDED:
            done = max(finished or queued, queued) + timedelta(microseconds=5)
        out.append({"row": row, "n": index, "key": str(_get(row, "name") or index), "queued": queued, "done": done,
                    "state": str(_get(row, "state") or "pending"), "raw": str(_get(row, "reason") or "")})
    return out


def _uploads(task) -> list:
    """进了对话的上传（没有上传时刻的是对话输入框里的一份，带着它的消息还没发出：``uploads.hold``，不出卡片）。"""
    return [{"row": row, "key": str(_get(row, "name") or index), "at": _moment(_get(row, "uploaded_at"))}
            for index, row in enumerate(_get(task, "uploads") or [], start=1) if _moment(_get(row, "uploaded_at"))]


def _doc_view(item) -> dict:
    row = item["row"]
    return {"doc_id": str(_get(row, "doc_id") or ""), "ref": str(_get(row, "ref") or ""), "party": str(_get(row, "party") or "")}


def last_time(task):
    """任务记录里最晚的时刻（会话状态、整段进度的时间）。"""
    times = [_moment(_get(task, key)) for key in ("creation", "started_at", "finished_at")]
    for item in _docs(task):
        times += [item["queued"], item["done"]]
    times += [item["at"] for item in _uploads(task)]
    return max(t for t in times if t)


def _round_id(p: str, done) -> str:
    """写入中补问卡的编号：按这一轮最后停下那张的时刻（同一轮后到的单并进来就换一个编号，前一个收成「已并入」）。"""
    return f"{p}round_{_ms(done)}"


def _both_id(card: str, done) -> str:
    """补问卡上还带着已停止的单（:func:`_stopped`）时的编号：停下的那批变了就换一个。"""
    return f"{card}_s{_ms(done)}"


def _handed_since(requeued, moment) -> list:
    """``moment`` 之后又交回过的单（人点过【重试】【继续】或答过题）。"""
    return [item for item in requeued if item["queued"] > moment]


def _stopped(base: dict, stopped: list) -> dict:
    """因整批停 / 停止没录成的单（【继续】管的那几张）：单独一张继续卡、或补问卡的后一段（12-23：同一时刻最多一张待答卡），内容同一份。"""
    stopper = next((item for item in sorted(stopped, key=lambda i: i["done"])
                    if reason_code(item["raw"]) in contracts.BATCH_STOPPERS), stopped[0])
    views = [_doc_view(item) for item in stopped]
    return {**base, **_doc_view(stopper), "reason": reason_code(stopper["raw"]), **_said(stopper),
            "doc_ids": [view["doc_id"] for view in views]}


def _round(out, p: str, base: dict, asked: list, anchor, handed_back=(), stopped=(), resume="") -> list:
    """这一轮停下等人的单（按停下先后）并成一张 ``operator_choose``：输入带 ``docs``（每张单号 · 对方 · 原因），页面一次预检、
    同一题（同对象、同一个 Express 框）只问一次、结果不明的每张一页、其余随提交一起交回。页面按编号去重、先到的为准，
    所以同一轮后到的单并进来时换新编号，这一轮之前出过的编号各补一条「已并入」把旧卡收掉（页面不画）。
    排在开始那一行之后（``anchor``），不排到它上面。``handed_back``：任务的全部单（看谁在这一轮之后交回过）。这一轮里已有单交回、剩下的还在等（结果不明的还没核对）：编号带上交回的时刻，
    不与交回前出过、已收掉的编号重名。回这一轮用过的编号（最后一个是这张卡）。"""
    asked = sorted(asked, key=lambda item: item["done"])
    # 停下之后又交回过的（点了【继续】，或先答了一部分）同样换编号：并着已停止的单出过的那张已收掉。那几张录完了也算交回过，编号不变
    # 回去——变回去就是一个已收掉的编号，页面当成答过，【重试】不出、状态行一直走（D-36）
    later = [item["queued"] for item in handed_back if item["queued"] > asked[0]["done"]]
    tail = f"_{_ms(max(later))}" if later else ""
    ids = list(dict.fromkeys(_round_id(p, item["done"]) + tail for item in asked))
    card, last = ids[-1], max([asked[-1]["done"], *later])  # 换了编号的排在它顶替的那张后面（页面按先后让位，`laterRound`）
    more = {}
    if stopped:
        # 同一时刻还有已停止的单：并进这一张、放在后一段，【继续】只管那几张（主会话 12-23）；单独出过的两张收掉
        when = max(item["done"] for item in stopped)
        more = {"stopped": {**_stopped(base, stopped), "docs": [_doc_view(item) for item in stopped]}}
        ids += [resume, _both_id(card, when)]
        card, last = ids[-1], max(last, when)
    elif later and _round_id(p, asked[-1]["done"]) not in ids:
        ids.insert(0, _round_id(p, asked[-1]["done"]))
    for earlier in ids[:-1]:
        out.answer(earlier, {"merged": True}, max(last, anchor), bump=1)
    first = asked[0]["view"]
    out.tool(card, CHOOSE, {**base, **first, "docs": [item["view"] for item in asked], **more}, max(last, anchor), custom=True, bump=2)
    out.run(card, "awaiting_approval", max(last, anchor), bump=2)
    return ids


def _pressed(items) -> dict:
    """上一张卡收成一行时写人点的是哪个按钮：在新卡上点「写入」交回的带 ``by``（`tasks.WRITE`），页面写「写入」；不带的写这张卡自己的「继续」
    （用户 12-24）。"""
    return {"by": tasks.WRITE} if any(str(_get(item["row"], "handed_by") or "") == tasks.WRITE for item in items) else {}


def _ask_reason(raw) -> str:
    """待答卡上这张的原因。结果不明而原来那台电脑能核的（给【重试】）只写「结果不明」：不叫人先去 Express 核对，电脑自己会核（用户 12-24）。"""
    if not raw:
        return ""
    if raw in tasks.UNKNOWN_REASONS and raw != tasks.RESULT_UNKNOWN:
        return _("operator.report.reason.result_unknown")
    return products.reason_text(raw)


def _moved_on(when, requeued, left):
    """已停止的那批停下（``when``）之后，别的单又交回、或核对出结论的最晚时刻；没有回 ``None``。"""
    return max([*(item["queued"] for item in _handed_since(requeued, when)), *(item["done"] for item in left if item["done"] > when)],
               default=None)


def _resume_id(p: str, when, moved) -> str:
    """继续卡的编号：按最后停下那张的时刻；停下之后别的单又有变化（:func:`_moved_on`；并着的那张可能已收掉）就带上那个时刻，换一张。"""
    return f"{p}resume_{_ms(when)}" + (f"_{_ms(moved)}" if moved else "")


def project(task, upload_states=None, tz: str = "UTC", floor=None) -> list[dict]:
    """一个任务记录 → 统一对话事件（旧 → 新）。``upload_states``：``{上传行名: shapes.upload_view(...)}``，产品此刻的识别状态；
    不给（实时推送）就只出上传这一步本身。``floor``：资料与开始前卡片不早于这一刻（站点时区；整段重放时取引擎记下的第一句）。
    纯函数：同一份记录、同一份识别状态两次投影逐条相同。"""
    name = str(_get(task, "name"))
    p = f"{PREFIX}{name}_"
    out = _Out(tz)
    status = str(_get(task, "status") or "preparing")
    created = _moment(_get(task, "creation"))
    started = _moment(_get(task, "started_at")) or created
    company = str(_get(task, "company") or "")
    base = {"task": name, "company": company}
    head = {**base, "company_title": str(_get(task, "company_title") or ""), "period": str(_get(task, "period") or "")}
    docs = _docs(task)
    uploads = _uploads(task)
    # 资料与开始前卡片排在用户这次的话与文件之后（11-08 生产：锚在建任务那一刻，卡片永远排在用户第一句前面；11-09 发布前：单多时
    # 卡片很高，把用户的话和回复挤出视口）：取建任务、第一句发出（``message_at``，发出成功后记）与最后一份上传（同样发出后记）里
    # 晚的那个。不往后挪成未来的时刻：页面按服务端时间取舍会话状态，先收到未来的「等你点开始」，后到的「本轮结束」就被当成旧的
    # 丢掉、状态行停在「正在执行」。整段重放时 ``floor``（引擎记下的第一句时刻）再垫一次，引擎的时刻比本站记的晚几百毫秒。
    # 建了任务、第一句还没发出：先不出这两张卡（发出时记上时刻、推送出来）
    said = _moment(_get(task, "message_at"))
    moments = [created, said, *[item["at"] for item in uploads if item["at"]], floor]
    anchor = max(moment for moment in moments if moment) + timedelta(microseconds=10)
    cards = bool(said or uploads) or status != "preparing"

    # E4 资料清单
    if cards:
        out.tool(p + "sources", SOURCES, head, anchor)
    if status != "preparing":
        groups = {}
        for item in docs:
            group = str(_get(item["row"], "doc_group") or "")
            groups[group] = groups.get(group, 0) + 1
        out.result(p + "sources_r", p + "sources", {"total": len(docs), "groups": groups}, started)

    # E5 / E6 开始前确认（只展示；开始走写入计划 `assistant.write_plan`）
    start = p + "start"
    if cards:
        out.tool(start, START, head, anchor, custom=True, bump=1)
    if status != "preparing":
        # 交单结论只写张数，不把没收的单回填进这张卡（11-08 生产：卡从「开始」原地变成 24 行，同一批单在这里、各自的卡、结尾各出一遍）：
        # 没录成的只在它自己那一步（与要人处理的卡）出现一次
        held = sum(1 for item in docs if item["state"] == "not_done" and _get(item["row"], "queued_at")
                   and _moment(_get(item["row"], "queued_at")) == _moment(_get(item["row"], "done_at")))
        out.answer(start, {"sent": len(docs) - held, "held": held, "not_sent": [],
                           "computer": str(_get(task, "computer") or ""), "start_at": str(_get(task, "start_at") or "")},
                   max(started, anchor), bump=2)

    # E3 上传
    for item in uploads:
        row, use = item["row"], f"{p}u{item['key']}"
        out.tool(use, UPLOAD, {**base, **{k: _get(row, k) or ("" if k != "size" else 0)
                                          for k in ("request_key", "filename", "size", "batch", "source")}}, item["at"])
        found = (upload_states or {}).get(item["key"])
        if not found or not found.get("state"):
            continue
        state = found["state"]
        if state in ("queued", "reading"):
            if found.get("to_check") and (found.get("pages_done") or 0) >= (found.get("page_count") or 0):
                # 各页都读完、在逐页重读：报重读到第几页
                out.progress(f"{use}_pchecking_{found.get('checked') or 0}", use, found.get("checked"), found["to_check"],
                             "checking_pages", item["at"], bump=1)
                continue
            label = "queued" if state == "queued" else "reading_pages"
            out.progress(f"{use}_p{state}_{found.get('pages_done') or 0}", use, found.get("pages_done"),
                         found.get("page_count"), label, item["at"], bump=1)
        elif state == "done":
            out.result(f"{use}_rdone", use, {"state": "done", "page_count": found.get("page_count") or 0,
                                             "documents": found.get("documents") or []}, item["at"], bump=2)
        else:
            # 原因码的给人看的那句（没识别成的统一说法，`execution.reasons`）；读不到记录的（unavailable）页面自己有词
            message = found.get("message") or ""
            if not message and found.get("code") not in (None, "", shapes.UNAVAILABLE):
                from pearnly_core.execution import reasons

                message = reasons.text(found["code"])
            out.result(f"{use}_rfailed", use, {"state": "failed", "code": found.get("code") or "",
                                               **({"message": message} if message else {})}, item["at"],
                       is_error=True, bump=2)

    # E8 / E9 每张单；E11 要人处理的单；中途交回的卡片收口
    awaiting, requeued, stopped, asked, left = [], [], [], [], []
    # 任务排着、主人一台能写的电脑都没有（未连接 / 够不到账套 / 只有同事的在线）：排队的单写「等待电脑 · 为什么」（单据页同一句），
    # 不只写「排队」（11-16 H 组）；本人有电脑（含关着的）照旧
    owner, computer = str(_get(task, "owner") or ""), str(_get(task, "computer") or "")
    no_computer = (products.computer_words(company, owner)[:120]
                   if status == "queued" and not products.waiting_on(company, owner, computer) else "")
    for item in docs:
        row, use = item["row"], f"{p}d{item['key']}"
        view = _doc_view(item)
        out.tool(use, DOCUMENT, {**base, "n": item["n"], **view, "group": str(_get(row, "doc_group") or "")}, item["queued"])
        if item["state"] in OPEN:
            blocked = str(_get(row, "blocked_by") or "")
            # 等电脑（科目表还没读到 / 电脑不在线，`tasks.WAITING_FOR_CC`）：步骤行写明在等什么，交上以后换回「排队」
            waiting = item["raw"] == tasks.WAITING_FOR_CC
            # 前面一张停在半路、Express 留着等人（写明是哪张）/ 这本账套正被人开着：不只写「排队」（12-22 D-16）
            ledger = item["raw"] if item["raw"] in tasks.LEDGER_WAITS else ""
            if ledger:
                label = "held" if blocked and ledger == tasks.HELD_BEFORE else tasks.ACCOUNT_BUSY
            else:
                label = "blocked" if blocked else tasks.WAITING_FOR_CC if waiting else "queued"
            if not blocked and not ledger and no_computer:
                label = "waiting_computer"  # 页面「等待电脑 · 原因」（同整段状态行的写法）
            out.progress(f"{use}_q{_ms(item['queued'])}" + ("_w" if waiting else "") + ("_n" if label == "waiting_computer" else "")
                         + (f"_{ledger}" if ledger else ""),
                         use, 0, 0, label, item["queued"], detail=blocked or (no_computer if label == "waiting_computer" else ""),
                         bump=1)
            if item["done"] and item["done"] < item["queued"]:
                requeued.append(item)
                out.answer(f"{p}c{item['key']}_{_ms(item['done'])}", {"answered": True}, item["queued"], bump=2)  # 每张一张那版的旧编号
            continue
        if item["state"] != "not_done" and result_unknown(row):
            item["raw"] = ""  # 早先核对成已入账的行还留着旧原因：结果不明只说没定下来的单
        code = reason_code(item["raw"])
        unknown = item["raw"] == tasks.RESULT_UNKNOWN
        detail = reason_detail(item["raw"])
        told = _product_said(item["raw"]) if item["state"] == "not_done" else ""   # 页面不认识产品那一套的码，只会写「需要处理」（D-253）
        value = {"state": item["state"], "docnum": str(_get(row, "docnum") or ""),
                 "voided_docnum": str(_get(row, "voided_docnum") or ""), "reason": code, "detail": detail, **({"message": told} if told else {}),
                 **({"next": next_step(item["raw"])} if item["state"] == "not_done" and next_step(item["raw"]) else {}),
                 "level": contracts.level(code) if code else "",
                 # 这一行只管显示：两个结果不明的码都不标「失败」。待答卡按 ``unknown``：只有问人的那个码出题，另一个能【重试】
                 "result_unknown": item["state"] == "not_done" and result_unknown(row), **view,
                 **({"elsewhere": wrote_elsewhere(row)} if wrote_elsewhere(row) else {})}
        out.result(f"{use}_r{item['state']}_{_ms(item['done'])}", use, value, item["done"],
                   is_error=item["state"] == "not_done" and not result_unknown(row), bump=0)  # 结果不明不算失败：步骤标题按它数「n 个失败」（D-34）
        if item["state"] != "not_done":
            if item["done"]:
                left.append(item)  # 结果不明核对成已入账等：它在过的补问卡要收口
            continue
        if _resumable(item["raw"]):
            stopped.append(item)
            continue
        stop = stop_at(item["raw"])
        asked.append(dict(item, view={**view, "reason": code, **_said(item), **({"stop": stop} if stop else {}), "level": contracts.level(code),
                                      "reason_text": " · ".join(part for part in (_ask_reason(item["raw"]), wrote_elsewhere(row)) if part),
                                      "result_unknown": unknown}))

    # E11 写入中要人处理的单：同一轮并成一张卡（用户 12-16：问题一起冒出来、同一个框问几遍；12-17 定「同一轮并卡、答完自动接着录」）
    # 能「继续」的：任务停下了；或停下之后人只交回了别的几张、它们还在录（剩下的照样能继续，`tasks.resume` 同一判据）
    if stopped and not (status in ("attention", "stopped") or (
            status in ("queued", "running") and _handed_since(requeued, max(item["done"] for item in stopped)))):
        stopped = []
    halted = max((item["done"] for item in stopped), default=None)
    moved = _moved_on(halted, requeued, left) if stopped else None
    resume = _resume_id(p, halted, moved) if stopped else ""
    live = _round(out, p, base, asked, anchor, docs, stopped, resume) if asked else []
    awaiting += live[-1:]
    # 交回了（或核对完）的单：它在过的那张补问卡收口。编号按它停下的时刻（:func:`_round_id`，含这一轮有单交回后带上的时刻）；
    # 此刻这一轮还在用的编号不收（同一次保存里几张单停下的时刻相同）
    tails, closed = [""] + sorted({f"_{_ms(item['queued'])}" for item in requeued}), set()
    # 并着已停止的单出过的那张：其中一段交回了，整张收掉（剩下的那一段换新编号再出）。一起交回的几张按最后停下的那张算
    handed = {item["queued"]: max(other["done"] for other in requeued if other["queued"] == item["queued"]) for item in requeued}
    # 只看最近几次交回（一张张重试几十次时不出成堆的收口）；更早的那几张当时已经收过，页面也按先后让位
    recent = sorted(handed)[-HANDED_KEPT:]
    handed, late = {at: handed[at] for at in recent}, ["", *(f"_{_ms(at)}" for at in recent)]
    rounds = {*handed.values(), *(max(item["done"] for item in group) for group in (asked,) if group)}
    halts = {*handed.values(), *(max(item["done"] for item in group) for group in (stopped,) if group)}
    for closing in sorted({_both_id(_round_id(p, done) + tail, halt) for done in rounds for tail in late for halt in halts}
                          if handed else ()):
        if closing not in live:
            out.answer(closing, {"answered": True, **_pressed(requeued)}, max(handed), bump=2)
    for item in [*requeued, *left]:
        for tail in tails:
            closing = _round_id(p, item["done"]) + tail
            if closing not in live and closing not in closed:
                closed.add(closing)
                out.answer(closing, {"answered": True, **_pressed([item])}, item["queued"] if item in requeued else item["done"], bump=2)

    # E12 整批停 → 继续（同时还有等人处理的单时在上面那张里）
    if requeued:
        # 一起交回的几张按最后停下的那张算（:func:`_resume_id`）；停下之后交回过别的单、换过编号的那张也收
        key = max(item["done"] for item in requeued)
        for closing in dict.fromkeys(f"{p}resume_{_ms(done)}{tail}" for done in [*sorted(handed.values()), key] for tail in late):
            if closing not in (*live, resume):
                out.answer(closing, {"resumed": True, **_pressed(requeued)}, max(handed), bump=3)
    if resume and not asked:
        shown = max(halted, moved or halted)
        out.tool(resume, RESUME, _stopped(base, stopped), shown, custom=True, bump=2)
        out.run(resume, "awaiting_approval", shown, bump=2)
        awaiting.append(resume)

    # E7 / E14 / E17 整个会话的状态
    last = max(last_time(task), anchor)  # 排在开始前卡片之后：它的时刻取过用户这次的话
    open_docs = [item for item in docs if item["state"] in OPEN]
    concluded = len(docs) - len(open_docs)
    if status == "preparing":
        # 开始由用户在对话里一句话下令（写入计划，用户 11-10）：开始前卡片只做预选、看清，不停着等人点；模型空闲
        if cards:
            _status(out, p, "wait", {"type": "end_turn"}, last)
    elif status in ("queued", "running"):
        # 在录时也报此刻还等着人点的卡（停下时是 ``event_ids``）：页面以名单为准，不靠收卡那几条的编号对得上（D-36）
        out.add({"type": "session.status_running", "id": f"{p}st_run_{_ms(last)}", "operator_cards": list(awaiting)}, last, 5)
        stopping = _moment(_get(task, "stopping_at")) if _get(task, "stopping_at") else None
        label = "stopping" if stopping else "waiting_computer" if status == "queued" else "entering"
        # 排着等电脑：带上在等的本人电脑名称（产品钩子，按任务主人；页面「等待电脑 · 名称」，A 线 11-12）
        waiting_on = products.waiting_on(company, owner, computer) if label == "waiting_computer" else ""
        if label == "waiting_computer" and not waiting_on:
            # 没有本人的电脑在等（一台都没有 / 够不到账套 / 只有同事的在线）：写明为什么，用单据页同一句（11-16 H 组：只写「等待电脑」）
            waiting_on = no_computer
        shown = max(last, stopping) if stopping else last  # 点了停止、手上这张还没录完：当场换成「正在停止」（12-23 D-27）
        if stopping:  # 因停止撤回、没录的不算录过：正录着第 1 张就写第 1 张
            concluded -= sum(1 for item in docs if item["state"] == "not_done" and _resumable(item["raw"]))
        out.progress(f"{p}pg_{label}_{concluded}_{_ms(shown)}", "", concluded, len(docs), label, shown,
                     detail=waiting_on, bump=8 if stopping else 6 if status == "queued" else 7)
    else:
        if not open_docs:
            counts = {state: sum(1 for item in docs if item["state"] == state) for state in CONCLUDED}
            # 收尾那句由服务端按任务记录定（主会话 11-19 方案 A）：模型那一轮早已结束，写成后不会再说话
            said = end_text(docs, status, _words(task))
            out.add({"type": "agent.message", "id": f"{p}end_{status}_{_ms(last)}", "content": [{"type": "text", "text": said}],
                     "operator": {"kind": status if status in ("finished", "stopped", "attention") else "finished",
                                  "task": name, "counts": counts,
                                  "report": {"filename": report_name(task), "url": REPORT_URL + name}}}, last, 4)
        if awaiting:
            _status(out, p, "act", {"type": "requires_action", "event_ids": awaiting}, last)
        else:
            _status(out, p, "end", {"type": "end_turn"}, last)
    return sorted(out.items, key=lambda event: event["processed_at"])


def _language(task) -> str:
    """这段代录对话里服务端写的字用什么语言：跟那段对话页面的语言，没记着的用任务主人的账号语言（`notices.language`，同对话里的
    通知行，12-22）。实时推送在后台出、整段重放在页面请求里出，两处都取这一个。取不到回空，按当前请求的语言。"""
    owner = str(_get(task, "owner") or "")
    if not owner:
        return ""
    try:
        from pearnly_core.assistant import notices

        return str(notices.language(owner, str(_get(task, "session_id") or "")) or "")
    except Exception:  # noqa: BLE001 —— 取不到语言就按当前请求的语言
        return ""


def _words(task):
    """按这段对话的语言取词（收尾那句，:func:`_language`）。"""
    lang = _language(task)
    return (lambda message: _(message, lang=lang)) if lang else (lambda message: _(message))


def end_text(docs, status, translate) -> str:
    """代录收尾那句：写成的单号（账本上的号，按账本原样，不写死 Express）、没写成的张数与原因（沿用报告里的原因词条）；
    停了的先说已停止。只有跳过 / 作废的没有可说的，留空（页面照张数写一句）。同一份记录同一句，事件编号不变，页面按编号只出一次。"""
    numbers = [str(_get(item["row"], "docnum") or "") for item in docs if item["state"] == "saved"]
    numbers = [number for number in numbers if number]
    # 结果不明（可能已写进账本、还没核对）单独数，不算失败（主会话 11-25：算成失败会让人重录、重复入账）
    unknown = [item["row"] for item in docs if item["state"] == "not_done" and result_unknown(item["row"])]
    failed = [item["row"] for item in docs if item["state"] == "not_done" and not result_unknown(item["row"])]
    parts = [translate("operator.end.stopped")] if status == "stopped" else []
    if numbers:
        parts.append(translate("intake.notice.created").format(", ".join(numbers)))
    if unknown:
        parts.append(translate("operator.end.result_unknown").format(len(unknown)))
    if failed:
        reasons: dict = {}  # 同一个原因说一次，后面列账本里留下的单号
        for row in failed:
            numbers = reasons.setdefault(_row_reason(_get(row, "reason"), translate), [])
            numbers += [left_behind(row)] if left_behind(row) else []
        said = [" ".join(part for part in (reason, ", ".join(numbers)) if part) for reason, numbers in reasons.items()]
        parts.append(translate("operator.end.not_done").format(len(failed), ", ".join(said)))
    return " · ".join(parts)


def result_unknown(row) -> bool:
    """这张没写成的单是不是「结果不明」（推送结果不明，账本里可能有）：单独一类，不算失败。"""
    return reason_code(_get(row, "reason")) in tasks.UNKNOWN_REASONS


def _status(out, p, kind, stop, last) -> None:
    out.add({"type": "session.status_idle", "id": f"{p}st_{kind}_{_ms(last)}", "stop_reason": stop}, last, 5)


def outcomes(session_id, doc_ids) -> dict:
    """这段代录对话里，这几张中已有结论的单此刻怎样：``{单据: {status, docnum? / reason_text?}}``，状态词同引导结果卡（`assistant.guide.documents.result`）。
    与步骤行、收尾那句同一个来源（任务的单据行）、同一套原因词：结果卡原来问产品，产品对还归代录的单只说「单据在代录中」，上面写待处理、
    下面写已跳过（D-35）。还没定下来、跳过、作废的不在里面，照产品说的。"""
    wanted = {str(doc_id) for doc_id in doc_ids or () if doc_id}
    name = frappe.db.get_value(tasks.DOCTYPE, {"session_id": str(session_id or ""), "owner": frappe.session.user}, "name") \
        if session_id and wanted else None
    out = {}
    for row in frappe.get_doc(tasks.DOCTYPE, name).get("documents") or () if name else ():
        if row.doc_id not in wanted or row.state not in ("saved", "not_done"):
            continue
        if row.state == "saved":
            out[row.doc_id] = {"status": "entered", "docnum": str(row.docnum or "")}
        elif result_unknown(row):
            out[row.doc_id] = {"status": "unconfirmed", "reason_text": " · ".join(part for part in (products.reason_text(row.reason), wrote_elsewhere(row)) if part)}
        else:
            text = " ".join(part for part in (_row_reason(row.reason, _), left_behind(row)) if part)
            out[row.doc_id] = {"status": "failed", "reason_text": text}
    return out


def awaiting(events) -> list[str]:
    """投影里此刻停着等人的卡片编号（最后一条会话状态是 requires_action 时）。"""
    for event in reversed(events):
        if str(event.get("type") or "").startswith(chat.STATUS_EVENT):
            return chat.parked_ids(event)
    return []


def run_state(events, as_of=None) -> dict:
    """代录会话按任务的运行状态（同 ``contracts.run_state`` 的形状）：在排在录 → running，等着人点的卡片 → requires_action。"""
    for event in reversed(events):
        kind = str(event.get("type") or "")
        if kind == "session.status_running":
            return {"status": "running", "parked": [], "awaiting_approval": [], "executing": [], "as_of": as_of}
        if kind == "session.status_idle":
            parked = chat.parked_ids(event)
            return {"status": "requires_action" if parked else "idle", "parked": parked, "awaiting_approval": parked,
                    "executing": [], "as_of": as_of}
    return {"status": "idle", "parked": [], "awaiting_approval": [], "executing": [], "as_of": as_of}


def always_sent(event, prefix: str) -> bool:
    """增量补拉不按时间筛的：会话状态、整段进度、卡片执行状态（少，且时间可能早于锚点），以及上传各步（识别状态没有时间）。"""
    kind = str(event.get("type") or "")
    if kind.startswith(chat.STATUS_EVENT) or kind == chat.TOOL_RUN_EVENT:
        return True
    if kind == chat.PROGRESS_EVENT and not event.get("tool_use_id"):
        return True
    ids = (event.get("id"), event.get("tool_use_id"))
    return any(str(value or "").startswith(prefix + "u") for value in ids)


def since(events, moment, prefix: str, slack=timedelta(minutes=5)) -> list[dict]:
    """增量：锚点时间（带时区，前推 ``slack``）之后的，加上不按时间筛的那几类。"""
    floor = moment - slack
    return [event for event in events
            if always_sent(event, prefix) or (chat.instant(event.get("processed_at")) or floor) >= floor]


# ── 任务保存前：记时间 ───────────────────────────────────────────────────────
def stamp(doc, before, now) -> None:
    """单据子表的 ``queued_at`` / ``done_at``：与库里的那一份（``before``：``{行名: {state, reason, docnum}}``）比，交进队列
    （新行、或有结论后又交回）记 ``queued_at``；有了结论或结论变了记 ``done_at``（交回队列时留着上一轮的，页面据此收口上一轮的卡片）。
    只加时间，不改任何判断。"""
    for row in doc.get("documents") or []:
        old = before.get(_get(row, "name")) if _get(row, "name") else None
        state = str(_get(row, "state") or "pending")
        if old is None:
            row.queued_at = row.queued_at or now
            if state in CONCLUDED:
                row.done_at = row.done_at or now
            continue
        was = str(old.get("state") or "pending")
        if state in OPEN and was in CONCLUDED:
            row.queued_at = now
        elif state in CONCLUDED and (was in OPEN or any(str(old.get(k) or "") != str(_get(row, k) or "")
                                                        for k in ("state", "reason", "docnum"))):
            row.done_at = now


def stored_rows(name) -> dict:
    if not name:
        return {}
    rows = frappe.get_all(tasks.DOCUMENT, filters={"parent": name, "parenttype": tasks.DOCTYPE},  # bounded: 一个任务的单（最多一个月的清单 `api.SOURCES_MAX`）
                          fields=["name", "state", "reason", "docnum"], limit_page_length=0)
    return {row.name: row for row in rows}


# ── 站点：读、推 ─────────────────────────────────────────────────────────────
def _tz() -> str:
    return frappe.utils.get_system_timezone()


def upload_states(doc) -> dict:
    """任务里每份上传此刻的识别状态（产品现读，同 ``uploads.read``），按上传行名。读不到的不给。已发出、还在等后台交识别的
    排队中，交不成的失败（``shapes.unstarted``）。"""
    out = {}
    for row in doc.get("uploads") or []:
        waiting = shapes.unstarted(row)
        if waiting:
            out[row.name] = shapes.upload_view({"filename": row.filename, "batch": ""}, waiting, doc.period or "")
    rows = [row for row in doc.get("uploads") or [] if row.batch]
    if not rows:
        return out
    try:
        found = products.uploads(doc.company, doc.period or "", [row.batch for row in rows])
    except Exception:
        frappe.log_error(title="Operator upload states read failed")
        return out
    return {**out, **{row.name: shapes.upload_view({"filename": row.filename, "batch": row.batch}, found.get(row.batch),
                                                   doc.period or "") for row in rows}}


def task_of(row):
    """代录会话的任务记录（本人的；读不到回 None）。"""
    name = row.get("operator_task") if row else None
    if not name:
        return None
    found = frappe.db.get_value(tasks.DOCTYPE, {"name": name, "owner": row.get("user") or frappe.session.user}, "name")
    return frappe.get_doc(tasks.DOCTYPE, found) if found else None


def events(row, moment=None, said=None) -> list[dict]:
    """``sessions.events`` 并进来的那一路：整段（``moment`` 为空）或锚点时间之后的。``said``：整段重放时引擎记下的第一句用户
    消息时刻（RFC3339），卡片垫在它之后。"""
    doc = task_of(row)
    if doc is None:
        return []
    tz = _tz()
    floor = chat.local_time(chat.instant(said), tz) if said and chat.instant(said) else None
    from pearnly_core.execution import language

    with language.use(_language(doc)):  # 整段重放同实时推送（:func:`publish`）：卡上的原因、步骤行、收尾那句一种语言
        found = project(doc, upload_states(doc), tz, floor)
    return found if moment is None else since(found, moment, f"{PREFIX}{doc.name}_u")


def _closed(earlier, now, tz) -> list:
    """上一版还开着等人的卡，这一版已经没有、也没说收掉（停下的时刻随结论变，按编号对不上，12-23：电脑迟到的回执补上单号后，
    「没有入账 / 已入账」那张还开着）：各补一条收掉，页面不再画它，同重放。"""
    def cards(events, kind, key):
        return {event[key] for event in events if event["type"] == kind}

    answered = cards(now, "user.custom_tool_result", "custom_tool_use_id")
    left = cards(earlier, "agent.custom_tool_use", "id") - cards(earlier, "user.custom_tool_result", "custom_tool_use_id") \
        - cards(now, "agent.custom_tool_use", "id") - answered
    out = _Out(tz)
    for card in sorted(left):
        out.answer(card, {"merged": True}, frappe.utils.now_datetime(), bump=1)
    return out.items


def publish(doc) -> None:
    """任务保存后（``tasks._announce``）：这次新出现的事件推给会话主人（同提醒，``{session_id, event}``，提交后）。上传的识别
    状态不在这里推。推不出去只记日志。"""
    if not doc.get("session_id"):
        return
    try:
        from pearnly_core.execution import language

        before = doc.get_doc_before_save() if hasattr(doc, "get_doc_before_save") else None
        tz = _tz()
        with language.use(_language(doc)):  # 步骤行里的字（在等哪台电脑）同收尾那句一种语言
            now = project(doc, None, tz)
            earlier = project(before, None, tz) if before is not None else []
        if before is not None:
            seen = {event["id"] for event in earlier}
            fresh = [event for event in now if event["id"] not in seen] + _closed(earlier, now, tz)
        else:
            floor = frappe.utils.now_datetime() - PUSH_WINDOW
            fresh = now if doc.get("status") == "preparing" and not doc.get("documents") else [
                event for event in now if (chat.instant(event["processed_at"]) and chat.local_time(
                    chat.instant(event["processed_at"]), tz) >= floor) or always_sent(event, f"{PREFIX}{doc.name}_u")]
        for event in fresh:
            frappe.publish_realtime(chat.REALTIME_EVENT, {"session_id": doc.session_id, "event": event}, user=doc.owner,
                                    after_commit=True)
    except Exception:
        frappe.log_error(title="Operator feed publish failed")


# ── 产品回执写回后的只读入口 ─────────────────────────────────────────────────
def receipt(doc_ids, *_args, **_kwargs) -> None:
    """产品回执写回后（Cowork ``cowork_push_state_changed`` 登记、ERP ``express.pending.notify`` 末尾调用；都在写回的事务里）：
    这几张单属于哪个还可能变的代录任务，就排一次提交后的刷新（``refresh``）。只读、不锁；出错只记日志，不影响回执。"""
    try:
        ids = [doc_ids] if isinstance(doc_ids, str) else [str(item) for item in doc_ids or () if item]
        ids = [item for item in ids if item]
        if not ids:
            return
        parents = list(dict.fromkeys(frappe.get_all(tasks.DOCUMENT, filters={"parenttype": tasks.DOCTYPE, "doc_id": ["in", ids]},
                                                    pluck="parent", limit_page_length=50)))
        if not parents:
            return
        names = frappe.get_all(tasks.DOCTYPE, filters={"name": ["in", parents], "status": ["in", list(RECEIPT_STATES)]},
                               pluck="name", limit_page_length=50)
        for name in names:
            # 上一趟收尾正在跑也要再排一趟：它读的是这次回执之前的（D-93）
            queue.enqueue_latest(RECEIPT_JOB, queue="short", enqueue_after_commit=True, job_id=f"pearnly-operator-feed:{name}",
                                 task=name)
    except Exception:
        frappe.log_error(title="Operator receipt hook failed")


# 等电脑的单（`tasks.WAITING_FOR_CC`）：查与叫醒放在 `tasks`（产品导入它较轻），这里照名字转一下
waiting_documents = tasks.waiting_documents
wake_waiting = tasks.wake_waiting


def refresh(task) -> None:
    """后台任务：以任务主人身份做一次 ``settle``（同页面的「以站点为准收尾」：没定下来的单问产品，写回子表），保存时照常推事件。"""
    owner = frappe.db.get_value(tasks.DOCTYPE, task, "owner")
    if not owner:
        return
    frappe.set_user(owner)
    tasks.settle(task)
    frappe.db.commit()


# ── 报告（E15）────────────────────────────────────────────────────────────────
REPORT_COLUMNS = ("ref", "party", "total", "status", "number", "reason", "time")
STATE_KEY = {"saved": "saved", "not_done": "notDone", "cancelled": "skipped", "skipped": "skipped", "pending": "waiting",
             "queued": "waiting"}


def report_name(task) -> str:
    title = " ".join(part for part in (str(_get(task, "company_title") or _get(task, "company") or ""),
                                       str(_get(task, "period") or "")) if part)
    safe = "".join(ch for ch in title if ch not in '\\/:*?"<>|').strip() or str(_get(task, "name"))
    return f"{safe}.csv"


def _reason_text(code, translate) -> str:
    if not code:
        return ""
    if code in tasks.UNKNOWN_REASONS:
        return translate("operator.report.reason.result_unknown")
    if code == "stopped":
        return translate("operator.end.stopped")  # 点了停止没录的：同上方那张卡的「已停止」（用户 12-24；原来落到「需要处理」）
    if code in contracts.REASONS:
        return translate(f"operator.report.reason.{code}")
    return translate("operator.report.reason.unknown")


_BARE_CODE = re.compile(r"[a-z][a-z0-9_.]*(?::\S*)?")   # 原因码：小写，冒号后面是细节；单号、整句不是


def _product_said(raw, code="") -> str:
    """产品（准备、写账那一套的码）对停下原因的那句话，按当前语言；代录自己的码、结果不明、产品也说不出的回空。"""
    code = code or reason_code(raw) or "unknown"
    if code in contracts.REASONS or code in tasks.UNKNOWN_REASONS or code in ("stopped", "unknown") or tasks._ACK_REASON.match(str(raw or "").strip()):
        return ""
    said = products.reason_text(raw)   # 按当前语言说：推送、重放时已换成这段对话的语言
    # 产品没有这个码的词条、把码原样给了回来（Cowork）：不露码
    return "" if said == str(raw or "").strip() and _BARE_CODE.fullmatch(said) else said


def _row_reason(raw, translate, code="") -> str:
    """单据行上记的停下原因 → 一句话。代录自己的码用代录的词；别的（产品准备、写账那一套的码）以前一律说「需要处理」，看不到具体原因
    （D-253），照产品给的说，同待答卡；产品也说不出的才是「需要处理」。"""
    return _product_said(raw, code) or _reason_text(code or reason_code(raw) or "unknown", translate)


def _with_next(raw, translate, code="") -> str:
    """单张的原因，后面带要人去做的那一句（有的话）；收尾那一行汇总几张，不带。"""
    said, step = _row_reason(raw, translate, code) if code or raw else "", next_step(raw)
    return f"{said} · {translate(f'operator.report.next.{step}')}" if step else said


def reason_line(raw, translate) -> str:
    """代录停下的一句原因（同代录报告那一栏）；不是代录回执的回空串（调用方用产品自己的说法）。"""
    return _with_next(raw, translate) if tasks._ACK_REASON.match(str(raw or "").strip()) else ""


def model_reason(raw) -> str:
    """给对话模型的原因码：代录回执只留 ``[OPERATOR_X]`` 与账本自己的话（:func:`reason_detail`），录单模型写的话与步骤诊断不给，
    否则会被转述给用户（语言不随用户、说的也未必是事实）。其余原样。"""
    text = str(raw or "").strip()
    found = tasks._ACK_REASON.match(text)
    return " ".join(part for part in (found.group(0), reason_detail(text)) if part) if found else str(raw or "")


def report_rows(task, translate) -> list[list[str]]:
    """每张单一行：单号、对方、金额、状态、Express 单号、原因、用时（同原来页面上的 ``reportCsv``）。金额与每张用时只在执行
    电脑上，服务端不估、不补，留空。"""
    head = [translate(f"operator.report.column.{key}") for key in REPORT_COLUMNS]
    rows = [head]
    for row in _get(task, "documents") or []:
        state = str(_get(row, "state") or "pending")
        code = reason_code(_get(row, "reason"))
        if state == "saved":
            reason = translate("operator.report.mismatch" if code == "readback_mismatch" else "operator.report.match")
        elif state in OPEN:
            reason = str(_get(row, "blocked_by") or "")
            wait = str(_get(row, "reason") or "")
            if wait in tasks.LEDGER_WAITS:
                held = wait == tasks.HELD_BEFORE and reason
                reason = " · ".join(part for part in (reason if held else "", translate(
                    "operator.report.reason.unknown" if held else "operator.report.reason.account_busy")) if part)
        else:
            parts = [_with_next(_get(row, "reason"), translate, code or ("voided" if state == "cancelled" else ""))]
            if _get(row, "voided_docnum"):
                parts.append(translate("operator.report.voided").format(_get(row, "voided_docnum")))
            reason = " · ".join(part for part in parts if part)
        unknown = state == "not_done" and result_unknown(row)
        if unknown:
            reason = wrote_elsewhere(row, translate)   # 状态栏就是「结果不明」，原因栏不重复；录进了另一本的写明是哪本
        rows.append([str(_get(row, "ref") or _get(row, "doc_id") or ""), str(_get(row, "party") or ""), "",
                     translate("operator.report.reason.result_unknown") if unknown
                     else translate(f"operator.report.state.{STATE_KEY.get(state, 'waiting')}"),
                     str(_get(row, "docnum") or ""), reason, ""])
    return rows


def report_csv(task, translate) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerows(report_rows(task, translate))
    return "﻿" + buffer.getvalue()  # BOM：Excel 按 UTF-8 认中文、泰文


@frappe.whitelist(methods=["GET"])
def report(name):
    """任务报告 CSV（只给任务主人，同 ``tasks.read``）。"""
    doc = tasks._own(name)
    frappe.response["filename"] = report_name(doc)
    frappe.response["filecontent"] = report_csv(doc, _).encode("utf-8")
    frappe.response["type"] = "download"


__all__ = ["PREFIX", "SESSION_PREFIX", "TOOL_NAMES", "awaiting", "events", "is_local", "last_time", "project", "publish",
           "end_text", "reason_detail", "stop_at", "receipt", "reason_code", "model_reason", "reason_line", "refresh", "report",
           "report_csv", "report_rows", "run_state", "session_of", "since", "outcomes",
           "stamp", "stored_rows"]
