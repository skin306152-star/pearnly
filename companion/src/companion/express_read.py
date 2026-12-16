# -*- coding: utf-8 -*-
"""按需请求 ``express_read``（2026-10 CC 闭环 L1）：只读读出一本 Express 账套某一个月的账，交回服务端（``readback`` 域）
出总账、税报和「推送以后改过哪些」的差异表。

- 只读这台电脑能推送的同一组账套：根目录必须是 CC 桌面端里设的 Express 数据根或授权根（``express_root`` /
  ``authorized_roots``），账套必须登记在那个根的公司登记表（SCCOMP）里；只读，不要求可写。不满足回 account_not_allowed，
  登记表或账套文件夹读不到回 account_unreachable。
- 不碰「等账套」：不探 ISRUN、不拿写者锁、不等推送（``account_lock`` 只给写入用）。要读的表先用普通的共享读打开（Express
  开着账套照样能读）整份复制到本机临时目录，再只读打开副本；复制时文件被独占（Express 在整理、压缩）就隔几秒再试，仍不行
  回 account_busy。复制前先看本机放不放得下，放不下回 disk_full（12-24）；复制、解码每有进展就续租（``request_progress``），大账套、慢网
  读得久不会被服务端收回重派。读完即删副本，账套里的文件一个字节都不动。
- 表是一张一张复制的：复制前后各记一次每个源文件的大小、修改时间和表头（记录数在表头里），有一个变了（复制途中推送或
  Express 正存一张单，副本里可能只有单据和税务记录、没有凭证）就隔几秒整份重读；读满次数仍在变就照读，并在 diagnostics
  报 ``snapshot_changed``（服务端转成提示）。
- 当月有借贷不平的凭证（多半是复制那一刻 Express 或推送正写到一半）：整份隔几秒重读一次，仍不平照报在 diagnostics。
- 只照表读、不算账：期初公式、总账与税报版式、与推送记录的比对都在服务端，改口径不用重发 CC 桌面版。金额一律两位小数的
  字符串（DBF 浮点 → str → Decimal 四舍五入），日期 ISO；结果是 gzip 后的 JSON（``RESULT_VERSION``）。

读出的内容（字段名见 ``collect``）：
- company：ISINFO 公司名、税号、分店号；settings：ISINFO 里推送写分录时会换用的几个默认科目（现金 ACCNUM00、存货 ACCNUM04、
  购货 ACCNUM18）与是不是期末盘存制（ISPERPETUA = 'N'），服务端据此认出推送时换过的科目（``dbf_writer`` / ``dbf_sales``）；
  calendar：ISPRD 24 期（读不到为空）；
- accounts：GLACC；balances：GLBAL 每个科目 BEG* / DEBIT* / CREDIT* 各列的合计（同一科目多行相加，只给非 0 的列）；
- movements：到本月为止、没作废的凭证的 GLJNLIT 行按（科目, 日历月, TRNTYP）相加——服务端据此算本月的期初；
- journal：行的 VOUDAT 在当月、或单据号被点名的凭证，带凭证头（作废的也给，看 docstat）；
- vat：ISVAT 里 VATPRD、DOCDAT 或 VATDAT 落在当月的行，以及被点名的单据号（不论月份）；软删的只给被点名的；
- documents：APTRN / ARTRN 里 DOCDAT 在当月的单据，以及被点名的单据号（不论日期，软删的标 deleted），带对方名称、税号与
  对方档上的科目（赊购 / 赊销的应付 / 应收行记它）。
"""

from __future__ import annotations

import datetime as dt
import errno
import gzip
import json
import ntpath
import os
import re
import shutil
import tempfile
import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Callable, Iterator, Optional

import dbf

from . import dbf_schema as S
from . import fiscal_period, request_progress
from .account_probe import probe_account_sets
from .logger import get_logger
from .request_contract import MAX_BYTES, RequestFailed, Result

log = get_logger(__name__)

