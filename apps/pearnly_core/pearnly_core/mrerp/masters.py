"""MR.ERP 主档默认值：读这家公司自己的主档、判定这次写哪个值、按账套记住人选的那个。纯函数，不碰框架与 IO。

为什么不能写死（2026-10-08 核实 MR.ERP 源码 `/Users/skin/mrerp-source/src`）：导入表头的分店 / 部门 / 工作 /
员工 / 销售区 / 运输，明细的部门 / 工作 / 仓库，自建客户 / 供应商 / 商品时的类型、科目、分类、单位，全部必填，
且由 `imp*/component/importpc.php` 与这家公司自己的主档逐条比对；对不上整张单据被拒，MR.ERP 不会自动建档。
旧线上写死的是 TEST2019 的值（`กร ทดสอบ` = Korn 测试），换任何一家公司都推不进去。

规则（用户 2026-10-08）：能用这家公司在 MR.ERP 里自己的设置与习惯就**不问人**，只有真定不下来的才请人选一次，
按「连接 + 账套」记住；选过的以选过的为准，选过的没了就停下请人重选，**不自动换**。
- 只有一个可用值就用它；
- 部门 / 项目 / 仓库 / 员工 / 销售区 / 运输：跟 MR.ERP 网页新建单据的默认走（按代码排序第一条，
  `artran/component/javascript/allform.js:1495-1562`）；本公司分店取总店（`statusmain`，同一页 :52-63）；
  销项的员工 / 销售区 / 运输优先用客户档里的（网页选了客户也改用客户档）；
- 新建库存物料的单位不在这里定：逐件用票面单位，认不出请人选一次（`mrerp.new_units`，用户 12-22）；这里的单位只给通用费用物料；
- 新建客户 / 供应商 / 商品的类型、科目、分类、（费用物料的）单位：照这家公司现有档案里最常用的那组（MR.ERP 自己「复制现有档案」
  `*/component/dupdata.php` 同源），有明显多数才用；
- 商品 8 个科目与现金科目取「参考科目」（`acreffile/acreffileform.php`）；称谓按票面名称的前缀对称谓表；
- 银行收款科目：科目表里只有一个「เงินฝาก…」存款科目就用它；
- 真要问的：多个存款科目时的银行收款科目、费用物料的费用科目、没有明显多数的类型 / 科目 / 分类 / 单位。

主档从各模块的 `component/bshlistboxdata.php`（登录并选好账套后 POST，不带参数，回 JSON）读；
`[id, 代码, 名称]` 一行，员工是 `[id, 代码, 称谓, "名 姓"]`。表为空时这个键整个不出现。
所选存在连接的 `mrerp_defaults`（{账套键: {字段: {code, name, chosen_by, chosen_at}}}），读到的选项存在
`mrerp_master_options`（{账套键: {observed_at, fields: {字段: [{code, name}]}, error, error_at}}）。
"""
from __future__ import annotations

from copy import deepcopy
import html as _html
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from pearnly_core.express_rules.contracts import codes as code_rules

# 字段 → 从哪个 JSON 键读（多个模块的接口给的是同一张表，先到先用）。
SOURCES: Dict[str, Tuple[str, ...]] = {
    "branch": ("txtothcombrh",),
    "dept": ("txtothdept_h", "txtdept[]"),
    "job": ("txtothsuborder_h", "txtsuborderd[]"),
    "store": ("txtstore[]",),
    "employee": ("txtemp",),
    "area": ("txtararea",),
    "delivery": ("txtardelivery",),
    "customer_type": ("txtrectype",),
    "supplier_type": ("txtsuptype",),
    "product_group": ("txtstkgrp",),
    "unit": ("txtunit_usell",),
    # 客户 / 供应商分店（不是选择项：自建主档时按票面分店号取，见 mrerp/push/defaults.py）
    "customer_branch": ("txtothcombrhcus",),
}
CHART = "txtacfile"  # 科目表：几个科目字段共用
# ``discount_account``：收款折扣记进的科目（MR.ERP 收款单「รับอื่นๆ 2」，ERP 收款直写 11-17）
ACCOUNT_FIELDS = ("ar_account", "ap_account", "bank_account", "expense_account", "discount_account")
FIELDS = (*(k for k in SOURCES if k != "customer_branch"), *ACCOUNT_FIELDS)

