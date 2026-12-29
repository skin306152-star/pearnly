"""代录的纯规则（多产品共用）：单据 / 批次状态、原因代码与三级、执行目标。无框架、无 IO。

执行目标不只 Express（ADR-026）：载荷 ``operator.target`` 写录到哪种账本（``express`` 桌面程序 / ``mrerp`` 网页），没写 = Express。

与 CC 桌面版 ``companion/src/companion/express_operator/contract.py`` 一字不差（两边各一份，因为 CC 桌面版是独立安装包，
不导入服务端代码；``tests/test_express_operator_shared.py`` 比对）。前端只按代码显示文案。
"""
from __future__ import annotations

ENTRY_MODE = "operator"

PENDING, ENTERING, SAVED, VOIDED, WAITING, SKIPPED = "pending", "entering", "saved", "voided", "waiting", "skipped"
DONE_STATES = frozenset({SAVED, VOIDED, SKIPPED})

BATCH_READY, BATCH_RUNNING, BATCH_PAUSED, BATCH_STOPPED, BATCH_FINISHED = (
    "ready", "running", "paused", "stopped", "finished")

AUTO, AUTO_REPORTED, HUMAN = "auto", "auto_reported", "human"

REASONS = {
    "party_missing": HUMAN,
    "item_missing": HUMAN,
    "warehouse_missing": HUMAN,  # 明细的仓码不在这本账套的仓库表（CC 桌面版动 Express 之前查出，或仓格弹查找框）
    "unit_missing": HUMAN,  # 物料主档一个单位都没有：录完数量 Express 逼着选单位
    "qty_decimals": HUMAN,  # 数量的小数位多于账套设置（ISINFO.DSIMLQTY）
    "item_tax_mismatch": HUMAN,  # 按商品记增值税的账套：物料的税码与这一行免税 / 应税对不上
    "department_missing": HUMAN,  # 表头部门码不在 Express 部门主档（弹部门选择框，12-18）
    "tax_setting_mismatch": HUMAN,
    "period_locked": HUMAN,
    "period_outside": HUMAN,
    "negative_stock": HUMAN,
    "login_failed": HUMAN,
    "login_missing": HUMAN,
    "program_missing": HUMAN,  # 这台电脑上找不到 Express 程序（整批停：同批后面的单开的是同一个程序）
    "license": HUMAN,
    "company_mismatch": HUMAN,
    "company_pick": HUMAN,  # 停在 Express 公司列表、要人选这家（配方没核过或登记表里找不到）
    "account_in_use": HUMAN,  # MR.ERP：这个账号在别处登录，本批被踢下线（不自动重登，整批停）
    "account_set_unavailable": HUMAN,  # MR.ERP：账套打不开（库不存在等，整批停）
    "recipe_mismatch": HUMAN,
    "unsupported": HUMAN,
    "readback_mismatch": HUMAN,
    "unknown_screen": HUMAN,
    "menu_choice": HUMAN,  # 单据菜单落到子菜单、里面几个命令定不下来：只停这一张，候选在结果 meta.menu_options，问一次记住后按 form_choice 再交
    "crash_repeated": HUMAN,
    "cc_restarted": HUMAN,  # 录到一半 CC 重启：上次留下的 Express 已按放弃收拾，这张没录成
    "partial_saved": HUMAN,  # 保存途中停住：账套里留了这张的半截单（结果 meta.operator.partial 带单号与缺什么），不重录、不作废
    "payment_left": HUMAN,  # 单已存完、记的是付现金，付款方式没改过去（Express 要先存成付现金才能改）：同样带 partial 单号，不重录、不作废
    "left_open": HUMAN,  # 保存前停下、放弃又收不干净：Express 里这张没保存的单开着（结果 meta.operator.held 带哪台电脑、哪本账套），不关、不重录
    "interrupted": HUMAN,  # 有人在本批的 Express 里点过 / 打过字、画面对不上或一直在点（CC 桌面版 1.12.23）：结果 meta.operator.interrupt 带停在哪
    "dialog_choice": HUMAN,  # 中途配方外的业务选择框（CC 桌面版 1.12.23）：Express 留着，结果 meta.operator.dialog 带原文、按钮与指纹，对话里出卡
    "placeholder_left": HUMAN,
    "record_locked": HUMAN,  # 另一台电脑正在存、持着要锁的行：Express 的锁重试框等满上限还在（12-03 X0）
    "network_down": HUMAN,
    "budget": HUMAN,
    "duplicate_ref": AUTO_REPORTED,
    "voided": AUTO_REPORTED,
    "ai_resolved": AUTO_REPORTED,
    "express_restarted": AUTO_REPORTED,
    "screen_locked": AUTO,
    "user_active": AUTO,
    "network_wait": AUTO,
    "account_busy": AUTO,
    "waiting_start": AUTO,
}

