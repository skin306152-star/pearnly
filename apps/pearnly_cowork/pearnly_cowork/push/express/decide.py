"""一张票在一份 Express 账套里的选择怎么定（推送准备 `push.application.service._decisions` 的判定核心，数字会计员第 3 期
第 11 条抽出）。纯函数，不连库、不依赖框架：推送服务与离线回放（`scripts/da-replay.py`）共用同一套判定。

取数（账套记忆、公司规则、Express 历史、同公司别年度借来的 POS 收款科目）由调用方做好传进来：
- ``remembered``：这份账套记过的 ``{kind: {subject: value}}``（`push.choices.remembered`），这里先垫上公司规则（`company_choices.overlay`）；
- ``rules`` / ``branch``：这家公司的规则与这份账套的分店（第 2 期）；``rules_read`` 为假（取规则出错）时这一张不用 Express 历史已定；
- ``borrow(remembered, receipts)``：就地借同公司别年度记过的 POS 收款科目（只用于这一次判断）；
- ``settle(needed)``：要人选费用科目时 Express 历史很一致的科目 ``{code, docs, ...}`` 或 None。

结果同 `choices.resolve` 的 ``{"applied", "needed"}``，另带 ``decided_by``（每一类按什么定的）、用上的公司规则 ``company_rules``
（`company_choices.used`）与历史已定时的 ``history``；
第二个返回值是各值的来源 ``{kind: {subject: source}}``（推送服务据此细分费用科目的 ``account_from``）。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Tuple

from pearnly_core.express_rules.push import choices as choice_rules, line_basis
from pearnly_core.write_precheck.preselect import propose
from pearnly_cowork.push.express import company_choices


def decide(fields: Mapping[str, Any], *, direction: str, posting_kind: Optional[str], config: Mapping[str, Any],
           remembered: Mapping[str, Mapping[str, str]], rules: Iterable[Mapping[str, Any]] = (), branch: str = "",
           rules_read: bool = True, account_resolved: bool = False, fixed: Optional[Mapping[str, str]] = None,
           receipts: Iterable = (), borrow: Optional[Callable] = None,
           settle: Optional[Callable] = None, undeclared_lines: bool = False,
           guided: bool = False, unattended: bool = False) -> Tuple[Dict[str, Any], Dict[str, Dict[str, str]]]:
    """→ ``(decision, sources)``（见文件头）。``posting_kind`` 是已解析的入账类型（`contracts.push.resolve_posting_kind`）；
    ``undeclared_lines``：没声明的行按行问存货对照（`choices.resolve` 同名参数，11-06）；``guided``：CC 对话里的判定与写入（引导式录入，同名参数）；
    ``unattended``：无人在场的写账（文件夹 / 定时任务），同名参数：新建物料的「允许负库存」不写；
    已有物料的票面单位对不上又没有换算的一律问按哪个单位记（`line_basis`，``config["book_facts"]`` 有物料单位时才判）：没人在场的也问，由调用方
    停下那一张进待处理（用户 12-30），答过的照用。存货答的是「新建」、账本里已有同名那件的也问（电脑会照名写进那一件，`line_basis.same_named`）。"""
    if isinstance(fields.get("items"), list):
        fields = {**fields, "items": [{line_basis.ASK: line_basis.KNOWN, **item} if isinstance(item, dict) else item for item in fields["items"]]}
    line_asks = {"asking": True, "cost": line_basis.COST_OFF}
    remembered, sources = company_choices.overlay(remembered, rules, branch, config)
    # 科目表没读到而先没用的公司规则：这一项不拿 Express 历史顶替，照常要选、等电脑读科目表（`company_choices.held_back`）
    held = company_choices.held_back(remembered, rules, branch, config)
    if borrow is not None:
        borrow(remembered, receipts)
    trace = {}
    # 这家对方的费用科目是公司规则给的：规则管整张票（`choices.resolve` 的 ``party_account_ruled``），没记过的品名不逐行问
    supplier = choice_rules.answer_subject(fields, direction)
    ruled = (sources.get("account") or {}).get(supplier) == "company_rule"
    decision = choice_rules.resolve(fields, direction=direction, posting_kind=posting_kind, config=config,
                                    remembered=remembered, account_resolved=account_resolved, fixed=fixed,
                                    receipts=receipts, trace=trace, undeclared_lines=undeclared_lines,
                                    guided=guided, party_account_ruled=ruled, unattended=unattended,
                                    line_asks=line_asks)
    # 这家对方的规则因科目表没读到先没用：不拿历史顶替（逐行的科目题也一样等）
    waiting = any(item.get("kind") == "account" and (item.get("subject") in held.get("account", ())
                                                     or supplier in held.get("account", ()))
                  for item in decision["needed"])
    settled = settle(decision["needed"]) if settle is not None and rules_read and not waiting else None
    if settled:
        # 历史很一致：当作这家已记住的科目用（只这一次判断，不写进账套记忆；主档页可见可删）
        # 每一道进项费用科目题（这家对方那一题，或明细里每一行没记过的那几题，12-14 逐行按物料定科目）都用它
        subjects = [item["subject"] for item in decision["needed"]
                    if item.get("kind") == "account" and item.get("subject") != choice_rules.REVENUE_SUBJECT]
        remembered = {**remembered, "account": {**(remembered.get("account") or {}), **dict.fromkeys(subjects, settled["code"])}}
        sources = {**sources, "account": {**(sources.get("account") or {}), **dict.fromkeys(subjects, "express_history")}}
        trace = {}
        decision = choice_rules.resolve(fields, direction=direction, posting_kind=posting_kind, config=config,
                                        remembered=remembered, account_resolved=account_resolved, fixed=fixed,
                                        receipts=receipts, trace=trace, undeclared_lines=undeclared_lines,
                                        guided=guided, party_account_ruled=ruled, unattended=unattended,
                                        line_asks=line_asks)
        decision["history"] = {"account": settled["code"], "docs": settled["docs"]}
        if settled.get("version"):
            # 汇总的版本（CC 桌面版 `account_history.RESULT_VERSION`）：只有排除了 Pearnly 自己写的行（v2）的「已定」才算
            # 规则定（`automation.tiers`），v1 的最高算 CC 判断（第 3 期第 1、11 条）
            decision["history"]["version"] = settled["version"]
        if settled.get("read"):
            decision["history"]["read"] = str(settled["read"])[:10]  # 读的日子：各层说法不一只比近 31 天内读的
    # 费用科目每个归类键按什么定的（这家对方那一题、明细每一行）：写账前置判定卡把按行定下的科目逐行列进「已定」，键同按行问的那一题
    # （`assistant.precheck_source.decided_items`；12-20 真机：卡上答了按行科目、提交时 Express 历史刚读到把那一题定掉，答案对不上卡被丢）
    decision["account_sources"] = {subject: (sources.get("account") or {}).get(subject, "remembered")
                                   for subject in trace.get("account") or () if subject}
    company_choices.finish(decision, trace, sources, rules, branch)
    return decision, sources


def proposal(item: Mapping[str, Any], *, fields: Optional[Mapping[str, Any]] = None, direction: str = "",
             accounts: Iterable[Mapping[str, Any]] = (), groups: Iterable[Mapping[str, Any]] = ()) -> tuple:
    """一道要人选的题没有记忆时的预选 → ``(值, 来源, 依据词条)``：薄适配，按 Cowork 的取法把数据交给共用层唯一的分派
    `write_precheck.preselect.propose`（ERP `express.precheck._preselect` 同一个函数，`tests/test_preselect_parity.py` 守住两边同输入
    同结果）。复核页的默认值（`service._choices` 给每题带的 ``preselect``）与写账前置判定卡（`assistant.precheck_source`）都经这里。
    ``accounts``：这份账套的科目表；费用科目的建议是题上已带的 ``suggested``（`service._suggest`）；``groups``：存货科目组那一题的
    合格组（`stock_acc_group.fit_stock_acc_groups`，带各组挂了几件 ``used_by``）。"""
    fields = fields or {}
    side = "buyer" if direction == "sales" else "seller"
    codes = [str(row.get("acccod") or "").strip() for row in groups or () if isinstance(row, Mapping)]
    counts = {str(row.get("acccod") or "").strip(): row.get("used_by") or 0 for row in groups or () if isinstance(row, Mapping)}
    # 存货对照题按行推荐（同 ERP 收单的「ERP 物料」题）：这一行的品名；没声明过账类型的行才有「记费用」这个选项。
    # Cowork 记住过的对照是已定、不出题，所以不给历史
    line = str(item.get("label") or "") if item.get("kind") == "item" else None
    expense = choice_rules.EXPENSE if item.get("kind") == "item" and item.get("expense") else ""
    return propose(item, accounts=list(accounts or ()), suggested=item.get("suggested") or (), fields=fields,
                   direction=direction or "purchase", branch=fields.get(f"{side}_branch"), counts=counts,
                   allowed=codes, line=line, expense=expense)


__all__ = ["decide", "proposal"]
