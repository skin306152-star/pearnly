"""产品怎么接代录（多产品共用，ADR-009）：产品在自己的 ``hooks.py`` 里声明 ``pearnly_express_operator``，共用层只读它。

    pearnly_express_operator = {
        "allowed": "<点路径>",   # (user, company) -> bool：谁能对这家公司发起代录（各用自己的权限：Cowork 收单权限 + 能用这条
                                 # Express 连接；ERP 单据写权限 + 本人可见公司）
        "sources": "<点路径>",   # (company, period, offset, limit) -> {"documents": [{"doc_id", "kind", "group", "moves", "date",
                                 # "party", "ref", "total"}], "next_offset", "total"}：可代录的单据（Cowork 识别草稿、ERP 采购 /
                                 # 销售单据与放文件识别出的收单记录），服务端分页；``total`` 是这个月一共几张。``moves``：这张能拖到
                                 # 哪几组（产品声明了 ``regroup`` 才算数，没有的不能拖）
        "elsewhere": "<点路径>", # 可选：(company, period) -> [{"month": "YYYY-MM", "count"}]：这个月以外还等着代录的单按单据月份计数
                                 # （与 sources 同一套判据），代录计划这个月没有可录的单时交给 CC 说清、问要不要改这次代录的月份
        "precheck": "<点路径>",  # (company, doc_ids) -> {"documents": [{"doc_id", "state": ready / choose / waiting / blocked,
                                 # "reason", "message", "needed": [{kind, subject, label, options}]}]}：按产品自己的准备逐张判
                                 # （与直写同一条路，不排写账件），要人选的一次问完
        "intake": "<点路径>",    # 可选：(company, filename, content, request_key) -> {"accepted", ...}：资料区上传一张，交识别并归到这家
                                 # 公司（Cowork 识别草稿、ERP 对话收单记录）；没声明的产品资料区不给上传
        "uploads": "<点路径>",   # 声明了 intake 就要声明：(company, period, batches) -> {batch: {"state": queued / reading / done /
                                 # failed, "pages_done", "page_count", "code", "documents": [{"doc_id", "ref", "date", "party",
                                 # "waiting"}]}}：任务里上传的那几份此刻识别到哪了（只读，照产品原来的识别记录现读；读不到的不回）
        "regroup": "<点路径>",   # 可选：(company, doc_id, group) -> {"ok"}：资料区拖到别的组（只会收到这张单 ``moves`` 里的组）。
                                 # ERP 不声明：采购单、销售单是两种单据，方向由单据本身定（网页也不能改），放文件识别时卖方是本公司
                                 # 就按销售读
        "submit": "<点路径>",    # (company, doc_ids, batch, computer, answers) -> [{"doc_id", "status", "reason", "computer"?}]：先记下预检里
                                 # 人定的（answers = {doc_id: [{kind, subject, value, label}]}），再按产品自己的准备出直写同一份
                                 # 载荷，经 ``contracts.for_operator`` 加代录标记，交进产品自己的写账队列，钉在一台电脑上
                                 # （``cc_desktop.wire.route_contracts.pin``，``computer`` 是任务已钉过的；回执带钉的那台）。
                                 # ``batch["target"]`` 是这家公司的执行目标（见 ``target``），产品出载荷时交给 ``for_operator(target=…)``
                                 # ``batch["mates"]``（``{单: [相同的单]}``）：查重时这几张不算另一张（`same_ticket.mates`）；
                                 # 声明了 tickets 的产品，precheck 与 written 也收同一份 ``mates``：出题与交单同一个判据
        "written": "<点路径>",   # 可选：(company, doc_ids) -> [{"doc_id", "ref", "docnum"}]：同一张票已写进账本的那几张（预检里 ``written``
                                 # 那一项单独问，:func:`written`）。另一张还没写完的带 "reason"（``same_ticket.QUEUED`` / ``UNKNOWN``）、没有单号
        "tickets": "<点路径>",   # 可选：(company, doc_ids) -> {doc_id: {"key", "ref", "doc"?}}：这几张各是哪张票，键相同 = 同一张票（判据同
                                 # ``written``）；``doc`` 相同的是同一张单的两个编号，不算两张。认不出的、肯定没有相同的可以不回。不认本人：别人排着的也要比，只拿来比、不给人看
        "target": "<点路径>",    # 可选：(company) -> "express" / "mrerp"：这家公司代录录到哪种账本（ADR-026）；没声明 = Express。
                                 # 产品要先有那个目标的准备与派单才声明（MR.ERP：Cowork 第 3 步、ERP 第 6 步）
        "unavailable": "<点路径>",  # 可选：(company, user) -> 原因码：这家公司的账本不能代录（MR.ERP、账套全在云端 Express，
                                 # ``contracts.refusal``，12-22）；
                                 # 能代录回空串。建代录任务、换公司、业务入口、收文件识别、交单都经它（:func:`unavailable`）
        "resolve": "<点路径>",   # 可选：(company, doc_id, entered, docnum) -> {"ok"}：上次推送结果不明的单，人在 Express 里核对后
                                 # 标「已入账（单号）/ 没有入账」（同产品复核页的核对那条路）；没声明的产品回 unsupported
        "left_empty": "<点路径>",  # 可选：(company, doc_ids) -> {单据: {"docnum", "computer", "batch"}}：代录中途断了、在 Express 里留下的
                                 # 空单头（``express_operator.left_empty``，补问卡给【作废】）；只报归本人、停着等人处理的。没声明不给
        "status": "<点路径>",    # (company, doc_ids) -> [{"doc_id", "state": saved / queued / not_done / cancelled / unknown,
                                 # "docnum", "reason", "ref", "party"}]：这些单在站点上现在怎样（CC 重启后恢复出来的任务以它为准
                                 # 收尾；单号、对方给页面把单据写成「单号 · 对方」）。排着的可多带 "waiting"（held_before = 前面一张
                                 # 停在半路、Express 留着等人，"blocked_by" 是哪张；account_busy = 账套正被人开着）。
                                 # 停下等人的可多带 "left"（``left_empty.reported``：那条回执说还留着哪张空单头、作废掉了哪些）
        "pending": "<点路径>",   # 可选：() -> [doc_id]：本人此刻在产品自己的「待处理」里列着的单（代录的单据编号写法）。CC「待处理」
                                 # 的代录一组按单据去重用（``tasks.attention``）：任务里没录成的单都已在那里列着的，任务不另算一条
        "reason_text": "<点路径>",  # 可选：(reason) -> str：任务里一张单没录成的原因（产品记的码）→ 按当前语言给人看的一句，
                                 # ``express_operator_status`` 交给模型时用（模型照话转述，不说码；测试机1 11-12）；给不出回空串
        "computer_state": "<点路径>",  # 可选：(company, user) -> 码：``user`` 此刻有没有自己的电脑能写这家公司的账本——能写（含
                                 # 关着、排队等它开机）回空串；一台登录过 CC 的电脑都没有、都够不到账套、只有同事的在线等回产品
                                 # 已有的原因码（ERP ``express.cc_desktop_not_connected`` 等、Cowork ``intake.agent.state.*``），
                                 # 经 ``reason_text`` 出话。代录排着等电脑时进度行与 ``express_operator_status`` 用（11-16 H 组：
                                 # 没有电脑时只写「等待电脑」、模型说「已交给电脑」）
    }
回执照产品原来的写账回执走（Cowork 推送记录、ERP 单据的 express_state），``meta.operator`` 带作废单号、空单头、自动处理的事。

没声明的站点（DMS、控制面）：一律不能发起。一个站点只装一个产品，取最后声明的那一份。批次表与接口随共用件那一步接（评估 §7）。
"""
import frappe
from frappe import _