# 没选过、又有多个可用值时，跟 MR.ERP 网页新建单据的默认（按代码排序的第一条）走，不问人。
WEB_DEFAULT = ("dept", "job", "store", "employee", "area", "delivery")
# 没选过、又有多个可用值时，照这家公司现有档案里最常用的那组（见 `suggest`），没有明显多数才问。
SUGGESTED = ("customer_type", "ar_account", "supplier_type", "ap_account", "product_group", "unit")
# 现有档案 dupdata 回应里各字段的列位（armas / apmas / stkmas `component/dupdata.php`，2026-10-08 核对源码）。
SAMPLE_COLUMNS = {"armas": {"customer_type": 1, "ar_account": 14},
                  "apmas": {"supplier_type": 1, "ap_account": 14},
                  "stkmas": {"product_group": 2, "unit": 43}}
MAJORITY = 0.6

# 录入提交前按票面方向问哪些（只问会用到的）。
FIELDS_FOR_DIRECTION = {
    # 单位默认值只给费用采购的那件通用费用物料；新的库存物料逐件定（`mrerp.new_units`，12-23）
    "sales": ("branch", "dept", "job", "store", "employee", "area", "delivery", "customer_type", "ar_account",
              "bank_account", "product_group"),
    "purchase": ("branch", "dept", "job", "store", "employee", "supplier_type", "ap_account", "product_group",
                 "unit", "expense_account"),
    # 收款单表头（impfarev）：科目不问——现金 / 零用金 / 其他三格照 MR.ERP 收款新单的参考科目，转账科目与折扣科目由收款人选的方式带
    "receipt": ("branch", "dept", "job", "employee"),
    # 库存入库 / 出库 / 调拨 / 调整（impstktranrec / impstktraniss 与网页 stktrant / stktranmod）：分店与每行的部门、งาน；
    # 物料与仓库由 ERP 单据上的（从 MR.ERP 主档整读来的编码）
    "stock": ("branch", "dept", "job"),
}
DOCUMENT_DIRECTIONS = ("sales", "purchase")  # 方向没定时（发票）只问这两组

# MR.ERP 导入对长度的硬要求（importpc.php）：不合的值导入必拒，不给人选。
_EXACT = {"branch": 5, "customer_branch": 5, "store": 4, "customer_type": 4, "supplier_type": 4}
_CODE_EXACT = {"area": 6, "delivery": 6}  # 自建客户主档写代码时
_RANGE = {"dept": (2, 20), "job": (2, 20), "product_group": (1, 6), "unit": (1, 6)}

# 参考科目（tbl_acreffile 的 id）：MR.ERP 网页新建商品 / 收款时的默认科目同源（stkmas/allform.php:20-80、
# farev/allform.php:65-104）。
REFERENCE = {"cash": 2, "acc_inv": 4, "acc_rev": 15, "acc_ret": 17, "acc_dis": 18, "acc_cost": 21, "acc_pur": 22,
             "acc_purret": 23, "acc_purdis": 24}

DISCOUNT_ACCOUNT_NAME = "ส่วนลดจ่าย"
DEPOSIT_ACCOUNT_NAME = "เงินฝาก"

CHOICE_REQUIRED = "ERR_MRERP_DEFAULT_CHOICE_REQUIRED"  # 有多个可用值，还没选
CHANGED = "ERR_MRERP_DEFAULT_CHANGED"                  # 选过的值在 MR.ERP 主档里已经没有了
UNREADABLE = "ERR_MRERP_MASTER_UNREADABLE"             # 读不到主档 / 这家公司这张主档是空的

