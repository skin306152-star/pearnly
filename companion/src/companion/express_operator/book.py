# -*- coding: utf-8 -*-
"""读账套（只读）：开录前记下各表行数，录完 / 续录时只读新增的行；逐字段核对；找「这张单存没存」。

经读取层（``dbf_schema``）以共享只读方式直接读要的那几行（尾部一次预取 / 按索引取命中行 / 按栏块读），Express 开着账套照样能读，
账套里的文件一个字节都不动；不整表复制到本机（ADR-029）。行数只读表头 8 个字节。金额口径同直写（``dbf_fields``）：NETVAL 税前、VATAMT 税、NETAMT 含税；明细看 STCRD，
有税的单另看 ISVAT 的 AMT01 / VAT01。
"""
from __future__ import annotations

import datetime as dt
import struct
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Protocol

from ..express_entry import entry as _entry
from . import payment
from .draft import DOC_TYPES, Draft, money

DOC_TABLES = ("APTRN", "ARTRN", "STCRD", "ISVAT")
# 凭证表（GLJNL.VOUCHER = 单号）：存完一张单 Express 最后才写凭证（11-13 测试机2 半截单 IV0000045：单头金额 0、STCRD 1 行、
# GLJNL / GLJNLIT / ISVAT 都没有；69EXP\TEST 原生 42 张有效 IV / HS 每张都有同号凭证）。表大，只在判「存完没有」时读
JOURNAL = "GLJNL"
STATE_TABLES = DOC_TABLES + (JOURNAL,) + payment.TABLES
# 半截单缺什么（回执 meta.operator.partial.missing、原因 partial_saved）
GAP_TOTAL = "total"
GAP_LINES = "lines"
GAP_JOURNAL = "journal"
GAP_VAT = "vat"
GAP_PAYMENT = "payment"  # 存成了付现金，付款方式还没改过去（12-24）


class Uncounted(RuntimeError):
    """要读「这之后新增的行」，可开录前没记下这张表的行数：从头整读一本大账套的凭证明细约 290 MB，不读，按读不了交人（D-265）。"""


class Book(Protocol):
    def counts(self, tables: Iterable[str] = DOC_TABLES) -> Dict[str, int]: ...

    def rows_since(self, since: Dict[str, int], tables: Iterable[str] = DOC_TABLES) -> Dict[str, List[Dict]]: ...


def _plain(value):
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, str):
        return value.rstrip()
    return value


def _field(rec, column: str):
    """真账套里偶有坏数字（如数值栏只存了「.」，10-26 实机 69EXP\\test）：读不出的栏给 None，不让整张表读不了。"""
    try:
        return _plain(rec[column])
    except Exception:  # noqa: BLE001
        return None


def keys_for_picture(code: str, picture: str) -> str:
    """按账套的编码格式（Express 的 ``STPICT``，如 ``99-!!!!-!!!!!!``）算往格子里敲哪些字：格式里的分隔符（不是字母、数字、空格，
    也不是占位符 ``!`` ``#``）是固定字符，光标走到那一位时 Express 自己补上并跳过，再敲一次就占了后面的位置（12-22 云端真机：
    要 ``15-GENI-PS2``，敲出来是 ``15--GEN-I-PS2``）。编码在固定位上正是那个字符就不敲它；编码里的空格照敲（``14-SUH -PS2``）。

    编码比格式长、或固定位上不是那个字符（编码不合这本账套的格式）：原样全敲，由敲完的读回核对兜底。没有格式也原样。"""
    code, picture = str(code or ""), str(picture or "").rstrip()
    fixed = [not (ch.isalnum() or ch in " !#") for ch in picture]
    if not any(fixed) or len(code) > len(picture):
        return code
    out = []
    for index, ch in enumerate(code):
        if fixed[index]:
            if ch != picture[index]:
                return code
            continue
        out.append(ch)
    return "".join(out)


