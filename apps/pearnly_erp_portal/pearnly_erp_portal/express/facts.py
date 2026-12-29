"""一份 Express 账套最近一次读回的整套主档与账套资料（按需请求 ``express_masters`` 的结果，ADR-025）。

存在站点私有目录 ``private/erp_express_facts/<账套键>.json.gz``：主档同步落进 ERP 主档用它，准备写账载荷也用它（对方档、存货、
科目表、部门、存货科目组，写账规则据此核编码、问要人选的项）。换成写账规则认的 ``reported_*`` 时与 Cowork 心跳同一套净化
（共用的 `cc_desktop.wire.report_rules`）：CC 桌面版 1.11.0 起结果里带 ``facts``（与心跳上报同形状的目录、科目表、默认科目）；
旧版只有主档，就从主档里取对方档、存货、部门，没有科目表时写账规则不核科目（同 Cowork 对旧版小助手的口径）。
"""
import fcntl
import gzip
import json
import os
import re
from contextlib import contextmanager

import frappe

from pearnly_core.cc_desktop.contracts import MAPPING_KEYS
from pearnly_core.cc_desktop.wire import report_rules
from pearnly_core.express_rules.push import reuse

FOLDER = "erp_express_facts"
# 读回那一刻的附带信息（CC 桌面版 meta：读的哪个文件夹、各表读了几行、各键条数），`masters._land` 存进资料里这一键
READ_META = "read_meta"
META_KEYS = ("folder", "rows", "counts", "bad_rows")
# 写成回执带回的新建主档行（CC 桌面版 ``meta.new_masters``，12-05，:func:`add_new_masters`）：与读回的整套主档分开存在这一键，只在
# 换成写账规则认的 ``reported_*`` 时并进去（:func:`reported`）；落进 ERP 主档（`masters.apply`）只用读回的那几张。下一次读回整份
# 存下（:func:`save`）时这一键随旧资料一起换掉，读回为准、不重复
WRITTEN = "written_masters"
# 读回落下的时刻（UTC，ISO 串，`masters._land` 存）：6 个默认科目在读回资料与 CC 扫描名单（账套行 ``mapping``）里各有一份，
# 谁新用谁（:func:`newer_than_book`，12-18：ISINFO 改了，盯守马上重读，扫描名单最长 24 小时才重扫）。12-18 前存的资料没有这一键
READ_AT = "read_at"
_KEY = re.compile(r"^[0-9a-f]{40}$")


def _path(key):
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise ValueError("invalid account set key")
    return frappe.get_site_path("private", FOLDER, key + ".json.gz")


@contextmanager
def _locked(key):
    """同一份账套资料的读改写排队（读回整份存下与回执并进新建行可能同时来，在不同的进程里）：账套资料旁的锁文件，独占。"""
    path = _path(key) + ".lock"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def save(key, data):
    with _locked(key):
        _write(key, data)


def _write(key, data):
    path = _path(key)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".part"
    with open(temporary, "wb") as handle:
        handle.write(gzip.compress(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))
    os.replace(temporary, path)


def exists(key) -> bool:
    """这份账套读过、存着账套资料（键不合法回 False）。只看文件在不在，不读内容。"""
    try:
        return os.path.exists(_path(key))
    except ValueError:
        return False


def load(key):
    """读回来的整份（没读过回 None）。一批单一起判定时（`express_rules.push.reuse`）同一份账套只读一次，各张共用、只读。"""
    found = reuse.once(("erp_facts", key), lambda: _load(key))
    if found is None:
        reuse.forget("erp_facts")  # 还没读过的不记：请电脑读好了，同一批后面的单就用得上
    return found


def _load(key):
    try:
        with open(_path(key), "rb") as handle:
            return json.loads(gzip.decompress(handle.read()))
    except (OSError, ValueError):
        return None


def landed(key, data) -> None:
    """这份资料落进 ERP 主档了：这本改过的旧名称（`book_switch.WAS`）用完清掉。期间又读回新的一份就不动，等它自己落库。"""
    from pearnly_erp_portal.express.book_switch import WAS

    if not isinstance(data, dict) or not data.get(WAS):
        return
    with _locked(key):
        now = _load(key)
        if isinstance(now, dict) and now.get(READ_AT) == data.get(READ_AT):
            _write(key, {name: value for name, value in now.items() if name != WAS})