_MAX_ACCOUNTS = 500
_MAX_OPTIONS = 3000
_MAX_TEXT = 120
_TAG = re.compile(r"<[^>]+>")


def _text(value: Any) -> str:
    return " ".join(_html.unescape(_TAG.sub(" ", str(value or ""))).split())[:_MAX_TEXT]


# ── 解析 MR.ERP 的回应 ─────────────────────────────────────────────────────


def parse_listbox(body: Any) -> Optional[Dict[str, Any]]:
    """`bshlistboxdata.php` 的回应 → JSON 对象；不是 JSON 对象（掉线时回 200 + 弹窗脚本 + No database selected）→ None。"""
    try:
        value = json.loads(body) if isinstance(body, (str, bytes)) else None
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _usable(field: str, code: str, name: str) -> bool:
    if field in _EXACT and len(code) != _EXACT[field]:
        return False
    low, high = _RANGE.get(field, (1, 100))
    if not low <= len(code) <= high:
        return False
    if field == "employee":
        # 导入按 CONCAT(名, 姓) = 去掉全部空格的输入比对：名或姓本身带空格的员工永远对不上（importpc.php
        # impartran :324-348），不给人选。接口给的是「名 姓」，多于一个空格就是这种。
        return bool(name) and name.count(" ") <= 1
    if field in ("area", "delivery"):
        return bool(name) and len(code) == _CODE_EXACT[field]
    return True


def masters(payloads: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, str]]]:
    """几个接口的 JSON → 每个字段的可用值 `[{code, name}]`（按接口给的顺序，代码去重）。科目表放在 `chart`。"""
    out: Dict[str, List[Dict[str, str]]] = {}
    for field, keys in (*SOURCES.items(), ("chart", (CHART,))):
        rows = next((p[k] for p in payloads if isinstance(p, dict) for k in keys if isinstance(p.get(k), list)),
                    None)
        if rows is None:
            continue
        seen, values = set(), []
        for row in rows:
            if not isinstance(row, list) or len(row) < 3:
                continue
            code = str(row[1] if row[1] is not None else "").strip()
            name = _text(row[3] if field == "employee" and len(row) > 3 else row[2])
            if code and code not in seen and (field == "chart" or _usable(field, code, name)):
                seen.add(code)
                values.append({"code": code, "name": name})
        out[field] = values[:_MAX_OPTIONS]
    return out


def customer_defaults(payload: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, str]]:
    """赊销 / 现金接口的 `txtarmas` → {客户码: {employee, area, delivery}}（客户档里的员工姓名 / 区域名 / 运输名，
    MR.ERP 网页选了客户就改用这几个，`artran/component/javascript/allform.js:1624-1645`）。"""
    out: Dict[str, Dict[str, str]] = {}
    for row in (payload or {}).get("txtarmas") or []:
        if isinstance(row, list) and len(row) >= 13 and row[1]:
            out[str(row[1]).strip()] = {"employee": _text(row[8]), "area": _text(row[10]), "delivery": _text(row[12])}
    return out


def known_codes(payload: Optional[Dict[str, Any]], key: str = "inpdupdata") -> Dict[str, str]:
    """主档接口带的全部客户 / 供应商 / 商品 `[id, 代码, 名称]` → {代码: 名称}。"""
    return {str(row[1]).strip(): _text(row[2]) for row in (payload or {}).get(key) or []
            if isinstance(row, list) and len(row) >= 3 and row[1]}


ITEMS = "items"  # 这份账套已有哪些物料的记号串（`new_units.item_marks`），只用来判「这件要不要新建」
# 推送时读过单位的那几件 ``{物料代码: 单位}``（形状见 `mrerp.item_units`，D-80），只留最近的一批
ITEM_UNITS, ITEM_UNITS_MAX = "item_units", 500
# 导入停在「通用费用物料用哪个单位」时记下的标记：单位默认值只有它用得上，停过才问（`view`）；货品单不为它多问一题（12-23）
EXPENSE_UNIT = "expense_unit"
# 导入那一步停下、要人选的对方档候选（`push.known_parties.asked_rows`）：``{"suppliers" / "customers": [{code, name, tax_id, branch}]}``
PARTIES, PARTIES_MAX = "parties", 200