# 代录回执原因最多存多长（``[OPERATOR_<原因>] <说明>`` 整段，CC 桌面版说明最多 2000 字）：同
# ``cc_desktop.wire.ack_rules.OPERATOR_REASON_MAX``（测试守住两边一致）
REASON_MAX = 2100
BATCH_STOPPERS = frozenset({"company_mismatch", "login_failed", "login_missing", "program_missing", "license", "network_down",
                            "budget", "account_in_use", "account_set_unavailable"})


# 任务行借「被谁挡着」那一栏记这张录进了哪本（`written_book.told`，D-252）：开头带它，与「单号 · 对方」分得开
WROTE_IN = "in: "
WROTE_ONLY_IN = "only in: "   # 同上，而且所选的那本里没有它

# 预检 ``written``、交单回执 ``written`` 的原因：不是已写进账本，是另一张还没写完。也是共用原因表的码（`guide.reasons`）
QUEUED = "already_queued"               # 另一张排队中 / 录入中
UNKNOWN = "last_write_result_unknown"   # 另一张写没写进去不知道
TWICE = "same_ticket"                   # 这次要写的里还有一张
STANDING = (QUEUED, UNKNOWN, TWICE)

def level(reason: str) -> str:
    return REASONS.get(reason, HUMAN)


# ── 执行目标（ADR-026）：录到哪种账本。Express 是 Windows 桌面程序，MR.ERP 是网页（CC 自带网页内核的独立窗口）───────
TARGET_EXPRESS = "express"
TARGET_MRERP = "mrerp"
TARGETS = (TARGET_EXPRESS, TARGET_MRERP)
# 代录做哪几种账本（全平台一处，不按站点 / 租户开关，10-07 定；取值同引导声明的 ``LEDGERS``）。12-22 用户定只做本地 Express：「东西先
# 保留，但是入口关闭，选代录，反应就不显示云端和mr.erp」——代录里选公司 / 账套的地方不出、服务端不受理（:func:`operable`），直写照旧；
# 云端、MR.ERP 代录的引擎与桌面端模块都留着，走不到。**要重开，把 ``express_cloud`` / ``mrerp`` 加回这里**（MR.ERP 另要补「自动选电脑」，
# 见 ADR-026）。
LEDGER_CLOUD = "express_cloud"
OPERATOR_LEDGERS = ("express_local",)
# MR.ERP 代录开没开（11-22 开过）：False 时产品对所有公司回 Express、出 Express 载荷，与没有 MR.ERP 代录时逐字节相同。只在服务端
# （CC 桌面版那一份契约不需要它：站点不派 MR.ERP 代录单，CC 就不会收到）
MRERP_OPERATOR_ENABLED = TARGET_MRERP in OPERATOR_LEDGERS
CLOUD_OPERATOR_ENABLED = LEDGER_CLOUD in OPERATOR_LEDGERS
# 不能代录的原因码：各产品、各入口同一个，文字 ``guide.reason.<码>``（选不到以后，只有早先的代录对话、公司后来改接、没刷新的旧页面会看到）
OPERATOR_MRERP, OPERATOR_CLOUD = "operator_mrerp", "operator_cloud"
OPERATOR_REFUSALS = (OPERATOR_MRERP, OPERATOR_CLOUD)


def refusal(ledger) -> str:
    """这种账本不能代录的原因码；能代录（含认不出的、没接账本的）回空串。``ledger``：``express`` / ``express_cloud`` / ``mrerp``…
    （云端按电脑心跳报的连接类型认，`cc_desktop.wire.link_contracts.adapter_of`，不看名字）。代录模式的公司与账套名单、侧栏的「＋」与
    占位行、引导入口、建任务、交单、领单都按这一处判，不各写一份（12-22）。"""
    if ledger == TARGET_MRERP and not MRERP_OPERATOR_ENABLED:
        return OPERATOR_MRERP
    if ledger == LEDGER_CLOUD and not CLOUD_OPERATOR_ENABLED:
        return OPERATOR_CLOUD
    return ""