def add_new_masters(key, new) -> int:
    """写成回执带回的新建主档行（``new_masters``，共用层净化）并进这份账套的资料：同名 / 相似判定（`express_rules.push.choices`）
    不等下一次定时读回就看得到刚建的档（12-04 真机：网页刚推两家相近的新供应商，几秒后 LINE 再推一家，出卡前判不出相似，到电脑写时
    才拒写）。按编码，读回目录里已有的、之前回执已记过的都不加（同一份回执再来幂等）；这份账套没读过、或那张目录读回里没有（旧版
    CC 不报供应商）不加——只有几条的目录会被当成整份。回加了几行。"""
    rows = report_rules.sanitize_new_masters(new)
    if not rows:
        return 0
    added = 0
    with _locked(key):
        data = load(key)
        if not isinstance(data, dict):
            return 0
        kept = data.get(WRITTEN) if isinstance(data.get(WRITTEN), dict) else {}
        for side, _keys in report_rules.NEW_MASTER_LISTS:
            read = data.get(side)
            if not isinstance(read, list) or not rows.get(side):
                continue
            noted = [row for row in kept.get(side) or [] if isinstance(row, dict)]
            merged = report_rules.merge_new_rows(read + noted, rows[side])
            if merged:
                fresh = merged[len(read) + len(noted):]
                kept[side] = noted + fresh
                added += len(fresh)
        if added:
            data[WRITTEN] = kept
            _write(key, data)
    return added


def saved_at(key):
    """这份资料最后一次存下的时刻（文件修改时间，秒）；没读过回 None。"""
    try:
        return os.path.getmtime(_path(key))
    except (OSError, ValueError):
        return None


def reported(data) -> dict:
    """整份结果 → 写账规则认的账套资料（``reported_*``，与 Cowork 心跳的净化同一套）。"""
    if not isinstance(data, dict):
        return {}
    return dict(reuse.derived(data, "reported", lambda: _reported(data)))


def _reported(data) -> dict:
    out = {
        "reported_customers": report_rules.sanitize_catalog(data.get("customers") or [], report_rules.CUSTOMER_KEYS),
        "reported_suppliers": report_rules.sanitize_catalog(data.get("suppliers") or [], report_rules.SUPPLIER_KEYS),
        "reported_products": report_rules.sanitize_catalog(data.get("products") or [], report_rules.PRODUCT_CATALOG_KEYS),
        "reported_departments": report_rules.sanitize_catalog(data.get("departments") or [],
                                                              report_rules.DEPARTMENT_KEYS),
    }
    bad = data[READ_META].get("bad_rows") if isinstance(data.get(READ_META), dict) else None
    if isinstance(bad, dict) and bad.get("ARMAS"):
        out["reported_customers_unsure"] = True  # 客户表有读坏的行：找不到现金客户不等于没有（`choices._no_walk_in`）
    if isinstance(data.get("units"), list):
        out["reported_units"] = report_rules.sanitize_catalog(data["units"], report_rules.UNIT_KEYS)
    facts = data.get("facts") if isinstance(data.get("facts"), dict) else {}
    catalog = facts.get("catalog") if isinstance(facts.get("catalog"), dict) else {}
    if facts.get("accounts") is not None:
        out["reported_accounts"] = report_rules.sanitize_accounts(facts["accounts"])
        # 科目表没报全（旧桌面版读到 3000 条就停）：找不到不当成没有（`choices.incomplete`）
        out["reported_accounts_incomplete"] = report_rules.accounts_incomplete(facts)
    fingerprint = report_rules.sanitize_fingerprint(catalog.get("fingerprint"))
    if fingerprint:
        out["catalog_fingerprint"] = fingerprint
    if catalog.get("isacc_candidates") is not None:
        out["reported_stock_acc_groups"] = report_rules.sanitize_stock_acc_groups(catalog["isacc_candidates"])
    out.update(report_rules.pay_reported(data))  # 账套自己的付款 / 收款方式（`express_rules.push.pay_method`，12-24 D-56）
    # 读回之后写成回执带回的新建主档行（:func:`add_new_masters`）：读回目录里没有的码追加在后面
    written = report_rules.sanitize_new_masters(data.get(WRITTEN))
    for side, _keys in report_rules.NEW_MASTER_LISTS:
        merged = report_rules.merge_new_rows(out["reported_" + side], written.get(side) or [])
        if merged:
            out["reported_" + side] = merged
    return out


