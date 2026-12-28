# -*- coding: utf-8 -*-
"""服务品进项税口径（APTRN.SRV_VATTYP）按这本账套的历史定（10-29）。

规则是服务端共用写账规则 ``pearnly_core.express_rules.push.service_vat`` 的副本（CC 桌面版不依赖服务端包），
``tests/test_companion_contract.py`` 逐例比对两边结果一致；改规则两边一起改。

历史：本账套 APTRN 里 Express 的人录的赊购单（RECTYP 3、价格类型 1 / 2、没作废、不是 Pearnly 写的），按供应商记口径
``1`` / ``2``。只读几栏的原始字节（不经 dbf 库逐行解析）；按「账套路径 + 表头」缓存，表只往后追加时只读新增的行
（写一张单要查一次，网络盘上的大表不整表重读）；表头变了、行数变少（PACK）就整表重读。Express 里改动旧单的口径不会
反映进缓存，直到 CC 重启——历史只用来定「一贯哪一种」，个别旧单改动不改变结论。
"""
from __future__ import annotations

import struct
import threading
from pathlib import Path
from typing import Dict, Iterable, Optional, Tuple

from . import writer_id
from . import dbf_schema as S
from .dbf_schema import PEARNLY_USERID

# ── 规则（与共用写账规则同一份，见文件头）────────────────────────────────────────
ACCRUAL = "1"   # เกณฑ์สิทธิ
CASH_BASIS = "2"  # เกณฑ์เงินสด
NO_VAT = "-"
VALUES = (ACCRUAL, CASH_BASIS)
OPTIONS = {"accrual": ACCRUAL, "cash_basis": CASH_BASIS}
CHOICE_CODE = "SERVICE_VAT_BASIS_CHOICE"
PAYLOAD_KEY = "srv_vattyp"
NO_HISTORY = "0"
# 口径 2 的进项税借方：账套设置里的「未到期进项税」(ภาษีซื้อยังไม่ถึงกำหนด) 科目（原生 6,690 行挂这里，10-30）
DEFERRED_VAT_SLOT = "ACCNUM28"  # 随供应商主档上报：读过、这家没有历史（没有这个键 = 旧版没读）
# 销项口径 2 的税贷方：账套设置里的「未到期销项税」(ภาษีขายยังไม่ถึงกำหนด) 科目（11-12 晚 S 盘副本 136 套：税额 > 0 的口径 2 销项单
# 4124 张税那一行贷 ACCNUM27、3 张贷 ACCNUM10；开单不写销项税记录 5095 / 46 张、单头 VATDAT 空 5141 / 5141；口径 1 对照：贷 ACCNUM10、写记录）
DEFERRED_OUTPUT_VAT_SLOT = "ACCNUM27"


def for_sale(payload, *, has_vat: bool, service: bool) -> str:
    """一张销货单写进 Express 的 SRV_VATTYP：载荷表头 ``srv_vattyp`` 给了 2（收付实现）且这张单有税、有服务品 → 2；
    其余照旧（有税 1、没税 -，同以前写死的值）。口径由服务端按客户档的 ``srv``（``customer_report``）定或在引导卡上问一次。"""
    if not has_vat:
        return NO_VAT
    if service and chosen_value((payload or {}).get(PAYLOAD_KEY)) == CASH_BASIS:
        return CASH_BASIS
    return ACCRUAL


def verdict(values: Iterable[str]) -> str:
    seen = {str(value or "").strip() for value in values or ()}
    return "".join(value for value in VALUES if value in seen)


def book_verdict(suppliers: Iterable[str]) -> str:
    return verdict("".join(str(item or "") for item in suppliers or ()))


def chosen_value(code) -> str:
    code = str(code or "").strip()
    return code if code in VALUES else OPTIONS.get(code, "")


def basis(*, has_vat: bool, cash: bool, service: bool, supplier: str = "", book: str = "",
          chosen: str = "") -> Optional[str]:
    if not has_vat:
        return NO_VAT
    if cash or not service:
        return ACCRUAL
    supplier, book = verdict(supplier), verdict(book)
    if supplier:
        decided = supplier if len(supplier) == 1 else ""
    else:
        decided = book if len(book) == 1 else ""
    return decided or chosen_value(chosen) or None