def operable(ledger) -> bool:
    """这种账本能不能代录（:func:`refusal`）。"""
    return not refusal(ledger)


# ── 载荷：直写同一份载荷 + 代录标记（载荷 16，CC 桌面版 payload_contract 同号）───────────────────
OPERATOR_PAYLOAD_VERSION = 16
# 代录到 MR.ERP（``operator.target = mrerp``）：CC 桌面版 payload_contract 同号，旧版诚实拒收（ERR_PAYLOAD_VERSION）
MRERP_OPERATOR_PAYLOAD_VERSION = 18


def target_of(payload) -> str:
    """代录载荷的执行目标：没写（载荷 16 / 17 与以前一样）= Express；写了什么就回什么（认不出的由执行方按「不支持」回执）。"""
    operator = payload.get("operator") if isinstance(payload, dict) else None
    found = operator.get("target") if isinstance(operator, dict) else None
    return str(found or TARGET_EXPRESS)


# 引导录入载荷 21（接口约定 docs/work/2026-11-12-cc-guided-entry-express-coverage.md 第 8 节「代录 × 新物料」，接缝负责人 CC 桌面版窗口）：
# 代录单只可以带这四个行键与下面的到期日（新物料的单位码、存货科目组、分类、允许负库存），带了版本至少 21 照派；其余载荷 21 新键是直写专用，
# 代录单带了服务端不发（拼载荷时报错），CC 桌面版也回 PAYLOAD_INVALID 兜底。与 CC 桌面版 ``payload_contract.OPERATOR_LINE_KEYS`` 相同、
# 是 ``express_rules.push.common.GUIDED_KEYS`` 的子集（测试守着）；本文件保持纯契约不导入写账规则，所以在这里列一份
GUIDED_PAYLOAD_VERSION = 21
OPERATOR_GUIDED_LINE_KEYS = ("unit_code", "acccod", "stkgrp", "negallow")
# 到期日 ``due_date_be``（12-22 主会话定）：代录也收，与直写同一个键、同一份值（佛历 YYMMDD，只有赊购 RR / 赊销 IV 带）；代录按
# 「到期日 − 单据日」填「เครดิต」格并读回核对。旧版 CC 桌面版不收，所以代录单带了它版本至少 27，旧版诚实拒收；没带 = 用对方档的账期（不变）
OPERATOR_DUE_DATE_PAYLOAD_VERSION = 27
OPERATOR_HEADER_KEYS = ("due_date_be",)
# 新对方档的账期天数（对方块 ``payterm``，12-24）：同一个键、同一份值，代录开工前建档时写进新档，已有的档不动。带了它的代录单版本至少 31，
# 旧版 CC 桌面版诚实拒收。它只跟着到期日走（`express_rules.push.common.with_new_party_terms`），所以旧版本来就因 27 领不到的单才会带
OPERATOR_PARTY_TERMS_PAYLOAD_VERSION = 31
OPERATOR_PARTY_KEYS = ("payterm",)
CREDIT_DOCTYPES = ("RR", "IV")
# ``pos``（收银日汇总）、行 ``remarks``（按台号码）代录录不了（`express_operator.limits`）：产品开始前已说明并留下，到这里还带着的不派
_DIRECT_ONLY_HEADER = ("guided", "cash_account", "pos")
# 不是付现金的现购 / 现销用账套里的哪种付款方式（12-24 D-56 直写，同日主会话定代录也做）：代录在 Express 付款页选这一种，存完读回核对。
# 与直写同一个键、同一份答案；旧版 CC 桌面版不会选、见到它就不录，所以带了它版本至少 30
PAY_METHOD_KEY = "pay_method"  # 同 `express_rules.push.pay_method.PAYLOAD_KEY`（测试守着）
PAY_METHOD_PAYLOAD_VERSION = 30
CASH_DOCTYPES = ("HP", "HS")
_DIRECT_ONLY_LINE = ("cost_choice", "cost", "remarks")
_DIRECT_ONLY_PARTY = ("type",)


