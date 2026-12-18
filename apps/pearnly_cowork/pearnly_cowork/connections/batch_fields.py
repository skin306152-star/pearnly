"""上传前按批预选的写账口径：「部门」这一格（Cowork 12-15，评估 docs/work/2026-12-15-cowork-dept-preselect-评估.md）。

用户 12-15：「cowork 那边，cc 出卡，网页端先出预选，line 这边也是先出预选，按批录入」「这个套帐在 erp 有部门主档就给出来让用户选呗，
没有就没有，没有也就是不记」「LINE 上那个可以不出……万一突然有一天这个套帐在 exp 主档那边加了部门呢……能不能自动出？」。

这里是**唯一一份声明**：这一格什么时候出、排在哪一项之后、选项、预填、核对、LINE 跳不跳过。网页「新建录入」对话框（经
`push.application.api.batch_department`）、CC 开始前预选卡（`assistant.precheck_source`）、LINE 发图前的选择（`line.flow`）
只读这里的结论，不各写一套判断。放在 connections 域：部门主档本来就是这里存的账套资料，line / push / assistant / folder_intake
都可以依赖 connections（`architecture-policy.json`），而 line 只许经 card_save 碰 push、也不依赖 contracts。

- 出不出：推往 Express、所选账套读回过部门主档且不空才出（CC 预选卡、LINE）；没有主档 = 不记，从无到有下一次读到主档就自动出现。
  网页（新建录入弹窗、网页文件夹任务）例外（用户 12-18，:func:`offered` / :func:`dialog`）：没有部门时照样出，只有「不记部门」并预选。
- 选项：第一项「不记部门」（:data:`NONE`），其余是这份账套的部门主档（代码 · 名称）。
- 预填（:func:`judge`，按这份账套这一方向近 12 个月的有效单，会计录的与经我们写入的都算，CC 桌面版 1.12.28 起随主档报 ``department_usage``）：
  · 不足 :data:`USAGE_MIN` 张或没读到 → 不预填、可不选（不选 = 照旧口径：单据簿默认或不记）；
  · 填部门的不到 :data:`UNUSED_SHARE` → 预填「不记部门」（``unused``）；
  · 填了的里同一个部门至少 :data:`FIXED_SHARE` → 预填它；
  · 其他（在变）→ 不预填、必须选。
- LINE 跳过（:func:`line_skip`）：``unused`` 且部门主档的指纹与第一次判为跳过时记下的一样（记在账套资料附注 :data:`BASELINE_NOTE`）。
  主档新增 / 改名 / 删除 → 指纹不同，或这类单开始有人填部门 → 不再 ``unused``：自动恢复出这一步，之后不再自己藏回去。
- 主档多久同步：CC 桌面版每 30 分钟报一次电脑当前所选账套；别的账套用到时读过超过 30 分钟就在后台补读
  （`connections.account_masters.REREAD_AFTER`）。不是即时：Express 里刚加的部门最长约 30 分钟后才进来。
- 值记在票上（识别批次 ``target_department`` → 票 ``push_department``）；推送时经钩子 ``cowork_push_fixed_choices``
  （`push.application.batch_department.fixed_for`）只在推往同一连接、同一份账套时交给写账规则（`express_rules.push.choices.resolve`）。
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
# 基准记在账套资料附注里的键（按方向）
BASELINE_NOTE = "department_baseline_"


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
        # ``read``：读过、确实一个部门都没有（区别于还没读到：那时可能有部门，不能当没有，网页弹窗不预选「不记部门」）
        return {"state": HIDDEN, "options": [], "preselect": "", "required": False, "unused": False, "fingerprint": "",
                "read": departments is not None}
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


def offered(departments: Any, *, web: bool) -> List[Dict[str, str]]:
    """部门这一格的选项（纯函数，所有入口同一份判断；用户 12-18：「这个套账有部门就有选项部门+不记部门；这个套账无部门网页就只默认选项
    不记部门，其它入口无部门的不出选择，因为本身就没有」）：有部门 = 「不记部门」+ 各部门；没有部门时网页（新建录入弹窗、网页文件夹任务）
    只有「不记部门」，其它入口（LINE、CC 各卡、CC 定时任务页）是空 = 不出这一格。没有部门时写账也不记部门（`express_rules.push.choices`）。"""
    rows = _rows(departments)
    return [{"code": NONE}] + rows if rows or web else []


def dialog(view: Mapping[str, Any]) -> Dict[str, Any]:
    """网页「新建录入」弹窗这一格（纯函数）：Express 选定账套与方向后总出，选项照 :func:`offered` 的网页口径；预填照 :func:`judge`
    （按进 / 销分别判），读过且没有部门时预填「不记部门」；还没读到时只列它、不预填（可能有部门，预填了会在读回后按「不记部门」
    写、要求载荷 24 版）；不打必填星号（用户 12-17）。CC 预选卡、LINE 仍读 :func:`judge`（没有部门不出题）。"""
    rows = [option for option in view.get("options") or () if option["code"] != NONE]
    preselect = str(view.get("preselect") or "") if rows else (NONE if view.get("read") else "")
    return {"state": SHOWN, "options": offered(rows, web=True), "preselect": preselect, "required": False}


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


def skip_on_line(connection: str, account_set_key: str, direction: str, found: Mapping[str, Any], *,
                 record: bool = True) -> bool:
    """LINE 跳不跳过这一步；第一次判为跳过时把主档指纹（基准）记在这份账套资料上（`pool.set_fact_note`）。基准只记一次、
    不自动更新：主档变了就一直出。``record`` 为假（只重问、不写的那一次）只判不记。"""
    note = BASELINE_NOTE + _subject(direction)
    baseline = pool.fact_note(connection, account_set_key, note)
    skip = line_skip(found, baseline)
    if skip and not baseline and record:
        pool.set_fact_note(connection, account_set_key, note, found["fingerprint"])
    return skip


def _subject(direction: str) -> str:
    return "sales" if direction == "sales" else "purchase"


__all__ = ["AFTER", "BASELINE_NOTE", "FIXED_SHARE", "HIDDEN", "KIND", "LINE_SKIP_WHEN_UNUSED", "NONE", "SHOWN", "UNUSED_SHARE",
           "USAGE_MIN", "USAGE_TYPES", "dialog", "fingerprint", "judge", "label", "line_skip", "offered", "skip_on_line", "valid", "view"]
