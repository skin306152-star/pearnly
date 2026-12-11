# -*- coding: utf-8 -*-
"""直写的录入人：记这台电脑、这个 Windows 用户在 CC「授权登录」存的 Express 账户名（11-07，用户「录入人应该记 exp 的账户人吧」）。

- 来源：``express_operator.credentials`` 目标 ``Pearnly CC/Express/default`` 的用户名（一个 Windows 用户一份，代录也用它登录，所以同一台
  电脑上直写与代录记的是同一个人）。只读用户名，不读密码；不写日志、不上报（回执的 ``writer`` 只带最后记了谁）。
- 规整照原生（S 盘 95 本 120 万张单：录入人 100% 大写、最长 8 个字符，栏宽 C(8)）：去空白、转大写。
- 退回 ``PEARNLY``（不拦单）：没授权、读不到、空、超过 8 个字符（不截断：截断后可能是另一个真人）、cp874 写不出、
  不在这本账套所在年度的 Express 用户表 ``secure\\SCUSER.DBF``（RECTYP U 的 RECCOD）里；找不到用户表时照用这个名字。
  用户表只读 RECTYP / RECCOD 两栏（同一行还有密码栏，不碰）。
- 凭证头 ``GLJNL.CREBY`` 不用它，一律记 ``PEARNLY``（机器标记，见 ``dbf_schema.is_pearnly``）。
"""
from __future__ import annotations

import struct
from pathlib import Path
from typing import Callable, Iterable, Optional, Set

import dbf

from . import dbf_schema as S
from .logger import get_logger

log = get_logger(__name__)

WIDTH = 8
_USERS_TABLE = ("secure", "SCUSER.DBF")
_LEVELS = 4  # 账套目录往上找几层用户表（70EXP\TEST → 70EXP\secure；套了一层年度的 64EXP\63EXP 也找得到）


def _stored() -> str:
    from .express_operator import credentials

    try:
        return credentials.user_name(credentials.target("default"))
    except Exception:  # noqa: BLE001 — 读凭据出任何错都当没授权
        return ""


def users_file(account_dir) -> Optional[Path]:
    """这本账套所在年度的 Express 用户表；找不到回 None。"""
    here = Path(account_dir)
    for folder in [here, *list(here.parents)[:_LEVELS]]:
        path = folder.joinpath(*_USERS_TABLE)
        if path.is_file():
            return path
    return None


def _users(path: Path) -> Optional[set]:
    try:
        table = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        table.open(dbf.READ_ONLY)
    except Exception:  # noqa: BLE001 — 读不了用户表：当作找不到
        return None
    try:
        return {str(rec["RECCOD"] or "").strip().upper() for rec in S.live_rows(table)
                if str(rec["RECTYP"] or "").strip().upper() == "U"}
    except Exception:  # noqa: BLE001
        return None
    finally:
        table.close()


def resolve(account_dir, *, stored: Callable[[], str] = _stored) -> str:
    """这次直写记谁：Express 账户名，不合格回 ``PEARNLY``（原因记一条 info / warning，不带名字以外的东西）。"""
    try:
        name = str(stored() or "").strip().upper()
    except Exception:  # noqa: BLE001 — 读凭据出任何错都当没授权
        name = ""
    if not name:
        return S.PEARNLY_USERID
    try:
        name.encode(S.CODEPAGE)
    except (UnicodeEncodeError, LookupError):
        log.warning("录入人：授权的 Express 账户名写不进账套编码，记 %s", S.PEARNLY_USERID)
        return S.PEARNLY_USERID
    if len(name) > WIDTH:
        log.warning("录入人：授权的 Express 账户名超过 %d 个字符，记 %s", WIDTH, S.PEARNLY_USERID)
        return S.PEARNLY_USERID
    path = users_file(account_dir)
    known = _users(path) if path else None
    if known is not None and name not in known:
        log.warning("录入人：%s 不在这本账套的 Express 用户表里，记 %s", name, S.PEARNLY_USERID)
        return S.PEARNLY_USERID
    return name


def cc_vouchers(account_dir) -> set:
    """CC 写的单的全部凭证号（整表按字节快读，:func:`_scan_cc_vouchers`）：凭证头 ``GLJNL.CREBY`` 是机器标记（11-07 起单头录入人记
    Express 账户名，只能这样认，``dbf_schema.is_pearnly``）。表不在、读不了回空集合。要判断的只是某几张单时用 :func:`cc_written`。"""
    with S.purpose("history"):   # 整表按块读凭证头（ADR-029 登记用途）；同一个入口调用里只读一遍
        return set(_cc_vouchers_once(account_dir))


