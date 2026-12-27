"""Bounded native connection inputs; no framework, clock, or IO."""
from copy import deepcopy
import hashlib
import ipaddress
import json
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

from pearnly_core.mrerp.urls import validate_url as _validate_system_url

CONFIG_KEYS = frozenset((
    "system_url", "comidyear", "seldb", "account_set", "account_dir", "express_root",
    "account_company", "account_set_row", "revenue_acc", "ar_acc", "vat_output_acc",
    "fallback_acc", "ap_acc", "vat_input_acc", "directions", "autonomy", "default_doctype",
    "method", "posting_profile", "stock_acccod", "seed_customer_code", "seed_product_code", "generic_product_code",
))
REPORTED_KEYS = frozenset(("reported_accounts", "reported_products", "reported_customers",
    "reported_suppliers", "reported_departments", "reported_warehouses", "reported_units", "reported_department_usage", "reported_payment_types",
    "reported_receipt_types", "reported_cash_account",
    "reported_stock_acc_groups", "reported_catalog_incomplete", "reported_accounts_incomplete", "catalog_fingerprint", "max_payload_version", "companion_version"))
# 一份账套主档存进一行的上限：上报、账套资料、目录快照、推送准备同一个数（12-22；原来各写 16MB / 8MB，三张目录各 2 万行就到）。
# 理由：整行一次写入，要放得进 MariaDB 的 `max_allowed_packet`（生产 64MB）还留一半余量。超过照实报错，不截断。
FACTS_MAX_BYTES = 32 * 1024 * 1024
SECRET_FIELDS = ("credential_username", "credential_password", "credential_token")
# 池里没有连接级的默认账套（ADR-021，方案 2.3 第 7 条）：旧心跳写进 Express 连接配置的所选账套与 6 个科目映射属于当时
# 上报的那台电脑，多台电脑时说不清是谁的。读配置的地方一律不再把它们当默认（选目标、冻结、推送准备都按池目录核），
# 数据原样留着、不升连接版本（不作废任何排队的单）。MR.ERP 不受影响。
EXPRESS_DEFAULT_KEYS = frozenset(("account_set", "account_dir", "express_root", "account_company", "account_set_row",
                                  "revenue_acc", "ar_acc", "vat_output_acc", "fallback_acc", "ap_acc", "vat_input_acc"))
# 池化前心跳写进连接配置的账套名单（当时上报那一台的写法），池化后不再写（`collector` 不碰 config_json），只剩旧残留：
# 账套与程序目录一律以池目录（登记 / 目录快照）为准，读配置时一并去掉，不让目录证据、冻结、选项兜底再读到它（12-15）。
EXPRESS_LEGACY_LIST_KEYS = frozenset(("reported_account_sets", "account_sets_seen_at"))


class ConnectionError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def parse(value, default=None):
    return json.loads(value) if isinstance(value, str) else (deepcopy(value) if value is not None else default)


