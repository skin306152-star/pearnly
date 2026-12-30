"""推送时这家公司的导入值：按这次读到的主档与这份账套选过的值（准备推送时冻结的 `_mrerp_defaults`）算好放进 mappings。

规则见 `mrerp/masters.py`；读取见 `mrerp/master_reader.py`。生成器只从 mappings 取（见 `xlsx/defaults.py`
与各主档生成器的 `_mrerp_*` 覆盖键），算不出就整批停下、给出原因码请人选，不写任何别家公司的值。

- 表头 / 明细：分店、部门、工作、仓库、员工，销项另有销售区、运输；没选过就跟 MR.ERP 网页新建单据的默认（总店、
  按代码第一条）；销项客户档里有员工 / 区域 / 运输的优先用客户档的。
- 现金销售：现金收款用参考科目 2「เงินสด」，转账 / 刷卡用这份账套选的银行科目。
- 自建客户 / 供应商：类型、应收 / 应付科目照这家公司现有档案最常用的那组（没有明显多数才问）；销售员 / 区域 / 运输
  代码同表头；称谓按名称前缀对称谓表，分店按票面分店号。
- 自建商品：分类、单位；货品 8 个科目取参考科目，费用物料 8 个科目取这份账套选的费用科目；默认供应商取现金供应商
  （没有就取第一个供应商）。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from pearnly_core.mrerp.master_reader import MasterReader
from pearnly_core.mrerp import item_units, masters as rules, new_units
from pearnly_core.mrerp.push.xlsx.fmt import fmt_number, line_amount
from pearnly_core.mrerp.push.xlsx.lookups import _build_product_lookup, _resolve_product_code
from pearnly_core.mrerp.push.xlsx.purchase import QTY_UNREADABLE

# 字段 → 从哪些接口读（先用这次会话里已经读过的，都没读过就读第一个）。
_MODULES = {
    "branch": ("fabillrev", "artran"), "dept": ("fabillrev", "artran"), "job": ("fabillrev", "artran"),
    "employee": ("fabillrev", "artran"), "store": ("stktraniss", "artran"),
    "area": ("armas", "artran"), "delivery": ("armas", "artran"),
    "customer_type": ("armas",), "supplier_type": ("apmas",), "customer_branch": ("armas", "apmas", "artran"),
    "product_group": ("stkmas",), "unit": ("stkmas",), "chart": ("armas", "apmas", "stkmas"),
}
_PRODUCT_REFERENCE = ("acc_rev", "acc_ret", "acc_dis", "acc_pur", "acc_purret", "acc_purdis", "acc_inv", "acc_cost")
# 「最常用的那组」从哪类现有档案抽样
_SAMPLE_MODULE = {"customer_type": "armas", "ar_account": "armas", "supplier_type": "apmas", "ap_account": "apmas",
                  "product_group": "stkmas", "unit": "stkmas"}
CASH_PARTY = "เงินสด"  # 与 xlsx/lookups.MRERP_CASH_CUSTOMER 同值（Pearnly 自建的现金客户 / 供应商码）
# 现购记账用的供应商（导入第 9 列）按这个顺序找：MR.ERP 标准初始库自带的「未指定供应商」样板（stderp2020.sql，科目 = 参考科目
# 「เงินสด」），再是 Pearnly 自建的现金供应商。
CASH_SUPPLIERS = ("CODE_NOAP", CASH_PARTY)
CASH_SUPPLIER_NOT_CASH = "ERR_MRERP_CASH_SUPPLIER_NOT_CASH"
CASH_SUPPLIER_NOT_CREATED = "ERR_MRERP_CASH_SUPPLIER_NOT_CREATED"  # 自建「เงินสด」没建成


# MR.ERP 导入报「主档里找不到」（imp*/component/importpc.php）：表头 / 明细里按账套取的值对不上这家公司的主档，
# 重推还是一样，要人重选默认值（选过的值在 MR.ERP 里被删改过）。
MASTER_MISMATCH = ("ไม่พบข้อมูลสาขา", "ไม่พบข้อมูลแผนก", "ไม่พบข้อมูลงาน", "ไม่พบข้อมูลคลัง", "ไม่พบข้อมูลพนักงาน",
                   "ไม่พบข้อมูลพื้นที่การขาย", "ไม่พบข้อมูลประเภทขนส่ง", "ไม่พบข้อมูลรับอื่นๆ")


def tag_default_changed(reasons: List[Any]) -> List[str]:
    """失败原因里有主档对不上 → 置顶 ERR_MRERP_DEFAULT_CHANGED（保留原文，幂等），网页按它请人重选。"""
    out = [str(r) for r in (reasons or [])]
    if any(p in r for r in out for p in MASTER_MISMATCH) and rules.CHANGED not in out:
        return [rules.CHANGED] + out
    return out


def _readable(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """要换算的行：数量先读成数，同导入表各生成器的取法（千分位；没印的按金额 ÷ 单价，再没有按 1）。来源记着票面数量的不用。
    印了却读不懂、也推不出的回 None：不拿 1 去换算。"""
    if item.get(item_units.PRINTED):
        return dict(item)
    qty, price, amount = fmt_number(item.get("qty") or item.get("quantity")), fmt_number(item.get("unit_price") or item.get("price")), line_amount(item)
    if not qty:
        if amount is not None and price:
            qty = round(amount / price, 4)
        elif str(item.get("qty") or item.get("quantity") or "").strip():
            return None
        else:
            qty = 1
    return {**item, "qty": str(qty)}


def _line_total(item: Dict[str, Any]) -> Any:
    """行金额，同导入表各生成器的取法：票面有就用它，没有按数量 × 单价。"""
    amount = line_amount(item)
    if amount is not None:
        return amount
    qty, price = fmt_number(item.get("qty") or item.get("quantity")), fmt_number(item.get("unit_price") or item.get("price"))
    return round(qty * price, 2) if qty is not None and price is not None else None


class Missing(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class AccountDefaults:
    def __init__(self, reader: MasterReader, chosen: Dict[str, Any]):
        self.reader = reader
        self.chosen = {k: str(v).strip() for k, v in (chosen or {}).items() if str(v or "").strip()}
        self.observed: Dict[str, List[Dict[str, str]]] = {}

    # ── 取一个字段 ────────────────────────────────────────────────────────

    def _options(self, field: str) -> Optional[List[Dict[str, str]]]:
        key = "chart" if field in rules.ACCOUNT_FIELDS else field
        modules = _MODULES[key]
        loaded = [m for m in modules if self.reader.lists.get(m) is not None]
        for module in loaded or modules[:1]:
            values = rules.masters([self.reader.listbox(module) or {}]).get(key)
            if values is not None:
                self.observed[key] = values
                return values
        return None

    def value(self, field: str) -> Dict[str, str]:
        values = self._options(field)
        single = field not in rules.ACCOUNT_FIELDS
        default = ""
        if values and not self.chosen.get(field) and not (single and len(values) == 1):
            default = self._rule_default(field, values)
        hit, reason = rules.resolve(values, self.chosen.get(field), single=single, default=default)
        if reason:
            raise Missing(reason)
        return hit

    def _rule_default(self, field: str, values: List[Dict[str, str]]) -> str:
        """没选过又不止一个可用值：按规则取（网页默认 / 总店 / 现有档案最常用的那组 / 唯一存款科目）。"""
        key = "chart" if field in rules.ACCOUNT_FIELDS else field
        observed = {key: values, "head_branch": self.reader.known_head_branch()}
        suggested = None
        if field in _SAMPLE_MODULE:
            suggested = self.reader.suggested(_SAMPLE_MODULE[field])
            if suggested:
                self.observed.setdefault("suggested", {}).update(suggested)
        return rules.rule_default(observed, field, suggested)

    def chart(self) -> List[str]:
        return [v["code"] for v in self._options("chart") or []]

    # ── 表头 / 明细 / 收款 ────────────────────────────────────────────────

    def header(self, mappings: Dict[str, Any], histories: List[Dict[str, Any]], *, sales: bool,
               cash_sale: bool) -> None:
        """算表头与明细的值放进 mappings；算不出抛 Missing。销项读赊销接口（带客户档的员工 / 区域 / 运输）。"""
        if sales:
            self.reader.listbox("artran")
        head = {"branch": self.value("branch")["code"], "dept": self.value("dept")["code"],
                "job": self.value("job")["code"], "store": self.value("store")["code"],
                "employee": self.value("employee")["name"]}
        if sales:
            head.update(area=self.value("area")["name"], delivery=self.value("delivery")["name"])
            mappings["_mrerp_customer_header"] = rules.customer_defaults(self.reader.lists.get("artran"))
        mappings["_mrerp_header"] = head
        # 税率名称按这家公司的税率表（单据接口 txtothvatrate，`fmt.vat_rates`）；读不到用初始库名
        from pearnly_core.mrerp.push.xlsx.fmt import vat_rates

        rates = vat_rates((self.reader.listbox("artran" if sales else "aptran") or {}).get("txtothvatrate"))
        if rates:
            mappings["_mrerp_vat_rates"] = rates
        if cash_sale:
            from pearnly_core.mrerp.push.xlsx.sales_cash import _is_cash

            if any(_is_cash(h) for h in histories):
                mappings["_mrerp_receipt_account_cash"] = self._reference("cash")
            if not all(_is_cash(h) for h in histories):
                mappings["_mrerp_receipt_account_bank"] = self.value("bank_account")["code"]
        chart = self.chart()
        if chart:
            # 科目安全阀主动层：用到的科目码都要在这家公司的科目表里（mrerp/push/account_valve.py）
            mappings["_mrerp_accounts"] = chart

    def _reference(self, key: str) -> str:
        code = (self.reader.reference() or {}).get(rules.REFERENCE[key]) or ""
        if not code:
            raise Missing(rules.UNREADABLE)  # 这家公司在 MR.ERP 的参考科目没配这一项
        return code

    # ── 自建主档 ─────────────────────────────────────────────────────────

    def _branch_for(self, wanted: Any) -> str:
        codes = [v["code"] for v in self._options("customer_branch") or []]
        if not codes:
            raise Missing(rules.UNREADABLE)
        want = "".join(ch for ch in str(wanted or "") if ch.isdigit()).zfill(5)[-5:] if wanted else "00000"
        return want if want in codes else ("00000" if "00000" in codes else codes[0])

    def _named(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """称谓一栏、名称一栏（`masters.split_prefix`）。"""
        prefixes = self.reader.prefixes()
        if not prefixes:
            raise Missing(rules.UNREADABLE)
        prefix, name = rules.split_prefix(record.get("name"), prefixes)
        return {**record, "prefix": prefix, "name": name}

    def customers(self, records: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
        """自建客户要的值：每个客户的称谓与分店，加上整批共用的结构码（`_mrerp_customer_*`）。"""
        shared = {"_mrerp_customer_type": self.value("customer_type")["code"],
                  "_mrerp_customer_account": self.value("ar_account")["code"],
                  "_mrerp_customer_salesman": self.value("employee")["code"],
                  "_mrerp_customer_area": self.value("area")["code"],
                  "_mrerp_customer_shipping": self.value("delivery")["code"]}
        return [{**self._named(r), "branch": self._branch_for(r.get("branch"))} for r in records], shared

    def suppliers(self, records: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
        self.reader.listbox("apmas")
        shared = {"_mrerp_supplier_type": self.value("supplier_type")["code"],
                  "_mrerp_supplier_account": self.value("ap_account")["code"]}
        return [{**self._named(r), "branch": self._branch_for(r.get("branch"))} for r in records], shared

    def new_items(self, records: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
        """要自建的库存物料 → (真要建的，逐件带好单位, MR.ERP 里已有的 ``{自建代码: 那边的代码}``)。已有的不再导入（单位也用不上）。
        推送前没判到的（没读到过物料清单、单位表后来改了）在这里按同一口径再认一次票面单位，仍定不了就停下请人选
        （`new_units.STOP`），不猜。"""
        payload = self.reader.listbox("stkmas")
        if payload is None:
            raise Missing(rules.UNREADABLE)
        self.observed[rules.ITEMS] = new_units.item_marks(payload)  # 停下时一起存回去，下一次出题就判得出
        there = new_units.existing(payload, records)
        todo = [record for record in records if record["code"] not in there]
        table = self._options("unit") if todo else []
        if todo and not table:
            raise Missing(rules.UNREADABLE)
        codes, fresh = {row["code"] for row in table}, []
        for record in todo:
            unit = str(record.get("unit") or "")
            unit = unit if unit in codes else new_units.printed_unit(table, record.get("printed_units") or [""])
            if not unit:
                raise Missing(new_units.STOP)
            fresh.append({**record, "unit": unit})
        return fresh, there

    def created(self, names: List[str]) -> None:
        """这次建成的物料并进存回去的清单：同一件下一张票不再问单位。"""
        known = new_units.known_items(self.observed.get(rules.ITEMS))
        self.observed[rules.ITEMS] = "".join(sorted(known | {new_units.item_mark(name) for name in names}))

    def line_units(self, history: Dict[str, Any], mappings: Dict[str, Any], *, sales: bool, fresh: Dict[str, str]) -> str:
        """这张票各行的数量换成 MR.ERP 记账的单位（`item_units.fit`，就地改）；写不了回原因码（一行都不改的那张票停下）。

        物料列表（单据页同一个接口，表头取税率时已读过）带着每件的进货 / 销售单位名：与票面单位相同的不再多读；不同的读那件物料的
        完整资料取换算率，读到的记进观测，下一张票开始前就能问。``fresh``：这次随单新建的 ``{代码: 单位}``。"""
        direction, lookup = "sales" if sales else "purchase", _build_product_lookup(mappings)
        generic = str((mappings or {}).get("_mrerp_generic_product") or "").strip()
        answers = (mappings or {}).get(item_units.ANSWERS) or {}
        names = {row["code"]: row.get("name") or "" for row in self._options("unit") or ()} if fresh else {}
        listing = self.reader.listbox("artran" if sales else "aptran")
        listed = {str(row[1]).strip(): row for row in (listing or {}).get("txtcode[]") or []
                  if isinstance(row, list) and len(row) >= 5 and row[1]}
        done, reasons = [], []
        for at, item in enumerate(new_units.items_of(history), start=1):
            name = new_units.line_name(item)
            code = str(_resolve_product_code(name, lookup) or "") if name else ""
            if not code or code == generic or not item_units.printed(item)[0]:
                continue
            if code in fresh:
                units = item_units.uniform(fresh[code], names.get(fresh[code], ""))   # 票面写着别的单位的行要有人填过换算，不照票面数写
            elif listing is not None and code not in listed:
                continue  # MR.ERP 没有这个代码：照交，由它自己回「没有这个物料」
            else:
                units = self._item_units(code, listed.get(code), item, direction)
            if units is None:
                return rules.UNREADABLE
            key = item_units.subject(code, item_units.printed(item)[0], units)
            row = _readable(item) if item_units.ratio(item, units, direction, str(answers.get(key) or "")) != 1 else dict(item)
            if row is None:
                return QTY_UNREADABLE
            answer = str(answers.get(key) or "")
            reason = item_units.fit(row, units, direction, answer=answer, amount=_line_total(item))
            reasons.append(item_units.unfit_reason(item, at, name, units, direction, answer) if reason == item_units.QTY_UNFIT else reason)
            done.append((item, row))
        if item_units.ASK in reasons:
            return new_units.STOP
        unfit = next((reason for reason in reasons if reason), "")
        if unfit:
            return unfit  # 说第一行放不下的：哪一行、哪个数
        for item, row in done:
            item.clear()
            item.update(row)
        return ""

    def _item_units(self, code: str, row: Optional[list], item: Dict[str, Any], direction: str) -> Optional[Dict[str, Any]]:
        """已有物料在 MR.ERP 的单位；读不到回 None。列表里那个名称就是票面单位时不用再读（换算率用不上）。"""
        if row is None:
            return None
        same = item_units.uniform(str(row[4] or "").strip())
        if same["std"] and item_units.ratio({"unit": item_units.printed(item)[0]}, same, direction) is not None:
            return same
        found = item_units.of_record(self.reader.record("stkmas", row[0]), self._options("unit") or [])
        if not found:
            return None
        self.observed.setdefault(item_units.ITEM_UNITS, {})[code] = {**found, "name": str(row[2] or "").strip()}
        return found

    def _expense_unit(self) -> str:
        """通用费用物料的单位：选过的，或公司现有物料里有明显多数的；都没有才停下问（记下标记，各入口据此出这一题）。"""
        try:
            return self.value("unit")["code"]
        except Missing:
            self.observed[rules.EXPENSE_UNIT] = "1"
            raise

    def products(self, *, expense: bool) -> Dict[str, str]:
        """自建商品 / 费用物料要的 `_mrerp_product_*`（费用物料另由 autocreate 换成费用类型与费用科目）。单位默认值只给费用物料，
        库存物料逐件带（:meth:`new_items`）。"""
        unit = self._expense_unit() if expense else ""
        values = {"_mrerp_product_category": self.value("product_group")["code"],
                  **({f"_mrerp_product_unit_{k}": unit for k in ("count", "std", "buy", "sell")} if unit else {}),
                  "_mrerp_product_supplier": self._product_supplier()}
        if expense:
            account = self.value("expense_account")["code"]
            values.update(_mrerp_expense_item_acc=account,
                          _mrerp_expense_item_category=values["_mrerp_product_category"],
                          **{f"_mrerp_product_{key}": account for key in _PRODUCT_REFERENCE})
        else:
            values.update({f"_mrerp_product_{key}": self._reference(key) for key in _PRODUCT_REFERENCE})
        return values

    def cash_supplier(self) -> Tuple[str, Optional[str]]:
        """现购记账用的供应商 → (代码, 要自建时它的科目；已有可用的是 None)。

        MR.ERP 导入采购不看「เงินสด」勾（`impaptran/component/importpc.php` 写死），记账时应付那笔贷方取菜单关联科目，没设就取
        **记账用供应商**（第 9 列）档案的科目（`aptran/component/aptranpc.php insacglhd`）；进项税挂**开票用供应商**（第 10 列）。
        所以现购 = 第 9 列放一个科目是现金类的供应商、第 10 列照写真实卖家。候选按 `CASH_SUPPLIERS` 顺序，科目是参考科目
        「เงินสด」或这份账套选过的银行科目才用；都没有 → 自建「เงินสด」、科目用参考科目「เงินสด」；「เงินสด」已有但科目不是
        现金类 → 停下（`CASH_SUPPLIER_NOT_CASH`），不改别人的档案。"""
        rows = {str(row[1]).strip(): row[0] for row in (self.reader.listbox("apmas") or {}).get("inpdupdata") or []
                if isinstance(row, list) and len(row) >= 2 and row[1]}
        cash = self._reference("cash")
        usable = {cash, self.chosen.get("bank_account") or cash}
        column = rules.SAMPLE_COLUMNS["apmas"]["ap_account"]
        for code in CASH_SUPPLIERS:
            if code not in rows:
                continue
            record = self.reader.record("apmas", rows[code])
            account = str(record[column]).strip() if record and len(record) > column else ""
            if account in usable:
                return code, None
            if code == CASH_PARTY:
                raise Missing(CASH_SUPPLIER_NOT_CASH if account else rules.UNREADABLE)
        return CASH_PARTY, cash

    def _product_supplier(self) -> str:
        # 商品主档的「รหัสผู้จำหน่าย」必填且要存在（impstkmas :761-787），MR.ERP 网页不预填：用现金供应商，没有就用第一个。
        codes = sorted(rules.known_codes(self.reader.listbox("apmas")))
        if not codes:
            raise Missing(rules.UNREADABLE)
        return CASH_PARTY if CASH_PARTY in codes else codes[0]