class DbfBook:
    """真账套。``account_dir`` 是这本账套的文件夹（批次开录前已核对是这家公司的这本）。"""

    # 表被独占（Express 整理 / 压缩账套）打不开：隔这么久再读尾部，都不行把错误交给调用方（同 ``express_read.COPY_WAITS``）
    BUSY_WAITS = (3.0, 10.0, 20.0)
    OPENING_WAITS = (3.0, 10.0)   # 开录前数行数：还没录，等不到就放回队列、过半分钟再来，不久占着写账线

    def __init__(self, account_dir, *, sleep=None):
        import time

        self.dir = Path(account_dir)
        self._sleep = sleep or time.sleep

    def _path(self, name: str) -> Optional[Path]:
        for entry in self.dir.iterdir():
            if entry.name.upper() == f"{name}.DBF":
                return entry
        return None

    def picture(self, name: str = "STPICT") -> str:
        """账套设置里的编码格式（ISINFO 的 ``STPICT`` 物料编码等；右边补的空格去掉）。读不到、没有这一栏回空串。只读、一本账套读一次。"""
        cache = self.__dict__.setdefault("_pictures", {})
        if name not in cache:
            try:
                rows = self._tail("ISINFO", 0) or []
                cache[name] = str((rows[0] if rows else {}).get(name.upper()) or "").rstrip()
            except Exception:  # noqa: BLE001 - 读不到按没有格式敲（读回核对兜底）
                cache[name] = ""
        return cache[name]

    def counts(self, tables: Iterable[str] = STATE_TABLES) -> Dict[str, int]:
        """各表行数（只读表头 8 个字节）；含凭证表，判「存完没有」时只读这之后的凭证。"""
        from .. import dbf_schema as S

        out = {}
        for name in tables:
            path = self._path(name)
            if path is not None:
                try:
                    with S.open_raw(path) as reader:
                        out[name] = struct.unpack("<I", reader.read(8)[4:8])[0]
                except OSError:
                    if name not in payment.TABLES:   # 付款方式的几张表只有选了付款方式的单才看：这会儿打不开不挡别的单（要看的单走 opening_counts）
                        raise
        return out

    def opening_counts(self, needed: Iterable[str] = (), sleep=None) -> Dict[str, int]:
        """开录前的行数，``needed`` 里的一张都不能少：有表被占着、够不到就按 ``OPENING_WAITS`` 隔几秒再数，仍数不到抛 ``Busy``（一个字没录，
        按「等账套」放回，过一会儿再来；``express_open`` = 表被占着，不是就是够不到）。少记一张，存完核对时就不知道从哪一行读起（D-265）。
        ``sleep``：批次的等待（点了停止就抛出来，不等满）。"""
        from ..account_write_lock import Busy

        for wait in (*self.OPENING_WAITS, None):
            held = True
            try:
                out = self.counts()
                missing = [name for name in needed if name not in out and self._path(name) is not None]
            except OSError as error:
                missing, held = [type(error).__name__], isinstance(error, PermissionError)
            if not missing:
                return out
            if wait is None:
                busy = Busy(f"rows not counted before entry: {', '.join(missing)}")
                busy.express_open = held
                raise busy
            (sleep or self._sleep)(wait)
        raise AssertionError("unreachable")

    @_entry("operator_readback")   # 代录写后读回（ADR-029）
    def rows_since(self, since: Dict[str, int], tables: Iterable[str] = DOC_TABLES) -> Dict[str, List[Dict]]:
        """各表第 ``since[表]`` 行起（0 起）的行（全栏 + ``_row`` / ``_del``）。经读取层直接读尾部这一段（一次预取），不整表复制到本机
        （12-10：BIGA 上 APTRN / ARTRN / STCRD / ISVAT 每次复制约 313 MB，客户机上一张代录单要几分钟）。表被独占打不开：按
        ``BUSY_WAITS`` 隔几秒再读尾部（以前退回整表复制，可独占时复制同样打不开），都不行回 ``account_busy`` / ``account_unreachable``
        （与原来复制失败时相同）。"""
        from ..request_contract import RequestFailed

        tables = list(tables)
        for wait in (*self.BUSY_WAITS, None):
            try:
                lost = [name for name in tables if since and name not in since and self._path(name) is not None]
                if lost:   # ``since`` 空 = 有意从头读（预检看整张主档）
                    raise Uncounted(f"rows before entry unknown: {', '.join(lost)}")
                return {name: rows for name in tables if (rows := self._tail(name, since.get(name, 0))) is not None}
            except PermissionError:
                code = "account_busy"
            except OSError:
                code = "account_unreachable"
            if wait is None:
                raise RequestFailed(code)
            self._sleep(wait)
        raise AssertionError("unreachable")

    def _tail(self, name: str, start: int) -> Optional[List[Dict]]:
        import dbf

        from .. import dbf_schema as S

        path = self._path(name)
        if path is None:
            return None
        table = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        table.open(dbf.READ_ONLY)
        try:
            columns = [str(c).upper() for c in table.field_names]
            S.prefetch(table, start)
            rows = []
            for index in range(max(0, start), len(table)):
                rec = table[index]
                row = {c: _field(rec, c) for c in columns}
                row.update({"_row": index, "_del": bool(dbf.is_deleted(rec))})
                rows.append(row)
            return rows
        finally:
            table.close()

    def rows_with(self, table: str, column: str, values: Iterable[str]) -> List[Dict]:
        """``column`` 等于这些值的未删行（全栏）：按 Express 索引只读命中行，用不了索引经读取层整读（12-10，代录预检以前整表复制再全读）。"""
        import dbf

        from .. import cdx_lookup
        from .. import dbf_schema as S

        values = sorted({str(v or "").strip() for v in values if str(v or "").strip()})
        path = self._path(table)
        if path is None or not values:
            return []
        found = cdx_lookup.find_many(self.dir, table, column, values)
        t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        t.open(dbf.READ_ONLY)
        try:
            columns = [str(c).upper() for c in t.field_names]
            rows = (S.live_rows(t) if found is None
                    else cdx_lookup.records(t, sorted({n for hits in found.values() for n in hits}), live=True))
            wanted = set(values)
            return [dict({c: _field(r, c) for c in columns}, _row=dbf.recno(r), _del=False)
                    for r in rows if str(r[column] or "").strip() in wanted]
        finally:
            t.close()

    def item_names(self, codes: Iterable[str]) -> Dict[str, str]:
        """这几个品码在商品主档里的品名 ``{码: STKDES}``（按索引只读命中行）。"""
        return {str(r.get("STKCOD") or "").strip(): str(r.get("STKDES") or "").strip()
                for r in self.rows_with("STMAS", "STKCOD", codes)}

    def name_editable(self, side: str) -> Optional[bool]:
        """这本账套录单时品名能不能改（ISINFO 的 ED_PSTKDES 采购 / ED_SSTKDES 销售 = Y）：能改的，品码回车后先停在品名格。读不到回 None。"""
        from ..account_rules import _first

        value = (_first(self.dir, "ISINFO") or {}).get("ED_PSTKDES" if side == "purchase" else "ED_SSTKDES")
        return None if value is None else str(value).strip().upper() == "Y"

    def warehouses(self) -> Dict[str, str]:
        """这本账套的仓库表 ``{仓码: 名称}``（与直写核仓码同一份读法）。"""
        from ..stock_location import warehouses

        return warehouses(self.dir)