RESULT_VERSION = 1
TABLES = ("GLACC", "GLBAL", "GLJNL", "GLJNLIT", "ISVAT", "ISINFO", "ISPRD", "APTRN", "ARTRN", "APMAS", "ARMAS")
REQUIRED = ("GLACC", "GLJNL", "GLJNLIT")
# 复制时文件被独占（Express 整理 / 压缩账套）：隔这么久再试，都不行回 account_busy。
COPY_WAITS = (3.0, 10.0, 20.0)
# 复制途中账套被写、读出借贷不平的凭证、或副本读到一半坏了：隔这么久整份重读；最多读这么多次。
REREAD_WAIT = 5.0
READS = 3
# 比对源文件前后是否变过时读的表头长度（DBF 表头前 32 字节含记录数与最后修改日；网络盘上的大小与修改时间可能是缓存）。
STAMP_HEAD = 32
COPY_BLOCK = 4 * 1024 * 1024   # 复制快照一块 4 MB（同 ``dbf_schema.block_rows``；以前 1 MB，SMB 上多 4 倍往返）
# 复制后本机系统盘至少还留这么多：Windows 与 Express 自己也要写临时文件，写满了整台电脑都不正常。要抄的比它小就只留同样大小——
# 盘本来就紧的老电脑，读几 MB 的小账套不受影响
SPARE_BYTES = 512 * 1024 * 1024
DOCNUMS_MAX = 2000
DOCNUM_MAX = 20
JOURNAL_LINES_MAX = 200_000
UNBALANCED_SHOWN = 50
CANCELLED = "C"
DEBIT = (S.TRNTYP_DEBIT, "D")
CREDIT = (S.TRNTYP_CREDIT, "C")
CENT = Decimal("0.01")
_PERIOD = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
# GLBAL 的余额列（BEGLY、DEBIT1..12 / CREDIT1..12 及其 LY、DEBITCLS / CREDITCLS……）：列名按前缀认，不写死个数。
_BALANCE_COLUMN = re.compile(r"^(BEG|DEBIT|CREDIT)[A-Z0-9]*$")
# ISVAT 的金额列：写入器只写 AMT01 / VAT01；别的税率组（AMT02……）有值就另外照报。
_VAT_COLUMN = re.compile(r"^(AMT|VAT)\d{2}$")


class _Unreadable(Exception):
    """副本读到一半坏了（复制那一刻 Express 正在追加）：整份重读。"""


# ── 参数 ────────────────────────────────────────────────────────────────────


def _period(value) -> tuple:
    found = _PERIOD.fullmatch(str(value or ""))
    if not found:
        raise RequestFailed("params_invalid")
    year, month = int(found.group(1)), int(found.group(2))
    first = dt.date(year, month, 1)
    last = dt.date(year + (month == 12), month % 12 + 1, 1) - dt.timedelta(days=1)
    return f"{year:04d}-{month:02d}", first, last


def _docnums(value) -> frozenset:
    """被点名的单据号（推送过的单）：不论日期都要读，好看出被改了日期、作废或删掉的。"""
    if value in (None, ""):
        return frozenset()
    if not isinstance(value, list) or len(value) > DOCNUMS_MAX:
        raise RequestFailed("params_invalid")
    out = set()
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item) > DOCNUM_MAX:
            raise RequestFailed("params_invalid")
        out.add(item.strip().upper())
    return frozenset(out)


def _norm(value) -> str:
    path = str(value or "").strip().replace("/", "\\").rstrip("\\")
    return ntpath.normcase(ntpath.normpath(path)) if path else ""


def resolve(cfg, account_set, account_root) -> Path:
    """云端点名的账套 → 本机账套文件夹（与推送同一组判据，只是不要求可写）。"""
    wanted = _norm(account_set)
    if not wanted:
        raise RequestFailed("account_not_allowed")
    root = _norm(account_root)
    if not root:
        # 没给根目录：只认 CC 桌面端里选定的那一本（同推送 `worker._task_settings`）
        chosen = [getattr(cfg, "account_set", ""), getattr(cfg, "account_dir", "")]
        if wanted not in {_norm(item) for item in chosen if item}:
            raise RequestFailed("account_not_allowed")
        folder = Path(str(getattr(cfg, "account_dir", "") or account_set))
    else:
        roots = [getattr(cfg, "express_root", "") or "", *(getattr(cfg, "authorized_roots", None) or ())]
        allowed = next((item for item in roots if item and _norm(item) == root), None)
        if not allowed:
            raise RequestFailed("account_not_allowed")
        try:
            registered = probe_account_sets(allowed, include_details=False)
        except Exception:
            raise RequestFailed("account_unreachable") from None
        selected = next((item for item in registered if _norm(item.path) == wanted), None)
        if selected is None:
            raise RequestFailed("account_not_allowed")
        folder = Path(str(selected.path))
    if not folder.is_dir():
        raise RequestFailed("account_unreachable")
    return folder