def _operator_guided_floor(payload: dict, target: str = TARGET_EXPRESS) -> int:
    """代录载荷里载荷 21 新键的检查：带新对方的账期天数 → 31；带到期日 → 27；只带四个行键 → 21；没带 → 0；带了直写专用的新键抛 ValueError（不派）。"""
    dated = any(key in payload for key in OPERATOR_HEADER_KEYS)
    if dated and (target != TARGET_EXPRESS or payload.get("doctype") not in CREDIT_DOCTYPES):
        raise ValueError("due date only goes on a credit purchase or a credit sale entered into Express")
    if any(key in payload for key in _DIRECT_ONLY_HEADER):
        raise ValueError("operator payload carries direct-write keys")
    for block in ("supplier", "customer"):
        if isinstance(payload.get(block), dict) and any(key in payload[block] for key in _DIRECT_ONLY_PARTY):
            raise ValueError("operator payload carries direct-write keys")
    lines = [item for item in payload.get("items") or [] if isinstance(item, dict)]
    if any(key in item for item in lines for key in _DIRECT_ONLY_LINE):
        raise ValueError("operator payload carries direct-write keys")
    if any(isinstance(payload.get(block), dict) and any(key in payload[block] for key in OPERATOR_PARTY_KEYS) for block in ("supplier", "customer")):
        if target != TARGET_EXPRESS or payload.get("doctype") not in CREDIT_DOCTYPES:
            raise ValueError("credit days of a new party only go with a credit purchase or a credit sale entered into Express")
        return OPERATOR_PARTY_TERMS_PAYLOAD_VERSION
    if dated:
        return OPERATOR_DUE_DATE_PAYLOAD_VERSION
    return GUIDED_PAYLOAD_VERSION if any(key in item for item in lines for key in OPERATOR_GUIDED_LINE_KEYS) else 0


def _operator_pay_method(payload: dict, target: str) -> dict:
    """代录载荷里的付款方式 ``{"prefix", "account"}``；没带、或录到 Express 以外的（MR.ERP 没有这一步）回空。不全、单种不对的不派。"""
    way = payload.get(PAY_METHOD_KEY)
    if not way or target != TARGET_EXPRESS:
        return {}
    found = {key: str(way.get(key) or "").strip() for key in ("prefix", "account")} if isinstance(way, dict) else {}
    if payload.get("doctype") not in CASH_DOCTYPES or not all(found.values()) or not found:
        raise ValueError("a payment method only goes on a cash purchase or a cash sale, with its prefix and account")
    return found


PAY_ROUTES = ("cash", "transfer")  # ``operator.pay_route`` 的取值（``menu_choice.pay_route``）
FORM_CHOICE_MAX = 200
# 中途配方外业务选择框的记住答案（``operator.dialog_answers`` = {框指纹: 按钮原文}，CC 桌面版 1.12.23 起读、旧版忽略）：同 CC
# ``draft.dialog_answers`` 的收法——16 位小写十六进制指纹、按钮 1–60 字、最多 50 条
DIALOG_ANSWERS_MAX, DIALOG_BUTTON_MAX = 50, 60


def dialog_answers(value) -> dict:
    if not isinstance(value, dict):
        return {}
    out = {}
    for digest, button in value.items():
        key, text = str(digest or "").strip().lower(), str(button or "").strip()
        if len(key) == 16 and all(c in "0123456789abcdef" for c in key) and 0 < len(text) <= DIALOG_BUTTON_MAX:
            out[key] = text
        if len(out) >= DIALOG_ANSWERS_MAX:
            break
    return out


OPERATOR_VOID = "operator_void"  # 补问卡上【作废】那一题的类（``left_empty``）


def void_of(batch) -> dict:
    """这一张的批次信息里带着的【作废】（``express_operator.left_empty``）：``{"docnum", "computer"}``，没有回空。"""
    found = ((batch or {}).get("void") or {}).get(str((batch or {}).get("doc") or ""))
    return found if isinstance(found, dict) and found.get("docnum") else {}