def opening_counts(book, draft=None, sleep=None) -> Dict[str, int]:
    """开录前记各表行数：真账套要把这张单存完要核的表（含付款方式的几张）都数到才算；没有这一道的（假账套、网页账本）照旧数一次。"""
    count = getattr(book, "opening_counts", None)
    if count is None:
        return book.counts()
    return count(payment.tables(draft, DOC_TABLES + (JOURNAL,)) if draft is not None else DOC_TABLES + (JOURNAL,), sleep=sleep)


# ── 核对 ──────────────────────────────────────────────────────────────────
def _text(value) -> str:
    return str(value or "").strip()


def _num(value) -> Decimal:
    return money(value or 0)


def _near(value) -> Decimal:
    """库存数量、换算系数：双精度栏带尾巴，Express 存到 3 位小数（35.851 × 35.851 存成 1285.294）。"""
    return Decimal(str(value or 0)).quantize(Decimal("0.001"), ROUND_HALF_UP)


def _qty(value) -> str:
    text = f"{Decimal(str(value or 0)):f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _day(value) -> Optional[dt.date]:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str) and value:
        return dt.date.fromisoformat(value[:10])
    return None


def heads_for(draft: Draft, rows: Dict[str, List[Dict]]) -> List[Dict]:
    spec = DOC_TYPES[draft.doc_type]
    return [r for r in rows.get(spec["head"], []) if not r.get("_del")
            and _text(r.get("DOCNUM")).upper().startswith(draft.doc_type)]