def fingerprint(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()


def request_identity(site, actor, purpose, key):
    if not isinstance(key, str) or not key.strip() or len(key) > 200:
        raise ConnectionError("connection.request_key_invalid")
    return str(uuid5(NAMESPACE_URL, dumps([site, actor, purpose, key])))


# 每条连接只记最近这么多个请求号（重放去重用：同一个号重发回同一次请求）。重发都在几秒到几分钟内，留 100 个够用；原来从不删，
# 连接这一行越写越长（D-130）。
KEEP_ALIASES = 100


def with_alias(aliases, identity, request_id, request_hash, at):
    """记上这个请求号，回要存的 JSON：只留最近 :data:`KEEP_ALIASES` 个。早先记的没有时刻，算最旧。"""
    kept = {key: value for key, value in aliases.items() if key != identity and isinstance(value, dict)}
    recent = sorted(kept, key=lambda key: str(kept[key].get("at") or ""), reverse=True)[:KEEP_ALIASES - 1]
    return dumps({**{key: kept[key] for key in recent},
                  identity: {"request_id": request_id, "request_hash": request_hash, "at": at.isoformat()}})


def boolean(value):
    if value in (True, 1, "1"):
        return 1
    if value in (False, 0, "0"):
        return 0
    raise ConnectionError("connection.config_invalid")


def configuration(adapter, value):
    if adapter not in {"express", "mrerp"}:
        raise ConnectionError("connection.adapter_invalid")
    value = parse(value, {})
    if not isinstance(value, dict) or set(value) - CONFIG_KEYS or len(dumps(value).encode()) > 65536:
        raise ConnectionError("connection.config_invalid")
    # Credentials, collector facts and binding identity have separate writers.
    result = deepcopy(value)
    for key, item in result.items():
        if key == "posting_profile":
            if (not isinstance(item, dict) or set(item) - {"posting_mode", "inventory_usage"}
                    or item.get("posting_mode") not in {"non_stock", "direct_account", "stock", "manual_review"}
                    or item.get("inventory_usage", "unknown") not in {"none", "perpetual", "mixed", "unknown"}):
                raise ConnectionError("connection.config_invalid")
        elif key == "directions":
            entries = item.split(",") if isinstance(item, str) else item
            if not isinstance(entries, list) or any(not isinstance(v, str) for v in entries):
                raise ConnectionError("connection.config_invalid")
            if {v.strip().lower() for v in entries if v.strip()} - {"purchase", "sales"}:
                raise ConnectionError("connection.config_invalid")
        elif not isinstance(item, (str, int, bool, type(None))):
            raise ConnectionError("connection.config_invalid")
        if isinstance(item, str) and len(item) > 2000:
            raise ConnectionError("connection.config_invalid")
    if result.get("autonomy") not in (None, "", "manual", "standard", "auto"):
        raise ConnectionError("connection.config_invalid")
    if adapter == "mrerp":
        result.setdefault("system_url", "https://www.mrerp4sme.com")
    if result.get("system_url"):
        validate_url(result["system_url"])
    return result


def pool_config(adapter, config):
    """读到的连接配置去掉 Express 连接级默认账套（:data:`EXPRESS_DEFAULT_KEYS`）与池化前的旧账套名单
    （:data:`EXPRESS_LEGACY_LIST_KEYS`）；别的键、MR.ERP 原样。"""
    config = parse(config, {}) or {}
    if adapter != "express":
        return config
    dropped = EXPRESS_DEFAULT_KEYS | EXPRESS_LEGACY_LIST_KEYS
    return {key: value for key, value in config.items() if key not in dropped}


def validate_url(value):
    """Storage syntax guard. Outbound adapters must separately pin public DNS.

    规则在共用层 `pearnly_core.mrerp.urls`（2026-11-02 搬去，MR.ERP 会话与 ERP 共用）；这里照旧抛本域的错误码。"""
    try:
        return _validate_system_url(value)
    except ValueError:
        raise ConnectionError("connection.url_invalid") from None


def preparation(value):
    """Only a trusted collector can attest complete source-context collection."""
    if value is None:
        return None
    value = parse(value)
    required = {"complete", "account_set", "root_key", "mappings", "supplier_profiles", "bank_index", "reported_config"}
    if not isinstance(value, dict) or set(value) != required or type(value["complete"]) is not bool:
        raise ConnectionError("connection.preparation_invalid")
    if (not isinstance(value["account_set"], str) or not value["account_set"].strip()
            or not isinstance(value["root_key"], (str, type(None)))
            or not isinstance(value["mappings"], dict) or not isinstance(value["supplier_profiles"], dict)
            or not isinstance(value["bank_index"], list) or not isinstance(value["reported_config"], dict)
            or set(value["reported_config"]) - REPORTED_KEYS or len(dumps(value).encode()) > FACTS_MAX_BYTES):
        raise ConnectionError("connection.preparation_invalid")
    if (set(value["mappings"]) != {"accounts", "clients"}
            or any(not isinstance(value["mappings"][k], list) for k in ("accounts", "clients"))
            or any(not isinstance(row, dict) for k in ("accounts", "clients") for row in value["mappings"][k])):
        raise ConnectionError("connection.preparation_invalid")
    return deepcopy(value)