# ── 复制到本机再读 ──────────────────────────────────────────────────────────


# 整表内容型读取的耗时（本线程这次请求）：复制秒数 / 字节、解码秒数 —— 入口交回时放进 meta（ADR-029：全条件下分开实测，登记表定上限）
_TIMES = threading.local()


def times_start() -> None:
    _TIMES.value = {"copy": 0.0, "bytes": 0, "decode": 0.0}


def times() -> dict:
    got = getattr(_TIMES, "value", None) or {"copy": 0.0, "bytes": 0, "decode": 0.0}
    return {"copy_seconds": round(got["copy"], 2), "copy_mb": round(got["bytes"] / 1048576, 1),
            "decode_seconds": round(got["decode"], 2)}


def _timed(kind: str, seconds: float, nbytes: int = 0) -> None:
    got = getattr(_TIMES, "value", None)
    if got is not None:
        got[kind] += seconds
        got["bytes"] += nbytes


def _copy(source: Path, target: Path, waits, sleep) -> None:
    for wait in (*waits, None):
        try:
            started = time.monotonic()
            with S.purpose("snapshot"), S.open_raw(source) as reader, open(target, "wb") as writer:
                while block := reader.read(COPY_BLOCK):
                    writer.write(block)
                    request_progress.tick()
            _timed("copy", time.monotonic() - started, target.stat().st_size)
            return
        except FileNotFoundError:
            target.unlink(missing_ok=True)
            log.info("复制账套：%s 列得到却打不开（这一刻没了），当这张表缺", source.name)
            return  # 这一刻表没了：当这张表缺，照缺表处理（必需的表缺了由各读法回 account_tables_missing）
        except PermissionError:
            code = "account_busy"  # 被独占（Express 整理 / 压缩账套）
        except OSError as error:
            if error.errno == errno.ENOSPC:   # 本机写满了：等不来
                target.unlink(missing_ok=True)
                raise RequestFailed("disk_full") from None
            code = "account_unreachable"
        target.unlink(missing_ok=True)
        if wait is None:
            raise RequestFailed(code)
        sleep(wait)


def _room(target: Path, todo: dict) -> None:
    """复制前先看本机放不放得下要抄的表（已有的旧副本会被盖掉、算进去）：放不下就不抄，回 disk_full，不把这台电脑的盘写满。"""
    need = sum(stamp[0] for _source, stamp in todo.values() if isinstance(stamp, tuple))
    held = sum(path.stat().st_size for path in (target / name for name in todo) if path.is_file())
    try:
        free = shutil.disk_usage(target).free
    except OSError:
        return   # 问不到剩余空间：照抄，真写满了 :func:`_copy` 会说
    extra = need - held
    if extra > 0 and extra + min(SPARE_BYTES, extra) > free:
        log.warning("本机剩余空间不够复制账套：要 %d MB，剩 %d MB", extra >> 20, free >> 20)
        raise RequestFailed("disk_full")


def _stamp(path: Path):
    """源文件此刻的大小、修改时间与表头；表被独占读不到表头时只比大小与时间。"""
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return None
    except OSError:
        return "unreadable"
    try:
        with S.open_raw(path) as reader:
            head = reader.read(STAMP_HEAD)
    except OSError:
        head = None
    return info.st_size, info.st_mtime_ns, head


def _sources(account_dir, tables=TABLES) -> dict:
    """账套文件夹里要读的表（含备注文件）：大写文件名 → (源路径, 此刻的戳)。"""
    try:
        found = {}
        for entry in os.listdir(account_dir):
            found.setdefault(entry.upper(), Path(account_dir) / entry)
    except OSError:
        raise RequestFailed("account_unreachable") from None
    names = [table + extension for table in tables for extension in (".DBF", ".FPT")]
    return {name: (found[name], _stamp(found[name])) for name in names if name in found}


