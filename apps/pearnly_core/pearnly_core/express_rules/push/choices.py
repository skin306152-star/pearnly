"""Express 账套里「系统猜不准、要人选一次」的决定（2026-09-28 Express 压测，用户：「不确定的多选项，录入前 /
复核时让人先选定一次，系统记住后同类自动套用」）。纯计算，不连库；记在哪、谁能选见 `push/choices.py`。

每个决定按「账套 + 这一类」记一次：
- `party`：票面对方（进项供应商 / 销项客户）落 Express 哪个档。同税号有几个档（连锁分店、会计按名称区分）、
  或同税号只有一个档但分店号对不上（识别常把 00113 读成 00013）时要选；选「新建」就照票面新建，不再拦。
- `item`：票面品名（对方的叫法）落哪个 Express 存货。库存行：名字能对上 Express 存货名的不问。没声明过账类型的行（11-06 按行选
  物料与库存，评估 docs/work/2026-11-06-erp-line-item-stock-choice-评估.md 第 15 节）：这一问同时定这一行动不动库存 —— 选存货 /
  新建存货（``__new__``）= 库存行，选「记费用」（``__expense__``）或 Express 的非库存品 = 费用 / 服务行；名字对上库存品或非库存品的照它，
  不问。选定的过账类型放进 ``applied["kinds"]``，映射器按它定行（`with_line_kinds`）。
- `account`：服务类进项记哪个费用科目。选了就按会计的记法写直接科目行，不建服务存货。按「对方 × 品名」记（12-10 用户定，归类键同存货对照
  `item_subject`）：这一行记过的 > 这家对方记过的（`supplier_subject`，人答「费用科目」题记的那一项）> 问；行上记的值在 CC 桌面版写成后按实际
  写的科目记下（`written_line_accounts`，直写、代录同一份），同一家对方开几类费用各记各的。
- `payment`：进项现购还是赊购（按供应商）。复核页改过付款方式就记下。
- `vat`：小票 / 简易税票上的税额抵不抵进项（按供应商）；完整税票没读到买方、买方是别家公司、票种认不出的也问，答案只管这一张（12-23）。
- `department`：部门码。Cowork 12-15 起按批选（经 ``fixed``，见 `resolve` 部门一段）；``*`` 归类键的账套记忆是 10-08 旧口径的存量兜底。
- `receipt`：POS 导出按天录的销售里，非现金的付款方式（转账、QR、刷卡、外卖平台）收进哪个银行 / 清算科目（按付款方式，
  2026-10-13）。每天按付款方式另记一张日记账凭证「借 这个科目 / 贷 现金」（`contracts/pos.py`）。
- `service_vat`：赊购单服务品的进项税口径（เกณฑ์สิทธิ / เกณฑ์เงินสด，按供应商；10-29）。这本账套的历史定得了的不问
  （`push/service_vat.py`，CC 桌面版随供应商主档报上来每家的口径串 ``srv``），定不了才问一次。
- `location`：库存行进 Express 哪个仓（11-08，评估 docs/work/2026-11-07-cowork-express-warehouse-评估.md）。只在这份账套「在用的仓」
  （CC 桌面版 1.12.18 起随目录报 ``reported_warehouses``：代码表全部仓，本账 STCRD 动库存的进货 / 销货行用过的仓与主仓标 ``used``）有两个以上时才定；
  逐行：行上人选的（复核页 ``location``）> 这一行记过的（归类键同存货对照 `item_subject`）> 这份账套旧的默认仓记忆（``subject = "*"``，
  12-05 起不再出这种题）。都没有时按这一行出题（每个入口都问，不预选，用户 12-04 / 12-05；不出题的入口停在「要人选」进待处理，不再悄悄
  写主仓）。单仓直接写主仓。主仓不写仓码（载荷同以前）。
- `unit`：随单新建的库存物料用哪个单位（12-22 用户「让人选一次」）。票面单位在这份账套的单位表里有就用票面的、不问；没写、或写了但单位表里
  没有就问，选项是整张单位表，不预选。存货对照还没答的行同时出（``when`` = 存货题答「新建」才成立），一次问完。单位表没报上来不问，
  交 CC 桌面版写时停下（``UNIT_CHOICE``）。非库存品、已有物料不问。
- `refund`：收银退货单 SR 的退货科目（借方，税前；ERP B3b）。Express 实录 SR0000001 记在 41-02 一类「รับคืน / ลดหนี้」科目，
  账套里查不到原生的取法（ISRUN / ISINFO 都没有这一栏），所以按公司问一次、记住（整家公司一个，归类键 ``pos_refund``）。

选过的值在 Express 主档里已经没有（被删 / 改了）→ 当作没选过、重新问，不静默换别的。
主档没报上来（旧版小助手）的那一类不拦，照旧由小助手按名匹配。
"""
from __future__ import annotations

import re
from collections import Counter
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from pearnly_core.express_rules.contracts import pos as pos_contract
from pearnly_core.express_rules.push import book_questions, item_names, line_basis, pack_lines, pay_method, reuse, new_item_negallow, posting_profile, service_vat
from pearnly_core.express_rules.push.payment import (payment_is_paid, payment_verdict, payment_written, receipt_is_paid, sale_payment_unclear,
                                                     sales_receipt)
from pearnly_core.tax_documents import payment_terms, rules as tax_rules
from pearnly_core.tax_documents.printed_parties import fields_without_blank_lines, without_blank_lines  # 原件自带的全空行不算一行（12-14）

NEW = "__new__"
# 回执并进目录的新建行带的标（CC 桌面版写成回执 ``meta.new_masters``，`cc_desktop.wire.report_rules.merge_new_rows` 打上，12-05）：这一行是
# 写账时才建出来的，下一次定时读回整张换掉时标随之消失。人选「新建」对方时账套里已有的候选（:func:`rejected_parties`）不算它
WRITTEN_ROW = "written"
# 对方块 ``rejected_codes`` 最多带几条（同 CC 桌面版 ``purchase_adapter.MAX_REJECTED_CODES``）
MAX_REJECTED = 500
# 存货对照的一个值：这一行不建存货、写成费用 / 服务行（不动库存；11-06 按行选）
EXPENSE = "__expense__"
KINDS = ("party", "item", "account", "payment", "vat", "department", "receipt", "service_vat",  # 第 8 项 = service_vat.KIND
         "location", "pay_method")  # 末项 = pay_method.KIND（12-24 D-56：不是付现金的现购 / 现销用账套里的哪种付款方式）
# A7 明细对不上：只管这一张（键带票号）的答案，同样记在记忆里、所有口径照用，但不是给人看的长期选择（不在 KINDS 里）
DETAIL = "detail"
LOCATION = "location"
# 随单新建的库存物料的单位（12-22）：答案按存货题同一个归类键记，不进 KINDS（同 ``detail``：建好就不再问，不是给人看的长期选择）
UNIT = "unit"
# 按批选的「不记部门」（Cowork 上传前预选的一项，12-15）：明确不记，不取单据簿默认
DEPARTMENT_NONE = "__none__"
# 整份账套的默认仓（同部门）
LOCATION_DEFAULT = "*"
# 只在 ERP 的收银退货单上出现的一类（不进 KINDS：Cowork 按 KINDS 存取、列出账套记忆，加进去会改 Cowork 现有输出）
REFUND = pos_contract.REFUND_KIND
PAYMENT_VALUES = ("cash", "credit")
# 引导式录入（覆盖表 A7）：明细对不上时怎么录——只记金额不入库 / 这次不录（「改明细」等第 2 期复核卡）；去留类，不预选
DETAIL_AMOUNT_ONLY, DETAIL_SKIP = "amount_only", "skip"
DETAIL_VALUES = (DETAIL_AMOUNT_ONLY, DETAIL_SKIP)
# 引导式录入（覆盖表 A14）：销项收入科目按账套记一个（归类键固定）
REVENUE_SUBJECT = "revenue"
VAT_VALUES = ("claim", "expense")
# 票面名称里的法人前后缀：比名称时去掉（「บมจ.」上市公司缩写压测里就没去掉，匹配不上 Big C 的档）。
_LEGAL = ("บริษัทมหาชนจำกัด", "บริษัทจำกัด", "บริษัท", "บมจ.", "บมจ", "ห้างหุ้นส่วนจำกัด", "ห้างหุ้นส่วนสามัญ",
          "หจก.", "หจก", "หสน.", "จำกัด(มหาชน)", "จำกัดมหาชน", "(มหาชน)", "จำกัด", "co.,ltd.", "co.,ltd",
          "company limited", "co., ltd.", "co.ltd.", "limited", "ltd.", "public company limited", "pcl.")
_EXPENSE_DOC_TYPES = ("receipt", "simplified_tax_invoice")


def digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


_NOISE = re.compile(r"[\s.,()\-_/\\'\"&]+")


def _without_legal(value) -> str:
    text = unicodedata.normalize("NFC", str(value or "")).lower().replace("\xa0", " ")
    for word in sorted(_LEGAL, key=len, reverse=True):
        text = text.replace(word.lower(), " ")
    return text


def norm_name(value) -> str:
    """对方名称归一（只用于比对 / 做键）：小写、去法人前后缀、去空白与标点；泰文声调符保留。品名用 :func:`item_norm`。"""
    return _NOISE.sub("", _without_legal(value))


def item_norm(value) -> str:
    """品名归一（只用于比对 / 做键）：同 :func:`norm_name`，但两个数字之间的 ``/`` ``.`` ``-`` 留着（1/2 寸不是 12 寸，12-26 D-119）。"""
    return item_names.squeeze(_without_legal(value), _NOISE)


def branch5(value) -> str:
    """分店号归一成 5 位（空 / 0 = 总店 00000）。"""
    number = digits(value)
    return (number[-5:] if number else "0").zfill(5)


def party_subject(direction, tax, branch, name) -> str:
    tax = digits(tax)
    who = tax if len(tax) == 13 else f"name:{norm_name(name)}"
    return f"{direction}|{who}|{branch5(branch)}|{norm_name(name)}"


# 同税号几个对方档（12-14，docs/work/2026-12-14-party-file-choice.md）：每批必选、不记忆。答案记在这张票上（``方向|税号|doc:票号|名称``）；
# 一批里按票面记号并题（``方向|税号|grp:`` + 客户编号 ``ref:`` / 分店 ``br:`` / 都没有 ``-``）
MARK_REF, MARK_BRANCH, MARK_DOC, MARK_GROUP = "ref:", "br:", "doc:", "grp:"
_BRANCH_WORDS = ("สาขาที่", "สาขา", "branchno.", "branchno", "branch", "支店", "分店", "分公司")
_HEAD_OFFICE_WORDS = ("สำนักงานใหญ่", "สนญ", "headoffice", "hq", "总公司", "總公司", "总部", "本社")


def _ascii_digits(text) -> str:
    """泰文 / 全角等数字换成 0-9（其余字符不动）。"""
    out = []
    for char in str(text or ""):
        value = unicodedata.decimal(char, None)
        out.append(str(value) if value is not None else char)
    return "".join(out)


def customer_ref(value) -> str:
    """票面客户编号归一（只用于做键）：全角半角、泰文数字统一，去空白，大写；空回空串。"""
    text = _ascii_digits(unicodedata.normalize("NFKC", str(value or "")))
    return re.sub(r"\s+", "", text).upper()[:60]


def branch_mark(text, number="") -> str:
    """票面分店 → 记号：原文里有数字按 5 位分店号（``no:00018``），印总店按 ``no:00000``，只有文字按文字归一（``tx:…``，
    去「สาขา / Branch」这类前缀、空白与标点）；没给原文时用识别出的分店号（``buyer_branch`` / ``seller_branch``，空 = 没有）。"""
    raw = _ascii_digits(unicodedata.normalize("NFC", str(text or ""))).strip()  # NFKC 会把泰文「ำ」拆开，比不上「สำนักงานใหญ่」
    if raw:
        # 只有明确是分店号才按号（「สาขาที่ 18」「Branch No. 18」「#00018」、整段是数字或 5 位号）；地名里的数字（「สาขา-พระราม 2」）
        # 照文字记，免得不同送货点因为地名里的数字落到同一个键（12-14 审查）
        found = re.search(r"(?:สาขาที่|สาขา\s*(?:no\.?|#)|branch\s*(?:no\.?|#)|#)\s*(\d{1,5})(?!\d)", raw, re.IGNORECASE) \
            or re.fullmatch(r"\s*(\d{1,5})\s*", raw) or re.search(r"(?<!\d)(\d{5})(?!\d)", raw)
        if found:
            return f"no:{found.group(1).zfill(5)}"
        folded = re.sub(r"[\s.,()\-_/\\'\"#:：]+", "", raw.casefold())
        if any(word in folded for word in _HEAD_OFFICE_WORDS):
            return "no:00000"
        for word in _BRANCH_WORDS:
            folded = folded.replace(word, "")
        return f"tx:{folded[:80]}" if folded else ""
    number = re.sub(r"\D", "", _ascii_digits(number))
    return f"no:{number[-5:].zfill(5)}" if number else ""


def party_marks(fields, direction) -> tuple:
    """这张票的对方记号 ``(客户编号, 分店)``：客户编号只认销项（本公司开出的票上印的、给买方的编号）；进项只有分店。"""
    fields = fields if isinstance(fields, Mapping) else {}
    side = "buyer" if direction == "sales" else "seller"
    ref = customer_ref(fields.get("buyer_customer_no")) if direction == "sales" else ""
    return ref, branch_mark(fields.get(f"{side}_branch_text"), fields.get(f"{side}_branch"))


def mark_subject(direction, tax, mark) -> str:
    return f"{direction}|{digits(tax)}|{mark}"[:1000]


def is_document_subject(subject) -> bool:
    """只管一张票的对方档答案（``…|doc:票号``）：不是长期记住的选择，「记住的选择」页不列、按天清。"""
    parts = str(subject or "").split("|")
    return len(parts) >= 3 and parts[2].startswith(MARK_DOC)


def _party_options(rows) -> List[Dict[str, Any]]:
    return [{"code": row["code"], "name": row.get("name") or "", "branch": branch5(row.get("branch"))}
            for row in sorted(rows, key=lambda row: str(row.get("code") or ""))[:50]]


def party_group_subject(fields, direction) -> str:
    """同税号几个对方档时，一批里这张票归哪一题（只用于并题，不存）：``方向|税号|grp:`` + 票面客户编号（销项）/ 分店原文 /
    明确的非总店分店号；都没读出来的 ``grp:-``（这一批没读出来的合成一题，不并进别的组）。12-14 用户：识别只决定分几题，不决定配给谁。"""
    fields = fields if isinstance(fields, Mapping) else {}
    _name, tax, branch = _party(fields, direction)
    side = "buyer" if direction == "sales" else "seller"
    ref = customer_ref(fields.get("buyer_customer_no")) if direction == "sales" else ""
    text = branch_mark(fields.get(f"{side}_branch_text"))
    number = branch5(branch) if digits(branch) else ""
    mark = (MARK_REF + ref if ref else MARK_BRANCH + text if text
            else f"{MARK_BRANCH}no:{number}" if number and number != "00000" else "-")
    return mark_subject(direction, tax, MARK_GROUP + mark)


def party_document_subject(fields, direction) -> str:
    """这张票自己的对方档答案的键：``方向|税号|doc:这张票的记号|名称``。只管这一张、不跨批；票面税号或名称被人改了键就变，旧答案作废重问。
    记号是 ``ticket_key``——这张单自己的记录名（Cowork :func:`ticket_fields`，ERP `express.contracts.pages`），不是票面号：同一张票再传一次、
    同一对方没有票号的几张、对方同一个号开的两张，都各问各的（用户 12-14「每批必选、不预选、不记忆」；12-22 ERP 与 Cowork、采购与
    销售同一套）。没给记号的（纯规则调用）才用票面号。"""
    fields = fields if isinstance(fields, Mapping) else {}
    name, tax, _branch = _party(fields, direction)
    number = str(fields.get("ticket_key") or fields.get("invoice_number") or fields.get("invoice_no") or "").strip()
    return mark_subject(direction, tax, f"{MARK_DOC}{customer_ref(number)}|{norm_name(name)}")


def ticket_fields(fields, name, own_tax_ids=()) -> Dict[str, Any]:
    """票面字段 → 出题 / 判定用的那一份（新字典，不改原来的），带上这张票自己的记录名（``ticket_key``，见 :func:`party_document_subject`）
    与本公司税号（``own_tax_ids``，判票面买方是不是别家公司，:func:`claim_undecided`）。"""
    fields = dict(fields) if isinstance(fields, Mapping) else {}
    if name:
        fields["ticket_key"] = str(name)
    owns = [str(own) for own in own_tax_ids or () if own]
    if owns:
        fields["own_tax_ids"] = owns
    return fields


def _shown_mark(fields, direction) -> str:
    """题目上写明这一组是哪个：票面客户编号或分店原文（照票面原样）；明确的分店号；都没有回空。"""
    side = "buyer" if direction == "sales" else "seller"
    for value in ((fields.get("buyer_customer_no") if direction == "sales" else ""), fields.get(f"{side}_branch_text")):
        if str(value or "").strip():
            return str(value).strip()[:80]
    branch = branch5(fields.get(f"{side}_branch")) if digits(fields.get(f"{side}_branch")) else ""
    return branch if branch and branch != "00000" else ""


def several_party_question(fields, direction, rows) -> Optional[Dict[str, Any]]:
    """同税号有两个以上对方档时这张票要答的那一题（`resolve` 与拒写后补题同一个样子）；不是这种情形回 None。
    ``subject`` 是一批里并题用的键（`party_group_subject`），``record_subject`` 是答了记在这张票上的键（`party_document_subject`）。"""
    fields = fields if isinstance(fields, Mapping) else {}
    name, tax, _branch = _party(fields, direction)
    same_tax = [row for row in _rows(rows) if len(digits(tax)) == 13 and digits(row.get("tax_id")) == digits(tax)]
    if len(same_tax) < 2:
        return None
    shown = _shown_mark(fields, direction)
    return {"kind": "party", "subject": party_group_subject(fields, direction),
            "record_subject": party_document_subject(fields, direction),
            "label": " · ".join(part for part in (name, shown) if part), "options": _party_options(same_tax), "current": "",
            **({"mark": shown} if shown else {})}


def other_tax(one, two) -> bool:
    """两个税号都是 13 位、而且不同：不是同一家。有一边没有、是旧的 10 位税号、或填的是 13 个 0（散客档常这样）：比不出来，不算。"""
    one, two = digits(one), digits(two)
    return len(one) == 13 == len(two) and one != two and bool(one.strip("0")) and bool(two.strip("0"))