def _live(rows: Dict[str, List[Dict]], table: str, column: str, docnum: str) -> int:
    return sum(1 for r in rows.get(table, []) if not r.get("_del") and _text(r.get(column)) == docnum)


def gaps(draft: Draft, head: Dict, rows: Dict[str, List[Dict]]) -> List[str]:
    """这张单头在账套里缺什么才算存完（按类，四种单同一口径；没读的表不判）：含税合计对上、明细行数够、有同号凭证、
    有税的单有进项 / 销项税记录（服务品收付实现 ``srv_vattyp`` 2 原生不写 ISVAT，不要求）、选了付款方式的记的是那一种（``payment``）。空列表 = 已完整。"""
    docnum = _text(head.get("DOCNUM"))
    want = draft.totals()
    missing = []
    if _num(head.get("NETAMT")) != want["total"]:
        missing.append(GAP_TOTAL)
    if "STCRD" in rows and _live(rows, "STCRD", "DOCNUM", docnum) < len(draft.lines):
        missing.append(GAP_LINES)
    if JOURNAL in rows and not _live(rows, JOURNAL, "VOUCHER", docnum):
        missing.append(GAP_JOURNAL)
    if want["vat"] != 0 and draft.srv_vattyp != "2" and "ISVAT" in rows and not _live(rows, "ISVAT", "DOCNUM", docnum):
        missing.append(GAP_VAT)
    if payment.problems(draft, head, rows):
        missing.append(GAP_PAYMENT)
    return missing


# 空单头上都该是 0 的金额栏（进货、销货两张表各有其中一部分）
_AMOUNTS = ("AMOUNT", "DISCAMT", "ADVAMT", "TOTAL", "AMTRAT0", "VATAMT", "NETAMT", "NETVAL", "PAYAMT", "RCVAMT", "REMAMT",
            "CSHPAY", "CHQPAY", "CSHRCV", "CHQRCV", "INTPAY", "INTRCV", "TAX", "CHQPAS")


def is_empty(draft: Draft, head: Dict, rows: Dict[str, List[Dict]], user: str) -> bool:
    """这张单头是不是代录自己开的、一个字没录进去的空单（D-19，12-24）：只有它才让人在对话里点【作废】。缺一条就不算：
    明细、凭证、税记录三张表都读到了、都没有它的行；金额栏全是 0；进货单头的对方单号填着且就是这张票的（销售配方不填这一栏）；
    单头的 USERID 是代录登录 Express 用的账号（表里没有建单人栏，12-24 真机）。"""
    docnum, spec = _text(head.get("DOCNUM")), DOC_TYPES[draft.doc_type]
    if not docnum or not user or _text(head.get("USERID")).upper() != user.strip().upper():
        return False
    for table, column in (("STCRD", "DOCNUM"), (JOURNAL, "VOUCHER"), ("ISVAT", "DOCNUM")):
        if table not in rows or _live(rows, table, column, docnum):
            return False
    if any(_num(head.get(name)) != 0 for name in _AMOUNTS):
        return False
    ref = _text(head.get(spec["ref"]))
    if spec["side"] == "purchase":
        return bool(ref) and ref == draft.ref_no
    # 销售票面号打成单号的那种：作废后这个号再也用不了，重录会换成别的号、税表与印出来的票对不上——不给作废，照旧交人
    return docnum.upper() not in {draft.ref_no.upper(), draft.docnum.upper()} and (not ref or ref == draft.ref_no)