def _cc_vouchers_once(account_dir) -> set:
    """:func:`_scan_cc_vouchers` 在入口一次调用内只读一遍（键带 GLJNL 的大小与修改时间；:func:`cc_vouchers` 与 :func:`cc_written` 的
    整读退路共用这一份）。结果共享，不改它。读记在调用方的用途下。"""
    import os

    path = Path(account_dir) / "GLJNL.DBF"
    try:
        stat = os.stat(path)
        key = ("cc_vouchers", os.path.normcase(str(path)), stat.st_size, stat.st_mtime_ns)
    except OSError:
        key = ("cc_vouchers", str(account_dir), None, None)
    return S.reuse_value(key, lambda: _scan_cc_vouchers(account_dir))


# 候选凭证多过这个数就整表快读（反正要读的行比整表快读还慢）；判据不变，只换读法
_INDEX_MAX = 500


def cc_written(account_dir, vouchers: Iterable[str]) -> Set[str]:
    """``vouchers`` 里哪些是 CC 写的（未删的凭证头 CREBY 是机器标记）：结论同 ``cc_vouchers(account_dir) & vouchers``。

    按需查，不存全量集合（12-04 提速验收：存在 ``PEARNLY.DOCNO`` 里的全量集合随 CC 写的凭证一直涨，BIGB 12.5 MB 每次整份读写）：
    按 ``GLJNL.VOUCHER`` 索引只读这几张凭证头；用不了索引、候选太多、读坏了 → 整表快读（标准答案），与 :func:`cc_vouchers` 共用入口
    一次调用内的那一份（12-11：以前候选 > 500 直接整读、不进缓存，同一请求里 ``input_vat`` / ``product_master`` 再整读 GLJNL 一遍）。"""
    wanted = {str(v).strip() for v in vouchers if str(v or "").strip()}
    if not wanted:
        return set()
    if len(wanted) <= _INDEX_MAX and (Path(account_dir) / "GLJNL.DBF").is_file():
        try:
            found = _cc_written_indexed(account_dir, wanted)
        except Exception as exc:  # noqa: BLE001 —— 栏位不全、读不了：照旧整表快读
            log.info("[cdx-lookup] cc vouchers by index failed, reading the whole GLJNL: %s", exc)
            found = None
        if found is not None:
            return found
    return _cc_vouchers_once(account_dir) & wanted


def _cc_written_indexed(account_dir, wanted: Set[str]) -> Optional[Set[str]]:
    from . import cdx_lookup

    hits = cdx_lookup.find_many(account_dir, "GLJNL", "VOUCHER", sorted(wanted))
    if hits is None:
        return None
    t = S.Table(str(Path(account_dir) / "GLJNL.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        rows = cdx_lookup.records(t, [n for numbers in hits.values() for n in numbers], live=True)
        return {str(r["VOUCHER"] or "").strip() for r in rows
                if S.is_pearnly(str(r["CREBY"] or "")) and str(r["VOUCHER"] or "").strip() in wanted}
    finally:
        t.close()


def _scan_cc_vouchers(account_dir) -> set:
    """整表按字节快读（标准答案）。"""
    for cand in ("GLJNL.DBF", "gljnl.dbf"):
        path = Path(account_dir) / cand
        if path.is_file():
            break
    else:
        return set()
    out = set()
    try:
        with S.open_raw(path) as f:
            count, hlen, rlen = struct.unpack("<IHH", f.read(32)[4:12])
            f.seek(32)
            raw, fields, off = f.read(max(hlen - 32, 0)), {}, 1
            for pos in range(0, len(raw), 32):
                if raw[pos] == 0x0D:
                    break
                name = raw[pos:pos + 11].split(b"\0")[0].decode("ascii", "replace").upper()
                fields[name] = (off, raw[pos + 16])
                off += raw[pos + 16]
            if "VOUCHER" not in fields or "CREBY" not in fields:
                return set()
            (voff, vsize), (coff, csize) = fields["VOUCHER"], fields["CREBY"]
            f.seek(hlen)
            per, left = max(1, (4 * 1024 * 1024) // rlen), count   # 4 MB 一块顺序读（一条一读隔网就是一条一次往返，12-10）
            while left > 0:
                chunk = S.read_full(f, min(per, left) * rlen)
                if not chunk:
                    break
                for k in range(0, len(chunk) - rlen + 1, rlen):
                    rec = chunk[k:k + rlen]
                    if rec[:1] != b"*" and S.is_pearnly(rec[coff:coff + csize].decode("cp874", "replace")):
                        out.add(rec[voff:voff + vsize].decode("cp874", "replace").strip())
                if len(chunk) < min(per, left) * rlen:
                    break
                left -= len(chunk) // rlen
    except (OSError, struct.error, IndexError):
        return set()
    return out
