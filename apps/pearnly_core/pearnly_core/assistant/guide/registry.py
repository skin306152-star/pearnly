"""引导声明注册表（多产品共用；总设计 2.4）：收各产品 hooks ``pearnly_guides`` 列出的声明，给业务菜单。

产品在 ``hooks.py`` 写 ``pearnly_guides = ["<模块路径>.GUIDES", ...]``，每个路径指向一个声明列表（纯字面量，形状见 :mod:`declaration`）。
形状不合的声明不上菜单、记一笔日志（闸门 ``scripts/check-cc-guides.py`` 在合入前就拦，这里只是不让一份坏声明拖垮整个菜单）；
同一个 id 声明两次算坏。菜单只列「这个模式能办 + 这个人有权限」的；账本种类与此刻能不能办（``capable``）在接上产品判定时加。
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping

import frappe

from pearnly_core.assistant.guide import declaration

HOOK = "pearnly_guides"


def _raw() -> List[Any]:
    found: List[Any] = []
    for path in frappe.get_hooks(HOOK) or []:
        value = frappe.get_attr(path)
        found.extend(value if isinstance(value, (list, tuple)) else [value])
    return found


def declared() -> List[Dict[str, Any]]:
    """本站产品声明的全部引导（形状合的），按 ``order`` 排。"""
    good: Dict[str, Dict[str, Any]] = {}
    bad: List[str] = []
    for guide in _raw():
        found = declaration.problems(guide)
        if not found and guide["id"] in good:
            found = [f"{guide['id']}: declared twice"]
        if found:
            bad.extend(found)
            continue
        good[guide["id"]] = dict(guide)
    if bad:
        frappe.log_error(title="Assistant guide declarations rejected", message="\n".join(bad))
    return sorted(good.values(), key=lambda guide: (guide["order"], guide["id"]))


def find(guide_id: str) -> Dict[str, Any] | None:
    return next((guide for guide in declared() if guide["id"] == str(guide_id or "")), None)


def _allowed(guide: Dict[str, Any]) -> bool:
    """这个人能不能办这项业务（声明的 ``allowed(user) -> bool``：产品里这项功能的那一处权限判断，勾了这个功能的人才有）；
    没声明 = 跟着产品的 CC 入口权限走（只有开场一句的引导可以不写，闸门 ``scripts/check-cc-guides.py`` 拦）。公司一层（本人可用的公司）在开始引导时由业务函数自己核。"""
    if not guide.get("allowed"):
        return True
    try:
        return bool(frappe.get_attr(guide["allowed"])(frappe.session.user))
    except Exception:  # noqa: BLE001 — 权限判断出错按没有权限处理，不上菜单
        frappe.log_error(title="Assistant guide permission check failed")
        return False


# 产品声明「这段对话的账本是哪一种」：``pearnly_guide_ledger = ["<点路径>"]``，函数(对话号, project=None) → ``declaration.LEDGERS`` 之一
# （没有对话号的新建页以 ``project=`` 交首页选的公司，12-02；只收对话号的旧写法会判不出、菜单不过滤）；
# 公司没接账本回 :data:`NO_LEDGER`；对话还没挂公司回 :data:`NO_COMPANY`。判不出（出错、回了不认识的值）是 :data:`UNKNOWN`。没声明的产品回 None，不按账本过滤
LEDGER_HOOK = "pearnly_guide_ledger"
NO_LEDGER, NO_COMPANY, UNKNOWN = "none", "no_company", "unknown"


def ledger_of(session_id: str, project: str = "") -> str | None:
    """这段对话此刻的账本种类（产品判，见 :data:`LEDGER_HOOK`）；产品没声明回 None；判不出 / 出错回 :data:`UNKNOWN`，照常上报。
    ``project``：还没有对话的新建页，按首页选的公司判（调用方先核过本人能用，`guided.offered_for`）；有对话号时不看它。"""
    paths = frappe.get_hooks(LEDGER_HOOK) or []
    if not paths:
        return None
    if not (session_id or project):
        return NO_COMPANY
    try:
        hook = frappe.get_attr(paths[-1])
        found = hook(session_id) if session_id else hook("", project=project)
    except Exception:  # noqa: BLE001 — 判不出不挡整份菜单：只出不挑账本的
        frappe.log_error(title="Assistant guide ledger check failed")
        return UNKNOWN
    if found in declaration.LEDGERS or found in (NO_LEDGER, NO_COMPANY):
        return found
    frappe.log_error(title="Assistant guide ledger check failed", message=f"unknown ledger kind: {found!r}"[:300])
    return UNKNOWN


def _any_ledger(guide: Mapping[str, Any]) -> bool:
    return set(guide.get("ledgers") or ()) >= set(declaration.LEDGERS)


def fits_ledger(guide: Mapping[str, Any], ledger: str | None, mode: str = "chat") -> bool:
    """菜单上这项业务在这个模式里对这种账本出不出现（直写 / 代录、ERP / Cowork 同一条，用户 12-02 / 12-22 定：先选公司再出菜单）：
    None（产品没声明账本判定）不过滤；没挂公司、没接账本的一项都不出；判不出只出不挑账本的（宁可少出不错出）；其余看声明的
    ``ledgers``（代录不含 MR.ERP，`declaration.ledgers_of`，12-22）。"""
    if ledger is None:
        return True
    if ledger in (NO_COMPANY, NO_LEDGER):
        return False
    return _any_ledger(guide) if ledger == UNKNOWN else ledger in declaration.ledgers_of(guide, mode)


def opens_on(guide: Mapping[str, Any], ledger: str | None, mode: str = "chat") -> bool:
    """能不能开这项业务的卡：同菜单，另放行还没挂公司的对话（打字说要收款）——卡开出来页面随即弹「选择公司」，选好接着走；只放不挑账本
    的，挑账本的要先知道是哪家。"""
    return _any_ledger(guide) if ledger == NO_COMPANY else fits_ledger(guide, ledger, mode)


def fits_company(guide: Mapping[str, Any], company: str) -> bool:
    """这项业务此刻出不出现、能不能开（按对话挂没挂公司）：声明 ``needs_company`` 的（预扣税、公司资料）只在挂了公司时出。
    不靠产品的账本判定（:data:`LEDGER_HOOK`）：没声明账本判定的产品（Cowork）同样适用（12-20 真机：Cowork 没选公司时「更多」
    里仍有公司资料，点了什么都不出）。菜单（`guided.offered_for`）、选业务（`sessions.set_business`）、开始（`run.start`）同一处判。"""
    return not guide.get("needs_company") or bool(company)


def operator_refusal(mode: str, company: str, session_id: str = "") -> str:
    """代录对话里这家公司的账本、或这段对话选定的账套（``session_id``，早先选的云端 Express）不能代录 → 原因码，哪项业务都不出；
    能代录、不是代录、还没挂公司回空串。
    没声明账本判定（:data:`LEDGER_HOOK`）的产品（Cowork）只靠它拦，声明了的也由它说出原因（`express_operator.products.unavailable`，
    12-22）。菜单（`guided.offered_for`）、开始与改投（`run.start` / `run._can_open`）、交文件（`documents.answer`）同一处判。"""
    if mode != "operator" or not company:
        return ""
    from pearnly_core.express_operator import products

    refused = products.unavailable(company, frappe.session.user)
    if refused or not session_id:
        return refused
    from pearnly_core.assistant import ledger

    return ledger.operator_refusal_of(session_id)


def menu(mode: str, ledger: str | None = None) -> List[Dict[str, Any]]:
    """这个模式的业务菜单：``[{id, label_key, icon, order, source}]``（``label_key`` 是术语表键，由调用方按本轮语言翻）。
    ``ledger``：这段对话的账本种类（:func:`ledger_of`）——不在声明 ``ledgers`` 里的业务不出现（不置灰、不说明，11-19）。
    只办交来的单的（``handed``，12-22）不上菜单。"""
    return [{"id": guide["id"], "label_key": guide["label_key"], "icon": guide["icon"], "order": guide["order"],
             "source": guide["source"]}
            for guide in declared() if mode in guide["modes"] and not guide.get("handed") and fits_ledger(guide, ledger, mode) and _allowed(guide)]


def offered(ledger: str | None = None) -> Dict[str, List[str]]:
    """``{chat: [业务 id], operator: [...]}``：同第 1 期 ``guided.offered`` 的形状（旧 hooks ``pearnly_guide_businesses`` 的替代）。"""
    return {mode: [item["id"] for item in menu(mode, ledger)] for mode in declaration.MODES}


def opens(guide: Mapping[str, Any], mode: str) -> bool:
    """这个人在这个模式能不能开、能不能办这项业务：菜单上有的，加上只办交来的单的（``handed``，不上菜单，开的时候要带单据）。"""
    return guide["id"] in offered().get(mode, []) or bool(guide.get("handed") and mode in guide["modes"] and _allowed(dict(guide)))


__all__ = ["HOOK", "LEDGER_HOOK", "NO_COMPANY", "NO_LEDGER", "UNKNOWN", "declared", "find", "fits_company", "fits_ledger", "ledger_of", "menu", "offered", "opens", "opens_on", "operator_refusal"]
