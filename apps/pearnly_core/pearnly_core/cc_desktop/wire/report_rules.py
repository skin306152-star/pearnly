"""CC 桌面版上报内容的净化规则（多产品共用，纯函数；ADR-025）：科目表、存货科目组、主档目录、记账指纹、账套名单的行。

由 `pearnly_cowork.connections.reports` 原样搬来（2026-10-23），只把私有名改成公开名；Cowork 的心跳与共用机器通道
（ERP 用）对同一份上报得出同一份账套资料。不连库、不依赖框架。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping

from pearnly_core.express_rules.push.choices import WRITTEN_ROW
from pearnly_core.express_rules.targets.identity import normalize_express_account_key


ACCOUNT_KEYS = ("code", "name", "type")

def sanitize_accounts(raw: Any) -> List[Dict[str, Any]]:
    """净化 Agent 上报的科目表:只留 code/name/type、限长,不限行数(同 :func:`sanitize_catalog`)。code 必填(科目码=记账锚)。"""
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        clean: Dict[str, Any] = {}
        for k in ACCOUNT_KEYS:
            v = item.get(k)
            if v is not None and str(v).strip() != "":
                clean[k] = str(v).strip()[:120]
        if clean.get("code"):
            out.append(clean)
    return out

STOCK_ACC_GROUP_KEYS = (
    "acccod",
    "name",
    "method",
    "stock_acc",
    "stock_acc_name",
    "cogs_acc",
    "cogs_acc_name",
)

ISACC_ALIASES = {
    "accdes": "name",
    "accnum01": "stock_acc",
    "accnum02": "cogs_acc",
    "code": "acccod",
    "desc": "name",
    "inv_acc": "stock_acc",
    "inv_acc_name": "stock_acc_name",
}

MAX_STOCK_ACC_GROUPS = 100

def sanitize_stock_acc_groups(raw: Any) -> List[Dict[str, Any]]:
    """净化上报的存货科目组候选:只留已知键、限长限量,fit 归一布尔。

    acccod 必填 —— 它是「选哪个组」的唯一锚,没有它这条候选选不了也存不住。
    """
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw[:MAX_STOCK_ACC_GROUPS]:
        if not isinstance(item, dict):
            continue
        src = {str(k).strip().lower(): v for k, v in item.items()}
        for alias, key in ISACC_ALIASES.items():
            if alias in src and key not in src:
                src[key] = src[alias]
        clean: Dict[str, Any] = {"fit": bool(src.get("fit"))}
        for k in STOCK_ACC_GROUP_KEYS:
            v = src.get(k)
            if v is not None and str(v).strip() != "":
                clean[k] = str(v).strip()[:120]
        try:  # 下拉上显示「N 个商品在用」,帮会计认出哪个才是这家真在用的组
            clean["used_by"] = max(0, int(src.get("used_by") or 0))
        except (TypeError, ValueError):
            clean["used_by"] = 0
        if clean.get("acccod"):
            out.append(clean)
    return out

PRODUCT_KEYS = ("code", "name", "kind")
# 定时 / 整套读回的物料目录另收两键（CC 桌面版 1.12.28 起报，旧版不带）：非库存品挂的成本 / 费用科目 ``account``（ISACC.ACCNUM01）与
# 收入科目 ``income``（ISACC.ACCNUM03）。没定科目的行按同名物料的科目记（`express_rules.push.choices.catalog_line_accounts`，12-10）。
# 回执的新建主档行（``new_masters``）仍只带 PRODUCT_KEYS：缺科目的行照今天的口径，下一次读回补上
# 库存品的单位（12-23，下一版 CC 桌面版起随心跳目录报，旧版不带；ERP 的整读一直有）：库存单位、三个包装单位与换算，栏名同整读。
# 票面单位对不上时出题用（`express_rules.push.line_basis`）；没有 ``unit`` 的行判不了，不问
PRODUCT_UNIT_KEYS = ("unit", "sale_unit", "sale_factor", "purchase_unit", "purchase_factor", "count_unit", "count_factor")
PRODUCT_CATALOG_KEYS = PRODUCT_KEYS + ("account", "income") + PRODUCT_UNIT_KEYS
# 回执新建的物料行另收库存品的「允许负库存」``negallow``（STMAS.NEGALLOW，CC 桌面版 1.12.28 起带，12-17）：写后读回核对
# （`express_rules.push.new_item_negallow`）用，不进目录判定；与自己的单位（12-23）：下一次读回之前再来这件物料的票照样判得了单位
NEW_MASTER_PRODUCT_KEYS = PRODUCT_KEYS + ("negallow",) + PRODUCT_UNIT_KEYS

# srv：这家客户在本账套赊销单上的服务品销项税口径串（CC 桌面版 11-12 起随客户档报，`companion/service_vat.customer_report`；
# "0" = 读过、没有历史）。12-18 前这里漏了它，销项口径判定（`express_rules.push.choices._sales_service_vat`）一直拿不到历史
# cash：这家在本账套的现销单张数（1.12.78 起报，12-28 D-199）：散客记到哪个客户档按它推荐（`express_rules.push.choices`）；没这个键 = 旧版没读或没读全
CUSTOMER_KEYS = ("code", "name", "tax_id", "kind", "branch", "srv", "cash")

# 供应商档（APMAS）与部门（ISTAB 50）：复核时让会计选一次（2026-09-28 Express 压测，小助手 1.3 起上报）。
# srv：这家供应商在本账套赊购单上的服务品进项税口径串（CC 桌面版 1.13 起报，`express_rules.push.service_vat`）；
# "0" = 读过、没有历史，没这个键 = 旧版没读；ivt：小票税额抵不抵进项的口径串（12-03 起报，`express_rules.push.input_vat`）
SUPPLIER_KEYS = ("code", "name", "tax_id", "branch", "srv", "ivt")

DEPARTMENT_KEYS = ("code", "name")

# 仓库（ISTAB 21 + 主仓，CC 桌面版 1.12.18 起报）：main / used 是 "1"（主仓 / 本账动库存用过的仓），Cowork 多仓账套选仓用
WAREHOUSE_KEYS = ("code", "name", "main", "used")

# 单位表（ISTAB 20）：名称 TYPDES、简称 SHORTNAM。随单新建的库存物料要人选单位时的选项（`express_rules.push.choices` 的 `unit`，12-22）。
# ERP 的整读（``express_masters``）一直带；心跳目录 ``catalog.units`` 由报它的 CC 桌面版带，旧版不带
UNIT_KEYS = ("code", "name", "short")

FINGERPRINT_INT_KEYS = ("stock_master_count", "stcrd_lines", "stcrd_lines_moving_stock")

# ── 目录报没报全（12-22 限制整改 M1，与 CC 桌面版的约定，tests/test_companion_contract.py `CatalogCompleteness`）──
# 旧桌面版（1.12.49 及以前）读到这么多行就停、不说：恰好这么多行就当没报全，不能把「没读到」当成账套里没有。新桌面版读全，
# 真有读不全的明说：商品 / 客户 / 供应商写在 ``catalog.truncated``（没报全的那几张表名的列表，全报全了给空列表），科目表是上报体里
# 与 ``accounts`` 同级的 ``accounts_truncated``（真假）。带了这两键就照它，不再数行数。
OLD_DESKTOP_CATALOG = 20000
OLD_DESKTOP_ACCOUNTS = 3000
CATALOG_LISTS = ("products", "customers", "suppliers")
TRUNCATED, ACCOUNTS_TRUNCATED = "truncated", "accounts_truncated"


def catalog_incomplete(catalog: Mapping[str, Any]) -> List[str]:
    """这次报来的目录里没报全的几张（:data:`CATALOG_LISTS` 里的名字）。"""
    said = catalog.get(TRUNCATED)
    if isinstance(said, list):
        return [name for name in CATALOG_LISTS if name in said]
    return [name for name in CATALOG_LISTS
            if isinstance(catalog.get(name), list) and len(catalog[name]) == OLD_DESKTOP_CATALOG]


def accounts_incomplete(body: Mapping[str, Any]) -> bool:
    """这次报来的科目表有没有报全。"""
    if isinstance(body.get(ACCOUNTS_TRUNCATED), bool):
        return body[ACCOUNTS_TRUNCATED]
    return isinstance(body.get("accounts"), list) and len(body["accounts"]) == OLD_DESKTOP_ACCOUNTS


def sanitize_catalog(raw: Any, keys: tuple) -> List[Dict[str, Any]]:
    """净化上报目录:只留已知键、每格限长;code 或 name 至少一个非空才收。

    不限行数(12-22;原来只收前 2 万行,后面的一声不响丢掉,已有的品和对方会被判成没有、建议新建):目录整份要么随心跳、
    要么随读账套请求送来,总量由那两处的请求体上限管(`request_contracts.MAX_BYTES`、站点 nginx),到不了这里就明确失败。"""
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        clean: Dict[str, Any] = {}
        for k in keys:
            v = item.get(k)
            if v is not None and str(v).strip() != "":
                clean[k] = str(v).strip()[:200]
        if clean.get("code") or clean.get("name"):
            out.append(clean)
    return out

# 写成回执里这一件新建的主档行（CC 桌面版 ``meta.new_masters``，12-05）：与心跳目录 ``catalog`` 同名的三张表、同一种行形状。
# 服务端收到就并进这份账套已上报的目录（ERP 账套资料 `express.facts`、Cowork 池里的账套资料 `connections.pool`），同名 / 相似判定
# （`express_rules.push.choices`）不等下一次定时读回就看得到刚建的档。
NEW_MASTERS_META = "new_masters"
NEW_MASTER_LISTS = (("suppliers", SUPPLIER_KEYS), ("customers", CUSTOMER_KEYS), ("products", NEW_MASTER_PRODUCT_KEYS),
                    ("units", UNIT_KEYS))   # 随新物料一起建的单位（``unit_new``，12-30）
MAX_NEW_MASTERS = 500


def sanitize_new_masters(raw: Any) -> Dict[str, List[Dict[str, Any]]]:
    """回执的 ``new_masters`` → ``{suppliers / customers / products / units: [行]}``：同目录净化，只留带编码的行、限量；没有回空字典。"""
    out: Dict[str, List[Dict[str, Any]]] = {}
    if not isinstance(raw, Mapping):
        return out
    for side, keys in NEW_MASTER_LISTS:
        rows = raw.get(side)
        rows = [row for row in sanitize_catalog(rows[:MAX_NEW_MASTERS] if isinstance(rows, list) else [], keys)
                if row.get("code")]
        if rows:
            out[side] = rows
    return out


def merge_new_rows(current: Any, rows: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]] | None:
    """已上报的一张目录加上回执新建的行：按编码，目录里已有的码不动（读回的那一行为准，它还带着 ``srv`` / ``ivt`` 等读回才有的键），
    只追加没有的；同一批里重复的码只加一次。这张目录从没读过（不是列表）不建：只有几条新行的目录会被当成「整份目录就这几条」。
    追加的行带 ``WRITTEN_ROW`` 标（`express_rules.push.choices`）：人选「新建」时算否掉的候选不算它（它是选了之后才建的）；下一次
    读回整张换掉，标随之消失。没有要加的回 None（调用方据此不写）。纯函数，重复同一份回执幂等。"""
    if not isinstance(current, list):
        return None
    codes = {str(row.get("code") or "").strip() for row in current if isinstance(row, Mapping)}
    added = []
    for row in rows or ():
        code = str(row.get("code") or "").strip()
        if code and code not in codes:
            codes.add(code)
            added.append({**row, WRITTEN_ROW: "1"})
    if not added:
        return None
    return list(current) + added


# 部门用法（CC 桌面版 1.12.28 起随部门主档报，Cowork 12-15 按批预选部门的预填依据）：近 12 个月有效单（含经我们写入的、不含作废）
# 按单据种类数各部门码用了几张，``""`` = 没填部门。只认这四种单
DEPARTMENT_USAGE_TYPES = ("RR", "HP", "IV", "HS")
DEPARTMENT_USAGE_CODES_MAX = 200


def sanitize_department_usage(raw: Any) -> Dict[str, Dict[str, int]]:
    """净化部门用法 ``{单种: {部门码: 张数}}``：只留四种单、码至多 20 字、张数归一成非负整数，每种至多 200 个码。"""
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Dict[str, int]] = {}
    for kind in DEPARTMENT_USAGE_TYPES:
        counts = raw.get(kind)
        if not isinstance(counts, dict):
            continue
        clean: Dict[str, int] = {}
        for code, number in list(counts.items())[:DEPARTMENT_USAGE_CODES_MAX]:
            code = str(code or "").strip()
            if len(code) > 20:
                continue
            try:
                value = max(0, int(number))
            except (TypeError, ValueError):
                continue
            if value:
                clean[code] = clean.get(code, 0) + value
        out[kind] = clean
    return out


PAY_TYPE_KEYS = ("code", "prefix", "name", "name_en", "bank", "account", "account_issue", "account_class", "uses")
BANK_ACCOUNT_KEYS = ("code", "bank", "short", "number", "branch", "via")
MAX_PAY_TYPES = 200  # 一本账套登记的收 / 付款方式（真账套几十种以内）；防坏数据撑大这一行


def pay_types(raw: Any) -> List[Dict[str, Any]] | None:
    """这本账套自己的付款方式（``payment_types``，ISRUN 的 ZP 行）或收款方式（``receipt_types``，ZR 行），每一行同形状；没报回 None。
    付款方式 CC 桌面版支持载荷 30 起报（12-24 D-56）：没报就不出「用哪种付款方式」那道题，照旧记现金。"""
    if not isinstance(raw, list):
        return None

    def cleaned(row, keys):
        return {key: str(row[key]).strip()[:60] for key in keys if row.get(key) not in (None, "")}

    return [{**cleaned(row, PAY_TYPE_KEYS), **({"bank_account": cleaned(row["bank_account"], BANK_ACCOUNT_KEYS)}
                                               if isinstance(row.get("bank_account"), Mapping) else {})}
            for row in raw[:MAX_PAY_TYPES] if isinstance(row, Mapping) and str(row.get("prefix") or "").strip()]


def pay_reported(raw: Mapping[str, Any]) -> Dict[str, Any]:
    """一份主档读回 / 目录里的付款方式三样 → ``reported_*``；没报付款方式（旧版）的一样都不给。"""
    if pay_types(raw.get("payment_types")) is None:
        return {}
    return {"reported_payment_types": pay_types(raw["payment_types"]), "reported_receipt_types": pay_types(raw.get("receipt_types")) or [],
            "reported_cash_account": str(raw.get("cash_account") or "").strip()[:20]}


def sanitize_fingerprint(raw: Any) -> Dict[str, int]:
    """净化记账指纹:只留三个计数键、归一非负整数(喂 posting_profile 推库存模式)。"""
    if not isinstance(raw, dict):
        return {}
    fp: Dict[str, int] = {}
    for k in FINGERPRINT_INT_KEYS:
        v = raw.get(k)
        try:
            fp[k] = max(0, int(v))
        except (TypeError, ValueError):
            continue
    return fp

def value_of(item: Mapping[str, Any], keys: Iterable[str]) -> str:
    for key in keys:
        value = str(item.get(key) or "").strip()
        if value:
            return value
    return ""

def attributes(item: Mapping[str, Any], keys: Iterable[str]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key in keys:
        value = item.get(key)
        if value is None or value == "":
            continue
        if isinstance(value, (bool, int)):
            result[key] = value
        elif isinstance(value, Mapping):
            result[key] = {
                str(child_key).strip()[:100]: str(child_value).strip()[:500]
                for child_key, child_value in value.items()
                if str(child_key).strip() and child_value not in (None, "")
            }
        else:
            result[key] = str(value).strip()[:500]
    return result

def options(
    raw: Any,
    *,
    source_keys: tuple[str, ...],
    label_keys: tuple[str, ...],
    attribute_keys: tuple[str, ...],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, Mapping):
            continue
        source_id = value_of(item, source_keys)[:300]
        if not source_id or source_id in seen:
            continue
        seen.add(source_id)
        rows.append(
            {
                "source_id": source_id,
                "label": (value_of(item, label_keys) or source_id)[:500],
                "attributes": attributes(item, attribute_keys),
            }
        )
    return rows

def account_sets(raw: Any) -> list[dict[str, Any]]:
    rows = options(
        raw,
        source_keys=("path", "code"),
        label_keys=("name", "company", "code", "path"),
        attribute_keys=(
            "code",
            "path",
            "company",
            "tax_id",
            "writable",
            "row",
            "root",
            "root_label",
            "mapping",
            # 账套会计期间与本公司分店号（小助手 1.2.2 起）：识别后按单据日期、本方分店挑账套。
            "period_start",
            "period_end",
            "next_end",
            "branch",
            # 与上面原始名单同一组新键（ADR-021）：认账套用，不进池目录（`connections.pool.catalog`）
            "uid",
            "share",
            # 录入标记（第 3 期 E3，1.9.1）：存进池登记、不进池目录，只给两份同期时的重问读
            "entry_mark",
        ),
    )
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        source_id = normalize_express_account_key(row["source_id"])
        if not source_id or source_id in seen:
            continue
        seen.add(source_id)
        normalized.append({**row, "source_id": source_id})
    return normalized
