"""一条连接当前的账套目录（服务端存着的那份），给系统内部读：识别后自动挑账套、LINE 卡片写账套名。

调用方已按入口授权（识别落库、推卡片），这里不做会话权限判断、不加锁、不刷新目录。
"""
from pearnly_core.express_rules.targets.identity import normalize_express_account_key
from . import left_over, model
from .state import CONNECTION, SNAPSHOT, heads, read, scope


def current(connection):
    """(adapter, 当前目录的账套行)；还没有目录或目录不属于这条连接当前版本 → 空列表。"""
    doc = read(CONNECTION, connection, lock=False)
    _, _, key = scope(None)
    head = heads(doc).get(key, {})
    if not head.get("snapshot_id"):
        return doc.adapter, []
    snapshot = read(SNAPSHOT, head["snapshot_id"], lock=False)
    if snapshot.connection != doc.name or snapshot.connection_revision != doc.record_revision:
        return doc.adapter, []
    return doc.adapter, model.parse(snapshot.body).get("account_sets") or []


def account_label(connection, account_set_key):
    """账套键 → 界面上的名字：Express「年度文件夹 · 登录列表名」，MR.ERP「公司 · 年度」；找不到返 ''。目录里还有同名的、或公司用的是
    另一本（`left_over`）时带上位置，看得出写的是哪一本（D-222）。"""
    if not connection or not account_set_key:
        return ""
    adapter, rows = current(connection)
    key = normalize_express_account_key(account_set_key) if adapter == "express" else str(account_set_key).strip()
    rows = [row for row in rows if isinstance(row, dict)]
    row = next((row for row in rows if str(row.get("source_id") or "") == key), None)
    if row is None:
        return ""
    name = _name(adapter, row)
    where = left_over.place(adapter, key)
    if where and (sum(_name(adapter, other) == name for other in rows) > 1 or key in left_over.keys(connection, adapter, rows)):
        return f"{name} · {where}"
    return name


def _name(adapter, row):
    attributes = row.get("attributes") or {}
    parts = ((attributes.get("root_label"), row.get("label")) if adapter == "express"
             else (attributes.get("company"), row.get("label")))
    return " · ".join(str(part).strip() for part in parts if str(part or "").strip())