from pearnly_core.express_operator import contracts

HOOK = "pearnly_express_operator"


def _path(key: str) -> str:
    found = frappe.get_hooks(HOOK) or {}
    values = found.get(key) if isinstance(found, dict) else None
    values = values if isinstance(values, list) else [values]
    values = [value for value in values if isinstance(value, str) and value]
    return values[-1] if values else ""


def enabled() -> bool:
    return bool(_path("allowed") and _path("sources"))


def allowed(user, company) -> bool:
    path = _path("allowed")
    return bool(path and user and user not in ("Guest", "Administrator") and company
                and frappe.get_attr(path)(user, company))


def sources(company, period, offset: int, limit: int) -> dict:
    path = _path("sources")
    return frappe.get_attr(path)(company, period, offset, limit) if path else {"documents": [], "next_offset": None}


ELSEWHERE_SHOWN = 12  # 给 CC 的其他月份最多这么多个（新到旧）


def elsewhere(company, period) -> list:
    """这个月以外还等着代录的单按月计数（产品声明了 ``elsewhere`` 才有；没声明、出错回 []）：``[{"month", "count"}]``，新到旧、
    张数大于 0。月份与张数是服务端数的，CC 照着说、照着问，不自己算（A 线 11-15）。"""
    path = _path("elsewhere")
    if not path or not company or not period:
        return []
    try:
        found = frappe.get_attr(path)(company, str(period))
    except Exception:
        frappe.log_error(title="Express operator elsewhere failed")
        return []
    out = []
    for item in found or ():
        month, count = str((item or {}).get("month") or "")[:7], int((item or {}).get("count") or 0)
        if len(month) == 7 and month[4] == "-" and month != str(period)[:7] and count > 0:
            out.append({"month": month, "count": count})
    return sorted(out, key=lambda item: item["month"], reverse=True)[:ELSEWHERE_SHOWN]