def find_saved(draft: Draft, rows: Dict[str, List[Dict]], user: str = "") -> Dict:
    """在这张单开录之后新增的行里找它，判「已完整 / 半截 / 没写」。回 ``{"docnum": 已完整的单号或空, "partial": [{"docnum",
    "missing"}], "placeholders": [半截单号]}``。

    按对方码 + 日期 +（有的话）对方单号认这张的单头（作废的不算）；再按 :func:`gaps` 看存完没有。录到明细时 Express 先写一张金额 0
    的单头占号、保存才填金额，保存途中停住（认不出的框、Express 被关）就留下半截单：单头在、金额 / 明细 / 凭证 / 税缺一样或几样。
    半截单不自动改、不作废，带单号交给人（``placeholders`` 是同一批单号，旧字段照旧给）。整段里只有一张、又认准是空单头的
    （:func:`is_empty`，``user`` = 代录登录 Express 的账号）另带 ``empty``：对话里给【作废】，人点了才作废（批次 ``_void_empty``）。"""
    spec = DOC_TYPES[draft.doc_type]
    docnum, partial = "", []
    for head in heads_for(draft, rows):
        same_party = _text(head.get(spec["party"])) == draft.party_code
        same_day = _day(head.get("DOCDAT")) == draft.day
        # 对方单号：单头这一栏空着就不比（销项配方不填 YOUREF，11-14 测试机2 IV0000048：草稿带对方单号、单头空着，原来因此认不出
        # 这张半截单；11-13 IV0000045 同样）；填了就要一致
        head_ref = _text(head.get(spec["ref"]))
        same_ref = not draft.ref_no or not head_ref or head_ref == draft.ref_no
        if not (same_party and same_day and same_ref) or _text(head.get("DOCSTAT")).upper() == "C":
            continue
        missing = gaps(draft, head, rows)
        if missing:
            partial.append({"docnum": _text(head.get("DOCNUM")), "missing": missing, "empty": is_empty(draft, head, rows, user),
                            **({"cash": True} if missing == [GAP_PAYMENT] and payment.recorded_as_cash(draft, head, rows) else {})})
        else:
            docnum = _text(head.get("DOCNUM"))
    partial = [p for p in partial if p["docnum"] != docnum]
    empty = [row.pop("empty") for row in partial]
    if empty == [True]:
        partial[0]["empty"] = True
    return {"docnum": docnum, "partial": partial, "placeholders": [p["docnum"] for p in partial]}


def state_of(draft: Draft, book: "Book", since: Dict[str, int]) -> Dict:
    """读账套判这张（含凭证表）：同 :func:`find_saved`。"""
    user = getattr(book, "user", None)   # 装配时挂上（``host.express_factory``）；认不出登录账号就没有 ``empty``
    return find_saved(draft, book.rows_since(since, payment.tables(draft, DOC_TABLES + (JOURNAL,))), str(user() or "") if callable(user) else "")