# ── 读历史 ──────────────────────────────────────────────────────────────────
_FIELDS = ("RECTYP", "SUPCOD", "CUSCOD", "FLGVAT", "SRV_VATTYP", "DOCSTAT", "USERID", "DOCNUM")
_CREDIT = "3"  # 赊购单 / 赊销单（APTRN / ARTRN 的 RECTYP 同为 3）
_CASH_SALE = "1"  # 现销单（ARTRN，`dbf_schema.SALES_RECTYP`）
# 随客户主档上报的键：这家在本账套的现销单张数（12-28 D-199，服务端按它推荐「散客记到哪个客户档」）；没有这个键 = 旧版没读，或没读全
CASH_KEY = "cash"
CC_SOLD = "\0cc"  # 计数里 CC 自己写的、作废了的归在这一格：不拿来推荐，但说明这本账套有过现销
PURCHASE = ("APTRN", "SUPCOD")  # 进项：按供应商
SALES = ("ARTRN", "CUSCOD")  # 销项：按客户（11-12 晚，同一套规则）
_lock = threading.Lock()
# 表的路径 → (表头签名, 已读行数, {对方: {口径}}, {客户: 现销单张数})；进项那张表的末项恒空
_cache: Dict[str, Tuple[tuple, int, Dict[str, set], Dict[str, int]]] = {}


def _table(account_dir, name: str = "APTRN") -> Optional[Path]:
    for cand in (f"{name}.DBF", f"{name.lower()}.dbf"):
        path = Path(account_dir) / cand
        if path.is_file():
            return path
    return None


def _aptrn(account_dir) -> Optional[Path]:
    return _table(account_dir, "APTRN")


def _layout(head: bytes, f) -> Tuple[tuple, int, int, int, dict]:
    count, hlen, rlen = struct.unpack("<IHH", head[4:12])
    f.seek(32)
    fields, off = {}, 1
    raw = f.read(max(hlen - 32, 0))
    for pos in range(0, len(raw), 32):
        if raw[pos] == 0x0D:
            break
        name = raw[pos:pos + 11].split(b"\0")[0].decode("ascii", "replace").upper()
        size = raw[pos + 16]
        if name in _FIELDS:
            fields[name] = (off, size)
        off += size
    return (hlen, rlen, tuple(sorted(fields.items()))), count, hlen, rlen, fields


BLOCK_BYTES = 4 * 1024 * 1024   # 一块 4 MB 顺序读（同 ``dbf_schema.block_rows``；12-11：以前一次 2000 行 ≈ 0.85 MB，大账套往返多 5 倍）