def same_coded_party(old, new, *, same_book) -> bool:
    """产品主档里带着这个编码的一档 ``old`` 与账本里这个编码现在的一行 ``new``（``{name, tax_id}``）是不是同一家。
    - 同一种账本（``same_book``）：编码就是凭据，只有税号、名称都不同才是编码被别家用了；
    - 公司换过账本：编码相同说明不了什么，税号不同就不是；税号相同，或比不出税号而名称相同，才算。"""
    named = norm_name(old.get("name")) == norm_name(new.get("name"))
    differ = other_tax(old.get("tax_id"), new.get("tax_id"))
    if same_book:
        return named or not differ
    tax = digits(old.get("tax_id"))
    return not differ and (named or len(tax) == 13 and bool(tax.strip("0")) and tax == digits(new.get("tax_id")))


def picked_party(fields, direction, answers) -> bool:
    """单上挂着的对方档是人选定的，不是系统按税号、名称自动挂的：提交前的表单里人在客户 / 供应商栏选的（``party_picked``），或已记成这张票
    自己的答案（:func:`party_document_subject`，ERP `express.push.remember_picked_party`）。``answers``：``{归类键: 值}``。"""
    code = str(fields.get("party_code") or "").strip()
    return bool(code) and (fields.get("party_picked") is True
                           or str((answers or {}).get(party_document_subject(fields, direction)) or "").strip() == code)


def _another_party(fields, direction, rows, answers) -> Optional[Dict[str, Any]]:
    """单上带的编码在这本账套里是税号不同的另一家时，回那一档（12-27 D-139：公司换了账本，两边都有 S001、却是两家）；同一家、比不出来回 None。
    - 单上挂的档自己的税号（``party_code_tax``）与账套里这个编码的不同：编码指的已不是挂的那一家，人选过也不算；
    - 票面税号与账套里的不同：系统自动挂的不算；人在单上选定的照人选的（票面税号可能读错一位）。
    这张票出题后答的就是这个编码（:func:`picked_party`）：照答案，不再问。"""
    code = str(fields.get("party_code") or "").strip()
    row = next((row for row in rows or () if str(row.get("code") or "").strip() == code), None) if code else None
    if row is None or str((answers or {}).get(party_document_subject(fields, direction)) or "").strip() == code:
        return None
    if other_tax(fields.get("party_code_tax"), row.get("tax_id")):
        return row
    return row if other_tax(_party(fields, direction)[1], row.get("tax_id")) and not picked_party(fields, direction, answers) else None


def _several_parties(fields, direction, tax, branch, name, same_tax, remembered, chosen, used, applied, needed) -> None:
    """同税号几个对方档（`resolve` 的一段，12-14 用户：分店是主档信息，每批必选、不记忆）：只认这张票自己答过的（键带这张票，
    `party_document_subject`）；任何记住的对应、旧的总店键、写法回退、公司规则一律不用，不预选；没答就出题（一批里按
    `party_group_subject` 并成几题）。选过的值在主档里已没有（被删 / 改了）当没选过；「新建」照认（建出后改记成新码）。"""
    codes = _codes(same_tax)
    document = party_document_subject(fields, direction)
    value = str(((remembered.get("party") or {}).get(document)) or "").strip()
    pinned = str(fields.get("party_code") or "").strip()
    if value == NEW and pinned:
        # 这张答「新建」、已挂上电脑写成时回的码（ERP `push.link_party`，主档还没读回）：按这个码，不再新建
        applied["party"] = pinned
        used("party", document)
        return
    if not value and fields.get("party_picked") is True and pinned in codes:
        # ERP 提交前的表单里人在客户 / 供应商栏刚选的档（``party_picked``，`express.push.form_document`）：就是这张票的答案
        applied["party"] = pinned
        return
    # 存下的 ERP 单上挂着的码（``party_code``）在几个档时不算答案（12-14 主会话：上线前的旧单可能是旧规则自动挂的，分不出就重新问）；
    # 网页 / LINE 编辑页提交时人在栏里选的档，ERP 提交当时已记成这张票自己的答案（`express.push.remember_picked_party`）
    if value == NEW or value in codes:
        applied["party"] = value
        if value == NEW:
            applied["party_subject"] = document
        else:
            # 复核时看得见配到了谁：卡上「已定」列出这一项，改它只改这一张
            applied["party_review"] = {"subject": document, "group": party_group_subject(fields, direction), "value": value,
                                       "label": name,
                                       "options": [{"code": row["code"], "name": row.get("name") or ""}
                                                   for row in _party_options(same_tax)]}
        used("party", document)
        return
    needed.append(several_party_question(fields, direction, same_tax))


def incomplete(config, key) -> bool:
    """账套上报的这张主档（``reported_*``）没报全（大账套，旧桌面版只报前一段，`cc_desktop.wire.report_rules.catalog_incomplete`）：
    里面找不到**不等于账套里没有**——不自动定「新建」、记过的值不因找不到作废，交 CC 桌面版写入时按账套现状认（12-22 M1）。"""
    config = config or {}
    if key == "reported_accounts":
        return config.get("reported_accounts_incomplete") is True
    return key[len("reported_"):] in (config.get("reported_catalog_incomplete") or ())


def _with_remembered(config, remembered, fixed):
    """没报全的科目表、对方档里补上记过的编码（只有码、没有名称税号）：它们是在这份账套里选过的，不因为没报到就当成已删。
    物料不补：分不出库存品与否，照问。都报全了原样回。"""
    extra = {"reported_accounts": [value for kind in ("account", "receipt", pos_contract.REFUND_KIND)
                                   for value in [*(remembered.get(kind) or {}).values(), (fixed or {}).get(kind)]],
             "reported_customers": [value for key, value in (remembered.get("party") or {}).items() if str(key).startswith("sales|")],
             "reported_suppliers": [value for key, value in (remembered.get("party") or {}).items() if str(key).startswith("purchase|")]}
    out = dict(config)
    for key, values in extra.items():
        rows = config.get(key)
        if not isinstance(rows, list) or not incomplete(config, key):
            continue
        known = _codes(_rows(rows)) | {NEW}
        missing = dict.fromkeys(code for code in (str(value or "").strip() for value in values) if code and code not in known)
        out[key] = [*rows, *({"code": code} for code in missing)]
    return out


def several_party_rows(config, direction, tax) -> List[Dict[str, Any]]:
    """这份账套里与这个 13 位税号相同的对方档（销项客户 / 进项供应商）；两个以上 = 「同税号几个档」（12-14 用户：每批必选、
    不记忆、不预选、没答不写）。所有决定对方的来源都先过这里（`_decide_party` 第一步），新增来源不经这里不许定对方
    （`tests/test_party_several_gate.py` 守住）。主档没读回回空。"""
    side_key = "reported_customers" if direction == "sales" else "reported_suppliers"
    if len(digits(tax)) != 13:
        return []
    rows = _rows((config or {}).get(side_key))
    return list(_by_tax(rows).get(digits(tax)) or ())


def _by_tax(rows) -> Dict[str, List[Dict[str, Any]]]:
    """对方档按税号（只留数字）分开，先后照主档。"""
    def build():
        found: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            found.setdefault(digits(row.get("tax_id")), []).append(row)
        return found
    return reuse.derived(rows, "tax", build)


def several_party_taxes(config) -> Dict[str, set]:
    """这份账套里同税号有两个以上对方档的税号 ``{"sales": {税号}, "purchase": {税号}}``（主档读回、准备推送、迁移时据此删掉
    这些对方的旧记忆与公司规则，`stale_party_subject`）。主档没读回的那一边回空集。"""
    found: Dict[str, set] = {}
    for direction, side_key in (("sales", "reported_customers"), ("purchase", "reported_suppliers")):
        counts: Dict[str, int] = {}
        for row in _rows((config or {}).get(side_key)):
            tax = digits(row.get("tax_id"))
            if len(tax) == 13:
                counts[tax] = counts.get(tax, 0) + 1
        found[direction] = {tax for tax, count in counts.items() if count >= 2}
    return found


def stale_party_subject(subject, several: Mapping[str, set]) -> bool:
    """对方档的这条长期记忆 / 公司规则（归类键 ``方向|税号|…``）是不是「同税号几个档」的对方的（`several_party_taxes`）：是就
    不再生效、该删（12-14 用户：新的压住旧的，旧的直接删）。只管一张票的答案（``|doc:``）与一批里并题的键不算。纯函数。"""
    parts = str(subject or "").split("|")
    if len(parts) < 3 or is_document_subject(subject) or parts[2].startswith(MARK_GROUP):
        return False
    return parts[0] in ("sales", "purchase") and digits(parts[1]) in (several or {}).get(parts[0], set())


WALK_IN_CODE = "เงินสด"  # 散客记的现金客户编码（同 `sales_mapper.CASH_CUSTOMER_NAME`；CC 桌面版按它认账套自己的现金客户）


def customer_missing(fields) -> bool:
    """销售票没读到客户（名字、税号都没有）、又不能当散客（12-23 用户：程序无法 100% 决定的事，写入前交给人）：完整税票依法必须写明
    客户；收据、简易税票照旧按散客，除非票面有赊账迹象（散客没有欠款）。买方栏写明「เงินสด」的照票面。POS 日汇总不在此列（一律现销）。"""
    if len(digits(fields.get("buyer_tax"))) >= 10 or tax_rules.has_buyer_identity(None, fields.get("buyer_name")) \
            or tax_rules.printed_cash_buyer(fields.get("buyer_name")):
        return False
    return str(fields.get("document_type") or "") == "tax_invoice" or payment_terms.on_credit(fields)


def walk_in_sale(fields) -> bool:
    """散客的销售票：没有客户名称、税号（「ลูกค้า」这类泛称也算没有），或买方栏写明「เงินสด」，又不用人选客户（:func:`customer_missing`）。"""
    if len(digits(fields.get("buyer_tax"))) >= 10 or customer_missing(fields):
        return False
    return not tax_rules.has_buyer_identity(None, fields.get("buyer_name")) or tax_rules.printed_cash_buyer(fields.get("buyer_name"))


# 标准的现金客户：编码「เงินสด」，或名称是这几个（CC 桌面版 `master_create._CASH_NAMES` 同一份，它一直就这么认；比法也同它：不看大小写、空白、标点，
# `tests/test_cowork_express_choices.py` 守两边一致）
CASH_CUSTOMER_NAMES = ("เงินสด", "ขายสด", "ขายเงินสด", "ลูกค้าเงินสด", "cash", "cashsale", "cashsales", "cashcustomer")
_GENERAL_NAMES = ("ลูกค้าทั่วไป", "walk-in customer")  # 也是散客档，电脑端不认（ERP 以前替散客建的叫「ลูกค้าทั่วไป」）
_WALK_IN_HINTS = ("เงินสด", "ขายสด", "ลูกค้าทั่วไป")  # 名称里带这些字、又不在上面两份名单里的（「เงินสดหน้าร้าน」）：说不准，要人定
# 名称里带这些字（去空白标点、不看大小写）的，可能是账套里自己叫法的散客档（「ลูกค้าหน้าร้าน」「Cash - counter」）：只用来判「一个都没有」，
# 有一个就不自动新建、照旧问一次；不当成散客档，也不影响原来就定得下来的（三审 12-28）
_MAYBE_WALK_IN = ("เงินสด", "ขายสด", "ลูกค้าทั่วไป", "ลูกค้าปลีก", "ขายปลีก", "รายย่อย", "ลูกค้าจร", "ขาจร", "หน้าร้าน", "walkin", "cash")
CASH_SALES_KEY = "cash"  # 客户表每行带的现销单张数（CC 桌面版 `service_vat.CASH_KEY`，12-28 D-199）；没有这个键 = 没读过
FEW_CUSTOMERS = 20  # 客户多过这么多还一个散客档都认不出：多半是叫法认不出来，不算确实没有（= 卡片一次列得完的条数 `write_precheck.contracts.SMALL_LIST`）
WALK_IN = "walkin"  # 「散客记到哪个客户档」归类键的第 2 段（``sales|walkin|账套``）
POS_DAY = "pos_day"  # ``fields["walk_in"]`` 的值：收银日汇总（D-54）；普通散客是 True


def kept_tax(record_tax, printed_tax, name="", code="") -> str:
    """单上挂现成的对方档时，写进单据与税表的税号（用户 12-27，客户、供应商同一条；写账那一端 12-15 起就这样，CC 桌面版 `master_create.party_face`）：
    档上登记了税号的用档上的（哪怕与票面不同）；档上没有的保留票面读到的 13 位税号；现金客户、散客档（:func:`named_walk_in`）不是具体哪一家，不带。"""
    if digits(record_tax):
        return digits(record_tax)
    printed = digits(printed_tax)
    return printed if len(printed) == 13 and printed.strip("0") and not named_walk_in({"name": name, "code": code}) else ""


def _plain(name) -> str:
    return "".join(ch for ch in str(name or "").lower() if ch.isalnum())


def walk_in_records(config) -> Tuple[List[str], bool]:
    """这本账套的散客档 → ``(编码, 定下来了)``（主会话 12-23）：有编码「เงินสด」就是它；再看标准的
    现金客户，有就只看它们（另有「ลูกค้าทั่วไป」不影响，电脑端本来就
    这么写、也写对，原来写对的不许变成问）；没有才看别的散客档。正好一个就定下来；几个、或只有名称像的，要人定；一个都没有回空表。"""
    rows = _rows((config or {}).get("reported_customers"))
    cash, general = {_plain(name) for name in CASH_CUSTOMER_NAMES}, {_plain(name) for name in _GENERAL_NAMES}
    if WALK_IN_CODE in _codes(rows):
        return [WALK_IN_CODE], True
    standard = [row["code"] for row in rows if _plain(row.get("name")) in cash]
    if standard:
        return standard, len(standard) == 1
    known = [row["code"] for row in rows if _plain(row.get("name")) in general]
    like = [row["code"] for row in rows if row["code"] not in known and any(word in str(row.get("name") or "") for word in _WALK_IN_HINTS)]
    return known + like, len(known) == 1 and not like


def _no_walk_in(config, found, day=False) -> bool:
    """这本账套确实一个散客档都没有：照标准新建「เงินสด」，不问人（电脑端建之前按编码、按现金客户的名称再认一遍）。用户 12-28「拿不准就问一次」：
    要全都满足才算——客户表读全、不空、没有读坏的行；电脑报了现销张数，而且没有任何客户记过现销（记过，就是以前记在某个档上）；没有名称
    沾边的（:data:`_MAYBE_WALK_IN`）；客户不多（:data:`FEW_CUSTOMERS`）。收银日汇总照旧，一个都没有就建（D-54）。"""
    if found or day:
        return not found
    rows = _rows((config or {}).get("reported_customers"))
    if not rows or len(rows) > FEW_CUSTOMERS or incomplete(config, "reported_customers") or (config or {}).get("reported_customers_unsure"):
        return False
    return any(CASH_SALES_KEY in row for row in rows) and not any(_cash_sales(row) for row in rows) and not any(
        _plain(word) in _plain(row.get("name")) for row in rows for word in _MAYBE_WALK_IN)


def _cash_sales(row) -> int:
    value = str(row.get(CASH_SALES_KEY) or "")
    return int(value) if value.isdecimal() else 0


def usual_walk_in(rows) -> str:
    """散客以往记到哪个客户档：现销单最多、档上没有登记税号的那一个（用户 12-28「按历史推荐」）。登记了税号的是具体一家，现销再多也不推荐；
    并列、没有现销、旧版没报张数的回空——只问不推荐。只用来排在前面标「推荐」，不替人选。"""
    sold = sorted(((_cash_sales(row), str(row["code"])) for row in rows if not digits(row.get("tax_id")).strip("0")), reverse=True)
    return sold[0][1] if sold and sold[0][0] and (len(sold) == 1 or sold[1][0] < sold[0][0]) else ""


def walk_in_settled(config, day=False) -> bool:
    """排队时客户表还没读到、写着「เงินสด」的散客单，电脑来领时照写对不对：定下来的散客档就是这个编码，或一个都没有、照新建。编码不同的
    转人工，再推时直接用那一档、不用选。``day``：收银日汇总。"""
    found, settled = walk_in_records(config)
    return _no_walk_in(config, found, day) or settled and found == [WALK_IN_CODE]


def _walk_in_found(config, name="") -> Tuple[List[str], bool]:
    """同 :func:`walk_in_records`；``name`` 是单上写的散客占位名：就是「ลูกค้าทั่วไป」这类、账套里正好有一个同名的档，就是它（原来电脑端按名称就
    写到它），别的不再看。"""
    rows = _rows((config or {}).get("reported_customers"))
    general = {_plain(word) for word in _GENERAL_NAMES}
    own = [row["code"] for row in rows if _plain(name) in general and _plain(row.get("name")) == _plain(name)]
    return (own, True) if len(own) == 1 else walk_in_records(config)


def named_walk_in(row) -> bool:
    """名称就是现金客户 / 散客的（两份名单）。只是带这几个字的不算：可能是一家真客户（「บริษัท เงินสดทันใจ จำกัด」），绝不能因为在某一张票上
    选过它就把以后的散客票都写给它。"""
    return str(row.get("code") or "") == WALK_IN_CODE or _plain(row.get("name")) in {_plain(name) for name in (*CASH_CUSTOMER_NAMES, *_GENERAL_NAMES)}


def walk_in_choices(config, name="") -> List[Dict[str, Any]]:
    """要人点的那几个散客档里名称明确的（:func:`named_walk_in`）的主档行；定得下来的、一个都没有的、只有名称像的回空表。``name`` 见
    :func:`_walk_in_found`。"""
    found, settled = _walk_in_found(config, name)
    return [] if settled else [row for row in _rows((config or {}).get("reported_customers")) if row["code"] in found and named_walk_in(row)]


def picked_walk_in(fields, config, subject, value) -> bool:
    """没读到客户的销售票（:func:`customer_missing`）这一张选的就是一个要人定的、名称明确的散客档：同时等于定了散客记到哪个档，还没定过的
    按账套记住（用户 12-28：选一次就完；定过没有由调用方看）。普通客户、只是名称像的、改的是别的题都不算，只管这一张。"""
    return is_document_subject(subject) and customer_missing(fields) and any(row["code"] == value for row in walk_in_choices(config))


AUTO_WALK_IN = "auto_walk_in"  # 载荷 ``customer`` 块的记号（CC 桌面版 ``master_create.AUTO_WALK_IN``）；旧版不认、照旧写


def walk_in_subject(book="") -> str:
    """「散客记到哪个客户档」的归类键。"""
    return f"sales|{WALK_IN}|{book}"[:1000]


def cash_customer_missing(rows) -> bool:
    """账套里没有现金客户这一档（编码「เงินสด」，或名称是 :data:`CASH_CUSTOMER_NAMES`）：选客户的题要补上它。已有的不补——名称是
    「ลูกค้าเงินสด」的有两个时再选补的那项，电脑端认不出唯一的一个，会新建第三个（12-23）。"""
    cash = {_plain(name) for name in CASH_CUSTOMER_NAMES}
    return not any(str(row.get("code") or "").strip() == WALK_IN_CODE or _plain(row.get("name")) in cash for row in rows)