def _besides(mates, doc_ids) -> dict:
    mine = {str(doc_id): list(mates[doc_id]) for doc_id in doc_ids if (mates or {}).get(doc_id)}
    return {"mates": mine} if mine else {}


def precheck(company, doc_ids, again=(), mates=None) -> dict:
    """``mates``：查重时不算另一张的（同交单的 ``batch["mates"]``）。``again``：已写进账本、人答了「再写一次」的几张：不再标 ``written``，照没录过的判还缺什么。"""
    path = _path("precheck")
    if not path:
        return {"documents": [{"doc_id": doc_id, "state": "ready"} for doc_id in doc_ids]}
    return frappe.get_attr(path)(company, list(doc_ids), **({"again": list(again)} if again else {}), **_besides(mates, doc_ids))


def written(company, doc_ids, mates=None) -> list:
    """这几张里同一张票已写进账本的（``written`` 钩子）：``[{doc_id, ref, docnum}]``，别的不在里面。只查这一件事，不做整套预检——
    引导卡每次取卡都要问（12-23 量过：200 张整套预检多 1.5–3.5 秒）。没声明的产品退回预检里挑。"""
    path = _path("written")
    if path:
        return list(frappe.get_attr(path)(company, list(doc_ids), **_besides(mates, doc_ids)) or [])
    return [doc for doc in precheck(company, doc_ids, (), mates).get("documents") or [] if isinstance(doc, dict) and doc.get("state") == "written"]


def names_tickets() -> bool:
    return bool(_path("tickets"))


def tickets(company, doc_ids) -> dict:
    """这几张各是哪张票（``tickets`` 钩子）：``{doc_id: {"key", "ref"}}``。一次给全：产品只对票号有重的才算合计。"""
    path = _path("tickets")
    found = (frappe.get_attr(path)(company, list(doc_ids)) or {}) if path and doc_ids else {}
    return {str(doc_id): {"key": str(row["key"]), "ref": str(row.get("ref") or ""), "doc": str(row.get("doc") or "")} for doc_id, row in found.items() if row.get("key")}


def unavailable(company, user) -> str:
    """这家公司的账本不能代录的原因码（``unavailable`` 钩子）；能代录、没声明回空串。判不出（出错）当能代录、只记日志：
    后面交单那一步产品照旧自己核，不因这里读库出错把好好的入口关掉。"""
    path = _path("unavailable")
    if not path or not company or not user:
        return ""
    try:
        return str(frappe.get_attr(path)(company, user) or "")
    except Exception:
        frappe.log_error(title="Express operator availability check failed")
        return ""


