"""Pure legacy Companion report rules; authentication and persistence stay outside.

Source ec2e5c957e6b. Raw caches and target projections deliberately retain
separate sanitizers. The caller supplies current report/config values and time.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Mapping

from pearnly_core.cc_desktop.wire.report_rules import (  # 上报内容的净化规则在共用层（ADR-025）
    CUSTOMER_KEYS as _CUSTOMER_KEYS, DEPARTMENT_KEYS as _DEPARTMENT_KEYS, PRODUCT_CATALOG_KEYS as _PRODUCT_CATALOG_KEYS,
    SUPPLIER_KEYS as _SUPPLIER_KEYS, UNIT_KEYS as _UNIT_KEYS, WAREHOUSE_KEYS as _WAREHOUSE_KEYS,
    account_sets as _account_sets, options as _options, sanitize_accounts as _sanitize_accounts,
    accounts_incomplete, catalog_incomplete, sanitize_catalog as _sanitize_catalog, sanitize_department_usage as _sanitize_department_usage,
    sanitize_fingerprint as _sanitize_fingerprint, pay_reported,
    sanitize_stock_acc_groups as _sanitize_stock_acc_groups)
from pearnly_core.cc_desktop.wire import route_contracts
from pearnly_cowork.connections import desktop_update
from pearnly_core.express_rules.targets.identity import normalize_express_account_key
from pearnly_cowork.targets.projection import MAX_ACCOUNT_SETS



# Fixed-source pure definitions: services/erp/express_push/agent_account_sets.py


_ACCOUNT_SET_KEYS = (
    "code",
    "name",
    "name_en",
    "company",
    "tax_id",
    "path",
    "root",
    "root_label",
    "row",
    "writable",
    # 多台电脑（ADR-021，方案 2.3）：账套目录的文件号与网络路径，认同一份物理账套用（`targets.identity.resolve`）。
    # 旧版不报，按路径认。
    "uid",
    "share",
    # 第 3 期 E3（CC 桌面版 1.9.1）：录入标记，Express GLJNL.DBF 表头的最后更新日期与记录数（``YYYY-MM-DD/记录数``）。
    # 旧版不报；存进池登记、不进目录（`connections.pool.entered_of`）
    "entry_mark",
)

_ACCOUNT_MAPPING_KEYS = (
    "revenue_acc",
    "ar_acc",
    "vat_output_acc",
    "fallback_acc",
    "ap_acc",
    "vat_input_acc",
)

# 有意改动（用户 2026-10-07）：来源版本这里只留前 50 个。推送前核「小助手报过这份账套、可写」
# （`connections.preparation.reported_writable`、`push.express.account_rules`、选目标 / 冻结目标的数据目录配对）
# 读的就是这份，而网页可选的账套来自目录投影（上限 ``MAX_ACCOUNT_SETS``）：排在 50 名以外的账套能选、推不了。
# 两边用同一个上限。
_MAX_ACCOUNT_SETS = MAX_ACCOUNT_SETS

def _sanitize_account_sets(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw[:_MAX_ACCOUNT_SETS]:
        if not isinstance(item, dict):
            continue
        clean: dict[str, Any] = {}
        for key in _ACCOUNT_SET_KEYS:
            value = item.get(key)
            if key == "writable":
                clean[key] = bool(value)
            elif key == "row" and value not in (None, ""):
                try:
                    clean[key] = max(0, int(value))
                except (TypeError, ValueError):
                    pass
            elif value is not None:
                clean[key] = str(value)[:200]
        mapping = item.get("mapping")
        if isinstance(mapping, dict):
            clean_mapping = {
                key: str(mapping.get(key) or "").strip()[:40]
                for key in _ACCOUNT_MAPPING_KEYS
                if str(mapping.get(key) or "").strip()
            }
            if clean_mapping:
                clean["mapping"] = clean_mapping
        if clean.get("code") or clean.get("name"):
            out.append(clean)
    return out


# Fixed-source pure definitions: services/erp/express_push/agent_reporting.py


_SELECTED_ACCOUNT_KEYS = (
    "account_set",
    "account_dir",
    "account_company",
    "account_set_row",
    "express_root",
)

def _clean_selected(fields: Dict[str, Any]) -> Dict[str, Any]:
    """从上报 dict 取所选账套整组的非空字段(account_set_row 转 int)。"""
    sel: Dict[str, Any] = {}
    for k in _SELECTED_ACCOUNT_KEYS:
        v = (fields or {}).get(k)
        if k == "account_set_row":
            if v is not None and str(v).strip() != "":
                try:
                    sel[k] = int(v)
                except (TypeError, ValueError):
                    pass
        elif v is not None and str(v).strip() != "":
            sel[k] = str(v).strip()
    return sel

def selected_account_changed(current: Dict[str, Any], reported: Dict[str, Any]) -> bool:
    """上报的所选账套整组是否与已存 config 不同(防每拍无谓写库)。"""
    for k in _SELECTED_ACCOUNT_KEYS:
        if str((reported or {}).get(k) or "").strip() != str((current or {}).get(k) or "").strip():
            return True
    return False

_MAPPING_KEYS = (
    "revenue_acc",
    "ar_acc",
    "vat_output_acc",
    "fallback_acc",
    "ap_acc",
    "vat_input_acc",
)


# Fixed-source pure definitions: services/erp/express_target_projection.py


_COLLECTOR_KIND = "companion"

def _selected_account_set(body: Mapping[str, Any]) -> str:
    return normalize_express_account_key(body.get("account_set") or body.get("account_dir"))

def _ensure_selected_choice(
    account_sets: list[dict[str, Any]], body: Mapping[str, Any], selected_key: str
) -> list[dict[str, Any]]:
    if not selected_key or any(row["source_id"] == selected_key for row in account_sets):
        return account_sets
    return [
        *account_sets,
        {
            "source_id": selected_key,
            "label": str(body.get("account_company") or selected_key).strip()[:500],
            "attributes": {
                "path": str(body.get("account_dir") or selected_key).strip()[:500],
                "writable": True,
            },
        },
    ]

def _masters(body: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    catalog = body.get("catalog") if isinstance(body.get("catalog"), Mapping) else {}
    return {
        "products": _options(
            catalog.get("products"),
            source_keys=("code",),
            label_keys=("name", "code"),
            attribute_keys=("kind",),
        ),
        "customers": _options(
            catalog.get("customers"),
            source_keys=("code",),
            label_keys=("name", "code"),
            attribute_keys=("tax_id", "kind", "branch"),
        ),
        "accounts": _options(
            body.get("accounts"),
            source_keys=("code",),
            label_keys=("name", "code"),
            attribute_keys=("type",),
        ),
    }

def stored_options(entity: str, rows: Any) -> list[dict[str, Any]]:
    """账套资料里存着的一张主档（净化过的上报行）→ 目录快照里这一项（``products`` / ``customers``）的下拉选项，与读回时同一写法
    （`collector` 这次不落空表、沿用上次时用）。"""
    return _masters({"catalog": {entity: rows if isinstance(rows, list) else []}})[entity]

def _form_schema() -> dict[str, Any]:
    fields = [
        {
            "key": "product_id",
            "label": "Product",
            "type": "reference",
            "options_source": "products",
        },
        {
            "key": "customer_id",
            "label": "Customer",
            "type": "reference",
            "options_source": "customers",
        },
        {
            "key": "account_id",
            "label": "Account",
            "type": "reference",
            "options_source": "accounts",
        },
    ]
    fields.extend(
        {
            "key": f"{entity[:-1]}_id",
            "label": entity.title(),
            "type": "unsupported",
            "visible": False,
            "attributes": {"status": "collector_not_connected"},
        }
        for entity in ("suppliers", "units", "branches")
    )
    return {"fields": fields}

def _capabilities() -> dict[str, Any]:
    actions = [
        {"key": f"master.{entity}.read", "label": entity.title()}
        for entity in ("products", "customers", "accounts")
    ]
    actions.extend(
        {
            "key": f"master.{entity}.read",
            "label": entity.title(),
            "enabled": False,
            "block_reason": "erp.target_projection_collector_not_connected",
        }
        for entity in ("suppliers", "units", "branches")
    )
    return {"actions": actions}

def _collector(body: Mapping[str, Any]) -> dict[str, str]:
    version = str(body.get("companion_version") or "").strip()[:200]
    result = {"kind": _COLLECTOR_KIND}
    if version:
        result["adapter_version"] = version
    return result

def _endpoint_observation(
    body: Mapping[str, Any], account_sets: list[dict[str, Any]], observed_at: datetime
) -> dict[str, Any]:
    return {
        "adapter": "express",
        "observed_at": observed_at,
        "collector": _collector(body),
        "account_sets": account_sets,
        "masters": {},
        "form_schema": {"fields": []},
        "capabilities": {"actions": []},
    }

def _account_observation(
    body: Mapping[str, Any],
    account_sets: list[dict[str, Any]],
    selected_key: str,
    observed_at: datetime,
) -> dict[str, Any]:
    return {
        "adapter": "express",
        "account_set_key": selected_key,
        "observed_at": observed_at,
        "collector": _collector(body),
        "account_sets": account_sets,
        "masters": _masters(body),
        "form_schema": _form_schema(),
        "capabilities": _capabilities(),
    }


SELECTED_KEYS = frozenset(_SELECTED_ACCOUNT_KEYS)
MAPPING_KEYS = frozenset(_MAPPING_KEYS)
CACHE_KEYS = frozenset((
    "reported_account_sets", "account_sets_seen_at", "reported_accounts", "accounts_seen_at",
    "reported_products", "reported_customers", "reported_suppliers", "reported_departments",
    "reported_warehouses", "reported_units", "reported_department_usage", "reported_payment_types", "reported_receipt_types", "reported_cash_account", "reported_catalog_incomplete", "reported_accounts_incomplete",
    "catalog_seen_at", "catalog_fingerprint",
    "reported_stock_acc_groups", "stock_acc_groups_seen_at", "max_payload_version",
    "companion_version", "agent_device_name", "agent_last_seen_at", "reindex_runner", "operator_targets",
    "update_hold",
    # 自动更新被 Windows 拦下（`desktop_update`，教程问题第 1 条）：只在变了时进补丁，上报记录不为它每拍重写
    desktop_update.KEY,
))
PATCH_KEYS = SELECTED_KEYS | MAPPING_KEYS | CACHE_KEYS
RUNNER_STATES = frozenset(("ok", "missing", "broken"))


class ReportError(ValueError):
    def __init__(self):
        self.code = "companion.report_invalid"
        super().__init__(self.code)


@dataclass(frozen=True)
class ReportPlan:
    offline: bool
    patch: dict
    observations: list[dict]
    projection_error: dict | None
    completion: dict | None
    response: dict
    lease_selection: str = ""
    # 这次心跳带的是哪份账套的主档（按单个账套刷新时）；空 = 小助手默认账套的例行上报。
    refreshed_account: str = ""
    # 这台电脑整份上报的账套名单（投影行，含文件号 / 网络路径）；没报名单（含只报「没变」）是 None。
    account_sets: list | None = None


def plan_report(body: Mapping, previous: Mapping, observed_at: datetime) -> ReportPlan:
    """Plan a report using server-supplied previous values and an aware UTC time.

    This never grants identity, changes native Connection metadata, completes a
    refresh lease, or attests ERP preparation. Those are the caller's duties.
    """
    if (not isinstance(body, Mapping) or not isinstance(previous, Mapping)
            or not isinstance(observed_at, datetime) or observed_at.tzinfo is None
            or observed_at.utcoffset() != timedelta(0)):
        raise ReportError()
    if body.get("offline"):
        return ReportPlan(True, {"agent_last_seen_at": "1970-01-01 00:00:00+00"}, [], None, None,
                          {"connected": False})
    timestamp = observed_at.isoformat()
    patch = {"agent_last_seen_at": timestamp}
    device = str(body.get("device") or "")
    if device:
        patch["agent_device_name"] = device[:60]
    stored = accounts_stored = 0
    if body.get("account_sets") is not None:
        values = _sanitize_account_sets(body["account_sets"])
        patch.update(reported_account_sets=values, account_sets_seen_at=timestamp)
        stored = len(values)
    if body.get("accounts") is not None:
        values = _sanitize_accounts(body["accounts"])
        patch.update(reported_accounts=values, reported_accounts_incomplete=accounts_incomplete(body), accounts_seen_at=timestamp)
        accounts_stored = len(values)
    mapping = body.get("mapping")
    if mapping is not None:
        # The old route raises AttributeError on nonempty non-object mapping.
        # Preserve rejection, with a stable transport-independent error code.
        if mapping and not isinstance(mapping, Mapping):
            raise ReportError()
        for key in _MAPPING_KEYS:
            value = str((mapping or {}).get(key) or "").strip()[:40]
            if value:
                patch[key] = value
    catalog = body.get("catalog")
    if isinstance(catalog, dict):
        patch.update(reported_products=_sanitize_catalog(catalog.get("products") or [], _PRODUCT_CATALOG_KEYS),
                     reported_customers=_sanitize_catalog(catalog.get("customers") or [], _CUSTOMER_KEYS),
                     reported_catalog_incomplete=catalog_incomplete(catalog),  # 没报全的几张：对不上不等于账套里没有
                     catalog_seen_at=timestamp)
        # 旧版小助手不报这几份：不写空表冒充「这份账套没有供应商 / 部门 / 仓库」（仓库 CC 桌面版 1.12.18 起报）。
        for key, keys in (("suppliers", _SUPPLIER_KEYS), ("departments", _DEPARTMENT_KEYS),
                          ("warehouses", _WAREHOUSE_KEYS), ("units", _UNIT_KEYS)):
            if catalog.get(key) is not None:
                patch[f"reported_{key}"] = _sanitize_catalog(catalog.get(key) or [], keys)
        if catalog.get("department_usage") is not None:
            # 部门用法（1.12.28 起）：旧版不报，不写空的冒充「这份账套从不填部门」（按批预选部门据此预填，`connections.batch_fields`）
            patch["reported_department_usage"] = _sanitize_department_usage(catalog["department_usage"])
        patch.update(pay_reported(catalog))  # 账套自己的付款 / 收款方式（12-24 D-56）：旧版不报，不写空的
        fingerprint = _sanitize_fingerprint(catalog.get("fingerprint"))
        if fingerprint:
            patch["catalog_fingerprint"] = fingerprint
        if catalog.get("isacc_candidates") is not None:
            patch.update(reported_stock_acc_groups=_sanitize_stock_acc_groups(catalog["isacc_candidates"]),
                         stock_acc_groups_seen_at=timestamp)
    selected = str(body.get("account_set") or "").strip() or None
    if selected and selected_account_changed(previous, body):
        patch.update(_clean_selected(body))
    if body.get("max_payload_version") is not None:
        try:
            version = int(body["max_payload_version"])
        except (TypeError, ValueError):
            version = 0
        if version >= 1:
            patch["max_payload_version"] = version
    if previous.get("companion_version") != body.get("companion_version"):
        version = str(body.get("companion_version") or "").strip()
        if version and len(version) <= 20:
            patch["companion_version"] = version
    # 索引重建程序在不在 / 能不能跑（1.12.3 起报；缺了就拒写转人工）：旧版不带，保留上次
    if body.get("reindex_runner") in RUNNER_STATES and previous.get("reindex_runner") != body["reindex_runner"]:
        patch["reindex_runner"] = body["reindex_runner"]
    # 自动更新在等遗留的写入撤销日志（1.12.51 起报，空串 = 没在等）：旧版不带、认不出的不记，保留上次；变了才写
    hold = route_contracts.stored_hold(body.get("update_hold"))
    if hold is not None and (previous.get("update_hold") or "") != hold:
        patch["update_hold"] = hold
    # 能代录到哪些目标（ADR-026，载荷 18 起报）：旧版不带、认不出的不记，保留上次；变了才写（存在电脑行上）
    targets = route_contracts.stored_targets(body.get("operator_targets"))
    if targets and previous.get("operator_targets") != targets:
        patch["operator_targets"] = targets
    # 旧版 CC 桌面版不带这个键：保留上次的值；带了（含 null = 没被拦）就以这次为准，变了才写。
    if desktop_update.KEY in body:
        blocked = desktop_update.parse(body.get(desktop_update.KEY))
        if blocked != previous.get(desktop_update.KEY):
            patch[desktop_update.KEY] = blocked

    account_sets = _account_sets(body.get("account_sets"))
    selected_key = _selected_account_set(body)
    reported_sets = body.get("account_sets") is not None
    # 小助手声明「账套名单与上次相同」（2026-10-08 心跳瘦身：名单只在变化时才整份上传）：这次不带名单，
    # 也不发目录观测，网页上的账套目录保持上次那份；不能像没报名单时那样把目录换成只剩所选的一个。
    unchanged = not reported_sets and body.get("account_sets_unchanged") is True
    if not reported_sets and not unchanged:
        account_sets = _ensure_selected_choice(account_sets, body, selected_key)
    scope = str(body.get("master_refresh_scope") or "").strip()
    request_id = body.get("master_refresh_request_id")
    error = str(body.get("master_refresh_error") or "").strip()
    refreshed = normalize_express_account_key(body.get("master_refresh_account_set"))
    projection_key = refreshed if scope == "account_set" and refreshed else selected_key
    observations, projection_error, completion = [], None, None
    if reported_sets and not account_sets:
        error = error or "ERR_ACCOUNT_SET_EMPTY"
        projection_error = {"scope": "account_set" if scope == "account_set" else "endpoint",
                            "account_set": projection_key if scope == "account_set" else None, "error_code": error}
        if request_id and scope in {"endpoint", "account_set"}:
            completion = {"request_id": request_id, "scope": scope, "account_set": projection_key, "error_code": error}
    elif account_sets or (isinstance(catalog, Mapping) and selected_key) or (unchanged and error):
        # 「没变」也可以带着读取失败的答复（D-214）：电脑名单不全时不交名单，只说这次没读成
        if request_id and error and scope in {"endpoint", "account_set"}:
            completion = {"request_id": request_id, "scope": scope, "account_set": projection_key, "error_code": error}
        if account_sets:
            observations.append(_endpoint_observation(body, account_sets, observed_at))
            if request_id and scope == "endpoint" and not error:
                completion = {"request_id": request_id, "scope": scope, "account_set": selected_key, "error_code": None}
        if isinstance(catalog, Mapping) and projection_key and any(row["source_id"] == projection_key for row in account_sets):
            observations.append(_account_observation(body, account_sets, projection_key, observed_at))
            if request_id and scope == "account_set" and not error:
                completion = {"request_id": request_id, "scope": scope, "account_set": projection_key, "error_code": None}
    response = {"connected": True, "account_set": selected or previous.get("account_set"),
                "method": previous.get("method") or "rpa", "account_sets_received": stored,
                "accounts_received": accounts_stored}
    # The response may display the previous selection. Refresh leasing must use
    # only this heartbeat's choice; the legacy lease then canonicalizes its key.
    lease_selection = str(body.get("account_set") or body.get("account_dir") or "").strip()
    # 只有这次按单个账套读取成功、且确实带回了目录，这些主档才属于那份账套；读取失败时心跳里带的是
    # 小助手默认账套的缓存（例如重启后账套还没扫完），不能记到被刷新的账套名下。
    account_refreshed = scope == "account_set" and refreshed and not error and isinstance(catalog, Mapping)
    return ReportPlan(False, deepcopy(patch), deepcopy(observations), projection_error, completion,
                      response, lease_selection=lease_selection,
                      refreshed_account=refreshed if account_refreshed else "",
                      account_sets=deepcopy(account_sets) if reported_sets else None)