def _walk_in_unclear(rows) -> bool:
    """记着「เงินสด」、账套里没有这个码、现金客户却不止一个：电脑端定不了是哪个、会停下（CC 桌面版 ``master_create.cash_customer_unclear``，同一条
    判断），记着的不再算数、重新问一次。正好一个的电脑端认得出，照用（12-29）。"""
    cash = {_norm_match(name) for name in CASH_CUSTOMER_NAMES}  # 比法同电脑端：先去掉「ร้าน」这类称谓
    return WALK_IN_CODE not in _codes(rows) and sum(1 for row in rows if _norm_match(row.get("name")) in cash) > 1


def customer_options(rows, usual="") -> List[Dict[str, Any]]:
    """整份客户表作选项；账套里没有现金客户这一档时末尾补上它（选了由 CC 桌面版认账套自己的现金客户，没有就建）。要人定的那几个名称明确的现金
    客户排最前（用户 12-28）；只是名称像的留在原来的位置（复审：排最前容易把一家真公司点成散客）。``usual``：按历史推荐的那个
    （:func:`usual_walk_in`）排第一，``hint`` = 只标「推荐」、不选中。"""
    first = {row["code"] for row in walk_in_choices({"reported_customers": rows})}
    options = [{"code": row["code"], "name": row.get("name") or "", "branch": branch5(row.get("branch"))}
               for row in sorted(rows, key=lambda row: (row.get("code") not in first, str(row.get("code") or "")))]
    options = [{**row, "hint": True} for row in options if row["code"] == usual] + [row for row in options if row["code"] != usual]
    if cash_customer_missing(rows):
        options.append({"code": WALK_IN_CODE, "name": WALK_IN_CODE, "branch": "00000"})
    return options


def _walk_in_customer(config, remembered, applied, needed, book, name="", day=False) -> None:
    """散客记到这本账套的哪个客户档（两个产品一样，主会话 12-23；``fields["walk_in"]`` 由产品标）：怎么认见 :func:`walk_in_records`；有几个、说不准的问一次、按这本账套记住。
    确实一个都没有：照标准新建「เงินสด」（:func:`_no_walk_in`，用户 12-28）；要问的按历史推荐一个（:func:`usual_walk_in`）；别的占位客户（原来 ERP 写的「Unknown buyer」「ลูกค้าทั่วไป」）照旧不建。
    ``day`` = 收银日汇总（D-54）：定下来的编码由服务端给，电脑端照用、不再自己猜。"""
    subject = walk_in_subject(book)
    raw = config.get("reported_customers")
    rows = _rows(raw)
    known, settled = _walk_in_found(config, name)
    value = str(((remembered.get("party") or {}).get(subject)) or "").strip()
    if settled and not value:
        value = known[0]  # 答过的照答的，不因为账套里后来多了、少了一个散客档而变
    elif not value and raw is not None and not day and _no_walk_in(config, known):
        value = WALK_IN_CODE  # 同人选了补上的那一项：CC 桌面版认账套自己的现金客户，没有就建
        applied[AUTO_WALK_IN] = True  # 程序定的、没有人选：电脑端写前再看一眼这本账套此刻有没有人记过现销（D-248）
    if value and (value in _codes(rows) or value == WALK_IN_CODE and (day or not _walk_in_unclear(rows))):
        applied["party"], applied["customer_picked"] = value, subject
        return
    if day and raw is not None and not known:
        return
    needed.append({"kind": "party", "subject": subject, "label": "", "options": [] if raw is None else customer_options(rows, "" if day else usual_walk_in(rows)),
                   "current": "", "missing": True, "existing_only": True, **({"unread": True} if raw is None else {}), **({"day": True} if day else {})})


def _missing_customer(fields, config, remembered, applied, needed) -> None:
    """没读到客户的销售票（:func:`customer_missing`）：选客户，答案只管这一张。选项是整份客户表，账套的现金客户也在里面（真是散客由人点，
    程序不替他落）；没有名字，不给「新建」。客户表还没读到的等读到再问（``unread``，同 :func:`_decide_party`）。"""
    subject = party_document_subject(fields, "sales")
    raw = config.get("reported_customers")
    rows = _rows(raw)
    value = str(((remembered.get("party") or {}).get(subject)) or "").strip()
    if value and (value in _codes(rows) or value == WALK_IN_CODE and not _walk_in_unclear(rows)):
        applied["party"] = value
        applied["customer_picked"] = subject
        return
    needed.append({"kind": "party", "subject": subject, "label": "", "options": [] if raw is None else customer_options(rows), "current": "",
                   "missing": True, "existing_only": True, **({"unread": True} if raw is None else {})})


def _decide_party(fields, direction, config, remembered, chosen, used, applied, needed, book="") -> None:
    """对方档怎么定（`resolve` 的一段）：唯一一处给 ``applied["party"]`` 赋值的地方（连同 `_several_parties`）。先过
    `several_party_rows`：同税号几个档时任何记住的对应、公司规则（已垫进 ``remembered``）、写法回退、分店号对上、名称相近
    都不用，只认这张票自己的答案；之后才是单档的各条老路。"""
    name, tax, branch = _party(fields, direction)
    side_key = "reported_customers" if direction == "sales" else "reported_suppliers"
    rows = _rows(config.get(side_key))
    same_tax = several_party_rows(config, direction, tax)
    subject = party_subject(direction, tax, branch, name)
    another = _another_party(fields, direction, rows, remembered.get("party"))
    # 编码指的就是单上挂的那一家（档的税号对得上），只是票面税号不同；或票面税号自己校验位就不对：说不准，让人定，不自动新建
    unsure = another is not None and (_misread(tax) or bool(digits(fields.get("party_code_tax")))
                                      and not other_tax(fields["party_code_tax"], another.get("tax_id")))
    if another is not None:
        fields = {**fields, "party_code": ""}  # 编码是另一家的：当单上没带编码，照票面的税号、名称认
    pinned = str(fields.get("party_code") or "").strip()
    if len(same_tax) >= 2:
        # 同税号几个档（连锁按送货分店建档，12-14 生产错配）：只认人确认过的、记在这张票上的对应
        _several_parties(fields, direction, tax, branch, name, same_tax, remembered, chosen, used, applied, needed)
        return
    document = party_document_subject(fields, direction)
    own = str((remembered.get("party") or {}).get(document) or "").strip() if unsure else ""
    if own == NEW or own in _codes(rows):
        applied["party"] = own  # 下面「说不准」那一题答过了：只管这一张
        if own == NEW:
            applied["party_subject"] = document
        used("party", document)
        return
    if direction == "sales" and not pinned and fields.get("walk_in"):
        _walk_in_customer(config, remembered, applied, needed, book, name, day=fields["walk_in"] == POS_DAY)
        return
    if direction == "sales" and not pinned and customer_missing(fields):
        _missing_customer(fields, config, remembered, applied, needed)
        return
    value = chosen("party", subject)
    if value and value != NEW and not _answerable(rows, value, tax, name):
        # 记住的值（账套记忆 / 公司规则）是税号与票面不同的档（别家，12-14 真机 P8：人在相似名题里选错一次就记住了）：当没选过。
        # 完全同名的除外：那一档是 12-15 起特意列进候选让人定的（票面税号可能读错一位），人选了它就照用，否则每次答完又问（D-104 查出）
        value = ""
    if pinned and value and value != pinned and (value == NEW or value in _codes(rows)) and pinned in _codes(rows) \
            and not picked_party(fields, direction, remembered.get("party")):
        pinned = ""  # 单上的档是系统自动挂的，这一家人答过别的（「新建」或另一个档）：照人答的（12-27 D-140）
    if pinned and (not rows or pinned in _codes(rows)):
        # 来源已给出 Express 的对方档编码（ERP 前台从 Express 回读的主档里选的，ADR-025）：照码，不问、不记
        applied["party"] = pinned
    elif len(digits(tax)) == 13 and config.get(side_key) is None and not (value == NEW and pinned):
        # 这份账套的对方资料从未读回（12-14：读不到就不知道同税号有几个档）：不套记忆、不交电脑自己找，整批停在等主档
        # （`unread`，产品按「主档还在读」等，读回后重判）。读回了确实 0 条的照旧走下面（新账套第一张单要能写）
        needed.append({"kind": "party", "subject": subject, "label": name, "options": [], "current": "", "unread": True})
    else:
        if not value and len(digits(tax)) == 13:
            # 同税号同分店记过、名称写法不同（识别把同一个名字读出一两个字不同，11-08 生产：「ซูเปอร์」/「ซุเปอร์」又问了一遍）：
            # 那里记的值只有一个就照用；记过几个不同的照常问。键本身不改，已记下的照样认。只在同税号至多一个档时用（12-14）
            prefix = f"{direction}|{digits(tax)}|{branch5(branch)}|"
            found = {key: str(v).strip() for key, v in (remembered.get("party") or {}).items()
                     if str(key).startswith(prefix) and str(v or "").strip()}
            if len(set(found.values())) == 1:
                subject, value = next(iter(found.items()))
                if value != NEW and not _answerable(rows, value, tax, name):
                    subject, value = party_subject(direction, tax, branch, name), ""  # 同上：别家的档不认
        if value == NEW and pinned:
            # 记过「新建」、这张单的对方档已挂上电脑写成时回的码（ERP 收回执时 `push.link_party` 挂上，主档还没读回）：按这个码，不再新建
            applied["party"] = pinned
            used("party", subject)
        elif value == NEW and _created_since(rows, tax, branch, name):
            # 记过「新建」、账套里现在已有这一档（第一张单建出来、主档已读回）：按档用，不再带 confirmed_new（带了 CC 桌面版跳过查重、
            # 每张都建一个重复档，12-04 审查）
            applied["party"] = _created_since(rows, tax, branch, name)
            used("party", subject)
        elif value and (value == NEW or not rows or value in _codes(rows)):
            applied["party"] = value
            used("party", subject)
        elif rows and len(digits(tax)) == 13:
            exact = [row for row in same_tax if branch5(row.get("branch")) == branch5(branch)]
            if (same_tax and not exact) or value:
                needed.append({"kind": "party", "subject": subject, "label": name,
                               "options": _party_options(same_tax), "current": value or ""})
    if "party" not in applied and not any(item["kind"] == "party" for item in needed):
        # A9：没有同税号档、名称也不完全相同，但 Express 里有名称相近的档（疑似重复）：CC 桌面版写的时候会拒写
        # SUPPLIER_DUP_SUSPECTED / CUSTOMER_DUP_SUSPECTED（问一次就能写）——所有入口都问选已有档还是新建（12-04）。判法同桌面版
        # （`suspected_duplicates`）：完全同名桌面版直接用那个档，不问
        similar = suspected_duplicates(rows, tax, name)
        # 完全同名、税号却与票面不同的档：可能是别家，也可能是票面税号读错了一位（校验位只有一位，读错仍有约一成能过校验）——
        # 不自动新建，列进候选让人定（12-15 主会话：自动新建会在真账套里凭空多一个重名、税号错的档）
        candidates = same_entity_possible(similar, tax) + same_name_other_tax(similar, tax, name)
        if unsure and not candidates:
            needed.append({"kind": "party", "subject": document, "label": name, "similar": True,
                           "options": _party_options([*same_tax, another]) + [{"code": NEW}], "current": ""})
        elif candidates:
            # ``similar``：候选只是名称相近（不是同税号的档），预选不推荐（`write_precheck.preselect._party`）
            needed.append({"kind": "party", "subject": subject, "label": name, "similar": True,
                           "options": _party_options(candidates) + [{"code": NEW}], "current": value or ""})
        elif similar and not incomplete(config, side_key):
            # 名称相近的档税号都与票面（校验位对）不同：是别家（12-14 真机 P8：คาร์ไฟว์ 被配成 คาร์ไฟร์）。不列它们，照「这个税号
            # 账套里没有档」新建；带 confirmed_new，CC 桌面版不再按名称相近拒写
            applied["party"] = NEW


def supplier_subject(direction, tax, name) -> str:
    """按对方（不分店）记的决定：费用科目、付款方式、抵不抵进项。"""
    tax = digits(tax)
    return f"{direction}|{tax if len(tax) == 13 else 'name:' + norm_name(name)}"


def party_unread(tax, name) -> bool:
    """对方的税号和名称都没读到：认不出是谁，「这家记过的」无从谈起。"""
    return len(digits(tax)) != 13 and not norm_name(name)


def answer_subject(fields, direction) -> str:
    """只由对方决定的答案（付款、抵不抵、整单费用科目、服务品税口径）记在哪个键：读到对方的按对方（:func:`supplier_subject`）；没读到的只管
    这一张——共用「名字为空」那一个键时，下一张同样没读到的会照这一张的答案写，不再问（D-87）。``fields`` 要带这张票的记录名
    （:func:`ticket_fields`）。销售票没读到客户按 :func:`customer_missing`（收据、简易税票照旧按散客）。ERP 采购单（带 ``party_code`` 这一格）的
    供应商是人选定的档，不是读出来的：名称只有符号也认得出是谁，照旧按对方。"""
    fields = fields if isinstance(fields, Mapping) else {}
    name, tax, _branch = _party(fields, direction)
    if customer_missing(fields) if direction == "sales" else "party_code" not in fields and party_unread(tax, name):
        return party_document_subject(fields, direction)
    return supplier_subject(direction, tax, name)


def task_fixed(fixed, fields, direction):
    """定时任务预设里管得到这张票的那些：销售收据、简易税票不吃预设的付款（用户 12-24「收据不吃预设，一律现销」，Express 与 MR.ERP 同一条）。"""
    if direction != "sales" or not (fixed or {}).get("payment") or not sales_receipt(fields):
        return fixed
    return {kind: value for kind, value in fixed.items() if kind != "payment"}


def item_subject(direction, party_tax, party_name, item_name) -> str:
    return f"{supplier_subject(direction, party_tax, party_name)}|{item_norm(item_name)}"


def current_subject(kind, subject, label) -> str:
    """交来的归类键照现在的品名归一算（12-26 D-119）：升级前打开的页面上，「1/2」那一行的键还是「12」，照记就记到 12 上。按一起交来的
    品名 ``label`` 认，对不上的原样用。"""
    found = item_names.moved(kind, subject, label, norm_name, item_norm)
    return found if found and found != item_names.UNSURE else subject


def service_item_subject(subject: str) -> str:
    """行上写明只记账的销售行自己的归类键（12-23）：同一件东西出库时与只记账时能选的物料不同，一个键答不了两种，一批单并成一题会卡住。
    第二段仍是对方、最后一段仍是品名（记住的选择列表照旧认）。"""
    party, _sep, name = subject.rpartition("|")
    return f"{party}|@service|{name}"


def _money(value):
    try:
        amount = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None
    return amount if amount.is_finite() else None


def _rows(value) -> List[Dict[str, Any]]:
    return reuse.derived(value, "rows", lambda: [row for row in value or [] if isinstance(row, Mapping)
                                                 and str(row.get("code") or "").strip()])


def _codes(rows) -> set:
    return reuse.derived(rows, "codes", lambda: {str(row["code"]).strip() for row in rows})


def _norms(rows) -> List[str]:
    """各行（对方）的规范名称（与 ``rows`` 同序）。"""
    return reuse.derived(rows, "norms", lambda: [norm_name(row.get("name")) for row in rows])


def _item_norms(rows) -> List[str]:
    """各行（物料）的规范品名（与 ``rows`` 同序）。"""
    return reuse.derived(rows, "item_norms", lambda: [item_norm(row.get("name")) for row in rows])


def _named(rows) -> Dict[str, Any]:
    """规范品名 → 编码（同名的取后面那件；没有名称的不算）。"""
    return reuse.derived(rows, "named", lambda: {norm: row["code"] for row, norm in zip(rows, _item_norms(rows)) if norm})


def _counts(rows) -> Counter:
    """规范品名 → 几件。"""
    return reuse.derived(rows, "counts", lambda: Counter(norm for norm in _item_norms(rows) if norm))


def _split_stock(catalog):
    """账套物料分成（库存品, 其它）：没标类别的按库存品（同目录口径）。"""
    return reuse.derived(catalog, "stock", lambda: (
        [row for row in catalog if str(row.get("kind") or "stock") == "stock"],
        [row for row in catalog if str(row.get("kind") or "stock") != "stock"]))


def _party(fields, direction):
    side = "buyer" if direction == "sales" else "seller"
    return (fields.get(f"{side}_name") or "", fields.get(f"{side}_tax") or "", fields.get(f"{side}_branch") or "")


def _stock_lines(fields, posting_kind, kinds: Optional[Mapping[str, str]] = None) -> List[Dict[str, Any]]:
    items = [item for item in without_blank_lines(fields.get("items")) or [] if isinstance(item, Mapping)]
    declared = line_kinds(items, posting_kind, kinds)
    return [item for item, kind in zip(items, declared) if kind == "stock"]


def _row_kind(item) -> str:
    kind = str(item.get("posting_kind") or "").strip()
    return kind if kind in ("stock", "service") else ""


def line_kinds(items, posting_kind, kinds: Optional[Mapping[str, str]] = None) -> List[str]:
    """每一行的过账类型（``stock`` / ``service`` / 空 = 没声明）：行上声明的（复核页逐行选的）> 存货对照定的（``kinds``，按规范品名）
    > 整批声明的。有一行在行上声明过时，没声明的行不套整批（同映射器 `item_posting_kinds`：部分行声明 = 要人补）。"""
    rows = [item for item in items or [] if isinstance(item, Mapping)]
    own = [_row_kind(item) for item in rows]
    batch = posting_kind if posting_kind in ("stock", "service") and not any(own) else ""
    picked = kinds or {}
    return [kind or str(picked.get(item_norm(str(item.get("name") or "")[:50])) or "") or batch
            for item, kind in zip(rows, own)]


def with_line_kinds(fields: Mapping[str, Any], kinds: Optional[Mapping[str, str]], posting_kind: Optional[str] = None):
    """把存货对照定下的过账类型写到行上（映射器定行之前）：行上已声明的不改；有定下的就把每一行都写上（没定下的行照整批），
    让映射器按行出 ``item_mode``。没有 ``kinds`` 原样返回。"""
    if not kinds or not isinstance(fields, Mapping):
        return fields
    items = fields.get("items")
    if not isinstance(items, list):
        return fields
    rows = [item for item in items if isinstance(item, Mapping)]
    declared = line_kinds(rows, posting_kind, kinds)
    if not any(declared) or not all(declared):
        return fields  # 有的行定不下（没整批声明）：不硬写，照旧交映射器判（部分声明 = 要人补）
    return {**fields, "items": [{**item, "posting_kind": kind} for item, kind in zip(rows, declared)]}


def _expense_only(needed, subject) -> Dict[str, Any]:
    """这一行还等着选物料（``subject`` 的存货题在同一批里、能选「记费用」）时，费用科目题挂的条件：物料题答了「记费用」才问（12-22：
    选了「新建」这一行就是库存品，科目题多余，却还留在同一张卡上写着「这一行费用…」）。选了已有的非库存物料，存下后重判时再问。
    条件的形状同 `write_precheck` 卡片项的 ``when``；一次只出一题的入口照 ``needed`` 的顺序，存货题总在前。"""
    waiting = any(item.get("kind") == "item" and item.get("subject") == subject and item.get("expense") for item in needed)
    return {"when": {"kind": "item", "subject": subject, "value": EXPENSE}} if waiting else {}