def departments(data) -> dict:
    """这份账套平时怎么记部门：``usage`` 近一年各单种各部门几张（同 Cowork 心跳那一份的净化）、``books`` 各本单据簿的默认部门
    （ISRUN.DEPCOD，账套里没有的簿没有键）。旧版 CC 桌面版不报，两样都空。"""
    found = data.get("facts") if isinstance(data, dict) and isinstance(data.get("facts"), dict) else {}
    books = found.get("department_books") if isinstance(found.get("department_books"), dict) else {}
    return {"usage": report_rules.sanitize_department_usage(found.get("department_usage")),
            "books": {str(prefix): str(code or "").strip()[:4] for prefix, code in books.items()}}


def accounts_first(rows, subject) -> list:
    """要人选科目时的顺序：这一边最常用的大类在前（进项费用 5、销项收入 4、收银收款 1），其余照旧跟在后面。共用层
    `write_precheck.account_suggest.side_first` 一处定义（Cowork「其他」下拉同用，12-19）。"""
    from pearnly_core.write_precheck import account_suggest

    return account_suggest.side_first(rows, subject)


def stale_for_collection(data) -> bool:
    """这份资料还没被带收款的 CC 桌面版读过（11-11 起主档读回才带 ``receipt_types`` / ``cash_account`` / ``salesmen``）：
    旧资料缺这几项不是「电脑要更新」，是要用新版重读一次（11-15 线上 testerp：TEST 停在 10-27 的旧读回，电脑早是 1.12.21，
    收款一直报需更新）。收款三处（方式、确认卡方式名、销售员）共用这一条判据。"""
    return not isinstance(data, dict) or not isinstance(data.get("receipt_types"), list)


def vat_initem(data):
    """CC 桌面版 1.12.6 测试包 c 起结果里带这份账套 ISINFO.VAT_INITEM（开了逐行 VAT 是 Y）；旧版没有这一项回 None。"""
    facts = data.get("facts") if isinstance(data, dict) and isinstance(data.get("facts"), dict) else {}
    if "vat_initem" not in facts:
        return None
    return str(facts.get("vat_initem") or "").strip().upper()


def newer_than_book(data, key) -> bool:
    """这份读回资料比账套行（CC 扫描名单）上一次变动新：读回时刻晚于报这份账套的各台电脑的行最后一次写入（`books.replace` 只在
    行变时写 ``seen_at``）。没有读回时刻（旧资料）、没有账套行都回 False（照旧以账套行为准）。

    两边都先归一成通道表里的写法（`cc_desktop.contracts.utc_naive`）再比：``read_at`` 可能是服务端存的不带时区 UTC，也可能是 CC 桌面版
    读主档时自己带的 ``…Z``（同一个键，12-18 前存下的资料里只有这一份）；``seen_at`` 是库里不带时区的 UTC（集成 12-19 真机）。"""
    from pearnly_core.cc_desktop import documents
    from pearnly_core.cc_desktop.contracts import utc_naive

    read = utc_naive(data.get(READ_AT)) if isinstance(data, dict) else None
    if read is None or not key:
        return False
    seen = frappe.get_all(documents.BOOK, filters={"book_key": key}, pluck="seen_at",  # bounded: 报这份账套的几台电脑各一行
                          order_by="seen_at desc", limit=1)
    last = utc_naive(seen[0]) if seen else None
    return bool(last and read > last)


def mapping(data) -> dict:
    """1.11.0 起结果里另带这份账套 ISINFO 的 6 个默认科目（心跳的账套行也带，这里是读主档那一刻的）。"""
    facts = data.get("facts") if isinstance(data, dict) and isinstance(data.get("facts"), dict) else {}
    value = facts.get("mapping")
    if not isinstance(value, dict):
        return {}
    return {key: str(value.get(key) or "").strip()[:40] for key in MAPPING_KEYS if str(value.get(key) or "").strip()}