_REF_INPUT = re.compile(r"<input\b[^>]*\bname=[\"']txtacfile\[(\d+)\][\"'][^>]*>", re.IGNORECASE)
_VALUE = re.compile(r"\bvalue=[\"']([^\"']*)[\"']", re.IGNORECASE)


_DOCTYPE_INPUT = re.compile(r"<input\b[^>]*\bid=[\"']txtdoctype[\"'][^>]*>", re.IGNORECASE)


def parse_menu_prefix(page: str) -> Optional[str]:
    """新单表单「เลขที่」前那格 ``txtdoctype``（菜单的单号前缀，只读）→ 前缀；页上没有这一格 → None。"""
    match = _DOCTYPE_INPUT.search(page or "")
    if not match:
        return None
    value = _VALUE.search(match.group(0))
    return _text(value.group(1)) if value else ""


def parse_reference(page: str) -> Optional[Dict[int, str]]:
    """`acreffile/acreffileform.php` → {参考科目 id: 科目代码}（没配的是空串）；页上一个都没有 → None。"""
    found = {}
    for match in _REF_INPUT.finditer(page or ""):
        value = _VALUE.search(match.group(0))
        found[int(match.group(1))] = _text(value.group(1)) if value else ""
    return found or None


_PREFIX_SELECT = re.compile(r"<select\b[^>]*\bname=[\"']selprefix[\"'][^>]*>(.*?)</select>", re.IGNORECASE | re.DOTALL)
_OPTION = re.compile(r"<option\b[^>]*>(.*?)</option>", re.IGNORECASE | re.DOTALL)


def parse_prefixes(page: str) -> Optional[List[str]]:
    """`armas/allform.php` 的称谓下拉 → 称谓名（页面顺序）；没有这个下拉 → None。"""
    match = _PREFIX_SELECT.search(page or "")
    if not match:
        return None
    return [name for name in (_text(option) for option in _OPTION.findall(match.group(1))) if name][:200]


# 同一种法人 / 称呼的几种写法（称谓, 名称末尾跟着的字）：MR.ERP 自带的称谓表只有 บริษัท、หจก.、หสม、น.ส.、นาย、นาง、คุณ 与一个空项
# （`stderp2020.sql` 的 tbl_prefix），一家公司可在网页里自己加（如 บจก.、บมจ.）；票面常写另一种（ห้างหุ้นส่วนจำกัด、
# บริษัท … จำกัด、บจก. …）。同一组里的写法算同一项：称谓取这家表里有的那种（票面原样那种在表里就用它），名称是去掉票面写法
# 之后的核心名再接上表里那种写法自己带的末尾字（บจก. = บริษัท … จำกัด，所以「บจก. ก」在只有 บริษัท 的表里写成 บริษัท +「ก จำกัด」）。
_SAME_FORM = (
    (("บริษัท", "จำกัด (มหาชน)"), ("บมจ.", ""), ("บมจ", "")),
    (("บริษัท", "จำกัด"), ("บจก.", ""), ("บจก", "")),
    (("ห้างหุ้นส่วนจำกัด", ""), ("หจก.", ""), ("หจก", "")),
    (("ห้างหุ้นส่วนสามัญ", ""), ("หสม.", ""), ("หสม", "")),
    (("นางสาว", ""), ("น.ส.", ""), ("น.ส", "")),
)