def compare(draft: Draft, rows: Dict[str, List[Dict]], docnum: str = "", *, check_ref: bool = True) -> Dict:
    """录完逐字段核对。回 ``{"ok", "docnum", "diffs": [{"field", "want", "got"}]}``。
    ``check_ref``：这种表单的配方填不填对方单号（销项的「อ้างอิง」是哪一栏还没在服务器版上录样本核过，评估 §16）；不填就不比。"""
    spec = DOC_TYPES[draft.doc_type]
    heads = heads_for(draft, rows)
    if docnum:
        heads = [h for h in heads if _text(h.get("DOCNUM")) == docnum] or heads
    real = [h for h in heads if _num(h.get("NETAMT")) != 0] or heads
    if not real:
        return {"ok": False, "docnum": "", "diffs": [{"field": "head", "want": draft.doc_type, "got": ""}]}
    head = real[-1]
    docnum = _text(head.get("DOCNUM"))
    diffs: List[Dict] = []

    def check(name, want, got):
        if want != got:
            diffs.append({"field": name, "want": str(want), "got": str(got)})

    extra = [_text(h.get("DOCNUM")) for h in heads if h is not head and _num(h.get("NETAMT")) == 0]
    if extra:
        diffs.append({"field": "placeholders", "want": "", "got": ",".join(extra)})
    if draft.docnum:
        check("docnum", draft.docnum, docnum)
    check("party", draft.party_code, _text(head.get(spec["party"])))
    check("date", draft.day, _day(head.get("DOCDAT")))
    if draft.ref_no and check_ref:
        check("ref", draft.ref_no, _text(head.get(spec["ref"])))
    # 部门（12-18）：选了部门 / 「不记部门」才比（单头与明细同一个值，实录三表一致）；没带 = 照单据簿默认，不比
    dept = draft.department if (draft.department or draft.department_none) else None
    if dept is not None:
        check("department", dept, _text(head.get("DEPCOD")))
    if draft.due:
        check("credit_days", draft.credit_days, _qty(head.get("PAYTRM")))
        check("due", dt.date.fromisoformat(draft.due), _day(head.get("DUEDAT")))
    check("head_disc", money(draft.head_disc or 0), _num(head.get("DISCAMT")))
    if draft.tax_rate:
        check("tax_rate", _near(draft.tax_rate), _near(head.get("VATRAT")))
    for name, wanted, got in payment.problems(draft, head, rows):
        diffs.append({"field": f"payment.{name}", "want": wanted, "got": got})
    want = draft.totals()
    check("net", want["net"], _num(head.get("NETVAL")))
    check("vat", want["vat"], _num(head.get("VATAMT")))
    check("total", want["total"], _num(head.get("NETAMT")))
    lines = sorted((r for r in rows.get("STCRD", []) if not r.get("_del") and _text(r.get("DOCNUM")) == docnum),
                   key=lambda r: (_text(r.get("SEQNUM")).rjust(5), r.get("_row", 0)))
    check("line_count", len(draft.lines), len(lines))
    for index, (line, got) in enumerate(zip(draft.lines, lines), start=1):
        check(f"line{index}.item", line.item_code, _text(got.get("STKCOD")))
        if line.loc:
            check(f"line{index}.loc", line.loc, _text(got.get("LOCCOD")))
        check(f"line{index}.qty", _qty(line.qty), _qty(got.get("TRNQTY")))
        if line.unit_code:
            check(f"line{index}.unit", line.unit_code, _text(got.get("TQUCOD")))
            check(f"line{index}.factor", _near(line.factor), _near(got.get("TFACTOR")))
            # 动结存的是库存单位数量（12-22 真机 RR2400197：3 件按 ×7 入了 21 件，金额还是对的）
            check(f"line{index}.base_qty", _near(Decimal(line.qty) * Decimal(line.factor)), _near(got.get("XTRNQTY")))
        check(f"line{index}.price", money(line.unit_price), _num(got.get("UNITPR")))
        check(f"line{index}.disc", money(line.disc or 0), _num(got.get("DISCAMT")))
        check(f"line{index}.amount", line.amount, _num(got.get("TRNVAL")))
        if dept is not None:
            check(f"line{index}.department", dept, _text(got.get("DEPCOD")))
    if want["vat"] != 0 and draft.srv_vattyp != "2":  # 服务品收付实现：原生不写税记录（11-13 LAB70SV2B）
        vat_rows = [r for r in rows.get("ISVAT", []) if not r.get("_del") and _text(r.get("DOCNUM")) == docnum]
        # 有免税行时进项税记录的应税基数只记应税部分、免税部分记 AMTRAT0（原生，语料 158 本；10-29 TEST2 实测 RR0000086 / 087
        # 原来按整张税前比被误判不符）
        exempt = sum((line.amount for line in draft.lines if line.exempt), Decimal(0))
        if not vat_rows:
            diffs.append({"field": "isvat", "want": "1", "got": "0"})
        else:
            check("isvat.amt", want["net"] - exempt, _num(vat_rows[-1].get("AMT01")))
            check("isvat.vat", want["vat"], _num(vat_rows[-1].get("VAT01")))
            if exempt:
                check("isvat.exempt", exempt, _num(vat_rows[-1].get("AMTRAT0")))
    return {"ok": not diffs, "docnum": docnum, "diffs": diffs}