def blocks(f, start: int, count: int, hlen: int, rlen: int):
    """行号 ``[start, count)`` 的原始字节按整行切成约 4 MB 的块，逐块交出（读满再切，网络盘短读不错位）。"""
    per = max(1, BLOCK_BYTES // max(rlen, 1))
    for first in range(start, count, per):
        f.seek(hlen + first * rlen)
        data = S.read_full(f, rlen * min(per, count - first))
        if not data:
            return
        yield data
        if len(data) < rlen * min(per, count - first):
            return


def _scan(f, start: int, count: int, hlen: int, rlen: int, fields: dict, found: Dict[str, set], ours=lambda _docnums: set(),
          party: str = "SUPCOD", cash: Optional[Dict[str, int]] = None) -> int:
    """把 ``start`` 之后的历史行并进 ``found``，回读到了几行。``ours(单号集合)``：其中 CC 写的（11-07 起看凭证头的机器标记），只对读到的
    候选单问一次。``cash``（销项）：同一趟数每家的现销单张数。"""
    basis_known = "SRV_VATTYP" in fields
    if party not in fields or not (basis_known or cash is not None):
        return count - start
    pending, sold, seen = [], [], 0
    for data in blocks(f, start, count, hlen, rlen):
        seen += len(data) // rlen
        for base in range(0, len(data) - rlen + 1, rlen):
            rec = data[base:base + rlen]
            if rec[:1] == b"*":
                continue

            def get(name):
                off, size = fields.get(name, (0, 0))
                return rec[off:off + size].decode("cp874", "replace").strip() if size else ""

            if cash is not None and get("RECTYP") == _CASH_SALE:
                sold.append((get("DOCNUM"), CC_SOLD if get("DOCSTAT") == "C" or get("USERID").upper() == PEARNLY_USERID else get(party)))
                continue
            value = get("SRV_VATTYP") if basis_known else ""
            if (value not in VALUES or get("RECTYP") != _CREDIT or get("FLGVAT") not in ("1", "2")
                    or get("DOCSTAT") == "C" or get("USERID").upper() == PEARNLY_USERID):
                continue
            pending.append((get("DOCNUM"), get(party), value))
    asked = {docnum for docnum, _code, _value in pending} | {docnum for docnum, _code in sold}
    cc = ours(asked) if asked else set()
    for docnum, code, value in pending:
        if docnum not in cc:
            found.setdefault(code, set()).add(value)
    for docnum, code in sold:
        code = CC_SOLD if docnum in cc else code
        cash[code] = cash.get(code, 0) + 1
    return seen


@S.purpose("history")   # 历史口径：首次整读、之后只读新增行（ADR-029 登记用途）
def history(account_dir, side: Tuple[str, str] = PURCHASE) -> Dict[str, str]:
    """{对方代码: 口径串}（只含有历史的）。``side``：:data:`PURCHASE`（APTRN 赊购单，按供应商）或 :data:`SALES`（ARTRN 赊销单，
    按客户）。表不在、读不了回 {}（当作整本没有历史）。"""
    try:
        return {code: verdict(values) for code, values in _read(account_dir, side)[0].items()}
    except (OSError, struct.error, IndexError):
        return {}


def _read(account_dir, side: Tuple[str, str]) -> Tuple[Dict[str, set], Dict[str, int], bool]:
    """→ ``({对方: {口径}}, {客户: 现销单张数}, 现销读全了没有)``；读不了照抛。"""
    table, party = side
    path = _table(account_dir, table)
    if path is None:
        return {}, {}, False
    key = str(path)
    with S.open_raw(path) as f:
        head = f.read(32)
        signature, count, hlen, rlen, fields = _layout(head, f)
        with _lock:
            cached = _cache.get(key)
        if cached and cached[0] == signature and cached[1] <= count:
            start, found, cash = cached[1], {code: set(values) for code, values in cached[2].items()}, dict(cached[3])
        else:
            start, found, cash = 0, {}, {}
        # CC 写的单不算历史：旧版单头录入人记 PEARNLY，11-07 起看凭证头的机器标记（只问新读到的候选单，``writer_id.cc_written``）
        seen = _scan(f, start, count, hlen, rlen, fields, found, lambda docnums: writer_id.cc_written(account_dir, docnums), party,
                     cash if side == SALES else None)
    with _lock:
        _cache[key] = (signature, start + seen, found, cash)  # 没读满的下次接着读
    return found, cash, start + seen == count and {"RECTYP", party} <= set(fields)


def supplier_report(account_dir, side: Tuple[str, str] = PURCHASE) -> Tuple[Dict[str, str], bool]:
    """随供应商（``side`` = :data:`SALES` 时客户）主档上报用：({代码: 口径串}, 读没读成)。"""
    path = _table(account_dir, side[0])
    if path is None:
        return {}, True
    try:
        return history(account_dir, side), True
    except Exception:  # noqa: BLE001 — 读坏了就不报这一项，服务端按旧版对待（不问，写时再定）
        return {}, False


def customer_report(account_dir) -> Tuple[Dict[str, str], bool]:
    """随客户主档上报：这家在本账套赊销单上的服务品销项税口径串（ARTRN.SRV_VATTYP 出现过的 1 / 2 并集；"0" = 没有历史）。"""
    return supplier_report(account_dir, SALES)


@S.purpose("history")
def cash_sales(account_dir) -> Optional[Dict[str, int]]:
    """``{客户代码: 现销单张数}``（作废的、CC 写的归在 :data:`CC_SOLD`）；ARTRN 不在、没读全回 None。与 :func:`customer_report` 同一趟读、
    同一份缓存。"""
    try:
        _found, cash, whole = _read(account_dir, SALES)
    except Exception:  # noqa: BLE001 — 读坏了就不报这一项
        return None
    return cash if whole else None


def cash_column(account_dir, codes: Iterable[str]) -> Dict[str, str]:
    """随客户主档上报的那一栏：``{客户代码: 现销单张数}``，``codes`` 每家一格；不报时回空表。全是 0 = 这本账套从来没有现销——没读全的、
    有现销却挂不到这些客户上的（客户码空着、客户档删了、只有 CC 写的或作废了的）都不报：服务端见到全是 0 会当成确实没有散客档、自动建（D-199）。"""
    cash = cash_sales(account_dir)
    if cash is None:
        return {}
    column = {code: cash.get(code, 0) for code in codes}
    return {} if any(cash.values()) and not any(count for code, count in column.items() if code) else {code: str(count) for code, count in column.items()}


def for_purchase(account_dir, *, has_vat: bool, cash: bool, service: bool, supplier_code: str,
                 chosen: str = "") -> Optional[str]:
    """一张进货单写进 Express 的 SRV_VATTYP；定不了回 None（调用方不写、回 :data:`CHOICE_CODE`）。"""
    if not has_vat or cash or not service:
        return basis(has_vat=has_vat, cash=cash, service=service)
    known = history(account_dir)
    return basis(has_vat=True, cash=False, service=True, supplier=known.get(str(supplier_code or "").strip(), ""),
                 book=book_verdict(known.values()), chosen=chosen)