def _prefix_match(text: str, prefixes: List[str]) -> Tuple[str, str, int]:
    """(称谓表里的那一项, 名称栏, 票面对上的写法长度)；都没对上 → ("", "", 0)。表里原样有的与同一组的其它写法一起比，
    取票面上对上的最长写法（含末尾字；「นางสาว」不被表里的「นาง」截走）；一样长时用表里原样那项。"""
    listed = [p for p in prefixes if p]
    found = [(len(p), 1, p, text[len(p):].strip()) for p in listed if text.startswith(p)]
    for group in _SAME_FORM:
        offered = [(lead, tail) for lead, tail in group if lead in listed]
        for lead, tail in group:
            rest = text[len(lead):].strip() if text.startswith(lead) else None
            if rest is None or (tail and not rest.endswith(tail)):
                continue
            core = rest[:len(rest) - len(tail)].strip() if tail else rest
            # 票面原样那种写法在表里就用它，否则用这一组在表里的第一种（按称谓表顺序）
            own = [form for form in offered if form == (lead, tail)]
            pick = own[0] if own else next((form for p in listed for form in offered if form[0] == p), None)
            if pick and core:
                found.append((len(lead) + len(tail), 0, pick[0], f"{core} {pick[1]}".strip()))
    if not found:
        return "", "", 0
    size, _exact, prefix, name = max(found, key=lambda hit: (hit[0], hit[1]))
    return prefix, name, size


def prefix_for(name: Any, prefixes: List[str]) -> str:
    """票面名称以哪个称谓开头就用哪个（取最长的；同一组的几种写法算同一项，见 ``_SAME_FORM``）；都不是就用称谓表第一项（MR.ERP 网页的默认）。"""
    text = " ".join(str(name or "").split())
    return _prefix_match(text, prefixes)[0] or (prefixes[0] if prefixes else "")


def split_prefix(name: Any, prefixes: List[str]) -> Tuple[str, str]:
    """票面名称 → (称谓, 名称栏)。MR.ERP 称谓与名称分两栏存（`tbl_armas` / `tbl_apmas` 的 idprefix、name；它自带的样例
    「นาย」+「อนุรักษ์ ทดสอบ」），单据打印拼成「称谓 + 空格 + 名称」（如 `report/115/all/260.php`），税报告只印名称栏（与 MR.ERP
    网页手工建的档一样）。开头对上称谓表里哪一项（含同一组的其它写法），名称栏是去掉那种写法后的名字；拿掉后什么都不剩，或开头
    不是任何一项（用第一项作称谓），名称原样留着。"""
    text = " ".join(str(name or "").split())
    prefix, core, _size = _prefix_match(text, prefixes)
    return (prefix or (prefixes[0] if prefixes else "")), core or text


# ── 判定这次写哪个值 ───────────────────────────────────────────────────────


def options(observed: Dict[str, List[Dict[str, str]]], field: str) -> Optional[List[Dict[str, str]]]:
    """这个字段这次可选的值；没读到这张主档 → None。"""
    return observed.get("chart" if field in ACCOUNT_FIELDS else field)


def resolve(values: Optional[List[Dict[str, str]]], chosen: Any, *, single: bool = True,
            default: Any = None) -> Tuple[Optional[Dict[str, str]], Optional[str]]:
    """这次写哪个值 → (值, None) 或 (None, 原因码)。选过的以选过的为准，失效就停下，不换。
    没选过：只有一个就用（科目字段 `single=False` 不算），再看规则给的默认 `default`（不在可用值里就当没有）。"""
    if values is None:
        return None, UNREADABLE
    want = str(chosen or "").strip()
    if want:
        hit = next((v for v in values if v["code"] == want), None)
        return (hit, None) if hit else (None, CHANGED)
    if single and len(values) == 1:
        return values[0], None
    rule = str(default or "").strip()
    hit = next((v for v in values if rule and v["code"] == rule), None)
    if hit:
        return hit, None
    return None, (CHOICE_REQUIRED if values else UNREADABLE)


