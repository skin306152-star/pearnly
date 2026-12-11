# -*- coding: utf-8 -*-
"""小票 / 简易税票的税额抵不抵进项：按这本账套的进货单历史，给每家供应商一个口径串（12-03，评估
``docs/work/2026-12-03-precheck-vat-history-评估.md`` 4.3）。服务端据此在写账前置卡片上推荐「抵」（一贯抵的）。

常量是服务端 ``pearnly_core.express_rules.push.input_vat`` 的副本（CC 桌面版不依赖服务端包），
``tests/test_companion_contract.py`` 比对两边一致。

历史：本账套 APTRN 里人在 Express 录的进货单（现购 RECTYP 1、赊购 RECTYP 3；作废的、Pearnly 写的不算），**只算有税额的**
（VATAMT > 0，主会话 12-03：没有税额的单不算抵也不算不抵）：价格类型 FLGVAT 为 1 / 2（进项税另记，进 ภพ.30）→ 抵；其余 → 不抵。
会计「记费用」的小票在 Express 里一般按无税录，和免税单分不开、不计入，所以实际能认出的主要是「一贯抵」。
读法同 ``service_vat``：只读几栏的原始字节（4 MB 一块），按「账套路径 + 表头」缓存，表只往后追加时只读新增的行；CC 写的单只对
新读到的候选单查凭证头（``writer_id.cc_written``）。
"""
from __future__ import annotations

import struct
import threading
from typing import Dict, Tuple

from . import writer_id
from . import dbf_schema as S
from .dbf_schema import PEARNLY_USERID
from .service_vat import _table, blocks

# ── 口径串（与服务端同一份，见文件头）────────────────────────────────────────
CLAIMED = "Y"
EXPENSED = "N"
NO_HISTORY = "0"
KEY = "ivt"  # 随供应商主档上报的键；没有这个键 = 旧版没读

_FIELDS = ("RECTYP", "SUPCOD", "FLGVAT", "VATAMT", "DOCSTAT", "USERID", "DOCNUM")
_PURCHASES = ("1", "3")  # 现购 HP / 赊购 RR
_CLAIM_PRICE_TYPES = ("1", "2")
_lock = threading.Lock()
# 表的路径 → (表头签名, 已读行数, {供应商代码: {口径}})
_cache: Dict[str, Tuple[tuple, int, Dict[str, set]]] = {}


def verdict(values) -> str:
    """一家的口径集合 → 口径串（排序后的并集，没有 → :data:`NO_HISTORY`）。"""
    found = sorted({value for value in values if value in (CLAIMED, EXPENSED)})
    return "".join(found) or NO_HISTORY


def _layout(f) -> Tuple[tuple, int, int, int, dict]:
    head = f.read(32)
    count, hlen, rlen = struct.unpack("<IHH", head[4:12])
    raw = f.read(max(hlen - 32, 0))
    fields, off = {}, 1
    for pos in range(0, len(raw), 32):
        if raw[pos] == 0x0D:
            break
        name = raw[pos:pos + 11].split(b"\0")[0].decode("ascii", "replace").upper()
        kind, size = chr(raw[pos + 11]), raw[pos + 16]
        if name in _FIELDS:
            fields[name] = (off, size, kind)
        off += size
    return (hlen, rlen, tuple(sorted(fields.items()))), count, hlen, rlen, fields


def _amount(raw: bytes, kind: str) -> float:
    if kind == "B" and len(raw) == 8:
        return struct.unpack("<d", raw)[0]
    try:
        return float(raw.decode("ascii", "replace").strip() or 0)
    except ValueError:
        return 0.0


def _scan(f, start, count, hlen, rlen, fields, found, ours=lambda _docnums: set()) -> None:
    """把 ``start`` 之后的历史行并进 ``found``。``ours(单号集合)``：其中 CC 写的（看凭证头的机器标记），只对读到的候选单问一次
    （同 ``service_vat._scan``，12-11：以前 APTRN 一有新增行就整读 GLJNL 认 CC 写的全部凭证）。"""
    if any(name not in fields for name in ("RECTYP", "SUPCOD", "FLGVAT", "VATAMT")):
        return
    pending = []
    for data in blocks(f, start, count, hlen, rlen):
        for base in range(0, len(data) - rlen + 1, rlen):
            rec = data[base:base + rlen]
            if rec[:1] == b"*":
                continue

            def get(name):
                off, size, _kind = fields.get(name, (0, 0, "C"))
                return rec[off:off + size].decode("cp874", "replace").strip() if size else ""

            off, size, kind = fields["VATAMT"]
            if (get("RECTYP") not in _PURCHASES or get("DOCSTAT") == "C" or get("USERID").upper() == PEARNLY_USERID
                    or _amount(rec[off:off + size], kind) <= 0):
                continue
            pending.append((get("DOCNUM"), get("SUPCOD"), CLAIMED if get("FLGVAT") in _CLAIM_PRICE_TYPES else EXPENSED))
    cc = ours({docnum for docnum, _code, _value in pending}) if pending else set()
    for docnum, code, value in pending:
        if docnum not in cc:
            found.setdefault(code, set()).add(value)


@S.purpose("history")   # 历史口径：首次整读、之后只读新增行（ADR-029 登记用途）
def history(account_dir) -> Dict[str, str]:
    """{供应商代码: 口径串}（只含有历史的）。表不在、读不了回 {}。"""
    path = _table(account_dir, "APTRN")
    if path is None:
        return {}
    key = str(path)
    try:
        with S.open_raw(path) as f:
            signature, count, hlen, rlen, fields = _layout(f)
            with _lock:
                cached = _cache.get(key)
            if cached and cached[0] == signature and cached[1] <= count:
                start, found = cached[1], {code: set(values) for code, values in cached[2].items()}
            else:
                start, found = 0, {}
            # CC 写的单不算历史：只问新读到的候选单（``writer_id.cc_written``：几张按索引读凭证头，多了整读一次、同一请求共用）
            _scan(f, start, count, hlen, rlen, fields, found, lambda docnums: writer_id.cc_written(account_dir, docnums))
    except (OSError, struct.error, IndexError):
        return {}
    with _lock:
        _cache[key] = (signature, count, found)
    return {code: verdict(values) for code, values in found.items() if code}


def supplier_report(account_dir) -> Tuple[Dict[str, str], bool]:
    """随供应商主档上报用：({代码: 口径串}, 读没读成)。表不在算读成（整本没有历史）；读坏了不报这一项（服务端当旧版）。"""
    if _table(account_dir, "APTRN") is None:
        return {}, True
    try:
        return history(account_dir), True
    except Exception:  # noqa: BLE001
        return {}, False