def _refused(company, task="") -> str:
    """当前用户对这家公司的 :func:`unavailable`，或代录任务 ``task`` 的对话选定的账套不能代录（早先选的云端 Express）；产品没声明
    这一项的不问。"""
    if not _path("unavailable"):
        return ""
    return unavailable(company, frappe.session.user) or task_refusal(task)


def task_refusal(task) -> str:
    """代录任务的对话选定的账套不能代录 → 原因码（`assistant.ledger.operator_refusal`，12-22）；没有任务、没选过回空串。"""
    if not task:
        return ""
    from pearnly_core.assistant import ledger

    return ledger.operator_refusal_of(task=task)


def unavailable_text(company, user) -> str:
    """:func:`unavailable` 的原因 → 按当前语言给人看的一句；能代录回空串。"""
    code = unavailable(company, user)
    return _reason(code) if code else ""


def _reason(code) -> str:
    from pearnly_core.assistant.guide import reasons

    return reasons.text(code)


def can_intake() -> bool:
    """产品收不收任务里的上传（声明了 ``intake``）。"""
    return bool(_path("intake"))


def intake(company, filename: str, content: bytes, request_key: str, task: str = "") -> dict:
    path = _path("intake")
    if not path:
        return {"accepted": False, "code": "unsupported"}
    refused = _refused(company, task)
    if refused:
        return {"accepted": False, "code": refused}  # 录不进去的不交识别、不扣费
    return frappe.get_attr(path)(company, filename, content, request_key)


def uploads(company, period: str, batches) -> dict:
    """任务里上传的那几份此刻的识别状态（``{识别任务号: {...}}``）；产品没声明 = 都读不到（页面显示失败 · 读不到）。"""
    path = _path("uploads")
    if not path:
        return {}
    found = frappe.get_attr(path)(company, period, list(batches))
    return found if isinstance(found, dict) else {}


def can_regroup() -> bool:
    return bool(_path("regroup"))


def regroup(company, doc_id: str, group: str) -> dict:
    path = _path("regroup")
    return frappe.get_attr(path)(company, doc_id, group) if path else {"ok": False, "reason": "unsupported"}


def target_of(company) -> str:
    """这家公司代录录到哪种账本（ADR-026）：产品没声明 = Express；声明了却回认不出的值按请求无效拦下，不悄悄当 Express 录。"""
    path = _path("target")
    if not path:
        return contracts.TARGET_EXPRESS
    found = str(frappe.get_attr(path)(company) or contracts.TARGET_EXPRESS)
    if found not in contracts.TARGETS:
        frappe.throw(_("Invalid request"))
    return found


def submit(company, doc_ids, batch: dict, computer: str, answers=None) -> list:
    """交给产品（开始、录到中途作答都走这里）：批次信息带上这家公司的执行目标 ``target``。"""
    path = _path("submit")
    if not path:
        return []
    refused = _refused(company, batch.get("task"))
    if refused:
        # 不能代录的不交：交了没有电脑会领，只会一直「等待电脑」、到期作废（12-22）。逐张带原因，票留在待录清单里
        return [{"doc_id": doc_id, "status": "failed", "reason": refused} for doc_id in doc_ids]
    batch = {**batch, "target": target_of(company)}
    return list(frappe.get_attr(path)(company, list(doc_ids), batch, computer, answers or {}))


def left_empty(company, doc_ids) -> dict:
    """这几张里代录留下空单头的（``express_operator.left_empty``）；产品没声明、读不出回空，补问卡就和原来一样。"""
    path = _path("left_empty")
    if not path or not doc_ids:
        return {}
    try:
        return dict(frappe.get_attr(path)(company, list(doc_ids)) or {})
    except Exception:
        frappe.log_error(title="Express operator left empty failed")
        return {}


