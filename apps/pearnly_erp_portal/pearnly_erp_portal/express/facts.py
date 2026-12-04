"""一份 Express 账套最近一次读回的整套主档与账套资料（按需请求 ``express_masters`` 的结果，ADR-025）。

存在站点私有目录 ``private/erp_express_facts/<账套键>.json.gz``：主档同步落进 ERP 主档用它，准备写账载荷也用它（对方档、存货、
科目表、部门、存货科目组，写账规则据此核编码、问要人选的项）。换成写账规则认的 ``reported_*`` 时与 Cowork 心跳同一套净化
（共用的 `cc_desktop.wire.report_rules`）：CC 桌面版 1.11.0 起结果里带 ``facts``（与心跳上报同形状的目录、科目表、默认科目）；
旧版只有主档，就从主档里取对方档、存货、部门，没有科目表时写账规则不核科目（同 Cowork 对旧版小助手的口径）。
"""
import gzip
import json
import os
import re

import frappe

from pearnly_core.cc_desktop.contracts import MAPPING_KEYS
from pearnly_core.cc_desktop.wire import report_rules

FOLDER = "erp_express_facts"
# 读回那一刻的附带信息（CC 桌面版 meta：读的哪个文件夹、各表读了几行、各键条数），`masters._land` 存进资料里这一键
READ_META = "read_meta"
META_KEYS = ("folder", "rows", "counts", "bad_rows")
_KEY = re.compile(r"^[0-9a-f]{40}$")


def _path(key):
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise ValueError("invalid account set key")
    return frappe.get_site_path("private", FOLDER, key + ".json.gz")


def save(key, data):
    path = _path(key)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".part"
    with open(temporary, "wb") as handle:
        handle.write(gzip.compress(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))
    os.replace(temporary, path)


def load(key):
    """读回来的整份（没读过回 None）。"""
    try:
        with open(_path(key), "rb") as handle:
            return json.loads(gzip.decompress(handle.read()))
    except (OSError, ValueError):
        return None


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
    out = {
        "reported_customers": report_rules.sanitize_catalog(data.get("customers") or [], report_rules.CUSTOMER_KEYS),
        "reported_suppliers": report_rules.sanitize_catalog(data.get("suppliers") or [], report_rules.SUPPLIER_KEYS),
        "reported_products": report_rules.sanitize_catalog(data.get("products") or [], report_rules.PRODUCT_KEYS),
        "reported_departments": report_rules.sanitize_catalog(data.get("departments") or [],
                                                              report_rules.DEPARTMENT_KEYS),
    }
    facts = data.get("facts") if isinstance(data.get("facts"), dict) else {}
    catalog = facts.get("catalog") if isinstance(facts.get("catalog"), dict) else {}
    if facts.get("accounts") is not None:
        out["reported_accounts"] = report_rules.sanitize_accounts(facts["accounts"])
    fingerprint = report_rules.sanitize_fingerprint(catalog.get("fingerprint"))
    if fingerprint:
        out["catalog_fingerprint"] = fingerprint
    if catalog.get("isacc_candidates") is not None:
        out["reported_stock_acc_groups"] = report_rules.sanitize_stock_acc_groups(catalog["isacc_candidates"])
    return out


def accounts_first(rows, subject) -> list:
    """要人选科目时的顺序：这一边最常用的大类在前（进项费用 5、销项收入 4），其余照旧跟在后面 —— 只排序不筛，进项也可能记
    资产（同 Cowork 列整张科目表）；收银日汇总的收款科目（``pos|`` 开头）是资产 1 在前。有 Express 科目类型（GROUP）按类型，
    没有按编号首位（同 共用 `write_precheck.account_suggest.expense`）。"""
    subject = str(subject or "")
    group = "4" if subject.startswith("sales|") else "1" if subject.startswith("pos|") else "5"

    def first(row):
        kind = str(row.get("type") or "").strip()
        return kind == group if kind else str(row.get("code") or "").strip()[:1] == group

    return sorted(rows, key=lambda row: not first(row))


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


def mapping(data) -> dict:
    """1.11.0 起结果里另带这份账套 ISINFO 的 6 个默认科目（心跳的账套行也带，这里是读主档那一刻的）。"""
    facts = data.get("facts") if isinstance(data, dict) and isinstance(data.get("facts"), dict) else {}
    value = facts.get("mapping")
    if not isinstance(value, dict):
        return {}
    return {key: str(value.get(key) or "").strip()[:40] for key in MAPPING_KEYS if str(value.get(key) or "").strip()}