class Snapshot:
    """要读的表（``tables``，含备注文件）在本机临时目录的副本，可多次 :meth:`refresh`：每次先重取各表的戳（大小、修改时间、表头 32 字节），
    只补抄戳与副本不同的表（12-11：借贷不平重读以前整份重抄，BIGA 一次 1 GB+，源没变时抄出来还是同一份）。文件名一律大写。"""

    def __init__(self, account_dir, *, tables=TABLES, waits=COPY_WAITS, sleep: Callable[[float], None] = time.sleep):
        self.account_dir, self.tables, self.waits, self.sleep = account_dir, tables, waits, sleep
        self.target = Path(tempfile.mkdtemp(prefix="pearnly-readback-"))
        self._copied: dict = {}   # 大写文件名 → 副本对应的源文件戳（只记读得到表头的）

    def refresh(self) -> tuple:
        """补抄变了的表 → (这次抄了没有, 复制途中源文件变没变过)。变过的副本可能只抄到一张单的一部分（单据有、凭证没有），由调用方
        决定重读；变过的表不记戳，下次 :meth:`refresh` 再抄。"""
        before = _sources(self.account_dir, self.tables)
        for name in [name for name in self._copied if name not in before]:   # 源里没了：副本也删
            (self.target / name).unlink(missing_ok=True)
            self._copied.pop(name)
        todo = {name: item for name, item in before.items() if not _same(self._copied.get(name), item[1])}
        if not todo:
            return False, False
        changed = True
        for _round in range(READS):
            _room(self.target, todo)
            for name, (source, _stamped) in todo.items():
                _copy(source, self.target / name, self.waits, self.sleep)
            after = _sources(self.account_dir, self.tables)
            # 只补复制这一轮里变了的表（12-10：Express 存单时抢锁，以前一变就整份重抄，GLJNLIT 280 MB 抄两三遍）；没变的表与补抄后的表
            # 戳都一致 = 一份一致的快照
            todo = {name: after[name] for name in after if before.get(name, (None, None))[1] != after[name][1]}
            todo.update({name: before[name] for name in before if name not in after})
            if not todo:
                changed = False
                break
            before = after
        self._copied = {name: item[1] for name, item in before.items() if name not in todo}
        return True, changed

    def forget(self) -> None:
        """副本读不出（``_Unreadable``）：下次 :meth:`refresh` 整份重抄。"""
        self._copied.clear()

    def close(self) -> None:
        shutil.rmtree(self.target, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def _same(copied, stamp) -> bool:
    """副本对应的戳与源文件此刻的戳相同（表头读不到 / 读不了的戳不算相同，照抄）。"""
    return copied is not None and isinstance(stamp, tuple) and stamp[2] is not None and copied == stamp


@contextmanager
def snapshot(account_dir, *, tables=TABLES, waits=COPY_WAITS,
             sleep: Callable[[float], None] = time.sleep) -> Iterator[tuple]:
    """要读的表（``tables``，含备注文件）复制到本机临时目录，给 (副本目录, 复制途中源文件变没变过)；出了 with 即删。
    文件名一律大写（读副本时按大写找）。变过的副本可能只抄到一张单的一部分（单据有、凭证没有），由调用方决定重读。"""
    with Snapshot(account_dir, tables=tables, waits=waits, sleep=sleep) as snap:
        _copied, changed = snap.refresh()
        yield snap.target, changed


@contextmanager
def _table(folder: Path, name: str):
    path = folder / f"{name}.DBF"
    if not path.is_file():
        yield None
        return
    try:
        table = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        table.open(dbf.READ_ONLY)
    except Exception as error:
        raise _Unreadable(f"{name}: {type(error).__name__}") from error
    try:
        yield table
    finally:
        table.close()


def _rows(folder: Path, name: str, diag: dict, pick, *, deleted: bool = False):
    """逐行交给 ``pick(rec, columns, is_deleted)``，回它给的非 None 结果。读不出的单行（坏字节）跳过并计数；整张表读到
    一半坏了（副本不完整）抛 ``_Unreadable``。"""
    out = []
    with _table(folder, name) as table:
        if table is None:
            return out
        columns = {str(item).upper() for item in table.field_names}
        count = bad = 0
        started = time.monotonic()
        try:
            for rec in S.block_rows(table):   # 整表内容：4 MB 块读、取值同 dbf 逐行（ADR-029）
                gone = dbf.is_deleted(rec)
                if gone and not deleted:
                    continue
                count += 1
                try:
                    item = pick(rec, columns, gone)
                except RequestFailed:
                    raise
                except Exception:
                    bad += 1
                    continue
                if item is not None:
                    out.append(item)
        except (RequestFailed, _Unreadable):
            raise
        except Exception as error:
            raise _Unreadable(f"{name}: {type(error).__name__}") from error
        _timed("decode", time.monotonic() - started)
        diag["rows"][name] = count
        if bad:
            diag["bad_rows"][name] = bad
    return out


def _get(rec, columns, name):
    return rec[name] if name in columns else None


def _text(value) -> str:
    return "" if value is None else str(value).replace("\xa0", " ").strip()


def _day(value) -> Optional[dt.date]:
    if isinstance(value, dt.datetime):
        return value.date()
    return value if isinstance(value, dt.date) else None


def _iso(value) -> str:
    day = _day(value)
    return day.isoformat() if day else ""


def _money(value) -> Decimal:
    if value in (None, ""):
        return Decimal("0.00")
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError("amount")
    return number.quantize(CENT, rounding=ROUND_HALF_UP)


def _shown(amount: Decimal) -> str:
    return f"{amount:.2f}"


def _branch(rec, columns) -> str:
    return S.orgnum_to_branch5(rec["ORGNUM"]) if "ORGNUM" in columns else ""


# ── 读一份副本 ──────────────────────────────────────────────────────────────


def collect(folder: Path, period: str, first: dt.date, last: dt.date, docnums: frozenset = frozenset()) -> dict:
    """从复制出来的账套表读出这个月要交回的内容（口径见文件头）。"""
    started = time.monotonic()
    diag = {"rows": {}, "bad_rows": {}, "missing_tables": [], "orphan_lines": 0, "unbalanced": [],
            "trntyp_unknown": 0}
    present = {name for name in TABLES if (folder / f"{name}.DBF").is_file()}
    if any(name not in present for name in REQUIRED):
        raise RequestFailed("account_tables_missing")
    diag["missing_tables"] = [name for name in TABLES if name not in present]

    def month(day) -> bool:
        return bool(day) and first <= day <= last

    def named(docnum) -> bool:
        return docnum.upper() in docnums

    infos = _rows(folder, "ISINFO", diag, lambda r, c, _g: (
        {"name": _text(_get(r, c, "THINAM")), "tax_id": _text(_get(r, c, "TAXID")), "branch": _branch(r, c)},
        {"cash": _text(_get(r, c, "ACCNUM00")), "stock": _text(_get(r, c, "ACCNUM04")),
         "purchases": _text(_get(r, c, "ACCNUM18")), "periodic": _text(_get(r, c, "ISPERPETUA")).upper() == "N"}))
    company, settings = infos[0] if infos else (
        {"name": "", "tax_id": "", "branch": ""}, {"cash": "", "stock": "", "purchases": "", "periodic": False})

    try:
        calendar = fiscal_period.load(folder)
    except Exception:
        calendar = None
    periods = [{"index": p.index, "slot": p.slot, "beg": p.beg.isoformat(), "end": p.end.isoformat()}
               for p in (calendar.periods if calendar else ())]

    accounts = _rows(folder, "GLACC", diag, lambda r, c, _g: {
        "code": _text(_get(r, c, "ACCNUM")), "name": _text(_get(r, c, "ACCNAM")),
        "name2": _text(_get(r, c, "ACCNAM2")), "group": _text(_get(r, c, "GROUP")),
        "level": _text(_get(r, c, "LEVEL")), "parent": _text(_get(r, c, "PARENT"))})
    accounts = [row for row in accounts if row["code"]]

    sums: dict = defaultdict(lambda: defaultdict(Decimal))

    def balance(rec, columns, _gone):
        code = _text(_get(rec, columns, "ACCNUM"))
        if not code:
            return None
        values = {name: _money(rec[name]) for name in sorted(columns) if _BALANCE_COLUMN.fullmatch(name)}
        for name, value in values.items():
            sums[code][name] += value
        return code

    _rows(folder, "GLBAL", diag, balance)
    balances = [{"code": code, "values": {name: _shown(value) for name, value in sorted(values.items()) if value}}
                for code, values in sorted(sums.items())]

    heads = {}

    def head(rec, columns, _gone):
        voucher = _text(_get(rec, columns, "VOUCHER"))
        if voucher:
            heads[voucher] = {"voucher": voucher, "book": _text(_get(rec, columns, "JNLTYP")),
                              "date": _iso(_get(rec, columns, "VOUDAT")), "descrp": _text(_get(rec, columns, "DESCRP")),
                              "docstat": _text(_get(rec, columns, "DOCSTAT")).upper(),
                              "trnstat": _text(_get(rec, columns, "TRNSTAT")),
                              "creby": _text(_get(rec, columns, "CREBY"))}
        return None

    _rows(folder, "GLJNL", diag, head)

    moved: dict = defaultdict(Decimal)
    picked: dict = defaultdict(list)
    shown = {"lines": 0}

    def line(rec, columns, _gone):
        voucher = _text(_get(rec, columns, "VOUCHER"))
        header = heads.get(voucher)
        if header is None:
            diag["orphan_lines"] += 1  # 没有凭证头的行（Express 里看不到）：不算
            return None
        day = _day(_get(rec, columns, "VOUDAT"))
        if day is None:
            raise ValueError("line without a date")
        account = _text(_get(rec, columns, "ACCNUM"))
        trntyp = _text(_get(rec, columns, "TRNTYP")).upper()
        amount = _money(_get(rec, columns, "AMOUNT"))
        if header["docstat"] != CANCELLED and day <= last:
            moved[(account, f"{day.year:04d}-{day.month:02d}", trntyp)] += amount
        if month(day) or named(voucher):
            shown["lines"] += 1
            if shown["lines"] > JOURNAL_LINES_MAX:
                raise RequestFailed("too_large")
            picked[voucher].append({"seq": _text(_get(rec, columns, "SEQIT")), "account": account,
                                    "date": day.isoformat(), "descrp": _text(_get(rec, columns, "DESCRP")),
                                    "trntyp": trntyp, "amount": _shown(amount),
                                    "dept": _text(_get(rec, columns, "DEPCOD"))})
        return None

    _rows(folder, "GLJNLIT", diag, line)
    movements = [{"code": code, "month": when, "trntyp": trntyp, "amount": _shown(amount)}
                 for (code, when, trntyp), amount in sorted(moved.items()) if amount]
    journal = []
    for voucher in sorted(picked):
        lines = picked[voucher]
        journal.append({**heads[voucher], "lines": lines})
        if heads[voucher]["docstat"] == CANCELLED:
            continue
        debit = sum((Decimal(item["amount"]) for item in lines if item["trntyp"] in DEBIT), Decimal(0))
        credit = sum((Decimal(item["amount"]) for item in lines if item["trntyp"] in CREDIT), Decimal(0))
        unknown = [item for item in lines if item["trntyp"] not in DEBIT + CREDIT]
        diag["trntyp_unknown"] += len(unknown)
        if debit != credit or unknown:
            diag["unbalanced"].append(voucher)
    diag["unbalanced"] = diag["unbalanced"][:UNBALANCED_SHOWN] + (
        ["..."] if len(diag["unbalanced"]) > UNBALANCED_SHOWN else [])

    def vat(rec, columns, gone):
        docnum = _text(_get(rec, columns, "DOCNUM"))
        dates = [_day(_get(rec, columns, name)) for name in ("VATPRD", "VATDAT", "DOCDAT")]
        if not (named(docnum) or (not gone and any(month(day) for day in dates))):
            return None
        extra = {name: _shown(_money(rec[name])) for name in sorted(columns)
                 if _VAT_COLUMN.fullmatch(name) and name not in ("AMT01", "VAT01") and _money(rec[name])}
        return {"vatrec": _text(_get(rec, columns, "VATREC")).upper(), "rectyp": _text(_get(rec, columns, "RECTYP")),
                "vatprd": _iso(dates[0]), "vatdat": _iso(dates[1]), "docdat": _iso(dates[2]), "docnum": docnum,
                "refnum": _text(_get(rec, columns, "REFNUM")), "descrp": _text(_get(rec, columns, "DESCRP")),
                "prenam": _text(_get(rec, columns, "PRENAM")), "taxid": _text(_get(rec, columns, "TAXID")),
                "branch": _branch(rec, columns), "docstat": _text(_get(rec, columns, "DOCSTAT")).upper(),
                "amt01": _shown(_money(_get(rec, columns, "AMT01"))),
                "vat01": _shown(_money(_get(rec, columns, "VAT01"))), "extra": extra, "deleted": bool(gone)}

    vat_rows = _rows(folder, "ISVAT", diag, vat, deleted=True)

    parties = {}
    for table, code_column, name_column in (("APMAS", "SUPCOD", "SUPNAM"), ("ARMAS", "CUSCOD", "CUSNAM")):
        found = {}
        for row in _rows(folder, table, diag, lambda r, c, _g, code_column=code_column, name_column=name_column: (
                _text(_get(r, c, code_column)), _text(_get(r, c, name_column)), _text(_get(r, c, "TAXID")),
                _text(_get(r, c, "ACCNUM")))):
            if row[0]:
                found.setdefault(row[0], row)
        parties[table] = found

    documents = []
    for table, side, code_column, ref_column, masters in (("APTRN", "AP", "SUPCOD", "REFNUM", "APMAS"),
                                                          ("ARTRN", "AR", "CUSCOD", "YOUREF", "ARMAS")):
        def document(rec, columns, gone, side=side, code_column=code_column, ref_column=ref_column, masters=masters):
            docnum = _text(_get(rec, columns, "DOCNUM"))
            docdat = _day(_get(rec, columns, "DOCDAT"))
            if not (named(docnum) or (not gone and month(docdat))):
                return None
            party = _text(_get(rec, columns, code_column))
            _code, name, tax_id, account = parties[masters].get(party, (party, "", "", ""))
            return {"table": side, "rectyp": _text(_get(rec, columns, "RECTYP")), "docnum": docnum,
                    "docdat": _iso(docdat), "ref": _text(_get(rec, columns, ref_column)), "party": party,
                    "party_name": name, "party_taxid": tax_id, "party_account": account,
                    "flgvat": _text(_get(rec, columns, "FLGVAT")),
                    "amount": _shown(_money(_get(rec, columns, "AMOUNT"))),
                    "netval": _shown(_money(_get(rec, columns, "NETVAL"))),
                    "vatamt": _shown(_money(_get(rec, columns, "VATAMT"))),
                    "netamt": _shown(_money(_get(rec, columns, "NETAMT"))),
                    "docstat": _text(_get(rec, columns, "DOCSTAT")).upper(),
                    "userid": _text(_get(rec, columns, "USERID")), "deleted": bool(gone)}

        documents.extend(_rows(folder, table, diag, document, deleted=True))

    diag["read_seconds"] = round(time.monotonic() - started, 2)
    return {"version": RESULT_VERSION, "period": period, "company": company, "settings": settings, "calendar": periods,
            "accounts": accounts, "balances": balances, "movements": movements, "journal": journal,
            "vat": vat_rows, "documents": documents, "diagnostics": diag}


# ── 处理函数（request_worker.HANDLERS["express_read"]）────────────────────────


@S.entry("express_read")   # 只读入口（ADR-029）
def read_books(cfg, params: dict, *, sleep: Callable[[float], None] = time.sleep) -> Result:
    """读一本账套的一个月：{account_set, account_root, period: "YYYY-MM", docnums: [...]}。"""
    times_start()
    period, first, last = _period(params.get("period"))
    docnums = _docnums(params.get("docnums"))
    folder = resolve(cfg, params.get("account_set"), params.get("account_root"))
    data = None
    # 一份副本跨几次重读：每次先重取各表戳（每表 32 字节表头），只补抄变了的表；借贷不平而源一张没变 → 重读也是同一份，直接照报（12-11）
    with Snapshot(folder, sleep=sleep) as snap:
        for attempt in range(READS):
            try:
                copied, changed = snap.refresh()
                if data is not None and not copied and not data["diagnostics"].get("snapshot_changed"):
                    break  # 借贷不平、源文件没变：不重抄、不重读，照报不平
                read = collect(snap.target, period, first, last, docnums)
            except _Unreadable as error:
                log.info("账套副本读不全，稍后重读: %s", error)
                snap.forget()
            else:
                data = read
                if changed:
                    # 复制途中有人在写：副本可能只有一张单的一部分（单据、税务记录有，凭证没有），借贷照样平，只能重读（只补抄变了的表）
                    log.info("复制账套途中有表变了，稍后重读")
                    data["diagnostics"]["snapshot_changed"] = True
                elif not data["diagnostics"]["unbalanced"] or attempt >= 1:
                    break  # 借贷不平只重读一次，仍不平照报
            if attempt == READS - 1:
                break
            sleep(REREAD_WAIT)
    if data is None:
        raise RequestFailed("account_unreadable")
    data["account_set"] = folder.name
    data["read_at"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    content = gzip.compress(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if len(content) > MAX_BYTES["express_read"]:
        raise RequestFailed("too_large")
    return Result(content, {"format": "json.gz", "version": RESULT_VERSION, "vouchers": len(data["journal"]),
                            "vat": len(data["vat"]), "documents": len(data["documents"]), **times()})