def _after_items(needed, expense_lines) -> Dict[str, Any]:
    """整单一题的费用科目（说不清对哪一行）等这张票所有还没定的物料题答完（用户 12-22：费用科目题都等物料题答完）：其中有一行答了
    「记费用」才问；已经有一行定为费用 / 服务的（``expense_lines``），答完就问。没有在问的物料题回空（直接问）。
    只等一题时条件同 :func:`_expense_only`；等几题的写成 ``subjects``，没有 ``value`` = 答了什么都问。"""
    asking = [item for item in needed if item.get("kind") == "item"]
    subjects = list(dict.fromkeys(str(item["subject"]) for item in asking))
    if not subjects or not (expense_lines or any(item.get("expense") for item in asking)):
        return {}
    if len(subjects) == 1 and not expense_lines:
        return {"when": {"kind": "item", "subject": subjects[0], "value": EXPENSE}}
    return {"when": {"kind": "item", "subjects": subjects, **({} if expense_lines else {"value": EXPENSE})}}


def conditional(item, needed) -> bool:
    """这一题此刻还不该问：挂着 ``when``、依赖的题有在同一批 ``needed`` 里的（还没答）。把要选的项直接列成文字的入口用它略过。"""
    when = item.get("when") if isinstance(item, Mapping) else None
    waits = (when.get("subjects") or [when.get("subject")]) if when else ()
    return any(other.get("kind") == when["kind"] and other.get("subject") in waits
               for other in needed or () if isinstance(other, Mapping)) if when else False


def _payment_question(subject, label) -> Dict[str, Any]:
    """付款方式那一题。不预选（用户 12-23「都不预选」）：票上没写付款，按票种猜现金或赊账会被顺手点过去；票面有到期日的由
    `write_precheck.preselect` 给推荐。"""
    return {"kind": "payment", "subject": subject, "label": label, "options": [{"code": code} for code in PAYMENT_VALUES], "current": ""}


def _detail_status(fields) -> str:
    """调用方没给明细对账状态时自己算（同映射器的对账闸 ``common.extract_line_items``）：税前额读不出、没有明细的回空（不出题）。"""
    from pearnly_core.express_rules.push import common

    base = _money(fields.get("subtotal"))
    if base is None or not isinstance(fields.get("items"), list) or not fields.get("items"):
        return ""
    total = _money(fields.get("total_amount") or fields.get("total"))
    return str(common.extract_line_items(dict(fields), base, total=total).get("status") or "")


def slip_vat_question(document_type, vat, seller_tax) -> bool:
    """要不要问「这家小票 / 简易税票的税额抵不抵进项」：票种是收据 / 简易税票、票面印了税额、卖方税号 13 位。
    Cowork 推送前与 ERP 提交前（`purchasing.recognition`，用户 12-03 挪到提交前问）同一个判据。"""
    return (str(document_type or "") in _EXPENSE_DOC_TYPES and (_money(vat) or Decimal(0)) > 0
            and len(digits(seller_tax)) == 13)


def claim_undecided(fields) -> str:
    """这张采购票印了税额、程序定不了抵不抵（`tax_documents.rules.claim_undecided`）→ 原因码；人已在这张票上选过「货品 / 费用」的、
    增项通知单（另停）回空串。``vat_undecided``：产品已判好原因、票面买方栏已换成本公司的（ERP 单据，`express.contracts.pages`）。"""
    if str(fields.get("vat_undecided") or "").strip():
        return str(fields["vat_undecided"])
    if str(fields.get("posting_item_type_manual") or "").strip().lower() in ("goods", "expense") \
            or tax_rules.is_debit_note(fields.get("doc_kind")):
        return ""
    return tax_rules.claim_undecided(fields.get("document_type"), vat=fields.get("vat"),
                                     buyer_tax_id=fields.get("buyer_tax"), buyer_name=fields.get("buyer_name"),
                                     own_tax_ids=fields.get("own_tax_ids"))


def vat_subject(fields) -> str:
    """这张采购票「抵不抵」的答案记在哪个键：定不了抵不抵的只管这一张，小票 / 简易税票按供应商；不用问的回空串。"""
    if claim_undecided(fields):
        return party_document_subject(fields, "purchase")
    return answer_subject(fields, "purchase") if _expense_receipt(fields) else ""


def expensed_vat(fields, answers: Mapping[str, str]) -> bool:
    """票面印了税额、写进账本却并进成本（不抵）——卡片据此显示要写的税额 0，不显示票面税额（12-23）。``answers``：``{归类键: claim /
    expense}``；还等人答的回 False（照票面显示）。判法同写账（`field_rules.lane_verdict`）。"""
    from pearnly_core.express_rules.push.field_rules import lane_verdict

    if (_money(fields.get("vat")) or Decimal(0)) <= 0:
        return False
    subject = vat_subject(fields)
    answer = str((answers or {}).get(subject) or "").strip() if subject else ""
    if subject and answer not in VAT_VALUES:
        return False
    return lane_verdict(dict(fields), today=_LANE_TODAY, vat_choice=answer or None)[0]


def _expense_receipt(fields) -> bool:
    return slip_vat_question(fields.get("document_type"), fields.get("vat"), fields.get("seller_tax"))


