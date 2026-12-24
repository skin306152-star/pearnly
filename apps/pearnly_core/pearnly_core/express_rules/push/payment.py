# -*- coding: utf-8 -*-
"""付款判据簇(Express/MR.ERP 共用 · 六级漏斗的家)。

从 common.py 拆出(体积闸 · 单一职责):现/赊判定的所有层级常量 + 判据函数都住这里。
common.py 经 re-export 对外暴露,既有全仓消费方(mapper/sales_mapper/routing/preflight 等)
零改动。钱一律 decimal,借贷/税额由确定性代码算(见 [[line-accounting-honest-status-boundary]])。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pearnly_core.tax_documents import payment_terms

SRC_MANUAL = "manual"  # F5 · 复核屏人工裁决(posting_payment_manual)· 最高优先级
SRC_EXPLICIT = "explicit"  # 票面付款字段(payment_status/method)直接给出
SRC_DOC_TYPE = "doc_type"  # 无付款字段 · 靠票种会计判据(收据=已付/税票=赊)推
SRC_PROFILE = "profile"  # F4 · 供应商过账档案默认(default_payment · 仅进项)
SRC_BANK = "bank"  # F6 · 银行流水命中同金额/方向/±7天交易(只加固已付,不反证未付)
SRC_NONE = ""  # 全无信号 · 留给各 mapper 的固定默认



def _face(fields: Dict[str, Any]) -> Optional[bool]:
    """票面自己写明的(付款状态优先,其次付款方式栏):True 已付 / False 赊 / None 没写明。方式栏的字怎么认只有
    ``tax_documents.payment_terms`` 一份(12-23;原来这里按「包含」认,「unpaid」「不是现金」、没勾的框都当成已付)。"""
    fields = fields or {}
    status = str(fields.get("payment_status") or "").strip().lower()
    if status == "paid":
        return True
    if status in ("unpaid", "credit"):
        return False
    if not str(fields.get("payment_method") or "").strip():
        return None  # 只有备注的不在这里认:识别时已认进付款状态,旧票照旧
    code = payment_terms.settled(fields, fields.get("document_type"))
    return None if not code else code != payment_terms.CREDIT


def payment_written(fields: Dict[str, Any]) -> bool:
    """票面自己写明了现购 / 赊购（付款状态或付款方式，即下面漏斗的第②级）：任务默认值与记过的选择都不盖它。"""
    return _face(fields) is not None


def payment_contradicts(fields: Dict[str, Any]) -> bool:
    """收据上印着「未付」:票面与票种相反,哪一边都不能替人定。付款状态已定的(识别给的、人改的)不算。"""
    return _face(fields) is None and payment_terms.contradicts(fields or {}, (fields or {}).get("document_type"))


def receipt_is_paid(fields: Dict[str, Any]) -> bool:
    """收据、简易税票本身就是钱已收的凭据(除非上面印着「未付」):销售按现销、哪个入口都不问(用户 12-23),也不看这家在税票上记过的赊。"""
    return sales_receipt(fields) and not payment_contradicts(fields or {})


def sales_receipt(fields: Dict[str, Any]) -> bool:
    """收据、简易税票这类票（不论印没印「未付」）：定时任务预设的付款不管它们（用户 12-24「收据不吃预设，一律现销」），票面写明的照票面，
    印着「未付」的照问。只用于销售。"""
    from pearnly_core.express_rules.push.field_rules import doc_type_payment_hint

    return doc_type_payment_hint((fields or {}).get("document_type")) is True


def sale_payment_unclear(fields: Dict[str, Any]) -> bool:
    """销售票要不要人定现销还是赊销(用户 12-23「和采购一样问」,盖过 11-17「网页和定时任务按票种写」):票面没写明就问,各入口一样。
    收据、简易税票本身就是钱已收的凭据,按现销不问;只在它印着「未付」时才问。"""
    fields = fields or {}
    return _face(fields) is None and not receipt_is_paid(fields)


def payment_verdict(
    fields: Dict[str, Any],
    *,
    profile: Optional[Dict[str, Any]] = None,
    bank_index: Optional[List[Dict[str, Any]]] = None,
    direction: str = "purchase",
    invoice_date: Any = None,
    total: Any = None,
) -> tuple[Optional[bool], str]:
    """票面是否已付 + 裁决来源(六级漏斗,可查哪层定的 · 验收/排障用)。

    优先级:① 人工裁决(posting_payment_manual · F5 复核屏显式改)> ② 票面显式付款字段
    (payment_status/method)> ③ 票种语义(收据在场=已收/已付,仅税票/贷项凭证=赊)>
    ④ 供应商过账档案默认(default_payment · F4 · 仅进项传 profile 才生效)> ⑤ 银行流水佐证
    (F6 · 命中同金额/方向/±7天交易即已付,不命中不反证未付,继续落空)> ⑥ 无信号
    (交各 mapper 的固定默认,如 Express 进项 RR / 销项 IV)。

    invoice_date/total 给 bank 佐证对账用:仓库惯例是 history 顶层字段权威(invoice_date/
    total_amount · 见 mapper 的 be_dates/amounts 取法),fields 常无 date/total_amount 两键,
    只读 fields 会静默不命中 —— 调用方传已解析的权威值,缺省才回落 fields 键。
    """
    manual = str(fields.get("posting_payment_manual") or "").strip().lower()
    if manual == "cash":
        return True, SRC_MANUAL
    if manual == "credit":
        return False, SRC_MANUAL

    face = _face(fields)
    if face is not None:
        return face, SRC_EXPLICIT
    if payment_contradicts(fields):
        return None, SRC_NONE

    # 票种语义(收据=已付 / 税票=赊)。旧线上汇总表批量建单的「合成票种跳过本层」分支随该功能一起删掉
    # (新平台只处理采购票与销售票,用户 2026-09-28)。
    from pearnly_core.express_rules.push.field_rules import doc_type_payment_hint

    hint = doc_type_payment_hint(fields.get("document_type"))
    if hint is not None:
        return hint, SRC_DOC_TYPE

    if profile:
        default_payment = str(profile.get("default_payment") or "").strip().lower()
        if default_payment == "cash":
            return True, SRC_PROFILE
        if default_payment == "credit":
            return False, SRC_PROFILE

    if bank_index:
        from pearnly_core.express_rules.push.bank_evidence import bank_paid_match

        matched = bank_paid_match(
            bank_index,
            amount=(
                total if total is not None else (fields.get("total_amount") or fields.get("total"))
            ),
            invoice_date=invoice_date if invoice_date is not None else fields.get("date"),
            direction=direction,
        )
        if matched:
            return True, SRC_BANK

    return None, SRC_NONE


def payment_is_paid(fields: Dict[str, Any]) -> Optional[bool]:
    """票面是否已付:True 已付 / False 未付 / None 无信号(由各 mapper 定默认)。

    薄壳(不带 profile/bank_index)· 既有消费方零改动 · 六级漏斗前四级同旧行为。
    """
    return payment_verdict(fields)[0]


def payment_verdict_for(
    flat: Dict[str, Any],
    fields: Dict[str, Any],
    mappings: Optional[Dict[str, Any]],
    *,
    direction: str,
    total: Any = None,
) -> tuple[Optional[bool], str]:
    """payment_verdict 调用前的证据装配(mapper/sales_mapper/routing 三处调用点共用样板)。

    从 mappings 取供应商过账档案(仅 direction=="purchase" 传 profile · 档案锚是卖方税号,
    销项无此维度)+ 银行流水索引;invoice_date/total 按仓库惯例(flat 顶层权威值优先,
    fields 缺省才回落)—— total 调用方已传(mapper/sales_mapper 已求出的自洽金额)则不覆盖。
    """
    m = mappings or {}
    profile = m.get("_supplier_profile") if direction == "purchase" else None
    if total is None:
        total = flat.get("total_amount") or fields.get("total_amount")
    return payment_verdict(
        fields,
        profile=profile,
        bank_index=m.get("_bank_index"),
        direction=direction,
        invoice_date=flat.get("invoice_date") or fields.get("date"),
        total=total,
    )