def rule_default(observed: Dict[str, Any], field: str, suggested: Optional[Dict[str, str]] = None) -> str:
    """没选过、又不止一个可用值时，按规则该用哪个（见文件头）；定不下来是空串。"""
    values = options(observed, field) or []
    codes = [v["code"] for v in values]
    if field in WEB_DEFAULT:
        return codes[0] if codes else ""
    if field == "branch":
        head = str((observed or {}).get("head_branch") or "")
        return head if head in codes else ("00000" if "00000" in codes else "")
    if field == "bank_account":
        deposits = [v["code"] for v in values if v["name"].startswith(DEPOSIT_ACCOUNT_NAME)]
        return deposits[0] if len(deposits) == 1 else ""
    if field == "discount_account":
        # 科目表里只有一个「ส่วนลดจ่าย…」（MR.ERP 收款新单「รับอื่นๆ 2」的参考科目 18 就叫这个）就用它
        found = [v["code"] for v in values if v["name"].startswith(DISCOUNT_ACCOUNT_NAME)]
        return found[0] if len(found) == 1 else ""
    if field in SUGGESTED:
        return str((suggested if suggested is not None else (observed or {}).get("suggested") or {}).get(field) or "")
    return ""


def resolve_field(observed: Dict[str, Any], chosen: Dict[str, str], field: str,
                  suggested: Optional[Dict[str, str]] = None):
    return resolve(options(observed, field), chosen.get(field), single=field not in ACCOUNT_FIELDS,
                   default=rule_default(observed, field, suggested))


def suggest(samples: Dict[str, List[Any]]) -> Dict[str, str]:
    """现有档案的 dupdata 回应 {模块: [记录, …]} → 各字段最常用的值；占比不到 MAJORITY 的不给（要人选）。"""
    out: Dict[str, str] = {}
    for module, columns in SAMPLE_COLUMNS.items():
        rows = [r for r in samples.get(module) or [] if isinstance(r, list)]
        for field, index in columns.items():
            values = [str(r[index]).strip() for r in rows if len(r) > index and str(r[index] or "").strip()]
            if not values:
                continue
            best = max(set(values), key=values.count)
            if values.count(best) / len(values) >= MAJORITY:
                out[field] = best
    return out


def sampled(found: Dict[str, str], modules: List[str]) -> Dict[str, str]:
    """这次抽样过的几类档案（``modules``）各字段的结论：有明显多数的是那个值，没有的是空串（「抽过、没有多数」）。
    存回主档观测时按字段并进去（`observe`）：推送只抽它用得到的那类档案，不能把别类字段原来的结论冲掉（10-19 lab：推了
    一张进项后客户类型 / 应收科目的结论没了，下一张销项又要人选；推了销项后供应商那两项也一样）。"""
    return {field: str(found.get(field) or "") for module in modules for field in SAMPLE_COLUMNS.get(module, {})}


_HEAD_BRANCH = re.compile(r"<input\b[^>]*\bid=[\"']txtothcombrh[\"'][^>]*>", re.IGNORECASE)


_NEGATIVE = re.compile(r"var\s+ssunegative\s*=\s*['\"]?([12])\b")


def parse_stock_negative(page: str) -> str:
    """出库新单网页里「允许负库存」的设置（``var ssunegative = 1|2``）→ ``"1"`` / ``"2"``；没有（没设置、被踢回登录页）回空串。"""
    match = _NEGATIVE.search(page or "")
    return match.group(1) if match else ""


def parse_head_branch(page: str) -> str:
    """赊销新建单据页（`artran/allform.php`）预填的本公司分店 = 总店（statusmain）；页上没有就是空串。"""
    match = _HEAD_BRANCH.search(page or "")
    value = _VALUE.search(match.group(0)) if match else None
    return _text(value.group(1)) if value else ""


_COMPANY_TAX = re.compile(r"<input\b[^>]*\bid=[\"']txttaxid[\"'][^>]*>", re.IGNORECASE)


def head_branch_id(rows: Any, head: str) -> str:
    """本公司分店列表（`fabillrev` 接口的 `txtothcombrh`，`[id, 代码, 名称]`）里总店那一行的 id：按总店代码找；
    读不到总店代码时只有一行就用它；找不到是空串。"""
    rows = [r for r in rows or [] if isinstance(r, list) and len(r) > 1 and str(r[0]).strip().isdigit()]
    head = str(head or "").strip()
    found = [r for r in rows if str(r[1]).strip() == head] if head else rows
    return str(found[0][0]).strip() if len(found) == 1 else ""