def resolve(fields: Mapping[str, Any], *, direction: str, posting_kind: Optional[str],
            config: Mapping[str, Any], remembered: Mapping[str, Mapping[str, str]],
            account_resolved: bool = False, fixed: Optional[Mapping[str, str]] = None,
            receipts: Iterable = (), trace: Optional[Dict[str, List[Optional[str]]]] = None,
            refund: bool = False, book: str = "",
            undeclared_lines: bool = False, guided: bool = False,
            items_status: str = "", party_account_ruled: bool = False, unattended: bool = False,
            line_asks: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """这张票在这份账套里的决定 → `{"applied": {...}, "needed": [...]}`。

    `config`：推送准备用的账套配置（含小助手上报的 `reported_customers / reported_suppliers / reported_products /
    reported_accounts / reported_departments`）；`remembered`：`{kind: {subject: value}}`，这份账套里记过的；
    `account_resolved`：费用科目已由科目映射（分类 → 科目）定下，不用再问。
    `needed` 每条：`{kind, subject, label, options?, current?, when?}`，页面据此弹一次框（``when``：别的题答完 / 答成这个值才问，:func:`_expense_only`、:func:`_after_items`）。
    `fixed`：`{kind: value}`，自动录入规则给这条规则定的值（付款 / 抵进项 / 费用科目或销项收入科目 / 存货 / 部门），只对这张票生效、
    优先于账套里记过的，不写进账套记忆（用户 2026-10-08：规则的默认值只管自己的票）。对方档不在此列。
    `receipts`：POS 日汇总票里非现金的付款方式 `[(subject, label)]`（`contracts.pos`）；每一种要一个收款科目，
    记过的（且在科目表里）放进 `applied["receipts"]` `{subject: 科目}`，没有的要人选。
    `refund`：这是收银退货单 SR（销项，`contracts.pos` 的 ``refund`` 块）：要一个退货科目，记过的（且在科目表里）放进
    `applied["refund"]`，没有的要人选（整家公司一个）。不给（默认）与以前完全一样。
    `book`：服务品进项税口径按「这本账套 × 这家供应商」记；账套记忆本来就按账套分的（Cowork）不给，按公司记的（ERP）给账套键。
    服务品进项税口径：账套历史定不了的**所有入口都问**（12-04 主会话：凡 CC 桌面版会拒写、问一次就能写的都出题；判法对齐桌面版
    ``service_vat.for_purchase``，见 :func:`_service_vat`；原来只有 ERP 与 CC 对话问，Cowork LINE / 网页存下去才在电脑上拒写
    SERVICE_VAT_BASIS_CHOICE）。无人在场的入口（定时任务、自动推）因此停在「要人选」，比推到电脑才失败早一步。
    `undeclared_lines`：没声明过账类型的行要不要按行问（11-06）：调用方在这张单推往这份账套「没声明就会交人」时给（永续 / 混合库存账套的
    商品单，Cowork `goods_posting.blocked`）；不给（默认）没声明的行照旧不问，交映射器按记账画像定。记过的、Express 同名的照样定下。
    `guided`：人在 CC 对话里过引导卡（引导式录入第 1 期，覆盖表 docs/work/2026-11-12-cc-guided-entry-express-coverage.md 第 5 节 A 类）：
    判不出的不再静默默认，一律出题——A1 进项付款状态是别的值、A3 服务品进项税口径、A6 多仓的仓、A7 明细对不上（``items_status``
    是 mismatch / incomplete）、A12 销项没有付款信号、A14 销项收入科目没记过（连接默认只作预选）。这几题不问时照默认写、CC 桌面版
    不拒写，所以只在引导模式问。A3、A9（没有同税号档但有同名档：桌面版按疑似重复拒写 *_DUP_SUSPECTED）12-04 起所有入口都问；
    销项服务品税口径（A3 的销项那半）12-18 起也所有入口都问（不问就写死 1，一贯收付实现的账套会被写错）。
    不给（默认）与以前完全一样。
    `party_account_ruled`：这家对方的费用科目来自人设的公司规则（Cowork `company_choices`，不是账套记忆）：规则管整张票，没记过的品名不逐行问
    （同任务默认；12-14 逐行按物料定科目只替代「记住的」，不推翻人设的规则）。不给（默认）没记过的品名逐行问。
    `unattended`：无人在场的写账（Cowork 文件夹 / 定时任务）：新建物料的「允许负库存」一律不写，连账套里人答过的 ``Y`` 也不用
    （用户口径「无人在场不写」，12-18 主会话按字面定）。不给（默认）与以前完全一样。
    `line_asks`：``{asking, cost, document}``，已有物料的单位对不上与出库没有成本这两题（`line_basis`，12-22）：``config["book_facts"]``
    （`book_questions.facts_of`）有这份账套的物料单位与结存时才判。不给（默认）与以前完全一样。
    `trace`：给了就就地记下「每一类用了哪几个归类键」`{kind: [subject | None]}`（None = 任务默认定的），
    `company_choices.decided_by` 据此说清按什么定的（第 2 期公司规则）；不给不记，结果不变。
    """
    fields = fields_without_blank_lines(fields) if isinstance(fields, Mapping) else {}
    direction = "sales" if direction == "sales" else "purchase"
    name, tax, branch = _party(fields, direction)
    applied: Dict[str, Any] = {}
    needed: List[Dict[str, Any]] = []
    fixed = task_fixed(fixed, fields, direction)
    config = _with_remembered(config, remembered, fixed)

    def chosen(kind, subject):
        if kind != "party" and str((fixed or {}).get(kind) or "").strip():
            return str(fixed[kind]).strip()
        return str((remembered.get(kind) or {}).get(subject) or "").strip()

    def used(kind, subject):
        if trace is not None:
            by_task = kind != "party" and str((fixed or {}).get(kind) or "").strip()
            trace.setdefault(kind, []).append(None if by_task else subject)

    # ── 对方档 ──（各来源一律经 `_decide_party` 这一处：同税号几个档时只认这张票自己的答案，见 `several_party_rows`）
    _decide_party(fields, direction, config, remembered, chosen, used, applied, needed, book)
    if incomplete(config, "reported_customers" if direction == "sales" else "reported_suppliers"):
        for item in needed:
            if item["kind"] == "party":
                item["incomplete"] = True  # 对方档没报全：候选里没有这个分店也不推荐「新建」（`write_precheck.preselect._party`）

    # ── 部门 ──
    # Cowork 12-15 起按批选（用户：网页 / CC / LINE 上传前预选，这一批都按它录，`pearnly_cowork.connections.batch_fields`）：
    # 这批选的经 ``fixed`` 进来（票上的 ``push_department``，只在推往同一份账套时给），文件夹任务的预设同样经 ``fixed``。
    # 没有这两样（老票、识别后导出再推、改投别的账套）才照 10-08 的旧口径：这份账套记过的（``*``，存量）照用；都没有由 CC 桌面版
    # 写入时取单据簿默认部门（ISRUN.DEPCOD），簿上也没设就不记部门。``DEPARTMENT_NONE`` = 这一批选了「不记部门」：
    # 载荷带 ``depcod_none``，CC 桌面版不取单据簿 / 本机默认、明确留空。选的码主档里已没有（被删 / 改了）→ 当作没选，照旧口径。
    # 账套一个部门都没有（用户 12-18：网页那一格只有「不记部门」并预选）：本来就不会有部门，不带 ``depcod_none``（不要求载荷 24 版）
    departments = _rows(config.get("reported_departments"))
    value = chosen("department", "*")
    if value == DEPARTMENT_NONE and str((fixed or {}).get("department") or "").strip() == DEPARTMENT_NONE and departments:
        applied["department_none"] = True
        used("department", "*")
    elif departments and value and value in _codes(departments):
        applied["department"] = value
        used("department", "*")

    party_key = answer_subject(fields, direction)  # 没读到对方的只管这一张
    if direction == "purchase":
        # ── 付款方式：票面人工裁决 / 票面写明的优先；没有就按任务的默认值 / 这家记过的；都没有要问 ──
        # 票面写明了（付款状态 / 方式，例如收据上的「เงินสด」）就照票面，任务默认值与记过的只管票面没写的
        # （10-09 实测：任务默认赊购把三张票面写明现金的票记成了 RR 赊购）。
        explicit = str(fields.get("posting_payment_manual") or "").strip()
        value = chosen("payment", party_key)
        written = payment_written(fields)
        if explicit in PAYMENT_VALUES:
            applied["remember_payment"] = explicit
        elif written:
            pass
        elif value in PAYMENT_VALUES:
            applied["payment"] = value
            used("payment", party_key)
            # 哪来的（写进载荷 doctype_src，CC 推送结果据此说清「按这家记过的现购」，验收 F19）
            applied["payment_from"] = "task_default" if str((fixed or {}).get("payment") or "").strip() else "remembered"
        elif guided or not str(fields.get("payment_status") or "").strip():
            # A1：引导模式下付款状态是别的值（判不出）也问，不落默认 RR
            needed.append(_payment_question(party_key, name))
        # ── 小票 / 简易税票的税额抵不抵进项（按供应商记）；定不了抵不抵的完整税票等只管这一张：不看这家记过的、不看任务默认 ──
        undecided = claim_undecided(fields)
        if undecided or _expense_receipt(fields):
            own = party_document_subject(fields, direction) if undecided else party_key
            value = str((remembered.get("vat") or {}).get(own) or "").strip() if undecided else chosen("vat", own)
            if value in VAT_VALUES:
                applied["vat"] = value
                if undecided:
                    applied["vat_subject"] = own  # 人为这张票选的：卡上「已定」列这个键，不说成「按记住的」
                else:
                    used("vat", party_key)
            else:
                question = {"kind": "vat", "subject": own, "label": name,
                            "options": [{"code": code} for code in VAT_VALUES], "current": "",
                            **({"undecided": undecided} if undecided else {})}
                history = _input_vat_history(config, fields, applied, tax, branch)
                if history:
                    question["history"] = history  # 这家在 Express 里的抵扣口径串（推荐用，`input_vat`）
                needed.append(question)


    else:
        # A12：销项没有付款信号（人定的 / 票面写明的）时，这家记过的现销 / 赊销**所有口径都用**（主会话 11-17 定 C）；没记过：
        # 税票等各入口都问，和采购一样（用户 12-23；原来只有引导模式问，网页、定时任务按票种写成赊销）；收据直接按现销，各入口都不问，
        # 这家在税票上记过的赊、定时任务预设的都不套到收据上（用户 12-24；同推 MR.ERP，`push.mrerp.questions`）
        explicit = str(fields.get("posting_payment_manual") or "").strip()
        missing = customer_missing(fields)
        value = chosen("payment", party_key)
        if receipt_is_paid(fields) and not missing:
            value = ""
        if explicit in PAYMENT_VALUES or payment_written(fields):
            pass
        elif value in PAYMENT_VALUES:
            applied["payment"] = value
            used("payment", party_key)
            applied["payment_from"] = "task_default" if str((fixed or {}).get("payment") or "").strip() else "remembered"
        elif sale_payment_unclear(fields) or (missing and str(fields.get("document_type") or "") != "tax_invoice"):
            needed.append(_payment_question(party_key, name))
        # 销项服务品税口径：记过的照用；历史定不了的不分入口都问（12-18 主会话，同 12-04 进项）
        _sales_service_vat(fields, posting_kind, config, applied, needed, chosen, used, explicit, book)

    # ── 不是付现金的现购 / 现销：用账套里的哪种付款方式（12-24 D-56，`pay_method`）；收银日汇总、退货单另有收款科目那道题 ──
    if not receipts and not refund and payment_is_paid(fields):
        method = pay_method.decide(fields, direction, config, remembered, book)
        if method.get("value"):
            applied[pay_method.KIND] = method["value"]
            if method["subject"]:
                used(pay_method.KIND, method["subject"])
        elif method.get("question"):
            needed.append(method["question"])

    # ── 存货对照：库存行落哪个存货；没声明过账类型的行顺带定它动不动库存（11-06 按行选）──
    catalog = _rows(config.get("reported_products"))
    products, others = _split_stock(catalog)
    rows_all = [item for item in without_blank_lines(fields.get("items")) or [] if isinstance(item, Mapping)]
    own_kinds = [_row_kind(item) for item in rows_all]
    batch = posting_kind if posting_kind in ("stock", "service") and not any(own_kinds) else ""
    items: Dict[str, str] = {}
    kinds: Dict[str, str] = {}
    if rows_all and catalog:
        names, other_names = _named(products), _named(others)
        codes, other_codes = _codes(products), _codes(others)
        # 「CC 桌面版照名找得到」按它自己的归一判（只去空白、大小写）：这里归一更宽（去标点、去法人词），宽归一才对上的把那件的码带到行上，
        # 不带它找不到、会当成新物料再建一件或停在「单位要人选」（12-22）
        by_name = reuse.derived(products, "book_norms", lambda: {book_questions.norm(row.get("name")) for row in products})
        # 同名几件（库存与非库存一起数）：照名找会取到哪件说不准（12-15 69SINCER「น้ำแข็งยูนิต」按袋、按公斤两件，照名配到按公斤那件），
        # 不照名配、出题让人选（不预选），选了才把码写到行上（评估 docs/work/2026-12-18-gaps-711-评估.md 一）
        name_counts = _counts(catalog)
        several = {norm for norm, count in name_counts.items() if count > 1}
        for line, own in zip(rows_all, own_kinds):
            if str(line.get("code") or "").strip():
                continue  # 行上已给出 Express 存货码（ERP 前台的单）：照码写，不按品名对、不问
            label = str(line.get("name") or "").strip()[:50]  # 载荷里的品名截到 50 字（`extract_line_items`）
            norm = item_norm(label)
            key = item_subject(direction, tax, name, label)
            if own == "service":
                continue  # 行上声明了服务（复核页逐行选的）：不问存货
            if not own:
                # 行上没声明：这一行记过的 > 整批声明 > Express 同名（库存品 = 库存行，非库存品 = 费用行）> 问
                value = str((remembered.get("item") or {}).get(key) or "").strip()
                if value == EXPENSE or value in other_codes:
                    kinds[norm] = "service"
                    used("item", key)
                    continue
                if value and (value in codes or (value == NEW and batch != "service"
                                                 and (direction != "sales" or undeclared_lines or norm in several))):
                    # 「新建」在整批声明为服务的行上、或不按行问的销售行（周期制账套，题是 `_sales_service_lines` 出的）上是新建
                    # 服务物料，不改成库存行；按行问的存货题、同名几件那题出的「新建」照旧是新建库存品
                    kinds[norm] = "stock"
                    items[norm] = value
                    used("item", key)
                    continue
                if batch == "service":
                    continue
                if not batch:
                    if norm in several and norm in names:
                        # 同名几件、其中有库存品：不交映射器照名配，问（同下面的存货题）
                        needed.append({"kind": "item", "subject": key, "label": label, "current": "",
                                       "non_stock": True, "expense": direction == "purchase"})
                        continue
                    if not undeclared_lines:
                        continue  # 调用方没要按行问：照旧交映射器按记账画像定（周期制账套同名存货也不改成库存行）
                    if norm in names:
                        kinds[norm] = "stock"
                        if book_questions.norm(label) not in by_name:
                            items[norm] = names[norm]
                    elif norm in other_names:
                        kinds[norm] = "service"
                    else:
                        # 存货题不预选、框留空（用户 12-16「必须点一次」）；没声明的行可选非库存品（``non_stock``，两个方向都要：
                        # 销项的服务行在 Express 里就是非库存品），「记费用」只给进项（用户 12-15「费用按功能区分」）
                        needed.append({"kind": "item", "subject": key, "label": label, "current": "",
                                       "non_stock": True, "expense": direction == "purchase"})
                    continue
            # 库存行（行上或整批声明了存货）：照旧——选过的（含任务默认的「新建」）> Express 同名不问 > 问
            value = chosen("item", key)
            if not own and not value and norm in other_names and norm not in names:
                # 整批走库存（卡片预选 / 公司选的），这一行却与 Express 的非库存品同名：Express 有这件、写入照名取它（不动库存），
                # 不问「没有商品资料」、不建重复物料，也不为它问出库仓（测试机 11-09 shots/13）。行上逐行声明了存货的照旧问
                kinds[norm] = "service"
                continue
            if value and (value == NEW or value in codes):
                items[norm] = value
                used("item", key)
            elif norm in names and value in ("", EXPENSE) and norm not in several:
                if book_questions.norm(label) not in by_name:
                    items[norm] = names[norm]
                continue  # Express 里有同名存货（只此一件）：小助手照名找得到，不用问
            else:
                # 整批声明的存货行也可以改成记费用（这一行的选择优先于整批）；行上声明的存货行不给「记费用」
                needed.append({"kind": "item", "subject": key, "label": label, "current": "",
                               "non_stock": not own, "expense": not own and direction == "purchase"})
    if direction == "sales" and rows_all and catalog:
        # 没声明过账类型、画像按直接科目记的销售行：映射器写成科目码品的直接科目行（`sales_mapper`），选物料用不上，不出题
        undeclared = "" if batch or any(own_kinds) else posting_profile.profile_from_config(config).posting_mode
        direct = undeclared == "direct_account"
        services = _sales_service_lines(rows_all, own_kinds, batch, catalog, items, kinds, needed, chosen, used,
                                        lambda label: item_subject(direction, tax, name, label), direct)
        if services:
            applied["services"] = services
        if undeclared == "non_stock" and "stock" in kinds.values():
            # 有一行选了库存品：其余没定下的行照画像本来就写成非库存行，写明它——有一行没写明时整张不按行写，选了的那件会丢（12-23）
            for line in rows_all:
                kinds.setdefault(item_norm(str(line.get("name") or "").strip()[:50]), "service")
    if items:
        applied["items"] = items
    if kinds:
        applied["kinds"] = kinds
    negallow = {} if unattended else _new_item_negallow(rows_all, posting_kind, kinds, items, catalog, products,
                                                         lambda label: item_subject(direction, tax, name, label), chosen, used)
    if negallow:
        applied[new_item_negallow.KIND] = negallow
    units = _new_item_units(rows_all, posting_kind, kinds, items, config, products, needed,
                            lambda label: item_subject(direction, tax, name, label), chosen, used, direction, book, applied)
    if units:
        applied["units"] = units
    if line_asks and rows_all:
        _merge(applied, line_basis.decide(
            zip(rows_all, line_kinds(rows_all, posting_kind, kinds)), facts=config.get("book_facts"), direction=direction, picked=items,
            item_asked=[question["subject"] for question in needed if question.get("kind") == "item"], allowed=negallow,
            subject_of=lambda label: item_subject(direction, tax, name, label), norm_of=item_norm, chosen=chosen, used=used, needed=needed,
            asking=bool(line_asks.get("asking")), cost=str(line_asks.get("cost") or ""), document=str(line_asks.get("document") or ""),
            book=book, new=NEW))
    lines = _stock_lines(fields, posting_kind, kinds)

    # ── 仓库：多仓账套的库存行进哪个仓 ──
    _locations(config, lines, direction, tax, name, remembered, chosen, used, applied, needed)

    # ── 服务类进项的费用科目：没有库存行的单；有库存行时只要有一行定为费用 / 服务（混行单，11-06）也问 ──
    effective = line_kinds(rows_all, posting_kind, kinds)
    expense_lines = any(kind == "service" for kind in effective)
    if (direction == "purchase" and not account_resolved
            and ((posting_kind != "stock" and not lines) or (lines and expense_lines))):
        accounts = _rows(config.get("reported_accounts"))
        value = chosen("account", party_key)
        # 按「对方 × 品名」记的（12-10 用户定）：任务默认（只管自己的票）定了就不看；这一行记过的盖过这家对方记的
        # 费用车道（进项税不可抵：小票 / 简易税票）映射器只出一行通用明细，按行的科目对不上，不用它定（同映射器 `lane_verdict`）
        by_line, covered, missing = ({}, False, []) if (str((fixed or {}).get("account") or "").strip()
                                                        or _expense_lane_now(fields, applied)) else _line_accounts(
            rows_all, effective, bool(lines), direction, tax, name, remembered, accounts, used,
            catalog_accounts(config.get("reported_products")))
        if by_line:
            applied["line_accounts"] = by_line
        party_value = value if value and (not accounts or value in _codes(accounts)) else ""
        if missing and not (party_account_ruled and party_value):
            # 有明细的费用行、这一行（对方 × 品名）没记过：照 Express / MR.ERP 原生逐行按物料定科目（12-14 用户「第三方 ERP 怎么做
            # 我们就怎么做」；真账 100 本：同一供应商不同品名 95.6% 落不止一个科目），每一行问一次、按行记住；这家对方记过的整单科目
            # 只作预选。整单科目只给没有明细 / 一行汇总（费用车道）的票兜底（下面照旧）
            for key, label in missing:
                needed.append({"kind": "account", "subject": key, "label": label, "current": party_value,
                               **_expense_only(needed, key)})
        elif party_value:
            applied["account"] = value
            # 哪来的（写进载荷 account_source，CC 推送结果据此说清科目怎么定的，验收 F19）；人这次选的 / 历史定的由
            # 推送服务再细分（`push.application.service._decisions`）
            applied["account_from"] = "task_default" if str((fixed or {}).get("account") or "").strip() else "remembered"
            used("account", party_key)
        elif covered:
            # 这家对方没记过、但每一条费用行都按行记过：不问，单据的科目取第一行的（总账按行拆，`common.split_by_account`）
            applied["account"] = next(iter(by_line.values()))
            applied["account_from"] = "remembered"
        else:
            # 整单一题：等这张票的物料题都答完再问（:func:`_after_items`）
            needed.append({"kind": "account", "subject": party_key, "label": name, "current": value or "",
                           **_after_items(needed, expense_lines)})

    # ── 销项的收入科目：只有定时任务设了默认收入科目才定（用户 2026-10-20），不用账套记忆、不问；没设照连接的默认收入科目。
    # 与进项同一口径：科目映射（分类 → 科目）已定的照映射，科目须在这份账套的科目表里
    value = str((fixed or {}).get("account") or "").strip()
    if direction == "sales" and value and not account_resolved:
        accounts = _rows(config.get("reported_accounts"))
        if not accounts or value in _codes(accounts):
            applied["account"] = value
            applied["account_from"] = "task_default"
            used("account", party_key)
    elif direction == "sales" and not account_resolved:
        # A14：收入科目按账套记一个。**记过的所有口径都用**（网页 / LINE / 后台再推也用 CC 里记下的，主会话 11-17 定 C：口径只管
        # 问不问，不管已答的用不用）；没记过：引导模式问（连接的默认收入科目只作预选），别的口径照旧落连接默认
        accounts = _rows(config.get("reported_accounts"))
        value = chosen("account", REVENUE_SUBJECT)
        if value and (not accounts or value in _codes(accounts)):
            applied["account"] = value
            applied["account_from"] = "remembered"
            used("account", REVENUE_SUBJECT)
        elif guided:
            default = str(config.get("revenue_acc") or "").strip()
            needed.append({"kind": "account", "subject": REVENUE_SUBJECT, "label": "",
                           "current": default if default and (not accounts or default in _codes(accounts)) else ""})

    # ── 明细对不上（A7）：怎么录由人定一次，只管这一张（键带票号），不预选。答过的**所有口径都用**（主会话 11-17 定 C）：
    # 「只记金额」交 `apply_to_payload` 写成表头、不入库；「这次不录」不动载荷，照旧按 items_mismatch / items_incomplete 停下。
    # 没答过：引导模式问；别的口径照旧（准备那一步停下交人）
    status = str(items_status or "") or _detail_status(fields)
    if status in ("mismatch", "incomplete"):
        # 没有票号的用这张票自己的记录名（`ticket_fields`），同一对方没票号的几张不共用
        ref = str(fields.get("invoice_number") or fields.get("invoice_no") or fields.get("ticket_key") or "").strip()
        subject = f"detail|{direction}|{digits(tax)}|{norm_name(name)}|{ref}"[:1000]
        value = chosen(DETAIL, subject)
        if value in DETAIL_VALUES:
            applied[DETAIL] = value
            used(DETAIL, subject)
        elif guided:
            needed.append({"kind": "detail", "subject": subject, "label": name, "current": "",
                           "options": [{"code": code} for code in DETAIL_VALUES]})

    # ── 服务品进项税口径：赊购单有服务品、这本账套的历史定不了才问。放在存货对照、明细对不上之后：判「有没有服务品」要用这两处
    # 已定的行类型与明细写法（同 CC 桌面版按载荷判，12-04 审查）──
    if direction == "purchase":
        _service_vat(fields, posting_kind, config, applied, needed, chosen, used, explicit, book, name, tax, branch,
                     items_status)

    # ── POS 日汇总：非现金付款方式的收款科目 ──
    accounts = _rows(config.get("reported_accounts"))
    for subject, label in receipts or ():
        value = chosen("receipt", subject)
        if value and (not accounts or value in _codes(accounts)):
            applied.setdefault("receipts", {})[subject] = value
            used("receipt", subject)
        else:
            needed.append({"kind": "receipt", "subject": subject, "label": label, "current": value or ""})

    # ── 收银退货单 SR：退货科目（整家公司一个）──
    if refund and direction == "sales":
        kind, subject = pos_contract.REFUND_KIND, pos_contract.REFUND_SUBJECT
        value = chosen(kind, subject)
        if value and (not accounts or value in _codes(accounts)):
            applied[kind] = value
            used(kind, subject)
        else:
            needed.append({"kind": kind, "subject": subject, "label": "", "current": value or ""})
    review = applied.pop("party_review", None)
    return {"applied": applied, "needed": needed, **({"party_review": review} if review else {})}


def party_review_item(review, direction, source) -> Optional[Dict[str, Any]]:
    """`resolve` 回的 ``party_review`` → 写账前置判定卡上「已定」的对方档一项（两产品同一个样子；``source`` 是产品的已定来源）。
    值显示「代码 · 名称」（照 Express），可改、改了只记这一张。没有回 None。"""
    if not isinstance(review, Mapping) or not review.get("value") or not source:
        return None
    named = next((row.get("name") for row in review.get("options") or () if row.get("code") == review["value"]), "")
    return {"kind": "party", "subject": review["subject"], "label": str(review.get("label") or ""), "value": review["value"],
            "value_label": " · ".join(part for part in (review["value"], named) if part), "source": source,
            "direction": direction, "options": list(review.get("options") or ())}


def _new_item_negallow(rows_all, posting_kind, kinds, items, catalog, products, subject_of, chosen, used) -> Dict[str, str]:
    """随单新建的库存物料写什么「允许负库存」（`new_item_negallow`，12-17）：``{规范品名: "Y" / "N"}``，空值不列（= 跟账套，载荷不带键）。

    新建 = 定为库存行、行上没带存货码、且存货对照是「新建」或（没对照）名字对不上这份账套的库存品——后一种 CC 桌面版写时照品名建档。
    主档目录没报上来（旧版小助手）判不出新不新：不列。答案按存货题同一个归类键（:func:`item_subject`）读；只有勾了（``Y``）才列。"""
    if not rows_all or not catalog:
        return {}
    names = _named(products)
    out: Dict[str, str] = {}
    seen = set()
    for line, kind in zip(rows_all, line_kinds(rows_all, posting_kind, kinds)):
        if kind != "stock" or str(line.get("code") or "").strip():
            continue
        label = str(line.get("name") or "").strip()[:50]
        norm = item_norm(label)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        picked = items.get(norm)
        if picked and picked != NEW:
            continue  # 选了已有物料
        if not picked and norm in names:
            continue  # 名字对得上已有库存品：CC 照名取它
        key = subject_of(label)
        answer = new_item_negallow.answered(chosen(new_item_negallow.KIND, key))
        if answer:
            used(new_item_negallow.KIND, key)
        value = new_item_negallow.value_for(answer)
        if value:
            out[norm] = value
    return out


def _unit_table(config):
    """``(单位码, 选项, 判定用的单位表)``；没有单位表时三样都是空的。一批单共用一份，只读不改。"""
    rows = _rows(config.get("reported_units"))

    def build():
        table = [{"code": str(row["code"]).strip(), "name": str(row.get("name") or ""), "short": str(row.get("short") or "")}
                 for row in rows if str(row.get("code") or "").strip()]
        return ({row["code"] for row in table},
                [{"code": row["code"], "name": (row["name"] or row["short"]).strip()} for row in table], {"units": table})
    return reuse.derived(rows, "units", build)


def _new_item_units(rows_all, posting_kind, kinds, items, config, products, needed, subject_of, chosen, used, direction, book, applied) -> Dict[str, str]:
    """随单新建的库存物料的单位（见文件头 `unit`）：定不了的加进 ``needed``，人选过的回 ``{规范品名: 单位码}``（只放人选的：票面单位认得出的
    CC 桌面版自己按票面定，不带键、不升载荷版本）。

    新建的判法同 :func:`_new_item_negallow`；存货题这一轮正在问的行还不知道是不是新建，题带 ``when``（存货题答「新建」才成立）。
    单位表或物料目录没报上来：判不了，不问。"""
    from pearnly_core.express_rules.push import common

    codes, options, facts = _unit_table(config)
    if not rows_all or not isinstance(config.get("reported_products"), list) or not codes:  # 读到了、一件物料都没有：都是新的
        return {}
    names = _named(products)
    # 「新建」建的是非库存服务品的那种存货题（``no_negallow``）不需要单位
    asking = {question["subject"]: question for question in needed if question.get("kind") == "item"}
    out: Dict[str, str] = {}
    seen = set()
    for line, kind in zip(rows_all, line_kinds(rows_all, posting_kind, kinds)):
        label = str(line.get("name") or "").strip()[:50]
        norm, key = item_norm(label), subject_of(label)
        if not norm or norm in seen or str(line.get("code") or "").strip() or _row_kind(line) == "service":
            continue  # 写明只记账的行建的是服务品，不要单位（与同名的库存行各管各的，12-23）
        question = asking.get(key)
        if question is not None:
            if question.get(new_item_negallow.QUESTION_FLAG):
                continue
        else:
            picked = items.get(norm)
            if kind != "stock" or (picked and picked != NEW) or (not picked and norm in names):
                continue
            if line_basis.same_named(config.get("book_facts"), line, label):
                continue  # 电脑会照名写进已有那件：单位由 `line_basis` 按那件问（12-30 D-276）
        seen.add(norm)
        # 同名几行是同一件新物料：每一行的单位都认得出才不问（CC 桌面版逐行核，有一行认不出就整张停）
        # 来源定好包装换算的行说的是基本单位（`pack_lines`，12-23 D-61）
        texts = [pack_lines.unit_text(row) for row in rows_all
                 if item_norm(str(row.get("name") or "").strip()[:50]) == norm and _row_kind(row) != "service"]
        found = [reuse.derived(facts, ("unit", text), lambda text=text: book_questions.resolve_unit(facts, text)) for text in texts]
        # 票面单位 → 单位码；表里没有、能照原样建的，建物料时连单位一起建（用户 12-30）
        stated = {text: code or (f"{common.UNIT_NEW}:{text}" if common.unit_creatable(text) else "") for text, code in zip(texts, found) if text}
        if stated and all(stated.values()) and all(texts):   # 有一行没写单位的说不准，照旧问
            first = next(iter(stated))
            if question is None and stated[first].startswith(common.UNIT_NEW):
                applied.setdefault("new_units", {})[norm] = first
            _other_units(stated, stated[first], first, norm, label, direction, book, question, key, needed, chosen, used, applied)
            continue
        value = chosen(UNIT, key)
        if value in codes and question is None:
            out[norm] = value
            used(UNIT, key)
            # 票面写着别的单位的行：选的不是它，数量要按人填的换算记，不照票面数写
            _other_units(stated, value, next((row["name"] for row in options if row["code"] == value), value), norm, label, direction, book, question, key,
                         needed, chosen, used, applied)
            continue
        needed.append({"kind": UNIT, "subject": key, "label": label, "current": "", "options": [dict(row) for row in options],
                       **({"when": {"kind": "item", "subject": key, "value": NEW}} if question is not None else {})})
    return out


def _merge(applied, more) -> None:
    for key, value in more.items():
        applied[key] = {**applied[key], **value} if isinstance(value, dict) and isinstance(applied.get(key), dict) else value


def _other_units(units, base, base_name, norm, label, direction, book, question, key, needed, chosen, used, applied) -> None:
    """随单新建的一件，按 ``base``（名称 ``base_name``）建；同名的行写着别的单位（``units``：``{票面单位: 单位码}``）的要人填换算——账本里照名只会有一件，
    不照票面数写（用户 12-30）。按「账套 × 方向 × 品名 × 票面单位」记住；定下的写进 ``applied``，`line_basis.apply` 换成 ``base`` 的数量交。"""
    from pearnly_core.express_rules.push import common

    for text, code in units.items():
        if code == base:
            continue
        subject = "|".join(part for part in (book, book_questions.unit_subject(direction, {"key": line_basis.NEW_ITEM + norm, "name": label, "unit": text})) if part)
        options = book_questions.conversion_options(text, base_name)
        value = chosen(UNIT, subject)
        if value and question is None and not book_questions.answer_problem({"options": options}, value):
            at = line_basis.unit_key(line_basis.line_key("", norm), text[:common.UNIT_WIDTH])   # 载荷里单位的截法
            applied.setdefault("line_units", {})[at] = value
            applied.setdefault("unit_bases", {})[at] = base_name if base.startswith(common.UNIT_NEW) else base
            applied.setdefault(line_basis.FRESH, []).append(at)
            used(UNIT, subject)
        else:
            needed.append({"kind": UNIT, "subject": subject, "label": label, "current": "", "options": options, "existing": True,
                           **({"when": {"kind": "item", "subject": key, "value": NEW}} if question is not None else {})})


def new_items_in_base_units(payload, applied, products) -> Dict[str, Any]:
    """来源定好包装换算的行（`pack_lines`）：随单新建的换成基本单位再交。新建的判法同 :func:`_new_item_units`：没有存货码、选了「新建」，
    或没对照而名字对不上这份账套的库存品。物料目录没报上来判不了：不换，照旧带换算率。"""
    names = _named(_split_stock(_rows(products))[0]) if isinstance(products, list) else None
    picked = applied.get("items") or {}

    def is_new(item) -> bool:
        norm = item_norm(item.get("name"))
        return names is not None and not str(item.get("code") or "").strip() and (picked.get(norm) == NEW or norm not in names)

    return pack_lines.settle(payload, is_new)


def warehouses_in_use(rows) -> List[Dict[str, Any]]:
    """这份账套报来的仓里在用的（``used``，含主仓）；不到两个回空 = 不让人选仓、照写主仓。旧版 CC 桌面版不报 → 空。"""
    found = [row for row in _rows(rows) if str(row.get("used") or "") == "1"]
    return found if len(found) >= 2 else []


def main_warehouse(rows) -> str:
    """主仓码（报来的仓里标 ``main`` 的）；没有回空。"""
    return next((str(row["code"]).strip() for row in _rows(rows) if str(row.get("main") or "") == "1"), "")


def _locations(config, lines, direction, tax, name, remembered, chosen, used, applied, needed) -> None:
    """库存行各进哪个仓（见文件头 `location`）。只放非主仓：主仓不带仓码，CC 桌面版写 ISINFO.MAINLOC。

    多仓账套（在用的仓 ≥ 2）里一行定不了仓（行上没带、这件东西没记过、账套也没有旧的默认仓记忆）：**每个入口都出题、按这一行问**
    （归类键同存货对照 `item_subject`，答了按这件东西记住），不预选、不推荐（用户 12-04「都不推荐默认仓」）；不出题的入口（自动推、
    定时任务、文件夹收单）因此停在「要人选」进待处理，不再悄悄写主仓（用户 12-05「a吧，进待处理就好了」；11-08「不问就写主仓」作废）。
    还在问存货对照的行（答了才知道是不是库存行）这一轮不问仓，答完重判再问。单仓照旧直接写主仓。
    旧的「这本账套的默认仓」记忆（``*``，12-05 以前答的）**不再用来定仓**（12-05 用户定 A：多仓只认按这件东西记住的、单据 / 行上
    自带的；整本账套的默认仓就是用户说不要的默认仓），数据留着不删。
    多仓时把每一行定下的仓（含主仓）记进 ``applied["location_settled"]``、标 ``applied["multi_warehouse"]``，交单前
    `apply_to_payload` 据此兜底：有库存行没定仓就拒绝出载荷，任何入口漏问都不会按主仓写。"""
    rows = warehouses_in_use(config.get("reported_warehouses"))
    if not rows:
        return
    # 多仓就标上（哪怕规则这边一行库存行都没认出来）：交单前兜底按载荷本身逐行核，映射器认成库存的行没定仓一样拒（代码审查 12-05）
    applied["multi_warehouse"] = True
    applied["location_settled"] = {}
    if not lines:
        return
    codes = _codes(rows)
    main = main_warehouse(config.get("reported_warehouses"))
    picked: Dict[str, str] = {}
    settled: Dict[str, str] = {}
    remember: Dict[str, Dict[str, str]] = {}
    open_lines: Dict[str, str] = {}
    for line in lines:
        label = str(line.get("name") or "").strip()[:50]
        norm = item_norm(label)
        # 行上带的仓：Cowork 复核页逐行选的 ``location``；ERP 单据每行自带的仓（``loccod``，ERP 仓映射到的 Express 仓码）
        own = str(line.get("location") or line.get("loccod") or "").strip()
        key = item_subject(direction, tax, name, label)
        line_value = str((remembered.get(LOCATION) or {}).get(key) or "").strip()
        if own in codes:
            value = own
            if own != line_value:
                remember[key] = {"value": own, "label": label}  # 行上人选的仓按这一行记下（同票上人改的付款方式），下回同一样东西照它
        elif line_value in codes:
            value = line_value
            used(LOCATION, key)
        else:
            open_lines.setdefault(key, label)
            continue
        settled[norm] = value
        if value != main:
            picked[norm] = value
    applied["location_settled"] = settled
    if picked:
        applied["locations"] = picked
    if remember:
        applied["remember_locations"] = remember
    options = [{"code": row["code"], "name": row.get("name") or ""} for row in rows]
    for key, label in open_lines.items():
        needed.append({"kind": LOCATION, "subject": key, "label": label, "current": "", "options": [dict(row) for row in options]})


def service_vat_subject(direction, tax, name, book: str = "") -> str:
    """服务品进项税口径的归类键：这家供应商（同 :func:`supplier_subject`），按公司记的前面加账套键。"""
    subject = supplier_subject(direction, tax, name)
    return f"{book}|{subject}" if book else subject


def sales_service_vat_subject(book: str = "") -> str:
    """销项服务品税口径按账套记一个（主会话 11-12：约一成账套历史定不了，问一次按公司记住）。"""
    return f"sales|*|{book}"


def _sales_service_vat(fields, posting_kind, config, applied, needed, chosen, used, explicit, book) -> None:
    """赊销带服务品（或没有明细）、有税时的销项税口径（Express ARTRN.SRV_VATTYP；引导模式）：记过的照用；这本账套的销项历史
    （客户档读回的口径串并集）一贯一种就照它写、不问；两种都有、或读过都没有历史，才问一次（12-18 起不分入口；定时任务按任务预设，
    经 ``fixed``）。客户档没带口径串（CC 桌面版还没报）不问。现销、没税、只有库存品的不问。"""
    items = [item for item in without_blank_lines(fields.get("items")) or [] if isinstance(item, Mapping)]
    has_vat = (_money(fields.get("vat")) or Decimal(0)) > 0 or any(item.get("vat_exempt") for item in items)
    paid = explicit == "cash" or applied.get("payment") == "cash" or payment_verdict(fields)[0] is True
    service = not items or len(_stock_lines(fields, posting_kind)) < len(items)
    if not has_vat or paid or not service:
        return
    subject = sales_service_vat_subject(book)
    value = chosen(service_vat.KIND, subject)
    if service_vat.chosen_value(value):
        applied[service_vat.KIND] = value
        used(service_vat.KIND, subject)
        return
    rows = [row for row in _rows(config.get("reported_customers")) if "srv" in row]
    if not rows:
        return
    book_verdict = service_vat.book_verdict(row.get("srv") for row in rows)
    decided = service_vat.basis(has_vat=True, cash=False, service=True, book=book_verdict)
    if decided in service_vat.VALUES:
        # 历史一贯一种：照它写（12-18 起客户档的 srv 才真正到服务端）。CC 桌面版销项只认载荷上的口径、不自己读历史，
        # 不带就写死 1——一贯收付实现的账套会被写成权责发生
        applied[service_vat.KIND] = decided
        return
    if decided is None:
        # ``history``：这本账套客户档的口径串并集（写账前置判定按它预选，`write_precheck.preselect.propose`）
        needed.append({"kind": service_vat.KIND, "subject": subject, "label": "", "history": book_verdict,
                       "options": [{"code": code} for code in service_vat.OPTIONS], "current": ""})


def _supplier_verdict(rows, fields, applied, tax, branch) -> Optional[str]:
    """这家供应商在账套里的口径串（主档行的 ``srv``）；没有这家（新供应商）回 ""；同税号几个档还没选定回 None（先问对方档）。"""
    code = str(applied.get("party") or fields.get("party_code") or "").strip()
    if code and code != NEW:
        row = next((row for row in rows if str(row["code"]).strip() == code), None)
        return service_vat.verdict(str((row or {}).get("srv") or ""))
    if code == NEW or len(digits(tax)) != 13:
        return ""
    same = [row for row in rows if digits(row.get("tax_id")) == digits(tax)]
    exact = [row for row in same if branch5(row.get("branch")) == branch5(branch)]
    if len(exact) == 1 or (len(same) == 1 and not exact):
        return service_vat.verdict(str((exact or same)[0].get("srv") or ""))
    return None if same else ""


def _input_vat_history(config, fields, applied, tax, branch) -> str:
    """这家供应商的小票税额抵扣口径串（主档行的 :data:`input_vat.KEY`，CC 桌面版 12-03 起报）；找不到这家、几个档定不了、
    旧版没报都回空串（当没有历史）。配对同 :func:`_supplier_verdict`。"""
    from pearnly_core.express_rules.push import input_vat

    rows = [row for row in _rows(config.get("reported_suppliers")) if input_vat.KEY in row]
    if not rows:
        return ""
    code = str(applied.get("party") or fields.get("party_code") or "").strip()
    if code and code != NEW:
        row = next((row for row in rows if str(row["code"]).strip() == code), None)
        return str((row or {}).get(input_vat.KEY) or "")
    if code == NEW or len(digits(tax)) != 13:
        return ""
    same = [row for row in rows if digits(row.get("tax_id")) == digits(tax)]
    exact = [row for row in same if branch5(row.get("branch")) == branch5(branch)]
    if len(exact) == 1 or (len(same) == 1 and not exact):
        return str((exact or same)[0].get(input_vat.KEY) or "")
    return ""


# CC 桌面版建对方档前的查重（`companion/master_create.py` 的 ``_PRENAMES`` / ``_DUP_RATIO``，tests/test_companion_contract.py 核两边一致）
PRENAMES = ("บริษัทจำกัด", "บริษัท", "ห้างหุ้นส่วนจำกัด", "ห้างหุ้นส่วนสามัญ", "หจก.", "หจก", "หสน.", "ร้าน")
MORE_PRENAMES = ("บมจ.", "บมจ", "บจก.", "บจก", "บจ.", "ห้างหุ้นส่วน", "ห.จ.ก.", "หสม.")   # 同 CC 桌面版 ``_MORE_PRENAMES``
PERSONAL_PRENAMES = ("นางสาว", "นาง", "นาย", "น.ส.", "คุณ")   # 后面跟空白才算（同 CC 桌面版 ``_prename_of``）
DUP_RATIO = 0.90


def _strip_prename(name) -> str:
    text = str(name or "").strip()
    for prefix in PRENAMES + MORE_PRENAMES:
        if text.startswith(prefix):
            return text[len(prefix):].strip()
    for prefix in PERSONAL_PRENAMES:
        if text.startswith(prefix) and text[len(prefix):len(prefix) + 1].isspace():
            return text[len(prefix):].strip()
    return text


def _norm_space(text) -> str:
    return " ".join(str(text or "").replace("\xa0", " ").split())


def _norm_match(name) -> str:
    return "".join(ch for ch in _strip_prename(name).lower() if ch.isalnum())


# CC 桌面版写单时以对方档为由拒写、选一次对方档就能写的码（`cc_desktop.wire.ack_rules.NEEDS_PERSON_CODES` 里的那几个）
PARTY_REFUSALS = frozenset({"SUPPLIER_DUP_SUSPECTED", "CUSTOMER_DUP_SUSPECTED", "SUPPLIER_BRANCH_AMBIGUOUS",
                            "CUSTOMER_BRANCH_AMBIGUOUS"})


def refused_party_question(fields, direction, config, applied, needed) -> Optional[Dict[str, Any]]:
    """上次写这张单 CC 桌面版以对方档拒写了（:data:`PARTY_REFUSALS`：疑似重复、同税号分店认不准），这一轮写账规则却没问对方档
    （服务端目录还没读回电脑那边刚建的相近档等）：补出对方档这一题——选已有档或确认新建（12-05，拒写后当场答的闭环）。选项：同税号的档，
    没有按疑似重复的判法（`suspected_duplicates`），再没有按名称包含，都没有就整张对方表（大列表页面走搜索）；末尾「新建」。归类键同
    `resolve` 记对方档的键，答了按既有口径记住（「新建」只到账套里有这一档为止，`_existing_party` / `written_new_party`）。
    这一题已经在问、或对方档已定（记过的、来源单带码）回 None。"""
    if "party" in (applied or {}) or any(item.get("kind") == "party" for item in needed or ()):
        return None
    name, tax, branch = _party(fields or {}, direction)
    rows = [row for row in _rows((config or {}).get("reported_customers" if direction == "sales" else "reported_suppliers"))
            if str(row.get("code") or "").strip()]
    wanted = digits(tax)
    # 税号与票面不同的档是别家，不进候选（12-14 真机 P8）；完全同名的除外（票面税号可能读错一位，让人定，12-15）
    rows = same_entity_possible(rows, tax) + same_name_other_tax(rows, tax, name)
    same = [row for row in rows if len(wanted) == 13 and digits(row.get("tax_id")) == wanted]
    similar = same or suspected_duplicates(rows, tax, name)
    if not similar and norm_name(name):
        wanted = norm_name(name)
        similar = [row for row, norm in zip(rows, _norms(rows)) if wanted in norm or (norm or "\0") in wanted]
    options = [{"code": row["code"], "name": row.get("name") or "", "branch": branch5(row.get("branch"))}
               for row in (similar or rows)[:2000]]
    several = several_party_question(fields, direction, rows)
    if several:
        return {**several, "options": several["options"] + [{"code": NEW}]}
    return {"kind": "party", "subject": party_subject(direction, tax, branch, name), "label": name,
            "options": options + [{"code": NEW}], "current": "", **({} if same else {"similar": True})}


def party_in_book(fields, direction, rows, remembered_party) -> tuple:
    """这张票的对方在这本账套里是哪个档 → ``(编码 | NEW, None)`` 或 ``("", 要人答的那一题)``。给没有桌面端把关的账本用（MR.ERP 导入，D-104）：
    判法就是 :func:`_decide_party`；它留给桌面端去认的（同税号同分店唯一、完全同名），这里按 :func:`_existing_party` 认。没有同税号档、
    完全同名的不止一个：问。``rows``：账套里的对方档 ``[{code, name, tax_id, branch}]``，要先读到才能调；``remembered_party``：``{归类键: 值}``。"""
    direction = "sales" if direction == "sales" else "purchase"
    remembered_party = dict(remembered_party or {})
    name, tax, branch = _party(fields, direction)
    core = _norm_space(_strip_prename(name))
    same_tax = [row for row in _rows(rows) if digits(tax) and digits(row.get("tax_id")) == digits(tax)]
    named = [row for row in _rows(rows) if core and _norm_space(row.get("name")) == core]
    # 人在这张单上选定了这本账套里的一个档：照它；系统自动挂的不算（D-140），见 `_decide_party`
    picked = str(fields.get("party_code") or "").strip() in _codes(_rows(rows)) and picked_party(fields, direction, remembered_party)
    if not picked and not same_tax and len(named) > 1 \
            and str(remembered_party.get(party_subject(direction, tax, branch, name)) or "").strip() == NEW:
        return NEW, None  # 几个同名的里人选了「新建」：不挂回其中第一个；已经建出来的由调用方按自建的编码认（`known_parties.decide`）
    applied: Dict[str, Any] = {}
    needed: List[Dict[str, Any]] = []
    _decide_party(fields, direction, {"reported_customers" if direction == "sales" else "reported_suppliers": rows}, {"party": remembered_party},
                  lambda _kind, subject: str(remembered_party.get(subject) or "").strip(), lambda *_used: None, applied, needed)
    if needed:
        return "", needed[0]
    if applied.get("party"):
        return str(applied["party"]), None
    if not same_tax and len(named) > 1:
        return "", {"kind": "party", "subject": party_subject(direction, tax, branch, name), "label": name, "similar": True,
                    "options": _party_options(named) + [{"code": NEW}], "current": ""}
    return _existing_party(rows, tax, branch, name) or NEW, None


def party_answers(remembered_party, fields, direction) -> Dict[str, str]:
    """记过的对方档里与这张票有关的几项（这张票自己的、这一家的），交给导入那一步再判时用（:func:`party_in_book`）。"""
    name, tax, _branch = _party(fields, direction)
    own = party_document_subject(fields, direction)
    prefix = f"{direction}|{digits(tax)}|" if len(digits(tax)) == 13 else f"{direction}|name:{norm_name(name)}|"
    return {str(key): str(value) for key, value in (remembered_party or {}).items()
            if value and (str(key) == own or (str(key).startswith(prefix) and not is_document_subject(key)))}


def written_new_party(remembered_party, payload, party_code) -> list:
    """CC 桌面版按「新建」写成了一张（载荷对方块带 ``confirmed_new``、回执带回实际用的码 ``party_code``）：这本账套记忆里同一对方
    记成「新建」的那几项 → ``[(归类键, 码)]``，调用方改记成这个码（两产品收写成回执时同调这里，12-04）。不改的话主档读回之前，
    同一对方的下一张仍带 ``confirmed_new``，桌面版跳过查重又建一个重复档。同一对方按税号 + 分店（13 位税号）或名称认，同 `resolve`
    记对方档的键（`party_subject`）；不是按「新建」写的、回执没带码的回空。"""
    payload = payload if isinstance(payload, Mapping) else {}
    side = "customer" if payload.get("direction") == "sales" else "supplier"
    block = payload.get(side) if isinstance(payload.get(side), Mapping) else {}
    code = str(party_code or "").strip()
    if not code or code == NEW or not block.get("confirmed_new"):
        return []
    direction = "sales" if side == "customer" else "purchase"
    tax = digits(block.get("tax_id"))
    prefix = (f"{direction}|{tax}|{branch5(block.get('branch'))}|" if len(tax) == 13
              else f"{direction}|name:{norm_name(block.get('name'))}|")
    asked = str(block.get("choice_subject") or "").strip()
    return [(key, code) for key, value in (remembered_party or {}).items()
            if str(value or "").strip() == NEW and (str(key) == asked if asked else str(key).startswith(prefix))]


def _existing_party(rows, tax, branch, name) -> str:
    """账套里已经认得出的这一档（同 CC 桌面版写单时的查找：同税号唯一 / 同税号同分店唯一；没有同税号时完全同名）；没有回空串。"""
    rows = [row for row in rows or () if isinstance(row, Mapping) and str(row.get("code") or "").strip()]
    wanted = digits(tax)
    same_tax = [row for row in rows if wanted and digits(row.get("tax_id")) == wanted]
    if same_tax:
        exact = [row for row in same_tax if branch5(row.get("branch")) == branch5(branch)]
        found = exact if len(exact) == 1 else same_tax if len(same_tax) == 1 and not str(branch or "").strip() else []
        return str(found[0]["code"]).strip() if len(found) == 1 else ""
    core = _norm_space(_strip_prename(name))
    named = [row for row in rows if core and _norm_space(row.get("name")) == core]
    return str(named[0]["code"]).strip() if named else ""


def _created_since(rows, tax, branch, name) -> str:
    """答过「新建」的这一家，账套里是不是已经建出来了：票面有 13 位税号的，建出来的档带着同一个税号，只按税号认——按名称会认回出题时列着、
    人刚否掉的那个同名异税号的档（D-104 审查）；没有税号的照旧按完全同名认。没有回空串。"""
    if len(digits(tax)) == 13 and not any(digits(row.get("tax_id")) == digits(tax) for row in rows or () if isinstance(row, Mapping)):
        return ""
    if not digits(tax):
        core = _norm_space(_strip_prename(name))
        if sum(1 for row in _rows(rows) if core and _norm_space(row.get("name")) == core) > 1:
            return ""  # 几个完全同名的里人选了「新建」：第一个就是人刚否掉的；建出来的由回执改记成它的码（`written_new_party`）
    return _existing_party(rows, tax, branch, name)


def same_entity_possible(rows, tax) -> list:
    """名称相近的候选里，可能和票面是同一家的：票面税号 13 位且校验位对时，去掉税号（13 位）与它不同的档（别家，12-14 真机 P8）；
    档上没有税号的留着（是不是同一家只有人判得了）。票面没有税号或校验位不对（可能读错）时原样。所有给人选对方档的候选都经这里
    （`_decide_party` 的疑似重复题、`refused_party_question`）。纯函数。"""
    from pearnly_core.tax_documents.amounts import valid_tax_id

    wanted = digits(tax)
    if len(wanted) != 13 or not valid_tax_id(wanted):
        return list(rows or ())
    return [row for row in rows or () if len(digits(row.get("tax_id"))) != 13 or digits(row.get("tax_id")) == wanted]


def _misread(tax) -> bool:
    """13 位税号的校验位不对：多半读错了一位。"""
    from pearnly_core.tax_documents.amounts import valid_tax_id

    return len(digits(tax)) == 13 and not valid_tax_id(digits(tax))


def _answerable(rows, value, tax, name) -> bool:
    """记住的对方档 ``value`` 能不能当这张票的答案：可能是同一家的（:func:`same_entity_possible`），或与票面完全同名、让人定过的
    （:func:`same_name_other_tax`）。名称只是相近、税号不同的别家不算。"""
    found = [row for row in rows if row.get("code") == value]
    return bool(same_entity_possible(found, tax) or same_name_other_tax(found, tax, name))


def same_name_other_tax(rows, tax, name) -> list:
    """``rows`` 里与票面完全同名（两边去掉法人前缀后空白归一相同）、税号却是 13 位且与票面（校验位对）不同的档。
    `same_entity_possible` 把它们当别家去掉；完全同名时还要让人定（票面税号可能读错一位），疑似重复题与拒写后补题都把它们加回候选。"""
    core = _norm_space(_strip_prename(name))
    if not core:
        return []
    kept = {id(row) for row in same_entity_possible(rows, tax)}
    return [row for row in rows or () if id(row) not in kept
            and (_norm_space(row.get("name")) == core or _norm_space(_strip_prename(row.get("name"))) == core)]


def suspected_duplicates(rows, tax, name) -> list:
    """CC 桌面版会按「疑似重复」拒写的情况下，账套里那几个名称相近的档（没有就回空，不问）。判法同桌面版写单时：
    ① 有同税号的档：桌面版按税号认（同税号几个档、分店对不上另有对方档那一题），不查疑似重复；
    ② 没有同税号的档、有完全同名的档（两边去法人前缀后空白归一相同，税号与票面不同的别家不算）：桌面版直接用它；
    ③ 否则名称归一（去法人前缀、只留字母数字）相同、或相似度 ≥ :data:`DUP_RATIO` 的别的档（税号不同或缺）就是疑似重复。
    核心名太短（< 3 个字）桌面版不比。"""
    rows = _rows(rows)
    if not reuse.active():
        return _suspected(rows, tax, name)
    # 同一批里同一家的票只比一次名称
    return list(reuse.derived(rows, ("suspected", digits(tax), str(name or "")), lambda: _suspected(rows, tax, name)))


def _by_name(rows) -> Dict[str, List[Dict[str, Any]]]:
    """对方档按名称分开（原样与去掉称谓后各算一个写法，空白归一）。"""
    def build():
        found: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            for text in {_norm_space(row.get("name")), _norm_space(_strip_prename(row.get("name")))}:
                found.setdefault(text, []).append(row)
        return found
    return reuse.derived(rows, "name", build)


def _suspected(rows, tax, name) -> list:
    import difflib

    wanted_tax = digits(tax)
    if wanted_tax and _by_tax(rows).get(wanted_tax):
        return []
    core = _norm_space(_strip_prename(name))
    # 完全同名（两边去掉称谓再比）的档桌面版直接用它——税号与票面不同（别家）的不算（同桌面版 ``_find_code`` ③，12-15）
    if core and same_entity_possible(_by_name(rows).get(core), tax):
        return []
    target = _norm_match(name)
    if len(target) < 3:
        return []
    found = []
    names = reuse.derived(rows, "norm", lambda: [_norm_match(row.get("name")) for row in rows])
    for row, cand in zip(rows, names):
        # 相似度最高也只有 2×短的 ÷ 两个之和：长度差太多的不用逐字比（同 ``SequenceMatcher.real_quick_ratio``）
        if not cand or 2.0 * min(len(target), len(cand)) / (len(target) + len(cand)) < DUP_RATIO:
            continue
        if (cand == target or difflib.SequenceMatcher(None, target, cand).ratio() >= DUP_RATIO):
            found.append(row)
    return found


def purchase_basis_inputs(fields, posting_kind, config, applied, explicit, items_status="") -> tuple:
    """服务品进项税口径的三个判据 ``(有税, 现购, 有服务品)``，对齐 CC 桌面版写进货单时的判法（`companion/dbf_writer.py` 调
    ``service_vat.for_purchase``：有税 = 载荷税额 > 0；现购 = 单别 HP；有服务品 = 明细没写进去（对账状态不是 ok 或没有明细）或有不是库存品的行），
    tests/test_companion_contract.py 逐例核。服务端在映射前判，按映射器的同一套来源推：
    - 有税：票面税额（缺了按「合计 − 税前额」，同映射器的金额取法）> 0 或有免税行，且映射器不走费用车道（`field_rules.lane_verdict`）；
    - 现购：人定的 / 选过的现购、付款判定漏斗判已付；漏斗判不出时账套默认单别是 HP（映射器的兜底）；
    - 有服务品：没有明细、明细对账状态不是 ok（桌面版不写明细，A7 选了「只记金额」的同样不写）、有没定成库存的行（行上声明的与存货
      对照已定的 ``applied["kinds"]``，同映射器 `with_line_kinds`）。
    判不准时宁可多问（问一次就记住），不让桌面版拒写。"""
    items = [item for item in without_blank_lines(fields.get("items")) or [] if isinstance(item, Mapping)]
    vat = _money(fields.get("vat"))
    if vat is None:
        total, base = _money(fields.get("total_amount") or fields.get("total")), _money(fields.get("subtotal"))
        vat = total - base if total is not None and base is not None else None
    has_vat = ((vat or Decimal(0)) > 0 or any(item.get("vat_exempt") for item in items)) and not _expense_lane(fields, applied)
    verdict = payment_verdict(fields)[0]
    chosen_pay = explicit if explicit in PAYMENT_VALUES else str(applied.get("payment") or "")
    # 账套设的默认单别是 HP（映射器判不出现 / 赊时按它定单别）；没设不算现购。这里只判，不往载荷里填默认值
    default_hp = str((config or {}).get("default_doctype") or "").strip().upper() == "HP"
    paid = chosen_pay == "cash" or (not chosen_pay and (verdict is True or (verdict is None and default_hp)))
    # 票面没有税前额时同映射器按「合计 − 税额」算（`_detail_status` 只认票面的税前额）；还判不了当作不写明细，宁可多问
    status = DETAIL_AMOUNT_ONLY if applied.get(DETAIL) == DETAIL_AMOUNT_ONLY \
        else (str(items_status or "") or _detail_status(_with_base(fields)))
    service = not items or status != "ok" or len(_stock_lines(fields, posting_kind, applied.get("kinds"))) < len(items)
    return has_vat, paid, service


# 进项车道只看票种、税额、买方（`field_rules.judge_direction`），与日期无关；票面规整要一个「今天」只为日期，给固定的一天
_LANE_TODAY = date(2099, 12, 31)


def _expense_lane(fields, applied) -> bool:
    """进项映射器走不走费用车道：与映射器同一个函数 `field_rules.lane_verdict`（这家选过的小票抵不抵 → 人工钉的货 / 费 → 先规整
    票面、再按票种决策表能不能抵进项）。"""
    from pearnly_core.express_rules.push.field_rules import lane_verdict

    return lane_verdict(dict(fields), today=_LANE_TODAY, vat_choice=applied.get("vat"))[0]


def _with_base(fields):
    """票面没写税前额时补上「合计 − 税额」（同映射器的金额取法），给明细对账状态用；有的原样回。"""
    if _money(fields.get("subtotal")) is not None:
        return fields
    total, vat = _money(fields.get("total_amount") or fields.get("total")), _money(fields.get("vat")) or Decimal(0)
    return {**fields, "subtotal": str(total - vat)} if total is not None else fields


def _service_vat(fields, posting_kind, config, applied, needed, chosen, used, explicit, book, name, tax, branch,
                 items_status=""):
    """赊购单服务品的进项税口径（`push/service_vat.py`）：记过的照用（写进载荷 ``srv_vattyp``）；没记过、这本账套历史定不了的问一次。
    主档没带口径串（旧版 CC 桌面版）的不问，交 CC 写时按账套历史定。现购单、只有库存品、没有税的不问。"""
    has_vat, paid, service = purchase_basis_inputs(fields, posting_kind, config, applied, explicit, items_status)
    if not has_vat or paid or not service:
        return
    own = answer_subject(fields, "purchase")
    subject = own if is_document_subject(own) else service_vat_subject("purchase", tax, name, book)
    value = chosen(service_vat.KIND, subject)
    if service_vat.chosen_value(value):
        applied[service_vat.KIND] = value
        used(service_vat.KIND, subject)
        return
    rows = _rows(config.get("reported_suppliers"))
    if not rows or not any("srv" in row for row in rows):
        return
    supplier = _supplier_verdict(rows, fields, applied, tax, branch)
    if supplier is None:
        return
    book_verdict = service_vat.book_verdict(row.get("srv") for row in rows)
    if service_vat.basis(has_vat=True, cash=False, service=True, supplier=supplier, book=book_verdict) is None:
        # ``history``：这本账套供应商档的口径串并集（写账前置判定按它预选，`write_precheck.preselect.propose`）
        needed.append({"kind": service_vat.KIND, "subject": subject, "label": name, "history": book_verdict,
                       "options": [{"code": code} for code in service_vat.OPTIONS], "current": ""})


def _expense_lane_now(fields, applied) -> bool:
    """这张进项走不走费用车道（映射器同一个判据 `field_rules.lane_verdict`，按这家选过的「抵不抵进项」覆盖）。"""
    from pearnly_core.express_rules.push.field_rules import lane_verdict

    try:
        return lane_verdict(dict(fields), today=_LANE_TODAY, vat_choice=applied.get("vat"))[0]
    except Exception:  # noqa: BLE001 — 判不出：当费用车道，不用按行记的（照旧按对方问）
        return True


def catalog_accounts(catalog, *, sales=False) -> Dict[str, str]:
    """账套物料目录里非库存品按规范品名 → 它挂的科目（CC 桌面版 1.12.28 起上报 ``account`` / ``income``）：同名几件、科目不一的不算。
    原生一行一件物料、科目跟着物料走（12-14 真账统计），同名物料就是人手录时会选的那件。旧版目录不带科目时为空。"""
    return reuse.derived(catalog, ("accounts", bool(sales)), lambda: _catalog_accounts(catalog, sales))


def _catalog_accounts(catalog, sales) -> Dict[str, str]:
    key = "income" if sales else "account"
    found: Dict[str, set] = {}
    for row in catalog or ():
        if not isinstance(row, Mapping) or str(row.get("kind") or "") in ("", "stock"):  # 没标类别的按库存品（同目录口径）
            continue
        norm = _line_key(row.get("name"))
        if norm:
            found.setdefault(norm, set()).add(str(row.get(key) or "").strip())
    return {norm: next(iter(values)) for norm, values in found.items() if len(values) == 1 and next(iter(values))}


def _line_accounts(rows, effective, has_stock, direction, tax, name, remembered, accounts, used, by_catalog=None):
    """费用行按「对方 × 品名」记过的科目（12-10 用户定）→ ``({规范品名: 科目}, 是否每一条费用行都记过, [(没记过的行的归类键, 品名)])``。费用行 = 定为费用 / 服务的行，
    没有库存行时连没声明的也算；行上自带存货码 / 科目的（ERP 前台的单）照它，不看记忆。记的科目已不在这份账套科目表里的当没记过。"""
    codes = _codes(accounts) if accounts else None
    memory = remembered.get("account") or {}
    found: Dict[str, str] = {}
    wanted = set()
    missing: List[Tuple[str, str]] = []
    for line, kind in zip(rows, effective):
        if kind == "stock" or (not kind and has_stock):
            continue
        if str(line.get("code") or "").strip() or str(line.get("account") or "").strip():
            continue
        label = str(line.get("name") or "").strip()[:50]
        norm = item_norm(label)
        if not norm or norm in wanted:
            continue
        wanted.add(norm)
        key = item_subject(direction, tax, name, label)
        value = str(memory.get(key) or "").strip()
        if value and (codes is None or value in codes):
            found[norm] = value
            used("account", key)
            continue
        value = str((by_catalog or {}).get(_line_key(label)) or "").strip()
        if value and (codes is None or value in codes):
            found[norm] = value  # 没记过这一行、Express 有同名非库存品：照那件物料挂的科目（同人手录选到它），不问
        else:
            missing.append((key, label))
    covered = bool(wanted) and wanted <= set(found)
    return found, covered, missing


def line_account_overrides(items, line_accounts, document_account) -> None:
    """映射器出的明细行（就地改）：费用行（``non_stock_item``，没自带科目 / 存货码）按「对方 × 品名」记过的科目（``resolve`` 的
    ``line_accounts``）与单据科目不同时写到行上（``account``），映射器随后把它当直接科目行、总账按行拆（`common.split_by_account`）。"""
    from pearnly_core.express_rules.push import common

    if not line_accounts:
        return
    for item in items or []:
        if not isinstance(item, dict) or str(item.get("item_mode") or "") != common.ITEM_MODE_NONSTOCK:
            continue
        if str(item.get("account") or "").strip() or str(item.get("code") or "").strip():
            continue
        value = str(line_accounts.get(_line_key(item.get("name"))) or "").strip()
        if value and value != str(document_account or "").strip():
            item["account"] = value[:20]


def catalog_line_accounts(items, catalog, document_account, *, sales=False) -> set:
    """没定科目的非库存行跟同名物料挂的科目（12-10 用户定「已定科目为准」的后半：同名物料只在没定科目时才用，科目跟着那件物料走）。

    ``catalog``：账套上报的物料目录（``reported_products``，CC 桌面版 1.12.28 起非库存品带 ``account`` 成本 / 费用科目、``income`` 收入科目；
    旧版不带就什么都不改，照今天的口径记单据科目）。同名（规范品名）的非库存品挂的科目只有一个时，把它写到行上（就地改 ``account``），
    行仍是非库存行（CC 桌面版直写、代录都按品名落到那件物料，总账按行拆到它的科目——与 Express 里人手录这件物料一致）；同名几件、
    科目不一的不动。只看没自带科目 / 存货码的 ``non_stock_item`` 行；回改过的行的 ``id`` 集合（映射器据此不把它们改成直接科目行）。"""
    from pearnly_core.express_rules.push import common

    found = catalog_accounts(catalog, sales=sales)
    changed = set()
    for item in items or []:
        if not isinstance(item, dict) or str(item.get("item_mode") or "") != common.ITEM_MODE_NONSTOCK:
            continue
        if str(item.get("account") or "").strip() or str(item.get("code") or "").strip():
            continue
        value = found.get(_line_key(item.get("name"))) or ""
        if value and value != str(document_account or "").strip():
            item["account"] = value[:20]
            changed.add(id(item))
    return changed


# 写成后按行记下费用科目（`written_line_accounts`）：只记人定的 / 记过的（不记任务默认、公司规则、Express 历史、科目映射、连接默认——
# 它们各有自己的来源，记进账套记忆会盖过来源本身）
LINE_ACCOUNT_SOURCES = ("remembered", "chosen", "choice")
DIRECT_ACCOUNT_MODE = "direct_account"


def written_line_accounts(payload) -> list:
    """CC 桌面版写成了一张进项（直写、代录同一个回执口径）：载荷里每一条直接科目行实际记的费用科目 → ``[(归类键, 科目)]``，调用方按
    「对方 × 品名」记进费用科目记忆（12-10 用户定；两产品收写成回执时同调这里）。归类键同存货对照（`item_subject`）。行上自带存货码的
    （ERP 前台的单）、科目不是人定 / 记过的（``account_source`` 不在 :data:`LINE_ACCOUNT_SOURCES`）不记；不是进项回空。"""
    payload = payload if isinstance(payload, Mapping) else {}
    if payload.get("direction") not in (None, "", "purchase") or str(payload.get("doctype") or "").upper() not in ("RR", "HP"):
        return []
    if str(payload.get("account_source") or "") not in LINE_ACCOUNT_SOURCES or payload.get("doc_lane") == "expense":
        return []  # 费用车道（进项税不可抵）只有一行通用明细，不是票面的品名
    block = payload.get("supplier") if isinstance(payload.get("supplier"), Mapping) else {}
    tax, name = block.get("tax_id") or "", block.get("name") or ""
    if len(digits(tax)) != 13 and not norm_name(name):
        return []
    default = str(payload.get("items_account") or "").strip()
    out: Dict[str, str] = {}
    for item in payload.get("items") or []:
        if not isinstance(item, Mapping) or str(item.get("item_mode") or "") != DIRECT_ACCOUNT_MODE:
            continue
        if str(item.get("code") or "").strip():
            continue
        label = str(item.get("name") or "").strip()[:50]
        account = str(item.get("account") or "").strip() or default
        if item_norm(label) and account:
            out[item_subject("purchase", tax, name, label)] = account[:20]
    return list(out.items())


def _line_key(name) -> str:
    """载荷行 → `_locations` 记仓用的键（同那里的取法：去空白、前 50 字、规整；长品名两边才对得上，代码审查 12-05）。"""
    return item_norm(str(name or "").strip()[:50])


class LocationUndecided(ValueError):
    """多仓账套里有库存行没定仓（`apply_to_payload` 交单前兜底）：调用方当「要人选」停下，不写。"""


def rejected_parties(rows, tax, name) -> List[str]:
    """人选「新建」对方时，账套里已有的同一身份候选的编码（随对方块下发为 ``rejected_codes``，12-05）：人选新建就是说「不是这几家」，
    CC 桌面版确认新建前找「已建的这一条」时一律不认（``master_create._find_confirmed_new``）。

    同一身份 = CC 桌面版会认的范围：票面 13 位税号 → 同税号的档（各分店都算，电脑再按分店筛）；没有税号 → 规范名相同的档（比电脑的
    精确同名宽，只多不少）。只算定时读回的行：回执并进来的（带 :data:`WRITTEN_ROW`）是人选新建之后才建出来的，正是同一对方第二张要认的
    那一条，不算否掉的。目录没读过（不是列表）回空，电脑按它自己的最低限度规则找。最多 :data:`MAX_REJECTED` 条。"""
    rows = [row for row in _rows(rows) if not row.get(WRITTEN_ROW)]
    tax, wanted = digits(tax), norm_name(name)
    if len(tax) == 13:
        found = [row for row in rows if digits(row.get("tax_id")) == tax]
    elif wanted:
        found = [row for row, norm in zip(rows, _norms(rows)) if norm == wanted]
    else:
        found = []
    return list(dict.fromkeys(str(row["code"]).strip() for row in found))[:MAX_REJECTED]


# 存货题能选哪些物料，两产品各入口（弹窗、引导卡、LINE、代录预检）只认这一处；值就是搜索类型（`write_precheck.api.SEARCH_KINDS`）
ITEMS_STOCK, ITEMS_ALL, ITEMS_SERVICE = "products", "products_all", "products_service"
SERVICE_ONLY = "service_only"  # 题上的标记：行上写明只记账（服务）的行，不列库存品（12-23，选了也用不上的不给选）


def item_range(question: Mapping[str, Any]) -> str:
    """一道存货题能选的物料范围：库存行 → 库存品；行上写明只记账的销售行 → 非库存品；没写明的行 → 都能选。"""
    if question.get(SERVICE_ONLY):
        return ITEMS_SERVICE
    return ITEMS_ALL if question.get("non_stock") or question.get("expense") else ITEMS_STOCK


def items_in(catalog, wanted: str) -> List[Dict[str, Any]]:
    """物料目录（``reported_products``）里属于这个范围（:func:`item_range`）的，照原顺序。"""
    rows = [row for row in catalog or [] if isinstance(row, dict)]
    if wanted == ITEMS_ALL:
        return rows
    return _split_stock(rows)[0 if wanted == ITEMS_STOCK else 1]


def _sales_service_lines(rows_all, own_kinds, batch, catalog, items, kinds, needed, chosen, used, subject_of,
                         direct=False) -> Dict[str, Dict[str, str]]:
    """销售的服务行（不动库存的行）落哪件物料（12-18 用户定「非库存行对不上改出题」）：账套里只有一件同名的 → 照名（``name``）；
    这一行记过的 / 任务默认的已有物料 → 照码（``code``）、「新建」→ ``new``；「同名那件」也带上那件的码（两边归一不同，见下）；对不上（没有同名、或同名几件）→ 出存货题，不预选、不给
    「记费用」，CC 桌面版不再按票面品名直接新建服务品。行上写明了服务（只记账）的照行上的：只列非库存品，记着的库存品不算数、重问
    （12-23：原来列着库存品、选了却不带码，电脑另建一件）；没写明的、整批声明的，选了库存品照库存行写。行上自带码或收入科目（ERP 前台）、库存行不管。采购的费用行先问科目、落
    「编码 = 科目码」那件物料，不按品名新建，不在这里。返回 ``{规范品名: {"choice", "code"}}``，`apply_to_payload` 写到服务行上。"""
    stock, others = _split_stock(catalog)
    other_codes, codes = _codes(others), _codes(stock)
    counts = _counts(catalog)
    other_names = reuse.derived(others, "norm_set", lambda: set(_item_norms(others)))
    other_code_by_name = reuse.derived(others, "code_by_name", lambda: {
        norm: str(row.get("code") or "").strip() for row, norm in zip(others, _item_norms(others))})
    asked = {question.get("subject") for question in needed if question.get("kind") == "item"}
    services: Dict[str, Dict[str, str]] = {}
    undeclared = {subject_of(str(line.get("name") or "").strip()[:50]) for line, own in zip(rows_all, own_kinds) if not own}
    # 写明只记账的排在后面看：同名的没写明的行先定（定成服务行就是同一件，不另问）
    for line, own in sorted(zip(rows_all, own_kinds), key=lambda pair: pair[1] == "service"):
        if str(line.get("code") or "").strip() or str(line.get("account") or "").strip():
            continue
        label = str(line.get("name") or "").strip()[:50]
        norm, key = item_norm(label), subject_of(label)
        if own == "service":
            shared, key = key, service_item_subject(key)
            if not norm or norm in services or key in asked or (shared in asked and shared in undeclared):
                continue
            # 自己的键没记过时，按这家对方 × 品名记过的（12-23 以前记的、公司规则）能用的照用；库存品用不上，重问
            key, value = next(((subject, picked) for subject in (key, shared) for picked in (chosen("item", subject),)
                               if picked == NEW or picked in other_codes), (key, ""))
            if value:
                services[norm] = {"choice": "new", "code": ""} if value == NEW else {"choice": "code", "code": value}
                used("item", key)
                continue
        elif not norm or own == "stock" or kinds.get(norm) == "stock" or norm in items or key in asked \
                or (batch == "stock" and kinds.get(norm) != "service") or (direct and norm not in kinds):
            continue
        value = "" if own == "service" else chosen("item", key)
        if value == NEW:
            services[norm] = {"choice": "new", "code": ""}
            used("item", key)
        elif value in other_codes:
            services[norm] = {"choice": "code", "code": value}
            kinds[norm] = "service"
            used("item", key)
        elif value in codes:
            items[norm], kinds[norm] = value, "stock"  # 人把这一行对到了一件库存品：照库存行写
            used("item", key)
        elif counts.get(norm) == 1 and norm in other_names:
            # 带上那件的码：这里按 `item_norm`（去标点、去法人词）判同名，CC 桌面版按名找只去空白，票面「.รายได้ค่าเช่า…」这里
            # 同名、电脑上找不到（甲骨文 158 本回放 12-19，3 本账各 1 行）。仍是「同名那件」（不是人选的码）：桌面版先按码取，
            # 开了「按商品记增值税」、税码不同的照旧建对应税码的
            services[norm] = {"choice": "name", "code": other_code_by_name.get(norm, "")}
        elif counts.get(norm) == 1:
            continue  # 同名的是一件库存品：照旧（存货对照 / 记账画像定）
        else:
            # 这一题答「新建」建的是非库存服务品（``item_choice = new``）：「新建」下面不出「允许负库存」（12-19 真机 B6）
            needed.append({"kind": "item", "subject": key, "label": label, "current": "", "non_stock": True, "expense": False,
                           new_item_negallow.QUESTION_FLAG: True, **({SERVICE_ONLY: True} if own == "service" else {})})
            asked.add(key)
    return services


def _branch_of_record(block: Dict[str, Any], code: str, parties: Any) -> None:
    """挂现成的对方档：载荷里的分店跟那个档走，不用票面的（12-23 夜班真机：选了分店档，Express 写成了却报「核对不一致」）。CC 桌面版
    写进税表的分店取自这个档，写完拿载荷里的分店核（`companion` 的 ``write_verify``）；给了编码时分店不参与找档，只用来核。
    没报分店的档给空（那边不比，对方编码照核）。票面写的另存 ``face_branch``（与档不同时才有；CC 桌面版不读这一键）。"""
    row = next((row for row in _rows(parties) if str(row.get("code") or "").strip() == code), {})
    known = str(row.get("branch") or "").strip()
    branch, printed = branch5(known) if known else "", str(block.get("branch") or "")
    if printed != branch:
        block.update(branch=branch, face_branch=printed)


def apply_to_payload(payload: Dict[str, Any], applied: Mapping[str, Any], parties: Any = None) -> Dict[str, Any]:
    """把选定的对方档 / 存货编码 / 部门码写进载荷（映射器出载荷之后、盖版本号之前）。

    带了存货编码或部门码 → 载荷版本 2：旧版小助手会静默忽略这两个键（按名新建存货、部门留空），
    所以用版本号让它诚实拒收（见 `preflight` 版本协商）。
    ``parties``：这份账套已上报的对方档目录（进项 ``reported_suppliers`` / 销项 ``reported_customers``）；选了「新建」时据此带上
    人否掉的候选 ``rejected_codes``（:func:`rejected_parties`；没有候选不带这一键，旧版 CC 桌面版不认这一键、照旧）。"""
    party = str(applied.get("party") or "")
    side = "customer" if payload.get("direction") == "sales" else "supplier"
    block = payload.get(side) if isinstance(payload.get(side), dict) else None
    if block is not None and party:
        if party == NEW:
            block.update(code="", confirmed_new=True, **{f"{side}_new": True})
            if str(applied.get("party_subject") or "").strip():
                # 这道「新建」是按哪个键答的（同税号几个档时是票面记号键）：写成后按它改记成新码（`written_new_party`）；CC 桌面版不读这一键
                block["choice_subject"] = str(applied["party_subject"]).strip()[:1000]
            rejected = rejected_parties(parties, block.get("tax_id"), block.get("name"))
            if rejected:
                block["rejected_codes"] = rejected
        else:
            block.update(code=party, **{f"{side}_new": False})
            if side == "customer" and applied.get(AUTO_WALK_IN):
                block[AUTO_WALK_IN] = True
            if applied.get("customer_picked"):
                # 票面没有客户、人从客户表里选的：名称、税号也跟那个档走（写账规则先按散客填的）
                row = next((row for row in _rows(parties) if str(row.get("code") or "").strip() == party), {})
                named = str(row.get("name") or "")
                if not named:
                    named = party
                for line in payload.get("lines") or []:
                    if line.get("desc") == block.get("name"):
                        line["desc"] = named
                block.update(name=named, tax_id=digits(row.get("tax_id")))
            _branch_of_record(block, party, parties)
    from pearnly_core.express_rules.push import common

    if applied.get("detail") == DETAIL_AMOUNT_ONLY and payload.get("items_status") in (common.ITEMS_MISMATCH, common.ITEMS_INCOMPLETE):
        # A7「明细对不上」人选了「只记金额」（引导卡上点的，`resolve` 读进 ``applied["detail"]``）：按 Express 现有的表头写法录
        # ——不带明细行、不入库，只记表头金额与分录（同 OCR 没读到明细，`common.ITEMS_EMPTY`）；对不上的原状态留在载荷里追溯
        payload["items_status_read"] = payload["items_status"]
        payload["items_status"] = common.ITEMS_EMPTY
        payload["items"] = []
        payload["detail_choice"] = DETAIL_AMOUNT_ONLY
    items = applied.get("items") or {}
    version = 1
    if items:
        for item in payload.get("items") or []:
            code = items.get(item_norm(item.get("name")))
            if item.get("code"):
                continue  # 行上自带的存货码（`common.extract_line_items` 照来源带上）不被同名的选择盖掉
            if code and code != NEW and str(item.get("item_mode") or "") in common.STOCK_ITEM_MODES:
                item["code"] = code
                version = 2
    negallow = applied.get(new_item_negallow.KIND) or {}
    if negallow:
        # 随单新建的库存物料的「允许负库存」（12-17）：只给没有存货码的库存行（有码 = 已有物料，CC 一个字节不改）；
        # 行键 ``negallow`` 由 `common.finalize_payload` 盖 21，旧版 CC 桌面版诚实拒收
        for item in payload.get("items") or []:
            value = negallow.get(item_norm(item.get("name")))
            if value and not str(item.get("code") or "").strip() \
                    and str(item.get("item_mode") or "") in common.STOCK_ITEM_MODES:
                item["negallow"] = value
    units = applied.get("units") or {}
    if units:
        # 随单新建的库存物料人选的单位（12-22）：只给没有存货码的库存行；行键 ``unit_code`` 由 `common.finalize_payload` 盖 21
        for item in payload.get("items") or []:
            value = units.get(item_norm(item.get("name")))
            if value and not str(item.get("code") or "").strip() and str(item.get("item_mode") or "") in common.STOCK_ITEM_MODES:
                item["unit_code"] = value
    line_basis.apply(payload.get("items"), applied, item_norm, common.STOCK_ITEM_MODES)
    fresh = applied.get("new_units") or {}
    for item in payload.get("items") or [] if fresh else ():
        if item_norm(item.get("name")) in fresh and not str(item.get("code") or "").strip() and str(item.get("item_mode") or "") in common.STOCK_ITEM_MODES:
            item[common.UNIT_NEW] = True
    services = applied.get("services") or {}
    for item in payload.get("items") or [] if services else ():
        # 销售服务行人怎么定的物料（载荷 25，`_sales_service_lines`）：只写到不动库存、没有行科目、没有自带码的服务行上
        picked = services.get(item_norm(item.get("name")))
        # 人选了哪件就写哪件：这时仍是非库存行、又有科目的，科目是照同名物料补的（`catalog_line_accounts`），不挡（12-23）
        if picked and str(item.get("item_mode") or "") == common.ITEM_MODE_NONSTOCK and not item.get("code") \
                and (not item.get("account") or picked["choice"] == "code"):
            item["item_choice"] = picked["choice"]
            if picked.get("code"):
                item["code"] = picked["code"]
    if applied.get("department"):
        payload["depcod"] = str(applied["department"])[:4]
        version = 2
    elif applied.get("department_none"):
        # 这一批选了「不记部门」：旧版 CC 桌面版不认这一键、会取单据簿默认部门，盖版本号让它诚实拒收
        from pearnly_core.express_rules.push import common as push_common

        payload["depcod_none"] = True
        version = max(version, push_common.DEPARTMENT_NONE_PAYLOAD_VERSION)
    if applied.get("multi_warehouse"):
        # 交单前兜底（12-05 真机 HP691205-015：多仓无仓的库存行被按主仓写了）：多仓账套里每一条库存行都得有定下的仓（行上自带的
        # ``loccod``，或 `_locations` 定下的），否则不出载荷——宁可停下要人选，也不按主仓写
        settled = applied.get("location_settled") or {}
        for item in payload.get("items") or []:
            if str(item.get("item_mode") or "") in common.STOCK_ITEM_MODES and not item.get("loccod") \
                    and _line_key(item.get("name")) not in settled:
                raise LocationUndecided(str(item.get("name") or ""))
    locations = applied.get("locations") or {}
    if locations:
        # 多仓账套选定的仓（只放了非主仓）：写在库存行上，`finalize_payload` 见行上 ``loccod`` 盖载荷 4（CC 校验在仓库代码表里）
        for item in payload.get("items") or []:
            code = locations.get(_line_key(item.get("name")))
            if code and not item.get("loccod") and str(item.get("item_mode") or "") in common.STOCK_ITEM_MODES:
                item["loccod"] = str(code)[:4]
    value = service_vat.chosen_value(applied.get(service_vat.KIND))
    if value and payload.get("direction") in (None, "", "purchase"):
        # 人选的服务品进项税口径（这本账套的历史定不了时用）：旧版 CC 桌面版不认这个键、恒写 1，盖版本号让它诚实拒收
        payload[service_vat.PAYLOAD_KEY] = value
        version = max(version, service_vat.PAYLOAD_VERSION)
    elif value and payload.get("direction") == "sales":
        # 销项服务品税口径（引导卡答的 / 记过的，主会话 11-12）：同名键；``2`` 由 `common.finalize_payload` 盖 21（旧版写死 1）
        payload[service_vat.PAYLOAD_KEY] = value
    pay_method.apply(payload, applied.get(pay_method.KIND))
    if version > int(payload.get("payload_version") or 1):
        payload["payload_version"] = version
    return payload


def borrow_receipts(remembered: Dict[str, Dict[str, str]], receipts: Iterable, borrowed: Mapping[str, str],
                    accounts: Any) -> None:
    """POS 收款科目按公司问一次：这份账套还没记过的付款方式，借同一家公司别的账套记过的值（``borrowed``
    `{subject: 科目}`），科目须在本账套科目表里（``accounts``，小助手报上来的；没报上来不借）。就地改 ``remembered``，
    只用于这一次判断，不写进本账套记忆。"""
    codes = _codes(_rows(accounts))
    mine = remembered.setdefault("receipt", {})
    for subject, _label in receipts or ():
        value = str((borrowed or {}).get(subject) or "").strip()
        if subject not in mine and value and value in codes:
            mine[subject] = value


__all__ = ["conditional", "DEPARTMENT_NONE", "WALK_IN_CODE", "cash_customer_missing", "customer_missing", "customer_options", "named_walk_in", "picked_walk_in", "walk_in_choices", "usual_walk_in", "walk_in_sale", "walk_in_settled", "walk_in_subject", "walk_in_records", "WALK_IN", "CASH_CUSTOMER_NAMES", "POS_DAY", "expensed_vat", "vat_subject", "ticket_fields", "MARK_BRANCH", "MARK_DOC", "MARK_GROUP", "MARK_REF", "branch_mark", "current_subject", "customer_ref", "is_document_subject", "mark_subject", "party_document_subject", "party_group_subject", "party_marks", "party_review_item", "kept_tax", "same_entity_possible", "several_party_question",
           "EXPENSE", "ITEMS_ALL", "ITEMS_SERVICE", "ITEMS_STOCK", "KINDS", "SERVICE_ONLY", "item_norm", "item_range", "items_in", "LOCATION", "LOCATION_DEFAULT", "LocationUndecided", "MAX_REJECTED", "NEW", "WRITTEN_ROW", "rejected_parties", "main_warehouse", "warehouses_in_use", "PAYMENT_VALUES", "REFUND", "UNIT", "VAT_VALUES", "apply_to_payload", "borrow_receipts", "catalog_accounts", "catalog_line_accounts", "line_account_overrides", "item_subject", "norm_name",
           "line_kinds", "answer_subject", "party_subject", "party_unread", "resolve", "service_vat_subject", "task_fixed", "supplier_subject", "with_line_kinds",
           "written_line_accounts"]
