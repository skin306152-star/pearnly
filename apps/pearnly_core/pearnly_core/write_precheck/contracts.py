"""「开始前确认」卡片的契约（多产品共用，纯函数；评估 `docs/work/2026-11-04-precheck-card.md` 第 2、3 节）。

产品把一批单逐张判好（每张单要人定的项，字段同共用写账规则 `express_rules.push.choices.resolve` 的 ``needed``，
另带这一项现在的值与来源），交给 :func:`merge` 合成一张卡片：

- **按业务分组**：账套与单据、采购、销售、库存、服务、付款（:data:`GROUPS`，卡片上的顺序）。
- **跨单去重**：同一类、同一归类键（``kind`` + ``subject``）的项只问一次，记下影响哪几张单（``docs``）。
- **三种状态**（:func:`state_of`）：已定（记住的、公司规则、Express 历史、任务默认值、来源单带的码、票面写明、账套设置定的，
  照写，卡片里收进「已定 N 项」可改）；预选（规则、历史次数、已有建议、CC 的提议给了值，要人点「开始」才算数，主会话 11-04 Q2）；
  未定（没有值，排在本组最前；依赖它的单留下，其余照写，不硬拦）。
- 值不在可选范围里（选过的档在 Express 里被删 / 改了）当没有值，不静默换别的（同 `resolve`）。

- **有条件的项**（``when``）：只在另一项最后答成某个值时才成立（例：按预选「走库存」才要问的出库仓、存货对照）；那一项答成别的值，
  它不留单、它的答案不展开（测试机 11-09：选了按服务录入，后面还问从哪个仓库出库）。

卡片点「开始」交回的答案经 :func:`expand` 展开到每张单 ``[{kind, subject, value, label, remember}]``，产品按自己现有的
记法存（记在哪、谁能选都在产品里）。:func:`held_back` / :func:`writable` 算哪些单因未定项留下、哪些照写。

不依赖 Frappe、不读库、不做 IO。
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from pearnly_core.desk import text_search
from pearnly_core.express_rules.contracts import codes as code_rules
from pearnly_core.tax_documents.amounts import money

# ── 业务分组（卡片上的顺序）──
BOOK, PURCHASE, SALES, STOCK, SERVICE, PAYMENT = "book", "purchase", "sales", "stock", "service", "payment"
GROUPS = (BOOK, PURCHASE, SALES, STOCK, SERVICE, PAYMENT)

# ── 三种状态（组内的顺序：未定在前）──
OPEN, PROPOSED, DECIDED = "open", "proposed", "decided"
STATES = (OPEN, PROPOSED, DECIDED)

# ── 值的来源 ──
# 已定：不用问、照写
PINNED = "pinned"                  # 来源单已带编码（ERP 前台从 Express 回读的主档里选的）
TASK_DEFAULT = "task_default"      # 定时任务 / 自动录入规则给的默认：只管这个任务的单，改了不进账套记忆（10-08）
REMEMBERED = "remembered"          # 账套记忆 / 按公司记的
COMPANY_RULE = "company_rule"      # Cowork 公司规则
EXPRESS_HISTORY = "express_history"  # Express 历史一贯（例：同一供应商近 12 个月 ≥3 次同科目）
BOOK_SETTING = "book_setting"      # 账套自己的设置定的（单别默认科目、逐行 VAT、只有一个可用值）
FACE = "face"                      # 票面写明（付款状态 / 方式）
DOCUMENT = "document"              # 这张单上人定的（只管这一张，不记进账套记忆；例：这家平时赊购，这一张现金付的）
DECIDED_SOURCES = frozenset({PINNED, TASK_DEFAULT, REMEMBERED, COMPANY_RULE, EXPRESS_HISTORY, BOOK_SETTING, FACE,
                             DOCUMENT})
# 预选：要人点「开始」才算数
SUGGESTED = "suggested"            # 已有的建议（费用科目建议的第一个）
HISTORY = "history"                # 按使用次数
RULE = "rule"                      # `preselect` 的固定判法
CC = "cc"                          # 直写时 CC 推送带的提议（主会话 11-04 Q4；定时与代录不调模型）
PROPOSED_SOURCES = frozenset({SUGGESTED, HISTORY, RULE, CC})
SOURCES = DECIDED_SOURCES | PROPOSED_SOURCES

# ── 每张单的状态（产品判出的，不是选择项）──
CHECK = "check"                    # 正常：看它的项
UNKNOWN = "unknown"                # 上次写入结果不明：要人核对已入账 / 没入账（流程锁，防重复入账）
FIX_DOC_TYPE = "doc_type"           # 写不了是因为判成借项 / 贷项单：复核卡上改「单据类型」就能写（``review.with_type``，用户 12-22）
FIX_FACE = "face"                   # 写不了只是因为票面缺了几项：复核卡上补了就能写（``review.lacking_cells``，12-28 A10）
FIXES = (FIX_DOC_TYPE, FIX_FACE)
NOT_WRITABLE = "not_writable"      # 写不了：Express 自己也拒（期间外等），卡片只列事实
WAITING = "waiting"                # 等电脑读账套（主档、科目表还没读到），读到后重判，不问人
DOC_STATES = (CHECK, UNKNOWN, NOT_WRITABLE, WAITING)

# ── 等待单在等什么（产品给了才带，事实里的 ``wait``；12-03 B 下半截）──
# 会自己好的：电脑正在读 / 退货原单还没写成，读到后重判，复核卡转圈、LINE 等读完再问；其余要人处理（开电脑、更新 CC 桌面版、
# 换账套…），只列原因、不转圈不重取。不认识的码照样透传、按要人处理。
WAIT_READING = "reading"
WAIT_REFUND = "refund_waiting"
WAIT_OFFLINE = "offline"
WAIT_MISSING = "missing"
WAIT_UPDATE = "update_needed"
WAIT_FAILED = "failed"
WAIT_UNAVAILABLE = "unavailable"
WAIT_NO_WRITER = "no_writer"
SELF_HEALING_WAITS = frozenset({"", WAIT_READING, WAIT_REFUND})
WAIT_MAX = 40


def waits_by_itself(code) -> bool:
    """这种等待会不会自己好（空串 = 产品没细分，按旧口径算在读）。"""
    return str(code or "") in SELF_HEALING_WAITS

# ── 哪一类进哪一组 ──
# party 按方向进采购 / 销售；account 按归类键与方向：``stock:<单别>`` 是库存单科目，销项是收入科目，其余是服务类费用科目
KIND_GROUPS = {
    "account_set": BOOK, "current_book": BOOK, "direction": BOOK, "document_policy": BOOK, "department": BOOK,
    "mrerp_menu": BOOK, "mrerp_default": BOOK,
    # 代录：这家定制过的 Express 菜单里这种单走哪个子菜单命令（归类键 = 单据种类，`express_operator.menu_choice`）
    "operator_form": BOOK,
    # 代录：停在 Express 中途配方外的业务选择框，这份账套这个框（指纹）点哪个钮（CC 桌面版 1.12.23，`express.choices.OPERATOR_DIALOG`）
    "operator_dialog": BOOK,
    "vat": PURCHASE,
    "refund": SALES, "vat_registered": SALES, "exempt_mode": SALES,
    # 库存单写进这份账套的哪一本单据簿（ERP 出入库、调整，`express.stock_entry.STOCK_BOOK`；12-22 前漏登记，判到这一题整张报错）
    "stock_book": STOCK,
    "item": STOCK, "stock_group": STOCK, "goods_posting": STOCK, "location": STOCK,
    "service_vat": SERVICE, "posting_kind": SERVICE,
    "payment": PAYMENT, "receipt": PAYMENT, "pay_method": PAYMENT,
    # 引导式录入第 1 期（覆盖表 docs/work/2026-11-12-cc-guided-entry-express-coverage.md 第 5 节 A 类）：
    # 现购 / 现销的现金或银行科目（G-A2、G-A13）、票面单位对不上物料单位（G-A5）、新物料的名称 · 单位与收起的科目组 / 分类（G-A10）、
    # 出库没有成本基础（G-A11）、明细对不上 / 费用票选了走库存（G-A7）
    "cash_account": PAYMENT,
    "unit": STOCK, "new_item": STOCK, "cost_basis": STOCK,
    "detail": BOOK,
}
# party / new_party / account 按方向与归类键分组（见 group_of）；new_party = 新建对方那一题（G-A8：名称、税号、分店，类型与科目收起）
KINDS = frozenset(KIND_GROUPS) | {"party", "new_party", "account"}
NEW_ITEM = "__new__"  # 存货题「新建」的值（同写账规则 `express_rules.push.choices.NEW`）
NEGALLOW = "negallow"  # 「新建」下面那个「允许负库存」勾选（同 `express_rules.push.new_item_negallow.KIND`）
# 存货题上的标记：这一题的「新建」不是库存品（销售服务行）或写不进 Express（MR.ERP、没接账本），不带上面那个勾选；同写账规则
# `express_rules.push.new_item_negallow.QUESTION_FLAG`（纯契约不导入写账规则，两边相等由 tests/test_express_new_item_negallow.py 守住）
NO_NEGALLOW = "no_negallow"
# 题上的「新建」建在哪个账本里（选项下面那行说明「在 … 新建」）：产品按公司实际接的账本给；不给是 Express（Cowork 与接 Express 的公司）
LEDGER, NO_LEDGER = "ledger", "none"
STOCK_ACCOUNT_PREFIX = "stock:"
# 只管这一张单的类：改了不记住
# 引导式录入：明细对不上怎么录、出库成本、新建对方 / 新物料（建档即定）都只管这一张，不记住（覆盖表 A7、A8、A10、A11）
PER_DOCUMENT_KINDS = frozenset({"posting_kind", "detail", "cost_basis", "new_party", "new_item"})
# 其中答案仍要记下的（键里带单号，等于只管这一张）：后台 / 网页再准备时照用（主会话 11-17 定 C，A7 明细对不上）。不进「记住的选择」
# 清单（Cowork `push.choices.of_sets` 排除；ERP 没有把这份记忆列给人看的清单）
KEPT_PER_DOCUMENT_KINDS = frozenset({"detail", "cost_basis"})
# 允许自己填值的类（引导卡每题末尾「其他」只在这些题出，``guide.build`` 标 ``free``）：值不是从主档里选的（例：出库没有成本基础时
# 填单位成本），答案是填的字本身，不要求在选项里
FREE_KINDS = frozenset({"cost_basis"})
# 能只答给其中一张单的类（答案带 ``doc_id``）：只写那一张自己的、不记住、不合并（主会话 11-05：「按供应商记住照旧是默认，
# 单张的例外 CC 在对话里也能改」）。产品把这一张自己定的列成单独一项，来源 :data:`DOCUMENT`
DOCUMENT_ANSWER_KINDS = frozenset({"payment"})

MAX_DOCUMENTS = 1000               # 一张卡片最多几张单：代录开始前那张是一个月的完整待录清单（同 `express_operator.api.SOURCES_MAX`）
MAX_ANSWERS = MAX_DOCUMENTS * 10   # 一次交回几条答案：每张单各有好几项要定时也交得完
SMALL_LIST = 20                    # 可选值超过这么多条的项不在卡片里给 options，只给预选值与搜索类型（服务端分页）
SUBJECT_MAX = 1000                 # 同 Cowork 账套记忆的归类键上限（`push/choices.record`）
LABEL_MAX = 200
VALUE_MAX = 200

# ── 答案出错的原因码（交回页面，页面按码出文案）──
ERR_UNKNOWN_KEY = "precheck.unknown_key"
ERR_DUPLICATE_KEY = "precheck.duplicate_key"
ERR_EMPTY_VALUE = "precheck.empty_value"
ERR_NOT_OFFERED = "precheck.value_not_offered"
ERR_TOO_MANY = "precheck.too_many_answers"
ERR_NOT_PER_DOCUMENT = "precheck.not_per_document"  # 这一类不能只答给一张单（不在 DOCUMENT_ANSWER_KINDS），或这张单不在这一项里


class PrecheckError(ValueError):
    """产品交来的数据不合契约（类、归类键、单号不对）：是程序错，不是要人选的事。"""


def item_key(kind: str, subject: str) -> str:
    """一项的稳定编号（页面拿它回答）：同一类、同一归类键得到同一个，跨请求、跨设备一致。"""
    raw = json.dumps([str(kind), str(subject)], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def group_of(kind: str, subject: str = "", direction: str = "") -> str:
    """这一类进哪一组。不认得的类抛 :class:`PrecheckError`（新加一类要同时登记分组）。"""
    if kind in ("party", "new_party"):
        return SALES if direction == "sales" else PURCHASE
    if kind == "account":
        if str(subject or "").startswith(STOCK_ACCOUNT_PREFIX):
            return STOCK
        return SALES if direction == "sales" else SERVICE
    if kind not in KIND_GROUPS:
        raise PrecheckError(f"unknown kind: {kind!r}")
    return KIND_GROUPS[kind]


def _codes(options) -> Optional[set]:
    if not isinstance(options, (list, tuple)) or not options:
        return None
    return {str(option.get("code") or "").strip() for option in options if isinstance(option, Mapping)}


def _text(value, limit) -> str:
    return str(value if value is not None else "").strip()[:limit]


def normalize_item(raw: Mapping[str, Any], direction: str = "") -> Dict[str, Any]:
    """产品交来的一项 → 卡片里的一项（还没合并）。

    入：``{kind, subject, label?, value?, value_label?, source?, options?, search?, direction?, title_key?}``。
    ``options``：``[{code, name?, ...}]``，给了就是可选范围；``search``：可选范围太大时页面去服务端搜（例如 ``accounts`` /
    ``products``），值不在 ``options`` 里也不算错。"""
    if not isinstance(raw, Mapping):
        raise PrecheckError("item must be a mapping")
    kind = str(raw.get("kind") or "").strip()
    subject = raw.get("subject")
    if kind not in KINDS:
        raise PrecheckError(f"unknown kind: {kind!r}")
    if not isinstance(subject, str) or not subject or len(subject) > SUBJECT_MAX:
        raise PrecheckError(f"bad subject for {kind}")
    direction = str(raw.get("direction") or direction or "")
    source = str(raw.get("source") or "").strip()
    if source and source not in SOURCES:
        raise PrecheckError(f"unknown source: {source!r}")
    value = _text(raw.get("value"), VALUE_MAX)
    options = [dict(option) for option in raw.get("options") or () if isinstance(option, Mapping)]
    codes = _codes(options)
    if value and codes is not None and value not in codes and not raw.get("search"):
        value, source = "", ""  # 选过的值不在可选范围里（被删 / 改了）：当没选过，不静默换别的
    if not value:
        source = ""
    item = {"key": item_key(kind, subject), "kind": kind, "subject": subject,
            "group": group_of(kind, subject, direction), "label": _text(raw.get("label"), LABEL_MAX),
            "value": value, "value_label": _text(raw.get("value_label"), LABEL_MAX) if value else "",
            "source": source}
    item["state"] = state_of(item)
    item["remember"] = (kind not in PER_DOCUMENT_KINDS or kind in KEPT_PER_DOCUMENT_KINDS) and source not in (TASK_DEFAULT, DOCUMENT)
    if options:
        # 预选 / 已定的值标「推荐」并排第一（卡片照 Claude Code 的提问卡片，推荐项在第一个，主会话 11-05）；``note`` 是这个
        # 选项的依据（一句话，产品给的照带）
        if value:
            options = ([{**option, "recommended": True} for option in options if str(option.get("code") or "") == value]
                       + [option for option in options if str(option.get("code") or "") != value])
        item["options"] = options
    if raw.get("search"):
        item["search"] = _text(raw.get("search"), 40)
    if raw.get("record_subject"):
        item[PER_TICKET] = True  # 答案逐张记在各自的票上（同税号几个对方档）：选项不同的不并（:func:`_apart`）
    if raw.get(NO_NEGALLOW):
        item[NO_NEGALLOW] = True  # 「新建」下面不带「允许负库存」勾选（建出来不是库存品 / 写不进 Express，12-18、12-19）
    if raw.get(LEDGER):
        item[LEDGER] = _text(raw.get(LEDGER), 20)
    if raw.get("title_key"):
        # 题目标题的词条键（缺省按种类 ``guide.q.<kind>``）：同一种类在一张卡上问两件不同的事时产品给自己的说法（12-04：ERP 收单
        # 记录这一行记成哪个 ERP 物料 vs 账本那边这一行对应哪个物料，原来都叫「物料」）
        item["title_key"] = _text(raw.get("title_key"), 60)
    when = raw.get("when")
    if when is not None:
        item["when"] = _when(when)
    context = _context(raw.get("context"))
    if context:
        item["context"] = context
    if raw.get("drives"):
        # 源题（车 2，12-18）：它定了，后面才判得出别的项（ERP 收单记录的付款 / 行 / 仓、Cowork 判不出的方向）；值不能一一列成
        # ``when``（物料是大列表、不预选）。CC 引导卡上点了它就按暂答再判一次（`assistant.guide.documents.peek`），新项就地补在同一张卡
        item["drives"] = True
    return item


def asked(item: Mapping[str, Any], options: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """要人选的一项 → 网页弹窗 / 代录预检回包里的一项（``needed``，Cowork 与 ERP 共用这一个出口，12-19 真机 1-6）。

    产品组好的题**整份透传**：描述句与题名靠的 ``context``、同税号几个档的 ``record_subject``、``search``、``non_stock`` 以及以后
    再加的格都原样带出，不在各入口另抄一份字段清单（12-19：ERP 只抄了 7 格，提问重做加的 ``context`` / ``record_subject`` 没带出，
    弹窗标题退回「Express」、题名没有「品名 · 数量 × 单价」）。只换上这一项能选的全部值 ``options``，补上预选 ``current``
    （卡片项的 ``value``；本来就带 ``current`` 的照旧），``label`` 缺省空串；没有预选时不带 ``value_label``。"""
    out = dict(item)
    out["label"] = str(item.get("label") or "")
    out["options"] = list(options)
    out["current"] = str(item.get("value") or item.get("current") or "")
    if out["current"] and item.get("value_label"):
        out["value_label"] = str(item["value_label"])
    else:
        out.pop("value_label", None)
    return out


def _context(raw) -> Optional[Dict[str, Any]]:
    """题目上下文（`express_rules.push.question_context`，提问重做 12-16）：哪张票、哪一行、问什么、管多久。只留已知的几格、截长。"""
    if not isinstance(raw, Mapping):
        return None
    doc = raw.get("doc") if isinstance(raw.get("doc"), Mapping) else {}
    line = raw.get("line") if isinstance(raw.get("line"), Mapping) else None
    out: Dict[str, Any] = {"doc": {key: _text(doc.get(key), 300 if key == "original" else 140)
                                   for key in ("number", "party", "direction", "original") if doc.get(key)},
                           "ask": _text(raw.get("ask"), 40), "scope": _text(raw.get("scope"), 20)}
    if raw.get("why"):
        out["why"] = _text(raw.get("why"), 60)  # 描述句词条键（用户 12-17）
    if line:
        out["line"] = {"name": _text(line.get("name"), LABEL_MAX), "qty": _text(line.get("qty"), 30),
                       "price": _text(line.get("price"), 30), "row": int(line.get("row") or 0),
                       "same_name": int(line.get("same_name") or 0)}
    return out


_MARKER = re.compile(r"^(@[a-z_]+|__[a-z_]+__)$")  # 系统标记码（散客 @any、新建 __new__），同前端 `isMarkerCode`


def shown_code(option: Mapping[str, Any]) -> str:
    """一个选项写给人看的编码（CC 卡片与 LINE 同一条）：带 ``ref`` 的写它（ERP 客户交的是自己的记录号，``ref`` 是 Express 客户编码，没有就空），
    否则写 code（Cowork 交的就是 Express 编码）；标记码（``@any``）、与名称相同的、名称已经以它开头的（MR.ERP 的
    「2120-01 · 应付账款」）不写，回空（D-110、D-135、D-136）；同前端 `optionLabel`。"""
    code, name = str((option["ref"] if "ref" in option else option.get("code")) or "").strip(), str(option.get("name") or "")
    return "" if code == name or name.startswith(code + " ") or _MARKER.match(code) else code


def entry_number(entry, typed) -> Optional[str]:
    """选项上「选它还要填一个数」（``entry``，例：单位题「填换算」、成本题「填单位成本」）填的数 → 规整后的数字串；不合回 None。

    数按票面金额那套读（``tax_documents.amounts.money``：逗号、฿、会计括号负数）；要是有限数，合 ``min_exclusive``（大于）/
    ``min``（不小于）。``entry`` 不是数字输入的一律不合。CC 引导卡核答案、共用记答、LINE 出题器同用这一条。"""
    if not isinstance(entry, Mapping) or entry.get("input", "number") != "number":
        return None
    amount = money(" ".join(str(typed or "").split()))
    if amount is None or not amount.is_finite():
        return None
    if entry.get("min_exclusive") not in (None, "") and not amount > Decimal(str(entry["min_exclusive"])):
        return None
    if entry.get("min") not in (None, "") and amount < Decimal(str(entry["min"])):
        return None
    return format(amount, "f")


def _entry_codes(item: Mapping[str, Any]) -> set:
    return {str(option.get("code") or "").strip() for option in item.get("options") or ()
            if isinstance(option, Mapping) and isinstance(option.get("entry"), Mapping)}


def entry_answer(options, value) -> Optional[str]:
    """答案「码:数」：码是带 ``entry`` 的选项、数合 :func:`entry_number` → 规整后的「码:数」；否则 None（不带 entry 的码带数也是 None）。"""
    code, sep, typed = str(value or "").strip().partition(":")
    if not sep:
        return None
    option = next((option for option in options or () if isinstance(option, Mapping)
                   and str(option.get("code") or "").strip() == code.strip() and isinstance(option.get("entry"), Mapping)), None)
    if option is None:
        return None
    found = entry_number(option["entry"], typed)
    return None if found is None else f"{code.strip()}:{found}"


def _when(raw) -> Dict[str, Any]:
    """``{kind, subject, value}``（产品交来的：另一项的类与归类键、要它答成的值）→ ``{key, value}``。
    等几项的（12-22）``{kind, subjects, value?}`` → ``{keys, value?}``：都答完、其中有一项答成 ``value`` 才成立；没有 ``value`` = 都答完就成立。"""
    if not isinstance(raw, Mapping) or str(raw.get("kind") or "") not in KINDS:
        raise PrecheckError("bad condition")
    if "subjects" in raw:
        subjects = raw["subjects"]
        if not isinstance(subjects, (list, tuple)) or not subjects \
                or any(not isinstance(one, str) or not one or len(one) > SUBJECT_MAX for one in subjects):
            raise PrecheckError("bad condition")
        value = _text(raw.get("value"), VALUE_MAX)
        return {"keys": [item_key(str(raw["kind"]), one) for one in dict.fromkeys(subjects)], **({"value": value} if value else {})}
    subject, value = raw.get("subject"), _text(raw.get("value"), VALUE_MAX)
    if not isinstance(subject, str) or not subject or len(subject) > SUBJECT_MAX or not value:
        raise PrecheckError("bad condition")
    return {"key": item_key(str(raw["kind"]), subject), "value": value}


def when_keys(when: Mapping[str, Any] | None) -> List[str]:
    """条件等的是哪几项（``{key, value}`` 或 ``{keys, value?}``）；没有条件回空。"""
    return list(when.get("keys") or ([when["key"]] if when.get("key") else [])) if when else []


def when_holds(when: Mapping[str, Any], values: Sequence[str]) -> bool:
    """等的那几项此刻的值（空串 = 还没定）让条件成立没有：都定了，且有一项是要的那个值（没写要哪个值的，都定了就成立）。"""
    return all(values) and (not when.get("value") or when["value"] in values)


def _either(conditions: Sequence[Mapping[str, Any] | None]) -> Dict[str, Any] | None:
    """几张票并成一题、各等各的物料题（12-22 用户：费用科目题都等物料题答完）：等的取并集，都答完、有一张用得上就问。有一张不用等的
    （它现在就要问）整题直接问，回 None——拿其中一张的条件管住别的几张会漏问（12-22 审查）。"""
    if not all(conditions):
        return None
    if all(one == conditions[0] for one in conditions):
        return dict(conditions[0])
    values = {str(one.get("value") or "") for one in conditions}
    value = next(iter(values)) if len(values) == 1 else ""
    return {"keys": list(dict.fromkeys(key for one in conditions for key in when_keys(one))), **({"value": value} if value else {})}


def applies(item: Mapping[str, Any], by_key: Mapping[str, Mapping[str, Any]],
            answers: Iterable[Mapping[str, Any]] = ()) -> bool:
    """这一项此刻成不成立：没有 ``when`` 的总成立；有的看它依赖的那一项最后的值（答了按答的，没答按它现在的值）。依赖的项不在卡片上
    （别的单判出的、已经不在）当成立，宁可多问一项。"""
    when = item.get("when")
    if not when:
        return True
    waits = [key for key in when_keys(when) if key in by_key]
    if not waits:
        return True
    given: Dict[str, str] = {}
    for answer in answers or ():
        if isinstance(answer, Mapping) and not _text(answer.get("doc_id"), 200) and str(answer.get("value") or "").strip():
            given.setdefault(str(answer.get("key") or ""), _text(answer.get("value"), VALUE_MAX))
    return when_holds(when, [given.get(key) or str(by_key[key].get("value") or "") for key in waits])


def state_of(item: Mapping[str, Any]) -> str:
    """已定 / 预选 / 未定。有值但来源不明的按预选算（宁可让人看一眼，不当已定照写）。"""
    if not str(item.get("value") or "").strip():
        return OPEN
    return DECIDED if item.get("source") in DECIDED_SOURCES else PROPOSED


_RANK = {DECIDED: 0, PROPOSED: 1, OPEN: 2}


def _pick(candidates: List[Dict[str, Any]]) -> Dict[str, Any]:
    """同一项在几张单上给的值不一样时取哪个：状态最强的（已定 > 预选 > 未定）；同状态取出现最多的值；再同取先出现的。"""
    best = min(_RANK[candidate["state"]] for candidate in candidates)
    pool = [candidate for candidate in candidates if _RANK[candidate["state"]] == best]
    counts = Counter(candidate["value"] for candidate in pool)
    top = max(counts.values())
    return next(candidate for candidate in pool if counts[candidate["value"]] == top)


def _doc_id(raw) -> str:
    doc_id = raw.get("doc_id") if isinstance(raw, Mapping) else None
    if not isinstance(doc_id, str) or not doc_id.strip():
        raise PrecheckError("document without doc_id")
    return doc_id.strip()


def _fact(doc: Mapping[str, Any], doc_id: str) -> Dict[str, Any]:
    fact = {"doc_id": doc_id, "reason": _text(doc.get("reason"), LABEL_MAX)}
    if doc.get("reason_text"):
        # 产品给的那一句（已按本轮语言翻好；原因码在共用原因表里没有词条时卡上就靠它说清，12-14 拼车补验 P2：缺单号只剩「无法写入」）
        fact["reason_text"] = _text(doc.get("reason_text"), LABEL_MAX)
    for field in ("ref", "party"):
        if doc.get(field):
            fact[field] = _text(doc.get(field), LABEL_MAX)
    if isinstance(doc.get("record"), str) and doc.get("record"):
        fact["record"] = doc["record"]
    if doc.get("fix") in FIXES:
        fact["fix"] = doc["fix"]
    if doc.get("fix") == FIX_FACE:
        fact["cells"] = [str(cell) for cell in doc.get("cells") or ()]
    if isinstance(doc.get("wait"), str) and doc.get("wait").strip():
        fact["wait"] = doc["wait"].strip()[:WAIT_MAX]
    return fact


PER_TICKET = "_per_ticket"  # 只在合卡时用，不带进卡片


def _apart(found: Dict[str, List[Dict[str, Any]]], order: List[str]) -> List[str]:
    """逐张记答案的题（:data:`PER_TICKET`），几张票的可选项不一样时按可选项分成几题（12-28 D-150：并成一题只列得出一张的选项，选了另一张
    没有的，整批答案被拒；只列共有的又会只剩「新建」，把人引去建重复的档）。键带可选项的指纹，重判一次还是同一个。改 ``found``、回新的次序。"""
    keys: List[str] = []
    for key in order:
        variants: Dict[str, List[Dict[str, Any]]] = {}
        for item in found[key]:
            codes = _codes(item.get("options")) if item.pop(PER_TICKET, False) and not item.get("search") else None
            variants.setdefault("\0".join(sorted(codes or ())), []).append(item)
        if len(variants) > 1:
            for codes, items in variants.items():
                own = f"{key}-{hashlib.sha256(codes.encode('utf-8')).hexdigest()[:8]}"
                found[own] = [{**item, "key": own} for item in items]
                keys.append(own)
        else:
            keys.append(key)
    return keys


# 答案不分账套的几类：选哪本账套本身、公司是不是增值税登记户、票是买是卖、这类单据录不录、这家公司的商品单走不走库存
ONE_FOR_ALL_BOOKS = frozenset({"account_set", "current_book", "vat_registered", "direction", "document_policy", "goods_posting"})


def _by_book(checked: Sequence[Tuple[Dict[str, Any], Mapping[str, Any]]]) -> None:
    """一张卡里的单分属几本账套：答案按账套记、可选项也各是各的，同一题按账套分开问（12-30：并成一题只列得出一本的选项，答案却两本都记）。
    键与它等的那几项的键都带上账套的指纹，重判一次还是同一个；只有一本的不动；没说写进哪本的
    （还没定）不算一本，也不带。分开的题带上账套名 ``book``，题目上看得出问的是哪本。改各项。"""
    if len({_target_key(target) for _item, target in checked if target.get("account_set")}) < 2:
        return
    shared = {item["key"] for item, _target in checked if item["kind"] in ONE_FOR_ALL_BOOKS}
    for item, target in checked:
        if not target.get("account_set"):
            continue
        mark = hashlib.sha256("\0".join(_target_key(target)).encode("utf-8")).hexdigest()[:8]

        def own(key):
            return key if key in shared else f"{key}-{mark}"

        if item["key"] not in shared:
            item["key"] = own(item["key"])
            item["book"] = _text(target.get("account_set_title"), LABEL_MAX)
        when = item.get("when")
        if when:
            item["when"] = {**when, **({"keys": [own(key) for key in when["keys"]]} if when.get("keys") else {"key": own(when["key"])})}


def _target_key(target: Mapping[str, Any]) -> Tuple[str, str]:
    return str(target.get("connection") or ""), str(target.get("account_set") or "")


def merge(docs: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """一批单 → 一张卡片。

    入：``[{doc_id, state?, reason?, ref?, party?, record?, wait?, direction?, target?, items?: [...]}]``（``state`` 缺省 ``check``；
    ``wait``：等待单在等什么，见 :data:`SELF_HEALING_WAITS`；
    ``target``：这张单写进哪份账套，字段同代录预检的写入目标 ``{connection, connection_title, account_set,
    account_set_title, account_set_path}``）。
    出：``{groups: [{group, items}], unknown, not_writable, waiting, ready, targets, counts}``：
    - ``groups`` 只含有项的组，按 :data:`GROUPS` 排；组内按 未定 → 预选 → 已定、再按名称；
    - 每项 ``{key, kind, subject, group, label, value, value_label, source, state, remember, docs, options?, search?}``；
    - ``ready``：没有未定、预选项的单（只剩已定的，照写）；
    - ``targets``：按（连接，账套）合并，带 ``count``；
    - ``counts``：``{open, proposed, decided}`` 各几项。"""
    if len(docs) > MAX_DOCUMENTS:
        raise PrecheckError("too many documents")
    seen: set = set()
    found: Dict[str, List[Dict[str, Any]]] = {}
    order: List[str] = []
    facts: Dict[str, List[Dict[str, Any]]] = {UNKNOWN: [], NOT_WRITABLE: [], WAITING: []}
    checked: List[str] = []
    targets: Dict[Tuple[str, str], Dict[str, Any]] = {}
    refs: Dict[str, str] = {}
    asked_in: List[Tuple[Dict[str, Any], Mapping[str, Any]]] = []   # （一项, 它那张单写进哪本）
    for doc in docs:
        doc_id = _doc_id(doc)
        if doc_id in seen:
            raise PrecheckError(f"duplicate document: {doc_id}")
        seen.add(doc_id)
        refs[doc_id] = str(doc.get("ref") or "").strip()
        state = str(doc.get("state") or CHECK)
        if state not in DOC_STATES:
            raise PrecheckError(f"unknown document state: {state!r}")
        target = doc.get("target")
        if isinstance(target, Mapping) and target.get("account_set"):
            entry = targets.setdefault(_target_key(target), {**{k: v for k, v in target.items() if k != "count"},
                                                             "count": 0})
            entry["count"] += 1
        if state != CHECK:
            facts[state].append(_fact(doc, doc_id))
            continue
        checked.append(doc_id)
        for raw in doc.get("items") or ():
            item = normalize_item(raw, str(doc.get("direction") or ""))
            item["doc_id"] = doc_id
            asked_in.append((item, target if isinstance(target, Mapping) else {}))
    _by_book(asked_in)
    for item, _target in asked_in:
        if item["key"] not in found:
            order.append(item["key"])
        found.setdefault(item["key"], []).append(item)
    items: List[Dict[str, Any]] = []
    pending_docs: set = set()
    for key in _apart(found, order):
        candidates = found[key]
        chosen = dict(_pick(candidates))
        chosen.pop("doc_id", None)
        docs_of = []
        for candidate in candidates:
            if candidate["doc_id"] not in docs_of:
                docs_of.append(candidate["doc_id"])
        chosen["docs"] = docs_of
        # 这一项涉及的单号（题目上写，看得出问的是哪张：12-04 真机代录开始卡「明细 · 对方」看不出是哪张旧单）
        chosen["refs"] = [refs[doc_id] for doc_id in docs_of if refs.get(doc_id)]
        if len(docs_of) > 1 and chosen.get("context"):
            # 几张票并成一题：单号看 ``refs``，各张的数量单价不同，只留品名（提问重做 12-16）
            context = dict(chosen["context"])
            kept = ("party", "direction") if context.get("scope") in ("party", "batch") else ("direction",)  # 按账套记的几张对方不一定同
            context["doc"] = {key: value for key, value in context.get("doc", {}).items() if key in kept}
            if context.get("line"):
                context["line"] = {"name": context["line"].get("name", "")}
            chosen["context"] = context
        chosen.setdefault("label", "")
        if not chosen["label"]:
            chosen["label"] = next((c["label"] for c in candidates if c["label"]), "")
        when = _either([c.get("when") for c in candidates])   # 几张票并成一题（同一家供应商的整单费用科目）：各等各的取并集
        chosen.pop("when", None)
        if when:
            chosen["when"] = when
        if any(c.get("drives") for c in candidates):
            chosen["drives"] = True
        if "options" not in chosen:
            options = next((c["options"] for c in candidates if c.get("options")), None)
            if options:
                chosen["options"] = options
        if chosen["state"] != DECIDED:
            pending_docs.update(docs_of)
        items.append(chosen)
    groups = []
    for group in GROUPS:
        # 同一行的仓库排在物料后面（12-22：点了物料当场补出仓，排到前面人会漏看；原来按编号的散列排，谁先谁后不定）
        # 对方档排在本组第一（12-14：它是这张票的对方主档，后面的付款、科目、存货有的按对方记，先定对方）
        members = sorted((item for item in items if item["group"] == group),
                         key=lambda item: (item["kind"] != "party", STATES.index(item["state"]), item["label"].casefold(),
                                           item["kind"] == "location", item["key"]))
        if members:
            groups.append({"group": group, "items": members})
    counts = Counter(item["state"] for item in items)
    return {"groups": groups, "unknown": facts[UNKNOWN], "not_writable": facts[NOT_WRITABLE],
            "waiting": facts[WAITING], "ready": [doc_id for doc_id in checked if doc_id not in pending_docs],
            "targets": list(targets.values()), "counts": {state: counts.get(state, 0) for state in STATES}}


REFS_SHOWN = 3  # 题目上最多写几张单号（再多的写「…」）


def shown_label(item: Mapping[str, Any]) -> str:
    """题目上的说明：这一项涉及的单号（最多 :data:`REFS_SHOWN` 张）· 原来的说明（对方名等）· 哪本账套（分属几本才有）。只拼现有字段；``label`` 本身不改
    （答案照它记）。"""
    refs = [str(ref) for ref in item.get("refs") or () if ref]
    shown = ", ".join(refs[:REFS_SHOWN]) + ("…" if len(refs) > REFS_SHOWN else "")
    return " · ".join(part for part in (shown, str(item.get("label") or ""), str(item.get("book") or "")) if part)


def items_of(card: Mapping[str, Any]) -> List[Dict[str, Any]]:
    return [item for group in card.get("groups") or () for item in group.get("items") or ()]


def needs_card(card: Mapping[str, Any]) -> bool:
    """直写要不要出卡片（主会话 11-04 Q1）：有预选、未定的项，或有结果不明的单才出；全部已定就直接写。
    代录的开始卡不看这个，一直出。"""
    return bool(card.get("unknown")) or any(item["state"] != DECIDED for item in items_of(card))


def defaults(card: Mapping[str, Any]) -> List[Dict[str, str]]:
    """照预选全部接受时的答案（卡片初始值、LINE「ยืนยัน」一键确认用）：只含预选项，未定项没有值不在内，已定项不用答。"""
    return [{"key": item["key"], "value": item["value"]} for item in items_of(card) if item["state"] == PROPOSED]


def expand(card: Mapping[str, Any], answers: Iterable[Mapping[str, Any]]
           ) -> Tuple[Dict[str, List[Dict[str, Any]]], List[Dict[str, str]]]:
    """卡片交回的答案 ``[{key, value, doc_id?}]`` → ``({doc_id: [{kind, subject, value, label, remember, document?}]}, errors)``。

    答案可以改已定项（卡片上「已定」可改）。值要在这一项的可选范围里（给了 ``options`` 且没有 ``search`` 时）；例外两种：
    选项带 ``entry`` 的答「码:数」（:func:`entry_answer`，展开成规整后的「码:数」），:data:`FREE_KINDS` 的题答自己填的字。
    带 ``doc_id`` 的只展开到那一张（这一类要在 :data:`DOCUMENT_ANSWER_KINDS`、这张单要在这一项里），记成 ``document: True``、
    ``remember: False``：产品只写那一张自己的；来源是 :data:`DOCUMENT` 的项（这张单上人定的）作答同样只写那一张。
    出错的答案逐条回 ``{key, code}``，不展开；其余照展开（调用方决定整批拒还是部分收）。"""
    answers = list(answers or ())
    errors: List[Dict[str, str]] = []
    if len(answers) > MAX_ANSWERS:
        return {}, [{"key": "", "code": ERR_TOO_MANY}]
    by_key = {item["key"]: item for item in items_of(card)}
    seen: set = set()
    result: Dict[str, List[Dict[str, Any]]] = {}
    for answer in answers:
        key = str((answer or {}).get("key") or "") if isinstance(answer, Mapping) else ""
        item = by_key.get(key)
        if item is None:
            errors.append({"key": key, "code": ERR_UNKNOWN_KEY})
            continue
        one = _text(answer.get("doc_id"), 200)
        if one and (item["kind"] not in DOCUMENT_ANSWER_KINDS or one not in item["docs"]):
            errors.append({"key": key, "code": ERR_NOT_PER_DOCUMENT})
            continue
        if (key, one) in seen:
            errors.append({"key": key, "code": ERR_DUPLICATE_KEY})
            continue
        seen.add((key, one))
        value = _text(answer.get("value"), VALUE_MAX)
        if not value:
            errors.append({"key": key, "code": ERR_EMPTY_VALUE})
            continue
        codes = _codes(item.get("options"))
        if codes is not None:
            value = code_rules.choose(value, codes)  # 复述时空白变了的编码换回选项里的原样
        entered = entry_answer(item.get("options"), value) if codes is not None else None
        if entered is not None:
            value = entered
        elif codes is not None and not item.get("search") and (value not in codes or value in _entry_codes(item)) \
                and item["kind"] not in FREE_KINDS:
            errors.append({"key": key, "code": ERR_NOT_OFFERED})  # 带 entry 的选项只答码、不带数也不收
            continue
        if not applies(item, by_key, answers):
            continue  # 依赖的那一项答成了别的值：这一项不成立，答了也不展开（不算错）
        document = bool(one) or item["source"] == DOCUMENT
        # 存货题答「新建」时卡上紧跟的「允许负库存」勾选（12-17）：随这一题交来（``negallow`` Y / N），展开成同归类键的一项，
        # 产品按「配上同一批的新建」记（`new_item_negallow.split_answers`）
        tick = _negallow_tick(answer) if item["kind"] == "item" and value == NEW_ITEM and not item.get(NO_NEGALLOW) else ""
        for doc_id in ([one] if one else item["docs"]):
            row = {"kind": item["kind"], "subject": item["subject"], "value": value, "label": item["label"],
                   "remember": item["remember"] and not document}
            if document:
                row["document"] = True
            result.setdefault(doc_id, []).append(row)
            if tick:
                result[doc_id].append({"kind": NEGALLOW, "subject": item["subject"], "value": tick,
                                       "label": item["label"], "remember": row["remember"]})  # 同它那道存货题记不记
    return result, errors


def _negallow_tick(answer) -> str:
    """答案上带的「允许负库存」勾选（Y / N，别的当没带）；没带这一键不导入写账规则（纯契约，替身测试也能跑）。"""
    if NEGALLOW not in answer:
        return ""
    from pearnly_core.express_rules.push import new_item_negallow

    return new_item_negallow.answered(answer.get(NEGALLOW))


def _answered(answers) -> set:
    """答了的 ``(key, doc_id)``；不带 ``doc_id`` 的（整项都答了）记 ``(key, "")``。"""
    return {(str(answer.get("key") or ""), _text(answer.get("doc_id"), 200)) for answer in answers or ()
            if isinstance(answer, Mapping) and str(answer.get("value") or "").strip()}


def held_back(card: Mapping[str, Any], answers: Iterable[Mapping[str, Any]] = ()) -> List[str]:
    """答了这些以后，还因为未定项留下的单（有未定项没答）。预选项没答也照预选写，不留。只答给其中一张的，别的几张照旧留下。"""
    answers = list(answers or ())
    answered = _answered(answers)
    by_key = {item["key"]: item for item in items_of(card)}
    held: List[str] = []
    for item in items_of(card):
        if item["state"] != OPEN or (item["key"], "") in answered or not applies(item, by_key, answers):
            continue
        held.extend(doc_id for doc_id in item["docs"] if doc_id not in held and (item["key"], doc_id) not in answered)
    return held


def writable(card: Mapping[str, Any], answers: Iterable[Mapping[str, Any]] = ()) -> List[str]:
    """点「开始」后照写的单：判过的单里去掉留下的（结果不明、写不了、等电脑的本来就不在内）。顺序同卡片里先出现的。"""
    held = set(held_back(card, answers))
    docs: List[str] = list(card.get("ready") or ())
    for item in items_of(card):
        docs.extend(doc_id for doc_id in item["docs"] if doc_id not in docs)
    return [doc_id for doc_id in docs if doc_id not in held]


def preview(card: Mapping[str, Any], limit: int = 4) -> Dict[str, Any]:
    """卡片的摘要（LINE 识别后那张卡上几行用）：前 ``limit`` 个没定下的项（未定在前）``{label, value, value_label, state}``，
    其余合成 ``more``（几项）。"""
    rows = [item for item in items_of(card) if item["state"] != DECIDED]
    rows.sort(key=lambda item: STATES.index(item["state"]))
    shown = [{"label": item["label"], "value": item["value"], "value_label": item["value_label"], "state": item["state"]}
             for item in rows[:max(0, int(limit))]]
    return {"rows": shown, "more": max(0, len(rows) - len(shown))}


# 账套里的对方档打字找时认的键（编码、名称、税号、分店号）；科目、物料只认编码与名称
PARTY_SEARCH_KEYS = ("code", "name", "tax_id", "branch")


def searched(rows, needle: str, party: bool = False) -> list:
    """大列表打字过滤（Cowork 引导卡 / LINE 与两产品网页弹窗同一份）：对方按 :data:`PARTY_SEARCH_KEYS`，科目、存货按编码与名称；
    几个词怎么算同全部搜索框（`desk.text_search`：都要有、不论先后，顺序对的在前）。空的原样回。"""
    return searched_similar(rows, needle, party)[0]


def searched_similar(rows, needle: str, party: bool = False) -> tuple:
    """同 :func:`searched`，另带「是不是都靠容错字才对上」（LINE 写「名称相近」用，D-141）。"""
    keys = PARTY_SEARCH_KEYS if party else ("code", "name")
    return text_search.picked(rows, needle, lambda row: [row.get(key) for key in keys])


def search_order(rows, needle: str) -> List[Dict[str, Any]]:
    """大列表打字查找的结果顺序（两产品同一份，12-19 真机：LINE 费用科目题打「5」，前 12 条是 11-05-xx 而不是 5 字头）：编码以打的字开头的
    在前，再是编码里包含的，最后是只有名称对上的；同一档内照原顺序。``needle`` 已规整（去空白、不分大小写）。"""
    needle = str(needle or "")
    if not needle:
        return list(rows)

    def rank(row):
        code = str(row.get("code") or "").casefold()
        return 0 if code.startswith(needle) else 1 if needle in code else 2

    return sorted(rows, key=rank)


__all__ = ["REFS_SHOWN", "shown_code", "shown_label", "BOOK", "BOOK_SETTING", "CC", "CHECK", "COMPANY_RULE", "DECIDED", "DECIDED_SOURCES", "DOCUMENT", "DOCUMENT_ANSWER_KINDS", "DOC_STATES",
           "ERR_DUPLICATE_KEY", "ERR_EMPTY_VALUE", "ERR_NOT_OFFERED", "ERR_NOT_PER_DOCUMENT", "ERR_TOO_MANY", "ERR_UNKNOWN_KEY",
           "EXPRESS_HISTORY", "FACE", "FREE_KINDS", "GROUPS", "HISTORY", "KINDS", "KIND_GROUPS", "MAX_ANSWERS", "MAX_DOCUMENTS",
           "KEPT_PER_DOCUMENT_KINDS", "NOT_WRITABLE", "OPEN", "PAYMENT", "PER_DOCUMENT_KINDS", "PINNED", "PROPOSED", "PROPOSED_SOURCES",
           "PURCHASE", "PrecheckError", "REMEMBERED", "RULE", "SALES", "SERVICE", "SMALL_LIST", "SOURCES", "STATES", "STOCK",
           "STOCK_ACCOUNT_PREFIX", "SUGGESTED", "TASK_DEFAULT", "UNKNOWN", "WAITING", "asked", "WAIT_FAILED", "WAIT_MISSING", "WAIT_NO_WRITER", "WAIT_OFFLINE",
           "WAIT_READING", "WAIT_REFUND", "WAIT_UNAVAILABLE", "WAIT_UPDATE", "SELF_HEALING_WAITS", "applies", "defaults", "entry_answer", "entry_number", "expand", "group_of",
           "held_back", "item_key", "items_of", "merge", "needs_card", "normalize_item", "preview", "PARTY_SEARCH_KEYS", "searched", "searched_similar", "search_order", "state_of",
           "waits_by_itself", "writable"]
