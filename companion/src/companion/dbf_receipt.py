# -*- coding: utf-8 -*-
"""收款单 RE（รับชำระหนี้）直写进 Express（载荷 20，``direction = receipt``；收款员在 LINE / CC 录的收款，评估
``docs/work/2026-11-11-collection-receipt-assessment.md`` §4.2、第 0 步与「接口契约」）。

照 NLTTEST 2920 张 Express 原生完成的 RE（1.0.1.94，例 RE2403079 BB 转账、RE2402952 纯现金、RE2402778 TB + DC 折扣、RE2401367.1 部分收款、
RE2401052 多张发票）：

- 单号：ISRUN ``DOCTYP = RE`` 那一行的 ``PREFIX`` + ``DOCNUM``（``DOCNUM`` 存的是下一个号，写完 +1）；账套里已有这个号（含软删行）就往后跳。
- 单头 ARTRN：RECTYP 9、DOCDAT / DUEDAT / CMPLDAT = 收款日、DEPCOD、SLMCOD、CUSCOD、YOUREF = 收款记录号（幂等键）、BILNUM ``~``、
  IVCAMT = NETAMT = Σ发票本次收、CSHRCV = 现金、CHQRCV = CHQPAS = Σ其他方式行（含折扣行）、INTRCV 0、CMPLAPP Y、DOCSTAT M、
  SRV_VATTYP ``-``、ORGNUM = 第一张发票的分店号（原生 3301 / 3301 张相同）、USERID。
- ARRCPIT：每张发票一行（RECTYP 3、RCVAMT 本次收、VATAMT 0）；ARRCPCQ：每种非现金方式一行（CHQNUM = 前缀 + 单号截 12 字），现金只进单头。
- 被收的发票：RCVAMT += 本次、REMAMT -= 本次；收清时 CMPLAPP Y、CMPLDAT = 收款日，没收清的不动这两栏。
- 凭证 GLJNL（单据簿 RE 行的 JNLTYP，原生 02；摘要按它的 JNLEXP 算，``payment_methods.journal_text``）、GLJNLIT：SEQIT 2 借现金
  （ISINFO.ACCNUM00）与各方式科目（``payment_methods``：SHORTNAM→BKMAS，否则 ACCNUM01；同科目合并、按科目排，负的方式行记贷方，
  :func:`journal_rows`），SEQIT 6 贷应收（客户档 ACCNUM，没有用 ISINFO.ACCNUM02）合计；部门按科目「使用部门」记（同其他单）。
- ARBAL 客户行 ``RE{期}`` 加 IVCAMT（``fiscal_period``），ARMAS.BALANCE 减 IVCAMT。
- 银行流水 BKTRN（11-13）：方式经 ``SHORTNAM`` 指到银行户头（BKMAS 有这个 BNKACC）的，每种方式另记一行（原生 NLTTEST 2247 / 2247 张这类
  方式行都有、没指户头的一行都没有，:func:`bank_row`）；只是科目号与户头科目相同、不经 SHORTNAM 的不记。

抵减单（载荷 23，退货 / 减项进收款，评估 ``docs/work/2026-11-28-credit-note-assessment.md`` §1.2，NLTTEST 39 张带减项、20 张带定金的原生 RE）：

- 载荷 ``offsets``：``[{docnum, rectyp, amount}]``，``rectyp`` 是 ``5``（减项，CN 簿 SR / SE / EC）或 ``0``（定金 AI），金额正数；
- ARRCPIT 每张一行（RECTYP 照原样、RCVAMT 正数、VATAMT 0），被抵的单同发票：RCVAMT += 本次、REMAMT -= 本次、抵清 CMPLAPP Y + CMPLDAT
  （原生定金有分几张 RE 抵的，部分抵照发票）；
- 单头 IVCAMT = NETAMT = Σ发票 − Σ抵减（净额，39 / 39、20 / 20），现金与方式合计等于净额；
- 应收这一侧按「冲掉的应收」= 净额 + Σ定金：减项单开单时已冲过应收，定金开单时记的是负债（AI：借银行 / 贷 ISINFO.ACCNUM31，本账套
  2133-01），抵扣时才从负债转回应收。所以凭证 SEQIT 4 **借定金科目**（ISINFO.ACCNUM31）Σ定金、SEQIT 6 贷应收 = 净额 + Σ定金，ARBAL
  ``RE{期}`` 加、ARMAS.BALANCE 减的也是这个数（NLTTEST 原生 RE2400956 / RE2401841 等定金单逐月对上；11-28 副本回放查出）；
- 冲掉的应收为 0（只有减项单、正好抵平，原生 29 张）：DOCSTAT ``N``、没有方式行、**没有凭证**（GLJNL / GLJNLIT 都不写）、ARBAL 与 ARMAS
  不动；有定金的全抵照样有凭证、DOCSTAT ``M``；
- 净额 < 0（抵减大于发票，差额退给客户）：只收**现金**（原生 69EXP 测试账套 TEST 的 RE0000034，11-28 实录）：CSHRCV = NETAMT = IVCAMT = 净额（负），
  DOCSTAT ``M``；凭证 SEQIT 2 **贷**现金、SEQIT 6 **借**应收（金额都写正数，借贷反过来），ARBAL ``RE{期}`` 加负数、ARMAS.BALANCE 加回；
  转账退负数照原生 RE0000035：方式行 RCVAMT 负数、单头 CHQRCV = CHQPAS 负数、BKTRN 负数，凭证 SEQIT 2 贷银行科目；支票 Express 自己
  不收负数（Message 13），服务端不派支票。退款里夹正数行载荷不合格；现金只在净额 < 0 时可为负。

管钱底线（写前，持 ``PEARNLY.LCK``，worker 已拿着）：同客户、同 YOUREF、没作废的 RE 已在 → 回原号，一行不写（幂等）；逐张重读发票，
任一张不在 / 不是这个客户 / 已作废 / 服务品现金制增值税（:data:`ERR_INVOICE_NOT_FOUND`，本批不收）或当前余额不够本次收（:data:`ERR_ALREADY_COLLECTED`，含已被别人收清）
→ **整单不写**，证据带每张的当前余额；不自动缩小金额。方式不在 / 没科目 / 科目冲突 → :data:`ERR_RECEIPT_TYPE`；有现金但账套没设现金科目
→ :data:`ERR_CASH_ACCOUNT`。写入用共享增量写（``shared_write``，12-03 NLT：以前整表备份 + 整表重建索引，网络盘一笔 331 秒且只能在没人开着 Express 时写）：检查之后紧挨着探占用，按操作清单共享加锁追加 / 改行、索引随写随更；任何一步失败或写完读回单头、两张明细、凭证（借贷平）与发票余额不符，按撤销日志撤回（留下带删除标记的行与用掉的单号，同 Express 作废）。
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import re
import time
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import dbf

from . import account_lock
from . import account_rules
from . import cdx_lookup
from . import docno
from . import cdx_reindex
from . import dbf_schema as S
from . import fiscal_period
from . import glbal_mark
from . import master_create
from . import payment_methods
from . import shared_write as W
from .consistency import account_company_matches
from .dbf_writer import (
    ERR_ACCOUNT_DIR,
    ERR_COMPANY,
    ERR_REINDEX_UNAVAILABLE,
    ERR_UNDO_INCOMPLETE,
    ERR_VALIDATION,
    ERR_VERIFY,
    ERR_WAITING_LOCK,
    ERR_WRITE,
    DbfWriteResult,
    StepClock,
    _WriteError,
    _department_accounts,
    _error_code,
    _gl_line,
    _open,
    _verify_index,
)
from .logger import get_logger
from .purchase_adapter import ALLOWED_ACCOUNT_SETS

log = get_logger(__name__)

DIRECTION = "receipt"
RUN_DOCTYP = "RE"          # ISRUN 单据簿行
RECTYP = "9"               # ARTRN：收款单
INVOICE_RECTYP = "3"       # ARTRN / ARRCPIT：发票（赊销 IV）
OFFSET_RECTYPS = ("5", "0")  # ARTRN / ARRCPIT：抵减单——减项（CN 簿）、定金（AI）
DOCSTAT = "M"              # 原生完成的 RE（非支票）
DOCSTAT_SETTLED = "N"      # 原生净额 0 的 RE（全抵，没有凭证）
CANCELLED = "C"
BILNUM = "~"
SRV_VATTYP = "-"
JNLTYP = "02"              # 单据簿没写时（原生 RE 行 JNLTYP 02、ISINFO.ARRCPJNL 02）
SEQIT_RECEIVED = "2"       # 借：现金 / 各方式
SEQIT_RECEIVABLE = "6"     # 贷：应收
SEQIT_DEPOSIT = "4"        # 借：定金（抵了定金时，原生 RE2400956）
DEPOSIT_RECTYP = "0"
DEPOSIT_SLOT = "ACCNUM31"
CASH_SLOT, RECEIVABLE_SLOT = "ACCNUM00", "ACCNUM02"
BALANCE_BUCKET = "RE"
# 服务品现金制增值税的发票（ARTRN.SRV_VATTYP 2）：原生收款时单头另记 FLGVAT / VATDAT（NLTTEST 15 张），本批不收（主会话 11-11，
# 需求用不到），写前遇到整单不写、按 invoice_not_found 转人工，problem cash_basis_vat；``express_ar_open`` 也不列
CASH_BASIS_VAT = "2"

# 失败码（契约原样；ERP 按它显示原因）
ERR_ALREADY_COLLECTED = "already_collected"
ERR_INVOICE_NOT_FOUND = "invoice_not_found"
ERR_RECEIPT_TYPE = "receipt_type_invalid"
ERR_CASH_ACCOUNT = "cash_account_missing"
ERR_DEPOSIT_ACCOUNT = "deposit_account_missing"   # 抵了定金但账套没设定金科目（ISINFO.ACCNUM31）
ERR_BOOK = "JOURNAL_BOOK_NOT_FOUND"            # 账套没有 RE 单据簿 / 收款明细表（同库存单的码）
ERR_CUSTOMER = "CUSTOMER_NOT_IN_ARMAS"
ERR_NOT_POSTABLE = "ACCOUNT_NOT_POSTABLE"
REFUSALS = (ERR_ALREADY_COLLECTED, ERR_INVOICE_NOT_FOUND, ERR_RECEIPT_TYPE, ERR_CASH_ACCOUNT, ERR_DEPOSIT_ACCOUNT, ERR_BOOK, ERR_CUSTOMER,
            ERR_NOT_POSTABLE)

WRITE_TABLES = ("ISRUN", "ARTRN", "ARRCPIT", "ARRCPCQ", "GLJNL", "GLJNLIT", "ARBAL")
# 收款可能动的全部表（验收脚本当「允许变化的表」用）；写的那一刻按这张单真要写的表探独占（``shared_write.commit``）
BACKUP_TABLES = WRITE_TABLES + ("ARMAS", "GLBAL", "BKTRN")
REQUIRED_TABLES = ("ISRUN", "ARTRN", "ARRCPIT", "ARRCPCQ", "GLJNL", "GLJNLIT", "ARMAS")
# 银行流水：只在有方式指到户头时写（写的那一刻只在真写时探）
BANK_TABLE = "BKTRN"
BANK_TRNTYP = "bR"          # 收款进户头（付款是 bP、收支票 QR）
BANK_CHQSTAT = "19"         # 原生 2265 / 2265 行同值，含义没查到，照原生
BANK_JNLTRNTYP = "0"
BANK_REFDOC = "~"
BANK_NAME_WIDTH = 50        # BKTRN.NAME C(50)
_VERIFY_TABLES = ("ARTRN", "ARRCPIT", "ARRCPCQ", "GLJNLIT")

_WIDTH = {"ref_no": 30, "customer": 10, "salesman": 10, "department": 4, "docnum": 12, "prefix": 2, "user": 8}
MAX_INVOICES = 300
MAX_METHODS = 20
_CENT = Decimal("0.01")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class Refused(Exception):
    """写前核不过：整单不写。``evidence`` 随回执 meta.evidence 交回。"""

    def __init__(self, code: str, message: str, evidence: Optional[dict] = None):
        super().__init__(message)
        self.code = code
        self.evidence = evidence


@dataclass(frozen=True)
class Method:
    prefix: str
    amount: Decimal
    code: str = ""


@dataclass
class Receipt:
    ref_no: str
    doc_date: _dt.date
    customer: str
    salesman: str
    department: str
    invoices: List[Tuple[str, Decimal]]
    cash: Decimal
    methods: List[Method]
    user: str
    total: Decimal = field(default=Decimal(0))       # 净额 = Σ发票 − Σ抵减
    offsets: List[Tuple[str, str, Decimal]] = field(default_factory=list)   # (单号, RECTYP, 本次抵多少)

    def lines(self) -> List[Tuple[str, str, Decimal]]:
        """ARRCPIT 要写的全部行：(单号, RECTYP, 金额)，发票在前。"""
        return [(docnum, INVOICE_RECTYP, amount) for docnum, amount in self.invoices] + list(self.offsets)

    def docnums(self) -> List[str]:
        return [docnum for docnum, _rectyp, _amount in self.lines()]

    def deposits(self) -> Decimal:
        return sum((amount for _d, rectyp, amount in self.offsets if rectyp == DEPOSIT_RECTYP), Decimal(0))

    def receivable(self) -> Decimal:
        """冲掉的应收：净额 + Σ定金（减项单开单时已冲过应收，定金是负债转回）。"""
        return self.total + self.deposits()

    def moves_money(self) -> bool:
        """这张收款有没有凭证：应收、定金、现金、方式任一不为 0。只有减项单、正好抵平才没有（原生 DOCSTAT N）；退还定金把应收冲成 0 的
        （发票 = 减项、定金退现金）应收不动、照样有凭证。"""
        return bool(self.receivable() or self.deposits() or self.cash or self.methods)


def _bytes(text: str) -> int:
    return len(str(text or "").encode("cp874", "replace"))


def _q2(value) -> Decimal:
    return Decimal(str(value)).quantize(_CENT, rounding=ROUND_HALF_UP)


def _dec(value) -> Decimal:
    try:
        number = Decimal(str(value if value not in (None, "") else 0))
    except (InvalidOperation, ValueError):
        return Decimal(0)
    return number if number.is_finite() else Decimal(0)


def _money(value, label: str, *, positive: bool, signed: bool = False) -> Decimal:
    """载荷金额：字符串或数字、至多两位小数；``positive`` 时必须 > 0，否则 >= 0；``signed``：可负、不可为 0。"""
    if isinstance(value, bool) or value is None or (isinstance(value, str) and not value.strip()):
        raise ValueError(f"{label} missing")
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        raise ValueError(f"{label} is not a number") from None
    if not number.is_finite() or number != number.quantize(_CENT):
        raise ValueError(f"{label} must have at most two decimals")
    if signed:
        if number == 0:
            raise ValueError(f"{label} out of range")
    elif number < 0 or (positive and number == 0):
        raise ValueError(f"{label} out of range")
    return number.quantize(_CENT)


def _text(value) -> str:
    return str(value or "").strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""


def _date(payload: Dict[str, Any]) -> _dt.date:
    raw = payload.get("doc_date")
    if isinstance(raw, str) and _DATE.fullmatch(raw.strip()):
        return _dt.date.fromisoformat(raw.strip())
    be = payload.get("docdate_be")  # 与其他写账载荷同一种写法也认（佛历 YYMMDD）
    if isinstance(be, str) and be.strip():
        return S.be_yymmdd_to_greg(be.strip())
    raise ValueError("doc_date must be YYYY-MM-DD")


def parse(payload: Dict[str, Any], allowed: tuple = ALLOWED_ACCOUNT_SETS) -> Receipt:
    """载荷 → :class:`Receipt`；不合格抛 ``ValueError``（调用方回 ``PAYLOAD_INVALID``）。"""
    if str(payload.get("direction") or "").strip().lower() != DIRECTION:
        raise ValueError("direction must be receipt")
    account_set = str(payload.get("account_set") or "").strip()
    if account_set not in allowed:
        raise ValueError(f"account_set {account_set!r} not in whitelist {allowed}")
    values = {key: _text(payload.get(key)) for key in ("ref_no", "customer", "salesman", "department", "user")}
    for key in ("ref_no", "customer"):
        if not values[key]:
            raise ValueError(f"missing {key}")
    for key in ("ref_no", "customer", "salesman", "department"):
        if _bytes(values[key]) > _WIDTH[key]:
            raise ValueError(f"{key} exceeds {_WIDTH[key]} bytes: {values[key]!r}")
    doc_date = _date(payload)
    rows = payload.get("invoices")
    if not isinstance(rows, list) or not rows or len(rows) > MAX_INVOICES:
        raise ValueError("invoices must be a non-empty list")
    invoices: List[Tuple[str, Decimal]] = []
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            raise ValueError(f"invoice {index} is not an object")
        docnum = _text(row.get("docnum"))
        if not docnum or _bytes(docnum) > _WIDTH["docnum"]:
            raise ValueError(f"invoice {index} docnum invalid: {docnum!r}")
        if any(docnum == seen for seen, _amount in invoices):
            raise ValueError(f"invoice {docnum} listed twice")
        invoices.append((docnum, _money(row.get("amount"), f"invoice {docnum} amount", positive=True)))
    given_offsets = payload.get("offsets") or []
    if not isinstance(given_offsets, list) or len(rows) + len(given_offsets) > MAX_INVOICES:
        raise ValueError("offsets must be a list")
    offsets: List[Tuple[str, str, Decimal]] = []
    for index, row in enumerate(given_offsets, start=1):
        if not isinstance(row, dict):
            raise ValueError(f"offset {index} is not an object")
        docnum, rectyp = _text(row.get("docnum")), _text(row.get("rectyp"))
        if not docnum or _bytes(docnum) > _WIDTH["docnum"]:
            raise ValueError(f"offset {index} docnum invalid: {docnum!r}")
        if rectyp not in OFFSET_RECTYPS:
            raise ValueError(f"offset {docnum} rectyp invalid: {rectyp!r}")
        if any(docnum == seen for seen, _amount in invoices) or any(docnum == seen for seen, _r, _a in offsets):
            raise ValueError(f"offset {docnum} listed twice")
        offsets.append((docnum, rectyp, _money(row.get("amount"), f"offset {docnum} amount", positive=True)))
    raw_cash = payload.get("cash") if payload.get("cash") not in (None, "") else "0.00"
    cash = (_money(raw_cash, "cash", positive=False, signed=True)
            if str(raw_cash).strip().startswith("-") else _money(raw_cash, "cash", positive=False))
    given = payload.get("methods") or []
    if not isinstance(given, list) or len(given) > MAX_METHODS:
        raise ValueError("methods must be a list")
    methods: List[Method] = []
    for index, row in enumerate(given, start=1):
        if not isinstance(row, dict):
            raise ValueError(f"method {index} is not an object")
        prefix = _text(row.get("prefix"))
        if not prefix or _bytes(prefix) > _WIDTH["prefix"]:
            raise ValueError(f"method {index} prefix invalid: {prefix!r}")
        if any(prefix == seen.prefix for seen in methods):
            raise ValueError(f"method {prefix} listed twice")  # 同一前缀两行会撞方式行编号（前缀 + 单号）
        # 方式行可为负（原生 RE2402899：客户多转 0.55，「25 รายได้อื่นๆ」-0.55，凭证 SEQIT 2 贷 0.55），不可为 0
        methods.append(Method(prefix, _money(row.get("amount"), f"method {prefix} amount", positive=True, signed=True),
                              _text(row.get("code"))))
    total = sum((amount for _docnum, amount in invoices), Decimal(0)) - sum((amount for _d, _r, amount in offsets), Decimal(0))
    paid = cash + sum((method.amount for method in methods), Decimal(0))
    if total != paid:
        raise ValueError(f"invoices less offsets {total} != cash + methods {paid}")
    if total < 0:
        # 退给客户：现金（原生 RE0000034 / RE0000036）、转账（RE0000035，方式行负数）；支票 Express 不收负数（Message 13），
        # 服务端不派支票。退款里不能夹正数行
        if cash > 0 or any(method.amount > 0 for method in methods):
            raise ValueError(f"offsets exceed invoices ({total}): every line must pay back")
    elif cash < 0:
        raise ValueError("cash out of range")
    elif paid == 0 and (not offsets or methods):
        raise ValueError("nothing received")
    return Receipt(values["ref_no"], doc_date, values["customer"], values["salesman"], values["department"], invoices,
                   cash, methods, values["user"], total, offsets)


# ── 写前只读 ─────────────────────────────────────────────────────────────────────────────────────


def _str(rec, name: str) -> str:
    try:
        return str(rec[name] or "").strip()
    except (KeyError, dbf.FieldMissingError):
        return ""


def _fields(table) -> set:
    return {name.upper() for name in table.field_names}


def _filtered(table, row: Dict[str, Any]) -> Dict[str, Any]:
    fields = _fields(table)
    return {key: value for key, value in row.items() if key.upper() in fields}


def run_row(account_dir) -> Optional[Dict[str, str]]:
    """ISRUN 里 RE 单据簿那一行（未删）→ ``{prefix, next, department, jnltyp, jnlexp}``；没有 None。"""
    table = _open(Path(account_dir), "ISRUN", dbf.READ_ONLY)
    try:
        for r in S.live_rows(table):
            if _str(r, "DOCTYP") == RUN_DOCTYP:
                try:
                    jnlexp = str(r["JNLEXP"] or "").rstrip()
                except (KeyError, dbf.FieldMissingError):
                    jnlexp = ""
                return {"prefix": _str(r, "PREFIX"), "next": _str(r, "DOCNUM"), "department": _str(r, "DEPCOD"),
                        "jnltyp": _str(r, "JNLTYP"), "jnlexp": jnlexp}
    finally:
        table.close()
    return None


@contextlib.contextmanager
def _artrn(account_dir, field: str = "", values=(), *, live: bool = True):
    """ARTRN 的行：给了 ``field`` 就按索引只取这个字段等于这些值的行（``cdx_lookup``，升序；用不了索引照旧整表读），没给整表读。
    调用方的过滤条件不变，所以结论与整表读一致。``live``：跳过软删行。产出 ``(行, 表)``。"""
    table = _open(Path(account_dir), "ARTRN", dbf.READ_ONLY)
    try:
        found = cdx_lookup.find_many(account_dir, "ARTRN", field, values, deleted=not live) if field else None
        if found is None:
            yield (S.live_rows(table) if live else S.all_rows(table)), table
        else:
            yield cdx_lookup.records(table, [n for numbers in found.values() for n in numbers], live=live), table
    finally:
        table.close()


# 这位客户的收款行不多于这个数就全读（判据与以前一字不差）；多了只读收款日期同一天的（见 :func:`_receipt_rows`）
_FEW_RECEIPTS = 150


def existing(account_dir, receipt: Receipt) -> Optional[str]:
    """同客户、同 YOUREF、没作废的 RE 已写过 → 它的单号（幂等：换电脑重写、回执丢失后重发、重领任务都不写第二张）。"""
    numbers = _receipt_rows(account_dir, receipt)
    if numbers is not None:
        table = _open(Path(account_dir), "ARTRN", dbf.READ_ONLY)
        try:
            return _first_receipt(cdx_lookup.records(table, numbers, live=True), receipt)
        finally:
            table.close()
    with _artrn(account_dir, "CUSCOD", [receipt.customer]) as (rows, _table):
        return _first_receipt(rows, receipt)


def _first_receipt(rows, receipt: Receipt) -> Optional[str]:
    for r in rows:
        if (_str(r, "RECTYP") == RECTYP and _str(r, "CUSCOD") == receipt.customer and _str(r, "YOUREF") == receipt.ref_no
                and _str(r, "DOCSTAT") != CANCELLED):
            return _str(r, "DOCNUM")
    return None


def _receipt_rows(account_dir, receipt: Receipt) -> Optional[List[int]]:
    """要核的 ARTRN 行号：按 Express 的组合索引（``RECTYP+CUSCOD…``）只取这位客户的收款行，不再按客户码读他的全部单据（12-10：NLT 真账
    大客户 4192 行单据，隔网逐行读几十秒）。收款行多过 :data:`_FEW_RECEIPTS` 时只取收款日期同一天的（``RECTYP+CUSCOD+DTOS(DOCDAT)``）：
    重发 / 重领 / 换电脑重写的是同一份载荷、同一个日期；Express 里把已写的收款改了日期之后再重发才会认不出。用不了索引回 ``None``
    （照旧按客户码读）。"""
    base = [("RECTYP", RECTYP), ("CUSCOD", receipt.customer)]
    numbers = cdx_lookup.find_key(account_dir, "ARTRN", base)
    if numbers is None or len(numbers) <= _FEW_RECEIPTS or receipt.doc_date is None:
        return numbers
    same_day = cdx_lookup.find_key(account_dir, "ARTRN", base + [("DTOS(DOCDAT)", receipt.doc_date.strftime("%Y%m%d"))])
    return numbers if same_day is None else same_day


def invoice_state(account_dir, customer: str, docnums, rectyps=None) -> Dict[str, dict]:
    """这几张发票（与抵减单）此刻在账套里的样子：docnum → ``{found, customer, cancelled, rows, remaining, received, orgnum, slmcod,
    depcod}``（只看未删、RECTYP 是要的那种的行）。``rectyps``：单号 → 要的 RECTYP，没给的按发票（RECTYP 3）。"""
    rectyps = rectyps or {}
    wanted = set(docnums)
    out: Dict[str, dict] = {docnum: {"found": False, "rows": 0} for docnum in wanted}
    with _artrn(account_dir, "DOCNUM", sorted(wanted)) as (rows, table):
        has_orgnum = "ORGNUM" in _fields(table)
        for r in rows:
            docnum = _str(r, "DOCNUM")
            if docnum not in wanted or _str(r, "RECTYP") != rectyps.get(docnum, INVOICE_RECTYP):
                continue
            state = out[docnum]
            state["rows"] += 1
            mine = _str(r, "CUSCOD") == customer and _str(r, "DOCSTAT") != CANCELLED
            if state["found"] and not mine:
                continue
            state.update(found=True, customer=_str(r, "CUSCOD"), cancelled=_str(r, "DOCSTAT") == CANCELLED,
                         cash_basis=_str(r, "SRV_VATTYP") == CASH_BASIS_VAT,
                         remaining=_q2(_dec(r["REMAMT"])), received=_q2(_dec(r["RCVAMT"])),
                         orgnum=int(_dec(r["ORGNUM"])) if has_orgnum else 0,
                         slmcod=_str(r, "SLMCOD"), depcod=_str(r, "DEPCOD"))
            if mine:
                state["mine"] = state.get("mine", 0) + 1
    return out


def check_invoices(account_dir, receipt: Receipt) -> Dict[str, dict]:
    """逐张核：在、是这个客户的、没作废、只有一张、当前余额够本次收。任一张不过抛 :class:`Refused`（整单不写），证据带每张的当前余额。"""
    states = _states(account_dir, receipt)
    report, worst = [], ""
    for docnum, _rectyp, amount in receipt.lines():
        state = states[docnum]
        problem = ""
        if not state["found"]:
            problem = "not_found"
        elif state["customer"] != receipt.customer:
            problem = "other_customer"
        elif state["cancelled"]:
            problem = "cancelled"
        elif state.get("mine", 0) > 1:
            problem = "duplicate"
        elif state.get("cash_basis"):
            problem = "cash_basis_vat"
        elif state["remaining"] < amount:
            problem = "short"
        report.append({"docnum": docnum, "amount": f"{amount:.2f}",
                       "remaining": f"{state['remaining']:.2f}" if state["found"] else "", "problem": problem})
        if problem and (worst != ERR_INVOICE_NOT_FOUND):
            worst = ERR_ALREADY_COLLECTED if problem == "short" else ERR_INVOICE_NOT_FOUND
    if worst:
        bad = ", ".join(f"{row['docnum']} {row['problem']} (remaining {row['remaining'] or '-'})"
                        for row in report if row["problem"])
        raise Refused(worst, f"receipt {receipt.ref_no} not written: {bad}",
                      {"kind": "receipt_invoices", "invoices": report})
    return states


def _states(account_dir, receipt: Receipt) -> Dict[str, dict]:
    return invoice_state(account_dir, receipt.customer, receipt.docnums(),
                         {docnum: rectyp for docnum, rectyp, _amount in receipt.lines()})


def plan_methods(account_dir, receipt: Receipt) -> List[Tuple[Method, str]]:
    """每种方式 → 科目（按前缀认，``payment_methods``）；不在 / 没科目 / 冲突 / 科目不能记账抛 :class:`Refused`。"""
    rows = payment_methods.types(account_dir, payment_methods.RECEIPT_TYPES)
    out = []
    for method in receipt.methods:
        account, issue = payment_methods.account_of(rows, method.prefix)
        if not issue and account_rules.chart_account(account_dir, account) is not None \
                and not account_rules.postable_account(account_dir, account):
            issue = "not_postable"
        if issue:
            raise Refused(ERR_RECEIPT_TYPE, f"receipt type {method.prefix!r}: {issue}",
                          {"kind": "receipt_type", "prefix": method.prefix, "code": method.code, "problem": issue,
                           "account": account})
        out.append((method, account))
    return out


def plan_bank(account_dir, methods: List[Tuple[Method, str]]) -> List[Tuple[Method, str]]:
    """要记银行流水的方式 → [(方式, 户头 BNKACC)]：这种方式在 ISRUN 里经 ``SHORTNAM`` 指到 BKMAS 里有的户头（同前缀几行取第一行指到户头的）。
    有要记的而账套没有 BKTRN 表 → :class:`Refused`（整单不写，不留缺流水的单）。"""
    if not methods:
        return []
    accounts = payment_methods.banks(account_dir)
    rows = payment_methods.types(account_dir, payment_methods.RECEIPT_TYPES)
    out = []
    for method, _account in methods:
        bank = next((row["bank"] for row in rows if row["prefix"] == method.prefix and row["bank"] in accounts), "")
        if bank:
            out.append((method, bank))
    if out and not any(path.stem.upper() == BANK_TABLE and path.suffix.upper() == ".DBF"
                       for path in Path(account_dir).iterdir()):
        raise Refused(ERR_BOOK, f"receipt types {[m.prefix for m, _b in out]} go to a bank account but the account set has no "
                                f"{BANK_TABLE}")
    return out


def cash_account(account_dir, receipt: Receipt) -> str:
    if not receipt.cash:
        return ""
    account = account_rules.default_account(account_dir, CASH_SLOT)
    if not account or (account_rules.chart_account(account_dir, account) is not None
                       and not account_rules.postable_account(account_dir, account)):
        raise Refused(ERR_CASH_ACCOUNT, f"cash {receipt.cash} received but the account set has no usable cash account "
                                        f"(ISINFO.{CASH_SLOT} = {account!r})")
    return account


def deposit_account(account_dir, receipt: Receipt) -> str:
    if receipt.deposits() <= 0:
        return ""
    account = account_rules.default_account(account_dir, DEPOSIT_SLOT)
    if not account or (account_rules.chart_account(account_dir, account) is not None
                       and not account_rules.postable_account(account_dir, account)):
        raise Refused(ERR_DEPOSIT_ACCOUNT, f"deposits {receipt.deposits()} taken off but the account set has no usable "
                                           f"deposit account (ISINFO.{DEPOSIT_SLOT} = {account!r})")
    return account


def receivable_account(account_dir, customer: str) -> str:
    account = account_rules.control_account(account_dir, "ARMAS", customer,
                                            account_rules.default_account(account_dir, RECEIVABLE_SLOT))
    if not account:
        raise Refused(ERR_NOT_POSTABLE, f"customer {customer!r} has no receivable account and ISINFO.{RECEIVABLE_SLOT} is empty")
    return account


def _missing_tables(account_dir) -> List[str]:
    present = {path.stem.upper() for path in Path(account_dir).iterdir() if path.suffix.upper() == ".DBF"}
    return [name for name in REQUIRED_TABLES if name not in present]


def _next_docnum(account_dir, run: Dict[str, str]) -> Tuple[str, str]:
    """(本张单号, 写完后 ISRUN.DOCNUM 该记的下一个号)。单号 = 前缀 + ISRUN 的下一个号；账套里已有（含软删行，号用过就是用过了）就往后跳。

    判占用走发号水位（``docno.counter_number``，12-04 方案 F：只读上次之后新增的行 + 索引里未删行，结论与整表读一致）。"""
    prefix, current = run["prefix"], run["next"]
    if not prefix or not current.isdigit():
        raise Refused(ERR_BOOK, f"ISRUN RE row has no usable running number (prefix {prefix!r}, next {current!r})")
    found = docno.counter_number(account_dir, "ARTRN", prefix, current, fits=lambda docnum: _bytes(docnum) <= _WIDTH["docnum"])
    if found is None:
        raise Refused(ERR_BOOK, f"no free RE number after {prefix}{current}")
    return found


# ── 写 ──────────────────────────────────────────────────────────────────────────────────────────


@dataclass
class _Plan:
    receipt: Receipt
    run: Dict[str, str]
    methods: List[Tuple[Method, str]]
    cash_acc: str
    ar_acc: str
    states: Dict[str, dict]
    salesman: str
    department: str
    userid: str
    bank: List[Tuple[Method, str]] = field(default_factory=list)   # 要记银行流水的方式与户头（plan_bank）
    deposit_acc: str = ""                                            # 抵了定金时借方的定金科目（deposit_account）


@S.entry("write_receipt", write=True)   # 写单入口（ADR-029）：整张单同一份大表只读一次，写盘时清空
def write_receipt(payload: Dict[str, Any], account_dir, *, userid: str = S.PEARNLY_USERID, depcod: str = "",
                  allowed_sets: tuple = ALLOWED_ACCOUNT_SETS, selected_dir: str = "",
                  expected_company: str = "", index_batch=None) -> DbfWriteResult:
    """把一张收款单写进账套（共享增量写，``shared_write``）。写前核不过整单不写；写到一半失败或读回不符按撤销日志撤回，绝不留半张
    （撤回留下带删除标记的行与用掉的单号，同 Express 作废）。调用方（worker）已持 ``PEARNLY.LCK``。``index_batch`` 不再用（不重建索引），
    留着与别的写路同一个调用口。"""
    clock = StepClock("receipt")
    try:
        receipt = parse(payload, allowed=allowed_sets)
    except ValueError as exc:
        return DbfWriteResult(False, error_code=ERR_VALIDATION, error=f"PAYLOAD_INVALID: {exc}")
    account_dir = Path(account_dir)
    ambiguous = S.path_ambiguity(account_dir) or S.path_ambiguity(selected_dir)
    if ambiguous:
        return DbfWriteResult(False, error_code=ERR_ACCOUNT_DIR,
                              error=f"账套路径不完整,系统会把落点改写成 {ambiguous!r}(原值 {str(account_dir)!r})")
    if not S.account_dir_allowed(account_dir, selected_dir):
        return DbfWriteResult(False, error_code=ERR_ACCOUNT_DIR,
                              error=f"write target {account_dir} != selected account dir {selected_dir!r}")
    co_ok, co_reason = account_company_matches(account_dir, expected_company)
    if not co_ok:
        return DbfWriteResult(False, error_code=ERR_COMPANY, error=co_reason)
    missing = _missing_tables(account_dir)
    if missing:
        return DbfWriteResult(False, error_code=ERR_BOOK, error=f"account set has no {', '.join(missing)}")
    if payload.get("respect_period_lock") and fiscal_period.locked(account_dir, receipt.doc_date):
        return DbfWriteResult(False, error_code=fiscal_period.ERR_PERIOD_LOCKED,
                              error=f"accounting period of {receipt.doc_date} is locked in Express")
    # 写过了：回原号，一行不写。放在核发票之前：已写的那张已经把余额收掉，再核会误报「已被收清」
    done = existing(account_dir, receipt)
    if done:
        log.info("receipt %s already written as %s, not written again", receipt.ref_no, done)
        states = _states(account_dir, receipt)
        return DbfWriteResult(True, docnum=done, skipped=True, party_code=receipt.customer,
                              receipt=_receipt_result(done, receipt, states, after=False))
    try:
        if not master_create._code_exists(account_dir, "ARMAS", "CUSCOD", receipt.customer):
            raise Refused(ERR_CUSTOMER, f"customer {receipt.customer!r} is not in Express")
        run = run_row(account_dir)
        if run is None:
            raise Refused(ERR_BOOK, "the account set has no receipt (RE) book in ISRUN")
        methods = plan_methods(account_dir, receipt)
        bank = plan_bank(account_dir, methods)
        cash_acc = cash_account(account_dir, receipt)
        ar_acc = receivable_account(account_dir, receipt.customer)
        deposit_acc = deposit_account(account_dir, receipt)
        states = check_invoices(account_dir, receipt)
    except Refused as exc:
        return DbfWriteResult(False, error_code=exc.code, error=str(exc), evidence=exc.evidence)
    first = states[receipt.invoices[0][0]]
    plan = _Plan(receipt, run, methods, cash_acc, ar_acc, states,
                 salesman=receipt.salesman or first.get("slmcod", ""),
                 department=receipt.department or run.get("department", "") or depcod,
                 userid=_userid(receipt.user, userid), bank=bank, deposit_acc=deposit_acc)
    clock.lap("checks")
    try:
        docnum, gl_rows, ops, notes = _ops(account_dir, plan)
    except _WriteError as exc:   # 计划时发现发票已不在（刚被删 / 改了客户）：一个字节没写
        return DbfWriteResult(False, error_code=_error_code(exc), error=str(exc), evidence=exc.evidence)
    since = _table_sizes(account_dir, _VERIFY_TABLES + ((BANK_TABLE,) if plan.bank else ()))
    missing_since = W.heads_since(account_dir)
    repair_since = W.repair_window(account_dir)   # Express 丢行自动补齐的起点（写后排一次）
    clock.lap("plan")
    # 探占用紧挨着写（12-03 NLT）。Express 开着单据窗口（共享打开这些表）照写：共享增量写与 Express 同一套锁（VFP 锁方案，锁表头追加、
    # 锁行改），写完再核写入时段内别人新存的凭证（:func:`express_unbalanced`）。只有被独占打开（重算、期末结账、重建索引、PACK 这类
    # 维护动作）才一个字节不动、按「等账套」回报（12-03 照写）
    started = time.monotonic()
    held = account_lock.exclusive_tables(account_dir, W.tables(ops))
    if held:
        clock.log(docnum, "exclusive_open")
        return DbfWriteResult(False, error_code=ERR_WAITING_LOCK,
                              error=f"the account set is held exclusively in Express ({','.join(held)}), nothing touched")
    try:
        applied = W.apply(account_dir, ops)
    except W.Conflict as exc:   # 写的同时别人刚改了单号 / 这张发票：已撤回，稍后再写
        clock.log(docnum, "changed_meanwhile")
        W.repair_after_undo(account_dir, repair_since)
        return DbfWriteResult(False, error_code=ERR_WAITING_LOCK,
                              error=f"the account set changed while writing ({exc}), nothing kept")
    except W.RunnerMissing as exc:
        return DbfWriteResult(False, error_code=ERR_REINDEX_UNAVAILABLE, error=str(exc))
    except W.ApplyError as exc:
        if not exc.undone and not exc.timeout and W.finish_undo(account_dir, W.tables(ops), exc.folder):
            exc.undone = True   # 同 ``shared_write.commit``：被独占挡住没撤完的，放开后撤完
        clock.log(docnum, "rolled_back" if exc.undone else "undo_incomplete")
        log.error("receipt write failed (%s): %s", "undone" if exc.undone else "UNDO INCOMPLETE", exc)
        if exc.undone:
            W.repair_after_undo(account_dir, repair_since)
        return DbfWriteResult(False, error_code=ERR_WRITE if exc.undone else ERR_UNDO_INCOMPLETE, error=str(exc))
    written = time.monotonic() - started
    clock.lap("write")
    if written > W.SLOW_SECONDS:
        log.warning("[shared-write] slow: receipt %s probe-to-written %.2fs (limit %.0fs)", docnum, written, W.SLOW_SECONDS)
    def check() -> None:
        _verify(account_dir, docnum, plan, gl_rows, since, _by_table(applied.appended))
        clock.lap("verify")
        _verify_index(account_dir, cdx_reindex.TAG_AR_DOCNUM, docnum, shared=True)
        clock.lap("index_check")
        W.check_unique(account_dir, ops, applied)

    try:
        W.read_back(account_dir, W.tables(ops), check)   # 刚写完就被 Express 占着的，等它放开再读，不撤一半（同别的直写路径）
    except W.NumberTaken as exc:   # 写的同时别人用了同一个单号：撤回，稍后重写时重新取号
        undone = W.undo(applied, account_dir, W.tables(ops), exc)
        clock.log(docnum, "number_taken" if undone else "undo_incomplete")
        if not undone:
            log.error("receipt %s: number taken meanwhile and the undo did not finish", docnum)
            return DbfWriteResult(False, error_code=ERR_UNDO_INCOMPLETE, error=f"{exc}, undo failed")
        W.repair_after_undo(account_dir, repair_since)
        return DbfWriteResult(False, error_code=ERR_WAITING_LOCK,
                              error=f"the receipt number was used by another writer meanwhile ({exc}), nothing kept")
    except Exception as exc:  # 读回不符 / 索引查不到：按撤销日志撤回（不整表覆盖）
        clock.lap("failed_step")
        undone = W.undo(applied, account_dir, W.tables(ops), exc)
        clock.log(docnum, "rolled_back" if undone else "undo_incomplete")
        log.exception("receipt readback failed, %s", "undone" if undone else "UNDO INCOMPLETE")
        if undone:
            W.repair_after_undo(account_dir, repair_since)
        return DbfWriteResult(False, error_code=_error_code(exc) if undone else ERR_UNDO_INCOMPLETE, error=str(exc),
                              evidence=exc.evidence if isinstance(exc, _WriteError) else None)
    applied.close()
    # 写成、丢掉撤销日志之后：核对与排补齐出任何错只记日志，单已写成（code review 1204 第 9 条）
    try:
        others = express_unbalanced(account_dir, since.get("GLJNLIT", 0), set(_by_table(applied.appended).get("GLJNLIT", ())))
        clock.lap("others_check")
        if others:
            log.warning("[shared-write] vouchers saved meanwhile do not balance: %s", others)
            notes = {**(notes or {}), NOTE_EXPRESS_UNBALANCED: others}
        mine = {table.upper(): set(numbers) for table, numbers in _by_table(applied.appended).items()}
        missing = W.express_missing(account_dir, missing_since, mine)
        W.schedule_repair(account_dir, repair_since, mine)
        if missing:   # 写入时段内别人新存的单分录整张缺了（Express 抢索引 / 表头锁只试一次）：只报，不动它的单
            log.warning("[shared-write] documents saved meanwhile have no journal lines: %s", missing)
            notes = {**(notes or {}), W.NOTE_EXPRESS_NO_LINES: missing}
    except Exception:
        log.exception("receipt %s: after-write checks failed; the receipt itself stands", docnum)
    clock.log(docnum, "ok")
    return DbfWriteResult(True, docnum=docnum, party_code=receipt.customer, notes=notes or None,
                          receipt=_receipt_result(docnum, receipt, states, after=True))


# 写入时段内别人（Express）新存的凭证借贷不平（12-03 照写）：随回执 ``notes.express_unbalanced = ["凭证号: 借 x 贷 y", …]`` 回云端。
# 我们这笔照常成功（已读回核对）；不平的单要人在 Express 里看（11-12 实验：Express 抢 GLJNLIT 表头锁被拒时会少存一行）。
NOTE_EXPRESS_UNBALANCED = "express_unbalanced"   # 同 shared_write.NOTE_EXPRESS_UNBALANCED（合同测试按这个常量对服务端）
_RECHECK_SECONDS = 5.0   # Express 存一张单分几次锁追加分录：刚好读在半中间会暂时不平，等一下再读一次


def express_unbalanced(account_dir, since: int, ours, *, recheck: float = _RECHECK_SECONDS) -> List[str]:
    """同 :func:`shared_write.express_unbalanced`（A 层通用，所有直写路径共用；这里保留收款原来的调用口）。"""
    return W.express_unbalanced(account_dir, since, ours, recheck=recheck)

def _userid(user: str, fallback: str) -> str:
    """单头录入人：载荷 ``user``（录这笔收款的人）按 cp874 截 8 字节；没给用这台电脑的录入人（``writer_id``）。"""
    raw = str(user or "").strip().encode("cp874", "replace")[:_WIDTH["user"]]
    text = raw.decode("cp874", "replace").strip()
    return text or fallback


def _receipt_result(docnum: str, receipt: Receipt, states: Dict[str, dict], *, after: bool) -> dict:
    """回执 ``meta.receipt``：``{docnum, invoices: [{docnum, remaining_after}]}``（``after``：这次刚收过，余额扣掉本次）。抵减单同列在
    ``invoices`` 里（服务端按单号改快照，不分类型）。"""
    rows = []
    for invoice, _rectyp, amount in receipt.lines():
        remaining = states.get(invoice, {}).get("remaining", Decimal(0))
        rows.append({"docnum": invoice, "remaining_after": f"{_q2(remaining - amount) if after else remaining:.2f}"})
    return {"docnum": docnum, "invoices": rows}


def _ops(account_dir: Path, plan: _Plan) -> Tuple[str, List[Tuple[str, str, str, Decimal]], list, dict]:
    """这张收款要动的行算成操作清单（``shared_write``，不写盘）→ (单号, 凭证分录, 清单, notes)。

    行与值逐字段同原生（以前 ``_write_all`` 直接写的那些）；顺序：先比对后改 ISRUN 取号（同 Express 保存那一刻才取号，别人刚取过就
    整批不写），再追加单头、比对后改被收发票的余额、追加收款明细与方式行、凭证、GLBAL 标待重算、银行流水，最后按增量加月桶与客户余额。"""
    from . import dbf_sales

    receipt, run = plan.receipt, plan.run
    docdat = receipt.doc_date
    since = W.row_count(account_dir, "ARTRN")
    docnum, following = _next_docnum(account_dir, run)
    received = sum((method.amount for method, _acc in plan.methods), Decimal(0))
    first = plan.states[receipt.invoices[0][0]]
    ops: list = [_run_swap(account_dir, following)]
    if since is not None:   # 本单号唯一（12-04 撞号）：取号之后别人新存的同号单在持锁段、读回各核一次，撞上撤回、重写时重新取号
        ops.append(W.Unique("ARTRN", "DOCNUM", docnum, since))
    ops.append(W.Append("ARTRN", {
        "RECTYP": RECTYP, "DOCNUM": docnum, "DOCDAT": docdat, "DEPCOD": plan.department, "SLMCOD": plan.salesman,
        "CUSCOD": receipt.customer, "YOUREF": receipt.ref_no, "DUEDAT": docdat, "BILNUM": BILNUM,
        "NETAMT": float(receipt.total), "IVCAMT": float(receipt.total), "CSHRCV": float(receipt.cash),
        "CHQRCV": float(received), "CHQPAS": float(received), "INTRCV": 0.0, "RCVAMT": 0.0, "REMAMT": 0.0,
        "CMPLAPP": "Y", "CMPLDAT": docdat, "DOCSTAT": DOCSTAT if receipt.moves_money() else DOCSTAT_SETTLED,
        "SRV_VATTYP": SRV_VATTYP,
        "ORGNUM": int(first.get("orgnum") or 0), "USERID": plan.userid, "CHGDAT": _dt.date.today(),
    }))
    # 被收的发票与被抵的单：余额减本次，收清的标完成（原生 CMPLAPP Y + CMPLDAT 收款日），没收清的不动这两栏
    amounts = {docno: (rectyp, amount) for docno, rectyp, amount in receipt.lines()}
    with _artrn(account_dir, "DOCNUM", sorted(amounts)) as (rows, _head):
        for rec in rows:
            docno = _str(rec, "DOCNUM")
            if docno not in amounts or _str(rec, "RECTYP") != amounts[docno][0] or _str(rec, "CUSCOD") != receipt.customer \
                    or _str(rec, "DOCSTAT") == CANCELLED:
                continue
            amount = amounts.pop(docno)[1]
            remaining = _q2(_dec(rec["REMAMT"]) - amount)
            changes = {"RCVAMT": (rec["RCVAMT"], float(_q2(_dec(rec["RCVAMT"]) + amount))),
                       "REMAMT": (rec["REMAMT"], float(remaining))}
            if remaining == 0:
                changes["CMPLAPP"] = (rec["CMPLAPP"], "Y")
                changes["CMPLDAT"] = (rec["CMPLDAT"], docdat)
            ops.append(W.Swap("ARTRN", W.recno(rec), changes))
    if amounts:
        raise _WriteError(f"invoices vanished while writing: {sorted(amounts)}", ERR_VERIFY,
                          {"kind": "receipt_invoices", "missing": sorted(amounts)})
    ops += [W.Append("ARRCPIT", {"RCPNUM": docnum, "DOCNUM": invoice, "RECTYP": rectyp, "RCVAMT": float(amount), "VATAMT": 0.0},
                     native=False) for invoice, rectyp, amount in receipt.lines()]
    ops += [W.Append("ARRCPCQ", {"RCPNUM": docnum, "CHQNUM": payment_methods.line_number(method.prefix, docnum),
                                 "RCVAMT": float(method.amount)}, native=False) for method, _acc in plan.methods]
    gl_rows = journal_rows(plan)
    if gl_rows:  # 全抵：原生没有凭证（29 / 29）
        descrp = description(account_dir, run.get("jnlexp", ""), receipt.customer)
        journal = _open(account_dir, "GLJNL", dbf.READ_ONLY)
        try:
            ops.append(W.Append("GLJNL", S.journal_stamp(journal, {
                "JNLTYP": run.get("jnltyp") or JNLTYP, "VOUDAT": docdat, "VOUCHER": docnum, "DESCRP": descrp, "TRNSTAT": "P",
                "DOCSTAT": "N", "CREBY": S.PEARNLY_USERID}, userid=plan.userid), native=False))  # 稽核栏照原生（``dbf_schema.journal_stamp``）
        finally:
            journal.close()
        departmental = _department_accounts(account_dir) if plan.department else frozenset()
        written = [_gl_line(docnum, seqit, docdat, acc, descrp, side, amount, plan.department, departmental)
                   for seqit, acc, side, amount in gl_rows]
        entries = _open(account_dir, "GLJNLIT", dbf.READ_ONLY)
        try:
            ops += [W.Append("GLJNLIT", S.journal_stamp(entries, line)) for line in written]
        finally:
            entries.close()
        ops += glbal_mark.ops(account_dir, written)  # 科目余额对应格标待重算（照 Express 原生，11-12）
    ops += _bank_ops(account_dir, plan, docnum)
    notes: dict = {}
    if receipt.receivable():  # 只有减项单、正好抵平：原生 ARBAL、ARMAS 都不动
        arbal, notes = dbf_sales.arbal_ops(account_dir, receipt.customer, receipt.doc_date, BALANCE_BUCKET, receipt.receivable())
        ops += arbal + master_create.party_balance_ops(account_dir, "ARMAS", receipt.customer, -receipt.receivable())
    return docnum, gl_rows, ops, notes
def journal_rows(plan: _Plan) -> List[Tuple[str, str, str, Decimal]]:
    """凭证分录 [(SEQIT, 科目, 借贷, 金额)]：SEQIT 2 现金与各方式按（科目, 借贷）合并、按科目排（原生多方式的 RE 分录行按科目升序，
    与方式行的先后无关：RE2402979 TX 行在前、分录 1112-01 在前；RE2402889 DC / AP / TF 三行分录 4100-04、5220-02、5390-01），
    负的方式行（多收的零头记其他收入等，原生 RE2402899）记贷方；抵了定金另有 SEQIT 4 借定金科目；最后 SEQIT 6 贷应收合计（净额 + 定金）。冲掉的应收为 0 没有凭证，回空。
    净额 < 0 退现金（原生 RE0000034）：现金贷方、应收借方，金额正数。"""
    if not plan.receipt.moves_money():
        return []
    merged: Dict[Tuple[str, str], Decimal] = {}
    if plan.receipt.cash:
        merged[(plan.cash_acc, S.TRNTYP_DEBIT if plan.receipt.cash > 0 else S.TRNTYP_CREDIT)] = abs(plan.receipt.cash)
    for method, acc in plan.methods:
        side = S.TRNTYP_DEBIT if method.amount > 0 else S.TRNTYP_CREDIT
        merged[(acc, side)] = merged.get((acc, side), Decimal(0)) + abs(method.amount)
    rows = [(SEQIT_RECEIVED, acc, side, amount) for (acc, side), amount in sorted(merged.items())]
    if plan.receipt.deposits():
        rows.append((SEQIT_DEPOSIT, plan.deposit_acc, S.TRNTYP_DEBIT, plan.receipt.deposits()))
    owed = plan.receipt.receivable()
    if not owed:
        return rows  # 应收不动（定金退现金正好冲成 0）：只有现金 / 方式与定金两边
    return rows + [(SEQIT_RECEIVABLE, plan.ar_acc, S.TRNTYP_CREDIT if owed > 0 else S.TRNTYP_DEBIT, abs(owed))]


def _armas_padded(account_dir, customer: str, names) -> Optional[Dict[str, str]]:
    """客户档这一行几栏的定宽原值（同 ``payment_methods.lookup_padded``）：按 CUSCOD 索引只读这一行，用不了索引照旧整表读。"""
    found = cdx_lookup.find(account_dir, "ARMAS", "CUSCOD", customer)
    if found is None:
        return payment_methods.lookup_padded(account_dir, "ARMAS", "CUSCOD", customer, names)
    table = _open(Path(account_dir), "ARMAS", dbf.READ_ONLY)
    try:
        for rec in cdx_lookup.records(table, found):
            if _str(rec, "CUSCOD") == customer:
                return payment_methods.padded(table, rec, names)
    finally:
        table.close()
    return None


def description(account_dir, jnlexp: str, customer: str) -> str:
    """凭证摘要：单据簿 RE 行的 ``JNLEXP`` 按这位客户算出、截到 50 字节（GLJNL / GLJNLIT.DESCRP C(50)）。"""
    from .pos_journal import fit

    armas = _armas_padded(account_dir, customer,
                                          ("CUSCOD", "PRENAM", "CUSNAM", "CUSNAM2")) or {}
    text = payment_methods.journal_text(jnlexp, {"ARMAS": armas})
    return fit(text, 50).rstrip(" ")


def _run_swap(account_dir: Path, following: str):
    """ISRUN 单据簿 RE 行的下一个号：比对后改（runner 锁行、锁内重读，还是读到的那个号才换成 ``following``）。"""
    table = _open(account_dir, "ISRUN", dbf.READ_ONLY)
    try:
        for r in S.live_rows(table):
            if _str(r, "DOCTYP") == RUN_DOCTYP:
                return W.Swap("ISRUN", W.recno(r), {"DOCNUM": (r["DOCNUM"], following)})
    finally:
        table.close()
    raise Refused(ERR_BOOK, "the account set has no receipt (RE) book in ISRUN")


def bank_name(account_dir, customer: str) -> str:
    """银行流水的户名：客户档 PRENAM 与 CUSNAM 去掉两头空格、有前缀名时中间用不换行空格（\xa0）连，截到 50 字节
    （原生 NLTTEST：没有前缀名的 2208 行 = CUSNAM，有前缀名的 13 行 = PRENAM + \xa0 + CUSNAM；其余 44 行是客户后来改了名）。"""
    from .pos_journal import fit

    armas = _armas_padded(account_dir, customer, ("PRENAM", "CUSNAM")) or {}
    text = "\xa0".join(part for part in (armas.get("PRENAM", "").strip(), armas.get("CUSNAM", "").strip()) if part)
    return fit(text, BANK_NAME_WIDTH).rstrip(" ")


def bank_row(*, docnum: str, docdat, prefix: str, bank: str, amount: Decimal, customer: str, name: str, department: str,
             userid: str, chgdat) -> Dict[str, Any]:
    """一行银行流水（BKTRN），逐字段照原生（NLTTEST 2265 行 bR）：类型 bR、户头 = 方式的 SHORTNAM、CHQNUM = 方式行编号（同 ARRCPCQ）、
    TRNDAT = CHQDAT = GETDAT = 收款日、客户与户名、部门同单头、AMOUNT = NETAMT = 这种方式的金额、CHQSTAT 19、JNLTRNTYP 0、REFDOC ``~``、
    VOUCHER = 收款单号、USERID / CHGDAT 同单头；其余栏（银行、分行、手续费、税、存入日、备注……）原生都空，不写。"""
    return {"BKTRNTYP": BANK_TRNTYP, "TRNDAT": docdat, "CHQNUM": payment_methods.line_number(prefix, docnum), "CHQDAT": docdat,
            "CUSCOD": customer, "NAME": name, "DEPCOD": department, "GETDAT": docdat, "AMOUNT": float(amount),
            "NETAMT": float(amount), "CHQSTAT": BANK_CHQSTAT, "BNKACC": bank, "JNLTRNTYP": BANK_JNLTRNTYP,
            "REFDOC": BANK_REFDOC, "VOUCHER": docnum, "USERID": userid, "CHGDAT": chgdat}


def _bank_ops(account_dir: Path, plan: _Plan, docnum: str) -> list:
    """有方式指到户头时每种方式追加一行银行流水（照原生逐字段，见 :func:`bank_row`）。"""
    if not plan.bank:
        return []
    receipt = plan.receipt
    name = bank_name(account_dir, receipt.customer)
    return [W.Append(BANK_TABLE, bank_row(
        docnum=docnum, docdat=receipt.doc_date, prefix=method.prefix, bank=bank, amount=method.amount,
        customer=receipt.customer, name=name, department=plan.department, userid=plan.userid,
        chgdat=_dt.date.today())) for method, bank in plan.bank]


def _table_sizes(account_dir: Path, names=_VERIFY_TABLES) -> Dict[str, int]:
    sizes = {}
    for name in names:
        table = _open(account_dir, name, dbf.READ_ONLY)
        try:
            sizes[name] = len(table)
        finally:
            table.close()
    return sizes


def _by_table(appended) -> Dict[str, List[int]]:
    out: Dict[str, List[int]] = {}
    for table, number in appended:
        out.setdefault(table.upper(), []).append(number)
    return out


def _verify(account_dir: Path, docnum: str, plan: _Plan, gl_rows, since: Dict[str, int],
            written: Optional[Dict[str, List[int]]] = None) -> None:
    """读回：单头一行（RECTYP 9、金额栏）、发票行与方式行与要写的一致、凭证与要写的一致且借贷平、发票余额扣对了。不符抛写盘错误（按撤销日志撤回）。"""
    receipt = plan.receipt

    def fail(what, table):
        raise _WriteError(f"receipt {docnum}: {what}", ERR_VERIFY,
                          {"kind": "readback_verify", "table": table, "docnum": docnum})

    def appended(name, key):
        table = _open(account_dir, name, dbf.READ_ONLY)
        try:
            # 这次追加的行号（APPLY 回报）：只读这几行；没有就照旧从写前行数往后整表读
            source = cdx_lookup.records(table, written[name]) if written and name in written else S.live_rows(table)
            return [{f: r[f] for f in table.field_names} for r in source
                    if dbf.recno(r) >= since.get(name, 0) and str(r[key] or "").strip() == docnum]
        finally:
            table.close()

    heads = appended("ARTRN", "DOCNUM")
    received = sum((method.amount for method, _acc in plan.methods), Decimal(0))
    if (len(heads) != 1 or str(heads[0]["RECTYP"]).strip() != RECTYP or _q2(heads[0]["IVCAMT"]) != receipt.total
            or _q2(heads[0]["CSHRCV"]) != receipt.cash or _q2(heads[0]["CHQRCV"]) != received
            or str(heads[0]["CUSCOD"]).strip() != receipt.customer):
        fail(f"header rows {heads!r}", "ARTRN")
    got = sorted((str(r["DOCNUM"]).strip(), str(r["RECTYP"]).strip(), _q2(r["RCVAMT"])) for r in appended("ARRCPIT", "RCPNUM"))
    if got != sorted(receipt.lines()):
        fail(f"invoice lines {got}", "ARRCPIT")
    got = sorted((str(r["CHQNUM"]).strip(), _q2(r["RCVAMT"])) for r in appended("ARRCPCQ", "RCPNUM"))
    if got != sorted((payment_methods.line_number(method.prefix, docnum), method.amount) for method, _acc in plan.methods):
        fail(f"method lines {got}", "ARRCPCQ")
    got = sorted((str(r["SEQIT"]).strip(), str(r["ACCNUM"]).strip(), str(r["TRNTYP"]).strip(), _q2(r["AMOUNT"]))
                 for r in appended("GLJNLIT", "VOUCHER"))
    if got != sorted(gl_rows):
        fail(f"journal lines {got} differ from {sorted(gl_rows)}", "GLJNLIT")
    debit = sum((amount for _s, _a, side, amount in got if side == S.TRNTYP_DEBIT), Decimal(0))
    credit = sum((amount for _s, _a, side, amount in got if side != S.TRNTYP_DEBIT), Decimal(0))
    receivable = sum(((amount if side != S.TRNTYP_DEBIT else -amount) for seqit, _a, side, amount in got
                      if seqit == SEQIT_RECEIVABLE), Decimal(0))
    if debit != credit or receivable != receipt.receivable():
        fail(f"journal not balanced {debit} / {credit} (receivable {receivable})", "GLJNLIT")
    if plan.bank:
        got = sorted((str(r["BKTRNTYP"]).strip(), str(r["BNKACC"]).strip(), str(r["CHQNUM"]).strip(), _q2(r["AMOUNT"]))
                     for r in appended(BANK_TABLE, "VOUCHER"))
        if got != sorted((BANK_TRNTYP, bank, payment_methods.line_number(method.prefix, docnum), method.amount)
                         for method, bank in plan.bank):
            fail(f"bank lines {got}", BANK_TABLE)
    now = _states(account_dir, receipt)
    for invoice, _rectyp, amount in receipt.lines():
        if now[invoice].get("remaining") != _q2(plan.states[invoice]["remaining"] - amount):
            fail(f"invoice {invoice} remaining {now[invoice].get('remaining')}", "ARTRN")


__all__ = ["DIRECTION", "ERR_ALREADY_COLLECTED", "ERR_CASH_ACCOUNT", "ERR_DEPOSIT_ACCOUNT", "ERR_INVOICE_NOT_FOUND", "ERR_RECEIPT_TYPE",
           "REFUSALS", "Receipt", "Refused", "bank_name", "bank_row", "check_invoices", "existing", "parse", "plan_bank", "run_row", "write_receipt"]
