# -*- coding: utf-8 -*-
"""一张要代录的单：由直写同一份载荷换来（上游准备、记住的选择都不变，只换执行方式）。

到这一步「账怎么记」已定，代录只管照着录。和直写的口径差别：
- 代录按明细录，要品码（``items[].code``）；没有品码的行在预检里报「商品主档没有」，不猜；
- 价格类型与直写同一条（:func:`vat_included`）：现购 HP / 现销 HS 有税的按含税价录（Express 原生 FLGVAT 1，直写
  `dbf_fields.amount_fields` / `inclusive_items`），每行单价 = 这一行的含税额（与直写同一个 `dbf_fields.line_grosses` 摊法）÷ 数量；
  赊购 RR / 赊销 IV 按不含税录（FLGVAT 2）。载荷的 ``operator.vat_included`` 为真时也按含税价录。12-14 H：现购油票 20 L × 33.55
  含税 671.00，原来按不含税单价 31.36 录，20 × 31.36 = 627.20 ≠ 票面税前 627.10，Express 存档前核对拦下。
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Dict, List, Optional

from .. import price_digits

CENT = Decimal("0.01")

# 单种 → 表头表、对方栏、对方单号栏（与 dbf_fields 同一口径：NETVAL 税前、VATAMT 税、NETAMT 含税）
DOC_TYPES = {
    "RR": {"side": "purchase", "head": "APTRN", "party": "SUPCOD", "ref": "REFNUM"},
    "HP": {"side": "purchase", "head": "APTRN", "party": "SUPCOD", "ref": "REFNUM"},
    "IV": {"side": "sales", "head": "ARTRN", "party": "CUSCOD", "ref": "YOUREF"},
    "HS": {"side": "sales", "head": "ARTRN", "party": "CUSCOD", "ref": "YOUREF"},
}


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(CENT, ROUND_HALF_UP)


def _dec(value) -> Optional[Decimal]:
    try:
        return Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None


def _plain(value: Decimal) -> str:
    text = f"{value:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


@dataclass
class Line:
    item_code: str
    qty: str
    unit_price: str
    loc: str = ""  # 空 = 用 Express 带出的默认仓
    unit: str = ""
    unit_code: str = ""  # 单位框里要填的单位码与换算系数（``masters._with_units`` 按直写同一套定好）；空 = 用 Express 带出的
    factor: str = ""
    name: str = ""  # 非库存行的票面品名：账套允许录单时改品名才填（同直写写进明细的品名）
    exact: str = ""  # 载荷 ``price_exact``：票面单价两位放不下时的原值；只在知道账套留几位时用（``fit_lines``），读不到就照两位的录
    want: str = ""  # 这一行该记的金额（载荷的行金额；按含税价录时是摊好的含税额）；空 = 载荷没给，按数量 × 单价
    disc: str = ""  # 「ส่วนลด」格要填的金额（``fit_lines`` 定；空 = 不填）
    exempt: bool = False  # 免税行（载荷 vat_exempt）：Express 原生记 VATCOD '0'、单头与进项税记录记零税额 AMTRAT0

    @property
    def amount(self) -> Decimal:
        return money(Decimal(self.qty) * Decimal(self.unit_price)) - Decimal(self.disc or 0)


@dataclass
class Draft:
    doc_id: str
    doc_type: str
    date: str  # 公历 ISO
    party_code: str
    lines: List[Line]
    ref_no: str = ""
    vat_rate: str = "7"
    vat_included: bool = False
    expected: Dict[str, str] = field(default_factory=dict)  # 载荷的 net / vat / total；空则按行算
    # 菜单落到多个命令的子菜单时选哪个（``menu.pick``）：站点记住的菜单文字、单据的付款方式（cash / transfer / 空）。
    # 载荷 ``operator.form_choice`` / ``operator.pay_route``，旧服务端不带就是空（定不下来停这一张、原因 menu_choice）
    form_choice: str = ""
    pay_route: str = ""
    # 载荷表头 ``srv_vattyp``（服务品税口径 1 权责 / 2 收付实现，别的值当没带）：存档途中 Express 问销项税 / 进项税口径时按它答（配方
    # ``button_by_srv_vattyp``），不带就按配方默认钮——行为同没有这个键时（11-13）
    srv_vattyp: str = ""
    # 载荷 ``operator.dialog_answers``（1.12.23）：中途配方外的业务选择框，人在对话里答过、站点按公司记住的答案
    # ``{框指纹 digest: 按钮原文}``。录到同一个框（指纹相同、按钮还在）就照点，不再停；没带 / 对不上照旧停下带回对话
    dialog_answers: Dict[str, str] = field(default_factory=dict)
    # 表头「แผนก」（部门，12-18 原生实录 `代录部门格实录-1218`）：载荷 ``depcod`` = 这一批选的部门码，清掉单据簿预填后键入；
    # ``depcod_none``（载荷 24）= 选了「不记部门」，主动清空这一格（Express 新建时会预填单据簿默认，清空后保存为空、不回填）；
    # 都没带 = 不碰这一格，照 Express 单据簿默认（同直写的旧口径）
    department: str = ""
    department_none: bool = False
    pay_prefix: str = ""  # 现购 / 现销不是付现金的：Express 付款页选哪种方式的前缀（载荷 30 ``pay_method``）；空 = 付现金，不碰付款页
    pay_bank: str = ""  # 这种方式挂的户头（``payment.settle`` 开录前按账套取的）；空 = 没挂，存完不该有银行流水
    pay_account: str = ""  # 这种方式的科目（同上），读回按它核凭证
    pay_is_cash: bool = False  # 这种方式的科目就是账套现金科目（同上）
    pay_seq: str = ""  # Express 付款方式名单里敲这两位停到它（同上，开录前现读）
    head_disc: str = ""  # 单头折扣（``fit_lines``：各行凑整多出来的几分合在一起）；空 = 不填
    tax_rate: str = ""  # 要在单头改成的税率：供应商档上是 0、票面有税时（``precheck.before_open``）；空 = 用 Express 带出的
    docnum: str = ""  # 销售：要打进单号格的票面号（与直写同一个判定，``precheck.before_open``）；空 = 由 Express 往下编
    void_empty: str = ""  # 载荷 ``operator.void_empty``：人在对话里点了【作废】的那张空单号（回执 meta.partial 带 empty 的才给按钮）
    due: str = ""  # 到期日，公历 ISO（载荷 ``due_date_be``，与直写同一份）；空 = 载荷没带，用 Express 按对方档带出的账期

    def __post_init__(self):
        self.doc_type = self.doc_type.upper()
        self.lines = [line if isinstance(line, Line) else Line(**line) for line in self.lines]
        dt.date.fromisoformat(self.date)

    @property
    def spec(self) -> Dict[str, str]:
        return DOC_TYPES.get(self.doc_type, {})

    @property
    def side(self) -> str:
        return self.spec.get("side", "")

    @property
    def day(self) -> dt.date:
        return dt.date.fromisoformat(self.date)

    @property
    def credit_days(self) -> str:
        """「เครดิต」格要填的天数 = 到期日 − 单据日（同直写与 Express 原生）；没带到期日为空。"""
        return str((dt.date.fromisoformat(self.due) - self.day).days) if self.due else ""

    @property
    def date_be(self) -> str:
        """Express 的打法：日/月/佛历两位年。"""
        day = self.day
        return f"{day.day:02d}/{day.month:02d}/{(day.year + 543) % 100:02d}"

    def totals(self) -> Dict[str, Decimal]:
        if self.expected:
            return {k: money(v) for k, v in self.expected.items()}
        gross = sum((line.amount for line in self.lines), Decimal(0)) - Decimal(self.head_disc or 0)
        rate = Decimal(self.vat_rate) / 100
        if self.vat_included:
            vat = money(gross * rate / (1 + rate))
            return {"net": gross - vat, "vat": vat, "total": gross}
        vat = money(gross * rate)
        return {"net": gross, "vat": vat, "total": gross + vat}

    @property
    def vat_mode(self) -> str:
        """表头「ประเภทราคา」：0 无增值税 / 1 含税 / 2 分开计税（10-29 实机读出的三项）。税额为 0、又没有免税行的才记 0
        （不收增值税的供应商：10-29 rec-laptop 原来按 2 录，Express 照 7% 算出税）。有免税行的（整单免税也一样）照 1 / 2 录：
        语料 158 本账套里免税单原生一律是 FLGVAT 1 / 2 + 明细 VATCOD '0' + 零税额 AMTRAT0，「按商品记增值税」开关开不开都如此。"""
        if self.totals()["vat"] == 0 and not any(line.exempt for line in self.lines):
            return "0"
        return "1" if self.vat_included else "2"

    def describe(self) -> str:
        """给模型看的一段说明（只有单据内容，不含任何凭据）。"""
        t = self.totals()
        rows = "\n".join(f"  {i + 1}. 品码 {l.item_code}  仓 {l.loc or '默认'}  数量 {l.qty}{' ' + l.unit_code if l.unit_code else ''}  单价 {l.unit_price}"
                         + (f"  折扣 {l.disc}" if l.disc else "")
                         for i, l in enumerate(self.lines))
        return (f"单种 {self.doc_type}，日期 {self.date_be}，对方码 {self.party_code}"
                + (f"，部门 {self.department}" if self.department else "，部门留空" if self.department_none else "")
                + (f"，对方单号 {self.ref_no}" if self.ref_no else "")
                + (f"，账期 {self.credit_days} 天" if self.due else "")
                + (f"，单头折扣 {self.head_disc}" if self.head_disc else "") + (f"，税率 {self.tax_rate}%" if self.tax_rate else "")
                + f"，价格{'含税' if self.vat_included else '不含税'}\n明细：\n{rows}\n"
                + f"合计：税前 {t['net']}、税 {t['vat']}、含税 {t['total']}")


def _be_to_iso(docdate_be: str) -> str:
    s = str(docdate_be or "").strip()
    if len(s) != 6 or not s.isdigit():
        raise ValueError(f"bad docdate_be: {docdate_be!r}")
    year = 2500 + int(s[0:2]) - 543
    return dt.date(year, int(s[2:4]), int(s[4:6])).isoformat()


CASH_TYPES = ("HP", "HS")  # 现购 / 现销：价含税（直写 `dbf_writer` paid = HP、`dbf_sales` cash）


def vat_included(payload: Dict) -> bool:
    """这张单按含税价录不录（与直写 `dbf_fields.amount_fields` 同一条）：现购 HP / 现销 HS、有税（税额 > 0 或带混合税率的
    ``vat_fields``）的录含税价；载荷 ``operator.vat_included`` 为真的也录含税价。"""
    if (payload.get("operator") or {}).get("vat_included") is True:
        return True
    if str(payload.get("doctype") or "").strip().upper() not in CASH_TYPES:
        return False
    vat = _dec(payload.get("vat_amount"))
    return (vat is not None and vat > 0) or bool(payload.get("vat_fields"))


def fit_lines(draft: "Draft", price_places: int, qty_places: int) -> List[int]:
    """Express 按账套的小数位记数量与单价（ISINFO 的 DSIMLQTY / DSIMLPRI；NLTTEST 1 / 3 位，69EXP\\TEST 3 / 2 位），行金额 = 数量 × 单价
    四舍五入到分 − 行折扣。把每行换成录得进去、又正好是行金额的单价与折扣：票面单价乘得出行金额就照录；乘不出的（整单折扣摊进各行、
    行上有折扣、单价位数不够）按行金额反推单价，凑不出的几分各行合起来填单头折扣（主会话 12-22 定：单头折扣不会变成这件物料下次的默认
    折扣，行折扣会——会计以后手工录单也会被带出来；人工也多记在单头）。免税与应税混在一张上的例外，填各自的行折扣：单头折扣由 Express 按
    比例摊给两边，税会差几分。只放这点凑整差额（每行不超过单价末位一个单位 × 数量），真折扣体现在单价里（同服务端摊进各行的做法）。

    依据（12-22 统计真账套副本 24 本，其中 8 本有人工录的明细，共 36 万行；早期程序写的已剔除）：没有一行改「จำนวนเงิน」，没有一行单价超过账套位数，补几分的都填折扣
    （行折扣 RO2100511 0.01；单头折扣 IV002600535 0.06、RO2300258 0.01 等 8 张，都是同一家公司）。
    回录不进去的行号（从 1 数）：数量小数位多于账套。"""
    step, unfit = Decimal(1).scaleb(-price_places), []
    draft.head_disc = ""
    for n, line in enumerate(draft.lines, start=1):
        qty, want = Decimal(line.qty), money(line.want) if line.want else line.amount
        if not price_digits.quantity_fits(qty, qty_places):
            unfit.append(n)
            continue
        if qty <= 0 or want < 0:
            continue
        printed, near = _dec(line.exact) or Decimal(line.unit_price), (want / qty).quantize(step, ROUND_HALF_UP)
        price = next((p for p in (printed, near) if p == p.quantize(step, ROUND_HALF_UP) and money(qty * p) == want),
                     (want / qty).quantize(step, ROUND_CEILING))
        over = money(qty * price) - want
        if not 0 <= over <= max(money(qty * step), Decimal("0.01")):
            unfit.append(n)  # 按行金额反推的单价到不了这里；守住「折扣格只放凑整差额」
            continue
        line.unit_price, line.disc = _plain(price), str(over) if over else ""
    if len({line.exempt for line in draft.lines}) == 1:
        together = sum((Decimal(line.disc or 0) for line in draft.lines), Decimal(0))
        draft.head_disc = str(together) if together else ""
        for line in draft.lines:
            line.disc = ""
    return unfit


def _gross_prices(items, total) -> List[tuple]:
    """按含税价录时各行的（含税单价，含税额）：各行含税额由直写同一个 `dbf_fields.line_grosses` 摊（免税行含税额 = 税前额，尾差落最后一个
    应税行，合计 = 含税合计），÷ 数量（4 位小数，同按金额反推单价）。行没有税前额的按数量 × 单价补上再摊。"""
    from ..dbf_fields import line_grosses

    rows = []
    for it in items:
        qty = _dec(it.get("qty")) or Decimal(1)
        amount = _dec(it.get("amount"))
        if amount is None:
            amount = money(qty * (_dec(it.get("price_exact") or it.get("unit_price")) or Decimal(0)))
        rows.append(({**it, "amount": str(amount)}, qty))
    grosses = line_grosses([row for row, _qty in rows], total)
    return [((gross / qty).quantize(Decimal("0.0001"), ROUND_HALF_UP) if qty else gross, gross)
            for gross, (_row, qty) in zip(grosses, rows)]


def from_payload(doc_id: str, payload: Dict) -> Draft:
    """直写载荷 → 草稿单。缺品码的行留空码（预检报 item_missing），不在这里猜。"""
    doc_type = str(payload.get("doctype") or "").strip().upper()
    party = (payload.get("supplier") if DOC_TYPES.get(doc_type, {}).get("side") == "purchase"
             else payload.get("customer")) or {}
    head_loc = str(payload.get("loccod") or "").strip()
    options = payload.get("operator") or {}
    items = [it for it in payload.get("items") or [] if isinstance(it, dict)]
    inclusive = vat_included(payload)
    total = _dec(payload.get("total_amount"))
    grossed = _gross_prices(items, total) if inclusive and total is not None and items else [(None, None)] * len(items)
    lines = []
    for it, (gross_price, gross) in zip(items, grossed):
        qty = _dec(it.get("qty")) or Decimal(1)
        amount = _dec(it.get("amount"))
        price = gross_price if gross_price is not None else _dec(it.get("unit_price"))
        if price is None:
            price = ((amount or Decimal(0)) / qty).quantize(Decimal("0.0001"), ROUND_HALF_UP) if qty else amount or Decimal(0)
        lines.append(Line(item_code=str(it.get("code") or "").strip(), qty=_plain(qty), unit_price=_plain(price),
                          loc=str(it.get("loccod") or head_loc).strip(), unit=str(it.get("unit") or "").strip(),
                          name=str(it.get("entry_name") or ""),
                          exact=str(it.get("price_exact") or "") if gross_price is None else "",
                          unit_code=str((it.get("entry_unit") or {}).get("code") or ""),
                          factor=str((it.get("entry_unit") or {}).get("factor") or ""),
                          want=str(money(gross if gross is not None else amount)) if (gross if gross is not None else amount) is not None else "",
                          exempt=it.get("vat_exempt") is True))
    expected = {}
    for key, name in (("net", "base_amount"), ("vat", "vat_amount"), ("total", "total_amount")):
        value = _dec(payload.get(name))
        if value is not None:
            expected[key] = str(money(value))
    if set(expected) != {"net", "vat", "total"}:
        expected = {}
    department = str(payload.get("depcod") or "").strip()
    ref_no = str(payload.get("ref_no") or "").strip()
    if DOC_TYPES.get(doc_type, {}).get("side") == "purchase":
        # 供应商票号进 REFNUM C(15)：照直写的缩法（去分隔符、再不够留后 15 字节），两种入账方式存进去的一样；
        # 不缩的话 Express 栏位只收前 15 字节，填完核对就对不上（10-27 实机 PDM-INV-0926-018-OP）
        from ..ref_numbers import fit_ref_no

        ref_no = fit_ref_no(ref_no)
    else:
        # 销售票号进参考号栏 YOUREF C(30)，超长照采购同一种缩法（主会话 12-23）；税表上的号是 Express 的单号，不受影响
        from ..ref_numbers import SALES_REF_BYTES, fit_ref_no

        ref_no = fit_ref_no(ref_no, SALES_REF_BYTES)
    return Draft(doc_id=str(doc_id), doc_type=doc_type, date=_be_to_iso(payload.get("docdate_be")),
                 party_code=str(party.get("code") or "").strip(), lines=lines,
                 ref_no=ref_no, vat_rate=str(payload["vat_rate"]) if payload.get("vat_rate") not in (None, "") else "7",
                 vat_included=inclusive, expected=expected,
                 form_choice=str(options.get("form_choice") or "").strip()[:200],
                 pay_route=_pay_route(options.get("pay_route")),
                 srv_vattyp=_srv_vattyp(payload.get("srv_vattyp")),
                 dialog_answers=dialog_answers(options.get("dialog_answers")),
                 void_empty=str(options.get("void_empty") or "").strip()[:20],
                 due=_be_to_iso(payload["due_date_be"]) if payload.get("due_date_be") else "",
                 pay_prefix=str((payload.get("pay_method") or {}).get("prefix") or "").strip(),
                 pay_bank=str((payload.get("pay_method") or {}).get("bank") or "").strip(),
                 pay_account=str((payload.get("pay_method") or {}).get("account") or "").strip(),
                 pay_is_cash=(payload.get("pay_method") or {}).get("is_cash") is True,
                 pay_seq=str((payload.get("pay_method") or {}).get("seq") or "").strip(),
                 department=department, department_none=not department and payload.get("depcod_none") is True)


MAX_DIALOG_ANSWERS = 50


def dialog_answers(value) -> Dict[str, str]:
    """``operator.dialog_answers`` 只收「16 位小写十六进制指纹 → 不空的按钮原文（≤60 字）」，最多 50 条；别的形状一律不认。"""
    if not isinstance(value, dict):
        return {}
    out: Dict[str, str] = {}
    for digest, button in value.items():
        key, text = str(digest or "").strip().lower(), str(button or "").strip()
        if len(key) == 16 and all(c in "0123456789abcdef" for c in key) and text and len(text) <= 60:
            out[key] = text
        if len(out) >= MAX_DIALOG_ANSWERS:
            break
    return out


def _srv_vattyp(value) -> str:
    choice = str(value if value is not None else "").strip()
    return choice if choice in ("1", "2") else ""


def _pay_route(value) -> str:
    route = str(value or "").strip().lower()
    return route if route in ("cash", "transfer") else ""