def parse_company_tax(page: str) -> str:
    """本公司分店档案的查看页（`combrh/allform.php?id=…&status=vie`，`tbl_othcombrh.taxid`）登记的税号 → 只留数字；
    页上没有是空串。是不是有效税号由调用方判（MR.ERP 样板库填的是 ``8-888-888-88888-8``）。"""
    match = _COMPANY_TAX.search(page or "")
    value = _VALUE.search(match.group(0)) if match else None
    return re.sub(r"\D", "", _html.unescape(value.group(1))) if value else ""


# ── 按账套记住所选 ─────────────────────────────────────────────────────────


def _load(raw: Any) -> Dict[str, Any]:
    try:
        value = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def choices(raw: Any) -> Dict[str, Dict[str, Dict[str, str]]]:
    out: Dict[str, Dict[str, Dict[str, str]]] = {}
    for account, fields in _load(raw).items():
        if not isinstance(account, str) or not isinstance(fields, dict):
            continue
        kept = {k: v for k, v in fields.items()
                if k in FIELDS and isinstance(v, dict) and str(v.get("code") or "").strip()}
        if kept:
            out[account] = kept
    return out


def chosen_map(raw: Any, account: str) -> Dict[str, str]:
    """这份账套各字段选过的代码（推送时冻结进载荷）。"""
    return {field: str(value["code"]).strip() for field, value in (choices(raw).get(account) or {}).items()}


def _entry(raw: Any, account: str) -> Dict[str, Any]:
    value = _load(raw).get(account)
    return value if isinstance(value, dict) and isinstance(value.get("fields"), dict) else {"fields": {}}


def observed_for(raw: Any, account: str) -> Optional[Dict[str, List[Dict[str, str]]]]:
    entry = _entry(raw, account)
    return entry["fields"] if entry["fields"] else None


def observe(raw: Any, account: str, fields: Optional[Dict[str, List[Dict[str, str]]]], *, at: str,
            error: Optional[str] = None) -> Dict[str, Any]:
    """记下这份账套这次读到的主档（只覆盖这次读到的字段）或读取失败的原因，返回新的整份记录。"""
    value = deepcopy(_load(raw))
    entry = _entry(value, account)
    if error:
        entry.update(error=str(error)[:80], error_at=at)
    else:
        entry["fields"] = {**entry["fields"], **{k: v for k, v in (fields or {}).items()
                                                 if (k in (*SOURCES, "chart") and isinstance(v, list))
                                                 or (k in ("head_branch", "stock_negative", ITEMS, EXPENSE_UNIT) and isinstance(v, str))}}
        if isinstance((fields or {}).get(ITEM_UNITS), dict):
            # 物料的单位按件并：这次读到的盖掉旧的、排到最后，只留最近的一批（只用来在开始前先问，写入时照现读的）
            kept = {**{k: v for k, v in (entry["fields"].get(ITEM_UNITS) or {}).items() if k not in fields[ITEM_UNITS]}, **fields[ITEM_UNITS]}
            entry["fields"][ITEM_UNITS] = dict(list(kept.items())[-ITEM_UNITS_MAX:])
        if isinstance((fields or {}).get(PARTIES), dict):
            # 对方档候选按边并（只用来在开始前先问，写入时照现读的）：一张票现读到的那一组（同税号 / 完全同名，``group``）整组盖掉旧的
            # ——MR.ERP 里删掉多的档后，下一次现读就把它从候选里去掉；同编码的也盖掉。记下读到的时刻，用的一方只认一天内的
            # （`push.known_parties.kept`）。排到最后，只留最近的一批
            stored = {**(entry["fields"].get(PARTIES) or {})}
            for side, rows in fields[PARTIES].items():
                codes, groups = {row["code"] for row in rows}, {row.get("group") for row in rows if row.get("group")}
                stored[side] = [*(row for row in stored.get(side) or () if row.get("code") not in codes and row.get("group") not in groups),
                                *({**row, "at": at} for row in rows)][-PARTIES_MAX:]
            entry["fields"][PARTIES] = stored
        if isinstance((fields or {}).get("suggested"), dict):
            # 按字段并：这次没抽样的那类档案的结论留着；抽过、没有多数的（空串）去掉
            merged = {**(entry["fields"].get("suggested") or {}), **fields["suggested"]}
            entry["fields"]["suggested"] = {k: v for k, v in merged.items() if isinstance(v, str) and v}
        entry.update(observed_at=at, error=None, error_at=None)
    value[account] = entry
    if len(value) > _MAX_ACCOUNTS:
        oldest = sorted((v.get("observed_at") or "", k) for k, v in value.items() if k != account)
        for _, key in oldest[:len(value) - _MAX_ACCOUNTS]:
            value.pop(key, None)
    return value