def withdraw(company, doc_ids, task="") -> dict:
    """人点了停止：把这几张还没被电脑领走的写账件撤掉（``withdraw`` 钩子）。回 ``{单: withdrawn / writing / settled}``：已撤、再也不会
    被领走 / 电脑正在录（记下要撤，这一轮没写成就不再派） / 已有结论，照现状。产品没声明这一项的回空（照旧只等执行电脑来取停止）。
    ``task``：点停止的是哪个任务；写账件是别的任务交的，产品不碰它、回 withdrawn（这个任务里没有东西要撤，D-176）。"""
    path = _path("withdraw")
    if not path or not company or not doc_ids:
        return {}
    return {str(key): str(value) for key, value in (frappe.get_attr(path)(company, list(doc_ids), task=task) or {}).items()}


def reason_text(reason) -> str:
    """产品给这条原因的一句话（``reason_text``）；没声明、给不出、出错回空串（调用方照原样）。"""
    if str(reason or "") in contracts.OPERATOR_REFUSALS:
        return _reason(str(reason))  # 共用层自己的原因：各产品同一句
    path = _path("reason_text")
    if not path or not reason:
        return ""
    try:
        return str(frappe.get_attr(path)(str(reason)) or "")
    except Exception:
        frappe.log_error(title="Express operator reason text failed")
        return ""


def waiting_on(company, user, computer="") -> str:
    """任务排着等电脑时在等的那位用户自己的电脑（名称，``waiting_on`` 钩子）；没声明、没有、出错回空串（页面照旧「排队」）。
    同事的电脑不算——活只归任务主人的电脑（谁的活谁的电脑做，A 线 11-12）。
    ``computer``：任务钉的那台（12-22）——只看它关没关着，别的电脑在线也不替。"""
    path = _path("waiting_on")
    if not path or not company or not user or unavailable(company, user):
        return ""  # 这种账本不能代录：不是在等哪台开机，原因由 :func:`computer_words` 说
    try:
        return str(frappe.get_attr(path)(company, user, *([computer] if computer else [])) or "")[:120]
    except Exception:
        frappe.log_error(title="Express operator waiting computer failed")
        return ""


def computer_state(company, user) -> str:
    """``user`` 此刻能不能由自己的电脑写这家公司的账本（``computer_state`` 钩子）：能写回空串；不能回产品的原因码。没声明、出错回空串
    （页面照旧「等待电脑」）。"""
    path = _path("computer_state")
    if not path or not company or not user:
        return ""
    try:
        return str(frappe.get_attr(path)(company, user) or "")[:120]
    except Exception:
        frappe.log_error(title="Express operator computer state failed")
        return ""


def computer_words(company, user) -> str:
    """:func:`computer_state` 的码 → 按当前语言给人看的一句（产品 ``reason_text``，同单据页 / 直写的词条）；能写或给不出回空串。
    这种账本不能代录的（:func:`unavailable`）先说这个，不只写「等待电脑」。"""
    said = unavailable_text(company, user)
    if said:
        return said
    code = computer_state(company, user)
    return (reason_text(code) or "") if code else ""


STATUS_STATES = ("saved", "queued", "not_done", "cancelled", "unknown")


def status(company, doc_ids) -> list:
    """这些单在站点上的真实状态（以站点为准）；产品没声明时一律 unknown（页面照旧显示「等待」，不收尾）。"""
    path = _path("status")
    if not path:
        return [{"doc_id": d, "state": "unknown", "docnum": "", "reason": ""} for d in doc_ids]
    rows = list(frappe.get_attr(path)(company, list(doc_ids)))
    return [{**row, "state": row.get("state") if row.get("state") in STATUS_STATES else "unknown"} for row in rows]


def pending_documents() -> set:
    """本人此刻在产品自己的「待处理」里列着的单（代录的单据编号写法）；产品没声明 = 空集（不去重）。"""
    path = _path("pending")
    return {str(doc_id) for doc_id in frappe.get_attr(path)() or ()} if path else set()


def resolve(company, doc_id: str, entered: bool, docnum: str = "") -> dict:
    """上次推送结果不明的单，人核对后标已入账 / 没入账（产品自己的核对那条路）。"""
    path = _path("resolve")
    return frappe.get_attr(path)(company, doc_id, entered, docnum) if path else {"ok": False, "reason": "unsupported"}
