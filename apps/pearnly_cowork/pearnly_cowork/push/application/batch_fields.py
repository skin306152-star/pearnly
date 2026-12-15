"""上传前按批预选的写账口径：「部门」这一格（Cowork 12-15，评估 docs/work/2026-12-15-cowork-dept-preselect-评估.md）。

用户 12-15：「cowork 那边，cc 出卡，网页端先出预选，line 这边也是先出预选，按批录入」「这个套帐在 erp 有部门主档就给出来让用户选呗，
没有就没有，没有也就是不记」「LINE 上那个可以不出……万一突然有一天这个套帐在 exp 主档那边加了部门呢……能不能自动出？」。

这里是**唯一一份声明**：这一格什么时候出、排在哪一项之后、选项、预填、核对、LINE 跳不跳过。网页「新建录入」对话框（经
`push.application.api.batch_department`）、CC 开始前预选卡（`assistant.precheck_source`）、LINE 发图前的选择（`line.flow`）、
文件夹定时任务的部门预设（`assistant.guided.folder_task`）只读这里的结论，不各写一套判断。

- 出不出：推往 Express、所选账套读回过部门主档且不空才出（三处一致）；没有主档 = 不记，从无到有下一次读到主档就自动出现。
- 选项：第一项「不记部门」（:data:`NONE`），其余是这份账套的部门主档（代码 · 名称）。
- 预填（:func:`judge`，按这份账套这一方向近 12 个月的有效单，会计录的与经我们写入的都算，CC 桌面版 1.12.28 起随主档报 ``department_usage``）：
  · 不足 :data:`USAGE_MIN` 张或没读到 → 不预填、可不选（不选 = 照旧口径：单据簿默认或不记）；
  · 填部门的不到 :data:`UNUSED_SHARE` → 预填「不记部门」（``unused``）；
  · 填了的里同一个部门至少 :data:`FIXED_SHARE` → 预填它；
  · 其他（在变）→ 不预填、必须选。
- LINE 跳过（:func:`line_skip`）：``unused`` 且部门主档的指纹与第一次判为跳过时记下的一样（:data:`push.choices.DEPARTMENT_BASELINE`）。
  主档新增 / 改名 / 删除 → 指纹不同，或这类单开始有人填部门 → 不再 ``unused``：自动恢复出这一步，之后不再自己藏回去。
- 主档多久同步：CC 桌面版每 30 分钟报一次电脑当前所选账套；别的账套用到时读过超过 30 分钟就在后台补读
  （`connections.account_masters.REREAD_AFTER`）。不是即时：Express 里刚加的部门最长约 30 分钟后才进来。
- 值记在票上（识别批次 ``target_department`` → 票 ``push_department``）；推送时经钩子 ``cowork_push_fixed_choices``
  （:func:`fixed_for`）只在推往同一连接、同一份账套时交给写账规则（`express_rules.push.choices.resolve` 部门一段）。
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Mapping, Optional

import frappe

from pearnly_core.express_rules.push.choices import DEPARTMENT_NONE
from pearnly_core.express_rules.targets.identity import normalize_express_account_key
from pearnly_cowork.connections import access as connection_access
from pearnly_cowork.connections import pool

KIND = "department"
NONE = DEPARTMENT_NONE
AFTER = "direction"  # 三处都排在「进项 / 销项」之后
HIDDEN, SHOWN = "hidden", "shown"
# 这一方向的单在 Express 里是哪几种（进项现购 / 赊购，销项赊销 / 现销）
USAGE_TYPES = {"purchase": ("RR", "HP"), "sales": ("IV", "HS")}
USAGE_MIN = 20                 # 少于这么多张不据此预填（统计口径同 12-15 的 143 本账）
UNUSED_SHARE = Decimal("0.1")  # 填了部门的不到 1 成 = 基本不填
FIXED_SHARE = Decimal("0.95")  # 填了的里同一个部门至少 95% = 固定用一个
# LINE 上「基本不填」的账套跳过部门这一步（用户 12-15 定；条件一变自动恢复，见 :func:`line_skip`）。只此一处判断
LINE_SKIP_WHEN_UNUSED = True


def _rows(departments: Any) -> List[Dict[str, str]]:
    rows = []
    for row in departments or ():
        if isinstance(row, Mapping) and str(row.get("code") or "").strip():
            rows.append({"code": str(row["code"]).strip(), "name": str(row.get("name") or "").strip()})
    return rows


def fingerprint(departments: Any) -> str:
    """部门主档内容的指纹（排好序的「代码 + 名称」）：新增 / 改名 / 删除都会变。"""
    rows = sorted((row["code"], row["name"]) for row in _rows(departments))
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()[:32]


def _counts(usage: Any, direction: str) -> Optional[Dict[str, int]]:
    if not isinstance(usage, Mapping):
        return None
    total: Dict[str, int] = {}
    seen = False
    for kind in USAGE_TYPES.get(direction, ()):
        counts = usage.get(kind)
        if not isinstance(counts, Mapping):
            continue
        seen = True
        for code, number in counts.items():
            try:
                total[str(code or "").strip()] = total.get(str(code or "").strip(), 0) + max(0, int(number))
            except (TypeError, ValueError):
                continue
    return total if seen else None


def judge(departments: Any, usage: Any, direction: str) -> Dict[str, Any]:
    """这一方向的部门格（纯函数）：``{"state", "options", "preselect", "required", "unused", "fingerprint"}``。

    ``departments``：这份账套读回的部门主档（None / 空 = 没有，不出）；``usage``：``reported_department_usage``（None = 没读到）。"""
    rows = _rows(departments)
    direction = "sales" if direction == "sales" else "purchase"
    if not rows:
        return {"state": HIDDEN, "options": [], "preselect": "", "required": False, "unused": False, "fingerprint": ""}
    codes = {row["code"] for row in rows}
    out = {"state": SHOWN, "options": [{"code": NONE}] + rows, "preselect": "", "required": False, "unused": False,
           "fingerprint": fingerprint(rows)}
    counts = _counts(usage, direction)
    total = sum(counts.values()) if counts else 0
    if not counts or total < USAGE_MIN:
        return out
    out["required"] = True
    filled = {code: number for code, number in counts.items() if code}
    used = sum(filled.values())
    if Decimal(used) < UNUSED_SHARE * total:
        out.update(preselect=NONE, unused=True)
        return out
    top, number = max(filled.items(), key=lambda item: (item[1], item[0]))
    if top in codes and Decimal(number) >= FIXED_SHARE * used:
        out["preselect"] = top
    return out


def line_skip(view: Mapping[str, Any], baseline: str) -> bool:
    """LINE 上这一步跳不跳过（纯函数）：基本不填、且主档指纹与记下的基准一样（还没记过基准的当一样，调用方随即记下）。"""
    return bool(LINE_SKIP_WHEN_UNUSED and view.get("state") == SHOWN and view.get("unused")
                and (not baseline or baseline == view.get("fingerprint")))


def valid(view: Mapping[str, Any], value: Any) -> str:
    """人选的值在这一格的选项里才收（码或 :data:`NONE`）；不在（伪造 / 主档已变）回空串 = 没选。"""
    value = str(value or "").strip()
    return value if value and any(option["code"] == value for option in view.get("options") or ()) else ""


def label(view: Mapping[str, Any], value: str) -> str:
    """选项的显示名（「代码 · 名称」；不记部门由调用方按词条翻）。"""
    for option in view.get("options") or ():
        if option["code"] == value and value != NONE:
            return " · ".join(part for part in (option["code"], option.get("name") or "") if part)
    return ""


# ── 读库的一侧 ─────────────────────────────────────────────────────────────────────────


def view(connection: str, account_set_key: str, direction: str, *, actor=None) -> Dict[str, Any]:
    """这条连接这份账套这一方向的部门格（调用方已按入口核过录入权限）。不是 Express、没选账套、没有部门主档 → ``hidden``。只读。"""
    key = normalize_express_account_key(account_set_key)
    if not connection or not key:
        return judge(None, None, direction)
    doc = frappe.get_doc("Cowork ERP Connection", connection)
    connection_access.require_connection(doc, actor=actor, lock=False)
    if doc.adapter != "express":
        return judge(None, None, direction)
    found = pool.facts(doc.name, key) or {}
    return judge(found.get("reported_departments"), found.get("reported_department_usage"), direction)


def intake_view(connection: str, account_set_key: str, direction: str) -> Dict[str, Any]:
    """新建录入对话框要这一格（接口 `push.application.api.batch_department`）：要录入权限。"""
    from pearnly_cowork.access import scope

    scope.require("intake")
    return view(connection, account_set_key, direction)


def skip_on_line(connection: str, account_set_key: str, direction: str, found: Mapping[str, Any], *,
                 record: bool = True) -> bool:
    """LINE 跳不跳过这一步；第一次判为跳过时记下主档指纹（基准）。基准只记一次、不自动更新：主档变了就一直出。
    ``record`` 为假（只重问、不写的那一次）只判不记。"""
    from pearnly_cowork.push import choices as memory

    baseline = _baseline(connection, account_set_key, direction)
    skip = line_skip(found, baseline)
    if skip and not baseline and record:
        memory.record(connection, account_set_key, memory.DEPARTMENT_BASELINE, _subject(direction), found["fingerprint"])
    return skip


def _subject(direction: str) -> str:
    return "sales" if direction == "sales" else "purchase"


def _baseline(connection: str, account_set_key: str, direction: str) -> str:
    from pearnly_cowork.push import choices as memory

    found = frappe.db.get_value(memory.DOCTYPE, {"connection": connection, "kind": memory.DEPARTMENT_BASELINE,
                                                 "account_set": normalize_express_account_key(account_set_key),
                                                 "subject": _subject(direction)}, "value")
    return str(found or "")


def fixed_for(history: str, connection: str, account_set: str) -> Dict[str, str]:
    """推送服务的钩子（``cowork_push_fixed_choices``）：这张票上传前这一批选的部门，只在推往票上记的同一连接、同一份账套时给。"""
    row = frappe.db.get_value("Cowork OCR History", history, ["push_connection", "push_account_set", "push_department"],
                              as_dict=True)
    value = str((row or {}).get("push_department") or "").strip()
    if not value or row.push_connection != connection or (
            normalize_express_account_key(row.push_account_set) != normalize_express_account_key(account_set)):
        return {}
    return {KIND: value}


def set_on_documents(names: Iterable[str], value: str) -> int:
    """CC 开始前卡片答的部门写到这一批票上（不进账套记忆）；回写了几张。"""
    count = 0
    for name in sorted({str(item) for item in names or () if item}):
        frappe.db.set_value("Cowork OCR History", name, "push_department", str(value or "")[:20], update_modified=False)  # loop-query: 一张卡里的票，几张到几十张
        count += 1
    return count


__all__ = ["AFTER", "FIXED_SHARE", "HIDDEN", "KIND", "LINE_SKIP_WHEN_UNUSED", "NONE", "SHOWN", "UNUSED_SHARE", "USAGE_MIN",
           "USAGE_TYPES", "fingerprint", "fixed_for", "intake_view", "judge", "label", "line_skip", "set_on_documents", "skip_on_line", "valid",
           "view"]