def choose(raw: Any, account: str, field: str, code: Any, observed: Any, *, actor: str,
           at: str) -> Optional[Dict[str, Any]]:
    """记下这份账套这个字段选的值；不是最近读到的可用值（或记录已满）返回 None。"""
    want = str(code or "").strip()
    known = observed_for(observed, account)
    if not account or field not in FIELDS or not known:
        return None
    offered = options(known, field) or []
    want = code_rules.choose(want, [v["code"] for v in offered])  # 复述时空白变了的编码换回读到的原样
    hit = next((v for v in offered if v["code"] == want), None)
    if not hit:
        return None
    value = deepcopy(choices(raw))
    value.setdefault(account, {})[field] = {"code": want, "name": hit["name"], "chosen_by": actor, "chosen_at": at}
    return value if len(value) <= _MAX_ACCOUNTS else None


def view(raw: Any, observed: Any, account: str) -> Dict[str, Any]:
    """选择入口要的：每个字段的可用值、选过哪个、这次要不要请人选（读不到的算未知，不问）。"""
    known = observed_for(observed, account)
    picked = chosen_map(raw, account)
    fields = {}
    for field in FIELDS:
        values = options(known, field) if known else None
        hit, reason = resolve_field(known, picked, field) if values is not None else (None, None)
        fields[field] = {"options": [{"code": v["code"], "name": v["name"]} for v in values or []],
                         "chosen": hit["code"] if hit else None, "reason": reason,
                         "needed": reason in (CHOICE_REQUIRED, CHANGED) and bool(values)
                         and (field != "unit" or bool((known or {}).get(EXPENSE_UNIT)))}
    entry = _entry(observed, account)
    # ``read``：小主档与科目表读到过（单独存下的「允许负库存」、物料记号那几项不算）
    return {"known": known is not None, "read": any(key in (known or {}) for key in (*SOURCES, "chart")), "observed_at": entry.get("observed_at"), "error": entry.get("error"),
            "error_at": entry.get("error_at"), "fields": fields}


__all__ = ["EXPENSE_UNIT", "ITEMS", "ITEM_UNITS", "ITEM_UNITS_MAX", "PARTIES", "PARTIES_MAX", "ACCOUNT_FIELDS", "CHANGED", "CHOICE_REQUIRED", "DEPOSIT_ACCOUNT_NAME", "DISCOUNT_ACCOUNT_NAME",
           "DOCUMENT_DIRECTIONS", "FIELDS", "FIELDS_FOR_DIRECTION", "REFERENCE",
           "SAMPLE_COLUMNS", "SUGGESTED", "WEB_DEFAULT", "head_branch_id", "parse_company_tax", "parse_head_branch", "parse_stock_negative",
           "rule_default", "sampled", "suggest",
           "UNREADABLE", "choices", "choose", "chosen_map", "customer_defaults", "known_codes", "masters",
           "observe", "observed_for", "options", "parse_listbox", "parse_prefixes", "parse_reference", "prefix_for",
           "resolve", "resolve_field", "view"]