def for_operator(payload: dict, batch: dict, *, vat_included: bool = False, target: str = TARGET_EXPRESS,
                 form_choice: str = "", pay_route: str = "", dialog_answers_by_digest=None) -> dict:
    """直写载荷 → 代录载荷：加 ``entry_mode = operator`` 与批次信息，版本至少 16（旧版 CC 诚实拒收，不会被当直写写进 DBF）。
    ``batch``：``{"id", "index", "total", "start_at", "doc", "company"}``（第几张从 1 数；``start_at`` 为 0 = 现在开始；``doc`` 是站点上
    这张单的编号，CC 用它当批次里的单据号，页面才对得上是哪一张）。

    ``target``（ADR-026）：``express`` 不写目标键，载荷与以前逐字节相同；``mrerp`` 写 ``operator.target``、版本至少 18。

    Express 子菜单多个候选时（评估 2026-11-05 修法 D，CC 桌面版 1.12.15 起读，旧版忽略，不升版本）：``form_choice`` 是这家这本账套
    这种单记住的菜单文字，``pay_route`` 是按单据付款文字认的 ``cash`` / ``transfer``；空的不写键（载荷与以前逐字节相同），MR.ERP 不带。"""
    if target not in TARGETS:
        raise ValueError("bad operator target")
    way = _operator_pay_method(payload, target)
    if PAY_METHOD_KEY in payload:  # 版本先退回不带它时的数，带它要的 30 由下面的下限定
        payload = {key: value for key, value in payload.items() if key != PAY_METHOD_KEY} | {
            "payload_version": int((payload[PAY_METHOD_KEY] or {}).get("otherwise") or 1)}
    info = {"id": str(batch.get("id") or ""), "index": int(batch.get("index") or 0),
            "total": int(batch.get("total") or 0), "start_at": float(batch.get("start_at") or 0)}
    if batch.get("doc"):
        info["doc"] = str(batch["doc"])[:140]
    if batch.get("company"):
        info["company"] = str(batch["company"])[:140]  # 站点上的公司编号：CC 重启后页面拿它向站点核这一批
    if not info["id"] or info["index"] < 1 or info["total"] < info["index"]:
        raise ValueError("bad operator batch")
    operator = {"batch": info, "vat_included": bool(vat_included)}
    floor = max(OPERATOR_PAYLOAD_VERSION, _operator_guided_floor(payload, target), PAY_METHOD_PAYLOAD_VERSION if way else 0)
    if target != TARGET_EXPRESS:
        operator["target"] = target
        floor = max(floor, MRERP_OPERATOR_PAYLOAD_VERSION)
    else:
        choice = " ".join(str(form_choice or "").split())[:FORM_CHOICE_MAX]
        route = str(pay_route or "").strip().lower()
        if choice:
            operator["form_choice"] = choice
        if route in PAY_ROUTES:
            operator["pay_route"] = route
        answers = dialog_answers(dialog_answers_by_digest)
        if answers:  # 空的不写键：载荷与以前逐字节相同
            operator["dialog_answers"] = answers
        void = void_of(batch).get("docnum")
        if void:  # 人点了【作废】的那张空单号（CC 桌面版 1.12.66 起读，旧版忽略、照旧停下带单号交人）
            operator["void_empty"] = str(void)[:20]
    return {**payload, **({PAY_METHOD_KEY: way} if way else {}), "entry_mode": ENTRY_MODE, "operator": operator,
            "payload_version": max(int(payload.get("payload_version") or 1), floor)}


# 库里存的载荷 JSON 是不是代录的（SQL ``LIKE``，同 :func:`is_operator`）：领单取排头时用，不逐条读载荷
OPERATOR_LIKE = '%"entry_mode"%"operator"%'


def batch_of(payload) -> str:
    """这份代录载荷是哪个任务交的（:func:`for_operator` 的批次号 = 任务号）；不是代录的、认不出的回空串。``payload`` 同 :func:`is_operator`。"""
    import json

    if not is_operator(payload):
        return ""
    found = json.loads(payload) if isinstance(payload, (str, bytes)) else payload
    return str(((found.get("operator") or {}).get("batch") or {}).get("id") or "")


def is_operator(payload) -> bool:
    """这份写账载荷是不是交给代录的（``entry_mode=operator``）。产品据此判一张单归代录：归代录、还没录成的单直写一律不接
    （主会话 10-27）。``payload`` 可以是 dict 或存库的 JSON 文本，认不出按不是。"""
    if isinstance(payload, (str, bytes)):
        import json

        try:
            payload = json.loads(payload or "{}")
        except ValueError:
            return False
    return isinstance(payload, dict) and str(payload.get("entry_mode") or "") == ENTRY_MODE
