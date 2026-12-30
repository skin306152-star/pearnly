# -*- coding: utf-8 -*-
"""按 CDX 索引找行号（cdx_lookup，12-03 NLT 写前检查提速）：runner 输出的解析；收款走「按索引」时与整表读结论、写出的字节完全相同。

真 runner 的 ``ROWS`` 在测试机上用真账副本验（``scripts/express-receipt-shared-regression.py``）；这里用一个整表扫描实现的假查找
（与 runner 同一语义：字段等于值的行，含软删行，升序）把收款写路切到「按索引」分支。"""

from __future__ import annotations

import hashlib
from pathlib import Path

import dbf
import pytest

from companion import cdx_lookup, dbf_receipt as R, dbf_schema as S
from test_dbf_receipt import _payload, _write, acct  # noqa: F401  (fixture)


def test_parse_groups_hits_per_query_in_order():
    text = "hit|1|9\nhit|0|5\nhit|0|3\nhit|0|5\nrows_done=.T.\n"
    assert cdx_lookup.parse(text, 3) == ([[3, 5], [9], []], False)


def test_express_tags_leave_out_deleted_rows_and_say_so():
    """Express 自己的标签都带 FOR .NOT.DELETED()（12-03 真账套实测）：runner 照用、回 live|序号。"""
    assert cdx_lookup.parse("live|0\nhit|0|4\nrows_done=.T.\n", 1) == ([[4]], True)


def test_a_query_without_a_plain_index_means_read_the_whole_table():
    assert cdx_lookup.parse("hit|0|3\nnotag|1\nrows_done=.T.\n", 2) is None


def test_an_unfinished_run_is_an_error():
    with pytest.raises(RuntimeError):
        cdx_lookup.parse("hit|0|3\n", 1)


def test_no_runner_reads_the_whole_table(tmp_path):
    assert cdx_lookup.find_many(tmp_path, "ARTRN", "DOCNUM", ["X"]) is None


def _scan(account_dir, table, field, values):
    t = dbf.Table(str(Path(account_dir) / f"{table}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        wanted = [str(v) for v in values]
        return {v: [dbf.recno(r) + 1 for r in t if str(r[field] or "").strip() == v] for v in wanted}
    finally:
        t.close()


def _state(folder: Path):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir()) if p.suffix.upper() == ".DBF"}


@pytest.fixture
def indexed(monkeypatch):
    calls = []

    def fake(account_dir, table, field, values, deleted=False, **_kw):
        calls.append((table, field))
        return _scan(account_dir, table, field, values)

    monkeypatch.setattr(cdx_lookup, "find_many", fake)
    return calls


PAYLOADS = [
    {},
    {"cash": "9972.00", "methods": ()},
    {"invoices": (("IVPB2400376", "10002.24"),), "methods": (("TB", "10002.00"), ("DC", "0.24"))},
    {"invoices": (("IVP42400240", "2001.00"), ("IVP42400241", "1000.00")), "cash": "3001.00", "methods": ()},
]


@pytest.mark.parametrize("over", PAYLOADS)
def test_indexed_reads_write_the_same_bytes_as_whole_table_reads(acct, tmp_path, indexed, over, monkeypatch, frozen_clock):
    import shutil

    twin = tmp_path / "twin" / acct.name
    shutil.copytree(acct, twin)
    res = _write(acct, _payload(**over))
    assert res.ok, res.error
    assert ("ARTRN", "DOCNUM") in indexed and ("ARTRN", "CUSCOD") in indexed
    monkeypatch.setattr(cdx_lookup, "find_many", lambda *a, **k: None)
    plain = R.write_receipt(_payload(**over), twin, allowed_sets=("NLTTEST",), selected_dir=str(twin))
    assert plain.ok and plain.docnum == res.docnum
    assert _state(acct) == _state(twin)


def test_indexed_reads_refuse_the_same_way(acct, indexed):
    paid = _write(acct, _payload(invoices=(("IVP42400239", "9972.00"), ("IVPAID", "300.00")), methods=(("BB", "10272.00"),)))
    missing = _write(acct, _payload(invoices=(("IVX", "50.00"),), methods=(("BB", "50.00"),)))
    other = _write(acct, _payload(customer="C2", invoices=(("IVP42400239", "10.00"),), cash="10.00", methods=()))
    assert (paid.ok, paid.error_code) == (False, R.ERR_ALREADY_COLLECTED)
    assert (missing.ok, missing.error_code) == (False, R.ERR_INVOICE_NOT_FOUND)
    assert (other.ok, other.error_code) == (False, R.ERR_INVOICE_NOT_FOUND)


def test_indexed_reads_find_a_receipt_already_written(acct, indexed):
    first = _write(acct, _payload())
    again = _write(acct, _payload())
    assert first.ok and again.ok and again.docnum == first.docnum
    t = _open(acct)
    try:
        assert len([r for r in S.live_rows(t) if str(r["DOCNUM"]).strip() == first.docnum]) == 1
    finally:
        t.close()


def test_indexed_reads_skip_numbers_already_used_even_deleted(acct, indexed):
    t = _open(acct, dbf.READ_WRITE)
    try:
        t.append({"DOCNUM": "RE2403080", "RECTYP": "9"})
        dbf.delete(t[-1])
        t.append({"DOCNUM": "RE2403081", "RECTYP": "9"})
    finally:
        t.close()
    res = _write(acct, _payload())
    assert res.ok and res.docnum == "RE2403082"


def _open(acct, mode=dbf.READ_ONLY):
    t = dbf.Table(str(acct / "ARTRN.DBF"), codepage=S.CODEPAGE)
    t.open(mode)
    return t


@pytest.mark.parametrize("over", PAYLOADS)
def test_express_style_indexes_without_deleted_rows_write_the_same_bytes(acct, tmp_path, monkeypatch, over, frozen_clock):
    """真账套的标签不含软删行：只看未删行的查找照用索引；单号占没占过（连软删行）走发号水位（``docno.counter_number``，不再要软删行
    索引）；写出的字节与整表读相同。"""
    import shutil

    twin = tmp_path / "twin" / acct.name
    shutil.copytree(acct, twin)
    asked = []

    def live_only(account_dir, table, field, values, deleted=False, **_kw):
        asked.append(deleted)
        if deleted:
            return None
        t = dbf.Table(str(Path(account_dir) / f"{table}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        t.open(dbf.READ_ONLY)
        try:
            return {str(v): [dbf.recno(r) + 1 for r in t if not dbf.is_deleted(r) and str(r[field] or "").strip() == str(v)]
                    for v in values}
        finally:
            t.close()

    monkeypatch.setattr(cdx_lookup, "find_many", live_only)
    res = _write(acct, _payload(**over))
    assert res.ok, res.error
    assert False in asked and True not in asked
    monkeypatch.setattr(cdx_lookup, "find_many", lambda *a, **k: None)
    again = _write(twin, _payload(**over))
    assert again.ok and again.docnum == res.docnum
    assert _state(acct) == _state(twin)


def test_a_prefix_lookup_sends_the_unpadded_prefix_and_needs_a_plain_tag_for_deleted_rows(acct, monkeypatch):
    """按前缀查（方案 D，12-04 主会话：按「前缀+日期」定新单号要连软删行一起数）：键不补空格到栏宽（runner 按键值前缀比对）；
    要看软删行时只认不带筛选条件的标签，只有 FOR .NOT.DELETED() 的标签时回 None（调用方整表读）。"""
    (Path(acct) / "ARTRN.CDX").write_bytes(b"x")
    monkeypatch.setattr(cdx_lookup.cdx_reindex, "runner_available", lambda: True)
    sent = []

    def run(account_dir, queries):
        sent.extend(queries)
        return outcome

    monkeypatch.setattr(cdx_lookup, "_run", run)
    outcome = ([[7, 3]], False)
    assert cdx_lookup.find_prefix(acct, "ARTRN", "DOCNUM", "SR691204-", deleted=True) == [7, 3]
    assert sent == [("ARTRN", "DOCNUM", b"SR691204-".hex().upper())]
    outcome = ([[7]], True)
    assert cdx_lookup.find_prefix(acct, "ARTRN", "DOCNUM", "SR691204-", deleted=True) is None
    assert cdx_lookup.find_prefix(acct, "ARTRN", "DOCNUM", "SR691204-") == [7]
    outcome = None
    assert cdx_lookup.find_prefix(acct, "ARTRN", "DOCNUM", "SR691204-", deleted=True) is None


def test_a_value_with_no_index_hit_is_looked_up_again_with_leading_spaces_not_read_whole(acct, monkeypatch):
    """索引按键原样比、调用方整表读按去两头空白比：账套里的码带前导空格（A层接手7 b62 回归 T8MRR「 00139」）时原值查不到。
    没命中的值在同一次补查里按「前导空格」变体再查索引（补 1…栏宽−值长 个空格），命中算命中；都没有就是真没有、不整表读
    （12-06 极端测试：新物料 / 新对方 / 新单号查不到是常态，以前一没命中就整表扫大表）。发号查重 / 补齐查漏传 ``whole_on_miss=False``，不补查。"""
    (Path(acct) / "ARTRN.CDX").write_bytes(b"x")
    monkeypatch.setattr(cdx_lookup.cdx_reindex, "runner_available", lambda: True)
    monkeypatch.setattr(cdx_lookup, "_widths", lambda account_dir, table: {"DOCNUM": 6})
    calls = []

    def run(account_dir, queries):
        calls.append(queries)
        if len(calls) == 1:
            return first
        return ([[9] if bytes.fromhex(key).decode() == " 00139" else [] for _, _, key in queries], True)

    monkeypatch.setattr(cdx_lookup, "_run", run)
    first = ([[4], []], True)
    # 「00139」原值没命中，带一个前导空格的「 00139」命中第 9 行（T8MRR）；只多一次批量查，不整表读
    assert cdx_lookup.find_many(acct, "ARTRN", "DOCNUM", ["IV1", "00139"]) == {"IV1": [4], "00139": [9]}
    assert len(calls) == 2 and [bytes.fromhex(k).decode() for _, _, k in calls[1]] == [" 00139"]
    # 新物料 / 新对方 / 新单号：变体也查不到 → 真没有（回空，不是 None）
    calls.clear()
    first = ([[]], True)
    assert cdx_lookup.find(acct, "ARTRN", "DOCNUM", "NEW1") == []
    assert [bytes.fromhex(k).decode() for _, _, k in calls[1]] == [" NEW1 ", "  NEW1"]
    # 查不到是常态的调用方不补查
    calls.clear()
    assert cdx_lookup.find(acct, "ARTRN", "DOCNUM", "IV9", whole_on_miss=False) == [] and len(calls) == 1
    # 全命中不补查
    calls.clear()
    first = ([[4], [5, 6]], True)
    assert cdx_lookup.find_many(acct, "ARTRN", "DOCNUM", ["IV1", "IV2"]) == {"IV1": [4], "IV2": [5, 6]} and len(calls) == 1
    # 补查时 runner 出错 / 要看软删行而只有不含软删的标签 → 照旧整表读
    calls.clear()
    first = ([[]], False)
    monkeypatch.setattr(cdx_lookup, "_run", lambda a, q: first if not calls.append(q) and len(calls) == 1 else None)
    assert cdx_lookup.find_many(acct, "ARTRN", "DOCNUM", ["NEW2"], deleted=True) is None



def test_a_known_prefix_field_looks_up_by_the_combined_tag_and_whole_reads_are_counted(acct, monkeypatch):
    """真账套 ISVAT 只有 ``VATREC+DOCNUM`` 标签（12-06 极端测试：每张单核税行都整表读 ISVAT）：调用方给 ``prefix=("VATREC", "P")``，
    查询栏写成「VATREC+DOCNUM」、键 = VATREC 补位 + DOCNUM 补位，runner 照「键表达式以此打头」挑到这个标签。退回整表读的每一次记进
    ``WHOLE_READS``（表.栏 → 次数），按单统计、目标 0。"""
    monkeypatch.setattr(cdx_lookup.S, "SMALL_TABLE_BYTES", -1)   # 夹具表很小：按大表计数
    (Path(acct) / "ISVAT.CDX").write_bytes(b"x")
    monkeypatch.setattr(cdx_lookup.cdx_reindex, "runner_available", lambda: True)
    monkeypatch.setattr(cdx_lookup, "_widths", lambda account_dir, table: {"VATREC": 1, "DOCNUM": 4})
    sent = []

    def run(account_dir, queries):
        sent.extend(queries)
        return outcome

    monkeypatch.setattr(cdx_lookup, "_run", run)
    outcome = ([[12]], True)
    assert cdx_lookup.find(acct, "ISVAT", "DOCNUM", "IV1", prefix=("VATREC", "P")) == [12]
    assert sent == [("ISVAT", "VATREC+DOCNUM", b"PIV1 ".hex().upper())]
    cdx_lookup.WHOLE_READS.clear()
    outcome = None   # 没有合适标签：整表读，记一笔
    assert cdx_lookup.find(acct, "ISVAT", "DOCNUM", "IV1") is None
    assert list(cdx_lookup.WHOLE_READS.values()) == [1] and next(iter(cdx_lookup.WHOLE_READS)).startswith("ISVAT.DOCNUM@")
    assert cdx_lookup.unexpected_whole_reads() == cdx_lookup.WHOLE_READS
    assert cdx_lookup.unexpected_whole_reads({"ARTRN.DOCNUM@docno": 2, "ISVAT.DOCNUM@express_repair": 1}) == {}
    cdx_lookup.WHOLE_READS.clear()


def test_too_many_leading_space_keys_read_the_whole_table_and_a_missing_combined_tag_falls_back_to_the_field(acct, monkeypatch):
    """补查变体超过 ``MAX_SPACED``（例：拿全部科目码去 STCRD 找）不在 CDX 读锁里扫几千次，按一次整表读处理；带前缀查不到组合标签的老账套
    照旧按单栏标签查（调用方本来就按前缀栏再过滤）。"""
    monkeypatch.setattr(cdx_lookup.S, "SMALL_TABLE_BYTES", -1)   # 夹具表很小：按大表计数
    (Path(acct) / "ISVAT.CDX").write_bytes(b"x")
    monkeypatch.setattr(cdx_lookup.cdx_reindex, "runner_available", lambda: True)
    monkeypatch.setattr(cdx_lookup, "_widths", lambda account_dir, table: {"VATREC": 1, "DOCNUM": 12})
    calls = []

    def run(account_dir, queries):
        calls.append(queries)
        if queries[0][1] == "VATREC+DOCNUM":
            return None
        return ([[] for _ in queries], True)

    monkeypatch.setattr(cdx_lookup, "_run", run)
    monkeypatch.setattr(cdx_lookup, "MAX_SPACED", 5)
    cdx_lookup.WHOLE_READS.clear()
    assert cdx_lookup.find(acct, "ISVAT", "DOCNUM", "IV1", prefix=("VATREC", "P"), whole_on_miss=False) == []
    assert [q[0][1] for q in calls] == ["VATREC+DOCNUM", "DOCNUM"] and not cdx_lookup.WHOLE_READS
    assert cdx_lookup.find_many(acct, "ISVAT", "DOCNUM", ["A1", "A2"]) is None   # 2 × 10 个变体 > 5
    assert sum(cdx_lookup.WHOLE_READS.values()) == 1
    cdx_lookup.WHOLE_READS.clear()


def test_a_large_read_only_table_is_read_into_memory_once_and_row_scans_of_large_tables_are_counted(acct, monkeypatch):
    """大表逐行扫（12-06 极端测试：新建对方 / 物料扫主档，一条记录一次网络往返，第一张 115 秒）：只读打开的先一次顺序读进内存再扫，
    行与整表直接读完全一样，记进 BULK_READS；读写打开的（或太大不往内存搬的）照旧逐行扫并记进 ROW_SCANS，关卡判失败。"""
    import dbf

    from companion import dbf_schema as S

    path = next(Path(acct).glob("ARTRN.DBF"))
    direct = dbf.Table(str(path), codepage=S.CODEPAGE)
    direct.open(dbf.READ_ONLY)
    want = [(dbf.recno(r), tuple(r)) for r in direct]
    direct.close()
    monkeypatch.setattr(S, "SMALL_TABLE_BYTES", -1)
    S.ROW_SCANS.clear(); S.BULK_READS.clear(); cdx_lookup.WHOLE_READS.clear()
    t = dbf.Table(str(path), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        assert [(dbf.recno(r), tuple(r)) for r in S.all_rows(t)] == want
        assert getattr(t, "_pearnly_preloaded", False) and list(S.BULK_READS) and not S.ROW_SCANS
    finally:
        t.close()
    t = dbf.Table(str(path), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        list(S.live_rows(t))
    finally:
        t.close()
    assert list(S.ROW_SCANS) and any(k.startswith("逐行扫 ARTRN@") for k in cdx_lookup.unexpected_whole_reads())
    S.ROW_SCANS.clear(); S.BULK_READS.clear()


def test_reading_a_column_by_blocks_gives_exactly_what_row_by_row_reads_give(acct, monkeypatch):
    """发号播种（12-06：逐行扫 27 万行 216 秒）改成按栏分块快读：每一行（连软删行）的值与 ``str(record[栏] or "").strip()`` 逐字相同，
    区间 ``[start, stop)`` 与只看未删行也一样；确实走了快读（不经 dbf 逐条读）。"""
    import dbf

    from companion import dbf_schema as S

    path = next(Path(acct).glob("ARTRN.DBF"))
    t = dbf.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_WRITE)
    if len(t):
        dbf.delete(t[0])   # 带一行软删（关表落盘）
    t.close()
    t = dbf.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        rows = [(dbf.is_deleted(r), str(r["DOCNUM"] or "").strip()) for r in t]
        monkeypatch.setattr(type(t), "__getitem__", lambda *a: (_ for _ in ()).throw(AssertionError("row-by-row read")))
        fast = [r["DOCNUM"] for r in S.field_rows(t, ["DOCNUM"])]
        live = [r["DOCNUM"] for r in S.field_rows(t, ["DOCNUM"], live_only=True)]
        part = [r["DOCNUM"] for r in S.field_rows(t, ["docnum"], start=1, stop=len(rows))]
    finally:
        monkeypatch.undo()
        t.close()
    assert fast == [v for _d, v in rows]
    assert live == [v for d, v in rows if not d]
    assert part == [v for _d, v in rows[1:]]


def test_a_large_file_is_read_once_per_document_and_again_when_it_changes(acct, monkeypatch, tmp_path):
    """一张单「算清单」那一段（``S.reuse_reads``）里同一份大表只读一次；文件大小或修改时间变了（有写入）就重读；出段即清。"""
    from companion import dbf_schema as S

    f = tmp_path / "ARMAS.DBF"
    f.write_bytes(b"x" * 100)
    reads = []
    real_open = open

    def counting(path, *a, **k):
        if str(path) == str(f):
            reads.append(1)
        return real_open(path, *a, **k)

    monkeypatch.setattr("builtins.open", counting)
    with S.reuse_reads():
        assert S._file_bytes(str(f), 100) == (b"x" * 100, False)
        assert S._file_bytes(str(f), 100) == (b"x" * 100, True)
        assert len(reads) == 2   # 第二次只读 8 字节表头核对行数
        with S.reuse_reads():   # 嵌套段沿用外层那份
            assert S._file_bytes(str(f), 100)[1] is True
        assert S._file_bytes(str(f), 100)[1] is True
        f.write_bytes(b"y" * 120)   # 写入：大小变了
        assert S._file_bytes(str(f), 120) == (b"y" * 120, False)
        f.write_bytes(b"y" * 4 + b"\x09" + b"y" * 115)   # 同样大小、表头行数变了（网络盘元数据缓存时）：也重读
        assert S._file_bytes(str(f), 120)[1] is False
    assert S._file_bytes(str(f), 120)[1] is False   # 段外不缓存


def test_a_combined_key_lookup_sends_the_joined_fields_and_padded_parts(acct, monkeypatch):
    """组合键前缀（12-10 收款判重）：查询式「栏1+栏2+DTOS(栏3)」，键 = 各段按栏宽补空格相连、日期段 8 位；用不了索引回 None。"""
    (Path(acct) / "ARTRN.CDX").write_bytes(b"x")
    monkeypatch.setattr(cdx_lookup.cdx_reindex, "runner_available", lambda: True)
    widths = cdx_lookup._widths(acct, "ARTRN")
    sent = []
    monkeypatch.setattr(cdx_lookup, "_run", lambda a, q: sent.extend(q) or ([[12, 40]], True))
    parts = [("RECTYP", "9"), ("CUSCOD", "C1"), ("DTOS(DOCDAT)", "20261210")]
    assert cdx_lookup.find_key(acct, "ARTRN", parts) == [12, 40]
    key = (b"9".ljust(widths["RECTYP"]) + b"C1".ljust(widths["CUSCOD"]) + b"20261210").hex().upper()
    assert sent == [("ARTRN", "RECTYP+CUSCOD+DTOS(DOCDAT)", key)]
    monkeypatch.setattr(cdx_lookup, "_run", lambda a, q: None)
    assert cdx_lookup.find_key(acct, "ARTRN", parts) is None
    assert cdx_lookup.find_key(acct, "ARTRN", [("NOSUCH", "x")]) is None


@pytest.fixture
def keyed(monkeypatch):
    """组合键查询的替身：按各段整表筛出未删行（同 Express 带 FOR .NOT.DELETED() 的标签）。"""
    calls = []

    def fake(account_dir, table, parts):
        calls.append([p[0] for p in parts])
        t = dbf.Table(str(Path(account_dir) / f"{table}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        t.open(dbf.READ_ONLY)
        try:
            def ok(r):
                for name, value in parts:
                    if name.startswith("DTOS("):
                        day = r[name[5:-1]]
                        if not day or day.strftime("%Y%m%d") != value:
                            return False
                    elif str(r[name] or "").strip() != value:
                        return False
                return True
            return [dbf.recno(r) + 1 for r in t if not dbf.is_deleted(r) and ok(r)]
        finally:
            t.close()

    monkeypatch.setattr(cdx_lookup, "find_key", fake)
    return calls


def test_the_receipt_duplicate_check_reads_only_this_customers_receipts(acct, keyed, monkeypatch):
    """收款判重按「收款类型+客户码」只读这位客户的收款行（不再读他的全部单据，12-10 NLT 大客户 4192 行）；收款行多时再加日期只读当天的。
    两种读法都认出已写过的那张，不写第二张。"""
    first = _write(acct, _payload())
    assert first.ok
    again = _write(acct, _payload())
    assert again.ok and again.docnum == first.docnum and keyed[-1] == ["RECTYP", "CUSCOD"]
    monkeypatch.setattr(R, "_FEW_RECEIPTS", 0)
    third = _write(acct, _payload())
    assert third.ok and third.docnum == first.docnum and keyed[-1] == ["RECTYP", "CUSCOD", "DTOS(DOCDAT)"]


# ---------------- 带筛选条件的标签，连键一起回（12-24 热门存货） ----------------

PARTS, ONLY = ("STKCOD", "DTOS(DOCDAT)", "DOCNUM"), ".NOT.DELETED.AND.POSOPR<'4'.OR.POSOPR=':'"


@pytest.fixture
def program(acct, monkeypatch):
    """假的随包程序：照查询文件答。``rows`` 是 [(行号, 整条键)]；``knows`` = 认不认 F；``keys`` = 回不回键；``tag`` = 账套有没有这条标签。"""
    (Path(acct) / "STCRD.CDX").write_bytes(b"x")
    state = {"rows": [], "knows": True, "keys": True, "tag": True}

    def run(cmd, **_kw):
        out = []
        for line in Path(cmd[3]).read_text("ascii").splitlines():
            kind, number, table, expression, key, only = line.split("|")
            assert (kind, table, expression) == ("F", "STCRD", "+".join(PARTS))
            if not state["knows"]:
                continue   # 旧程序：不认的行一声不吭地略过
            if bytes.fromhex(only).decode() != ONLY or not state["tag"]:
                out.append(f"notag|{number}")
                continue
            out += [f"hit|{number}|{n}" + (f"|{raw.hex().upper()}" if state["keys"] else "")
                    for n, raw in state["rows"] if raw.startswith(bytes.fromhex(key))]
        Path(cmd[6]).write_text("\n".join([*out, "rows_done=.T."]), "cp874")

    monkeypatch.setattr(cdx_lookup.cdx_reindex, "runner_available", lambda: True)
    monkeypatch.setattr(cdx_lookup.subprocess, "run", run)
    monkeypatch.setattr(cdx_lookup, "_widths", lambda _dir, _table: {"STKCOD": 6, "DOCNUM": 4})
    return state


def test_the_key_of_each_row_comes_back_split_into_its_columns(acct, program):
    program["rows"] = [(9, b"HOT   20260105RR2 "), (3, b"HOT   20260101RR1 "), (4, b"HOTTER20260101RR9 "), (5, b" B    20260102RR3 ")]
    assert cdx_lookup.find_keys(acct, "STCRD", PARTS, ["HOT", "B", "NONE"], ONLY) == {
        "HOT": [(3, ("HOT", "20260101", "RR1")), (9, ("HOT", "20260105", "RR2"))],
        "B": [(5, ("B", "20260102", "RR3"))], "NONE": []}   # 前导空格照样补查


@pytest.mark.parametrize("missing", ["knows", "keys", "tag"])
def test_an_older_program_or_a_missing_index_is_not_taken_for_no_rows(acct, program, missing):
    program[missing] = False
    program["rows"] = [(3, b"HOT   20260101RR1 ")]
    assert cdx_lookup.find_keys(acct, "STCRD", PARTS, ["HOT"], ONLY) is None


def test_a_failed_second_look_is_not_taken_for_no_rows(acct, program, monkeypatch):
    """前导空格补查那一次出错（索引忙）：整个退回，不当成这件存货没有进货。"""
    real, calls = cdx_lookup._run_keys, []
    monkeypatch.setattr(cdx_lookup, "_run_keys", lambda *a: calls.append(1) or (real(*a) if len(calls) == 1 else None))
    assert cdx_lookup.find_keys(acct, "STCRD", PARTS, ["00139"], ONLY) is None and len(calls) == 2


def test_the_bundled_program_matches_its_source_and_notes():
    """源码、随包程序、README 三处一起换：少换一处，新的查法就悄悄退回去。"""
    native = Path(__file__).resolve().parents[1] / "packaging" / "native"
    current = (native / "README.md").read_text(encoding="utf-8").split("- 当前随包 exe", 1)[1].split("\n- ", 1)[0]
    for name in ("cdx_reindex_runner.prg", "cdx_reindex_runner.exe"):
        assert hashlib.sha256((native / name).read_bytes()).hexdigest()[:16] in current, name


def test_taking_thousands_of_rows_by_number_does_not_scan_what_was_taken(acct):  # noqa: F811
    """``dbf`` 库取满 1,024 行以后每取一行都把取过的扫一遍（平方级，34 万行的账套里一件 1.5 万行的货要几分钟）：按行号取行时关掉，取到的行不变。"""
    table = S.Table(str(acct / "ARTRN.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    try:
        rows = cdx_lookup.records(table, [2, 1, 1])
        assert [dbf.recno(row) + 1 for row in rows] == [1, 2] and table._table._dead_check > 10 ** 9
    finally:
        table.close()


# ── 整张单要用的值一次问齐（12-31：200 行的进货单逐行问，起两千多次随包程序）────────────────────────────


@pytest.fixture
def asked(acct, monkeypatch):  # noqa: F811
    """按索引查的真入口都在，只把起程序那一步换成整表扫；记下每次起程序问了哪些键。"""
    calls = []
    (acct / "ARTRN.CDX").write_bytes(b"")
    monkeypatch.setattr(cdx_lookup, "BATCHED", ("ARTRN",))
    monkeypatch.setattr(cdx_lookup.cdx_reindex, "runner_available", lambda: True)

    def run(account_dir, queries):
        calls.append([bytes.fromhex(key).decode(S.CODEPAGE).strip() for _table, _field, key in queries])
        return [_scan(account_dir, queries[0][0], queries[0][1], [value])[value] if not bytes.fromhex(key).startswith(b" ") else []
                for value, (_t, _f, key) in zip(calls[-1], queries)], True

    monkeypatch.setattr(cdx_lookup, "_run", run)
    return calls


def test_values_the_whole_document_needs_are_asked_for_once(acct, asked):  # noqa: F811
    wanted = ["IVP42400239", "IVP42400240", "IVPAID"]
    one_by_one = {value: cdx_lookup.find(acct, "ARTRN", "DOCNUM", value) for value in wanted}
    assert all(one_by_one.values()) and len(asked) == 3
    asked.clear()
    with S.reuse_reads():
        cdx_lookup.expect("DOCNUM", wanted)
        assert {value: cdx_lookup.find(acct, "ARTRN", "DOCNUM", value) for value in wanted} == one_by_one
        assert len(asked) == 1 and sorted(asked[0]) == sorted(wanted)
        cdx_lookup.find(acct, "ARTRN", "DOCNUM", "IVP42400241")   # 没说过的照常单独问
        assert asked[1] == ["IVP42400241"]


def test_rows_somebody_added_meanwhile_and_rows_we_wrote_are_asked_for_again(acct, asked):  # noqa: F811
    import os

    with S.reuse_reads():
        cdx_lookup.expect("DOCNUM", ["IVP42400239"])
        first = cdx_lookup.find(acct, "ARTRN", "DOCNUM", "IVP42400239")
        t = _open(acct)
        t.close()
        t.open(dbf.READ_WRITE)
        t.append({"DOCNUM": "IVP42400239"})
        t.close()
        os.utime(acct / "ARTRN.DBF", ns=(1, 1))
        assert len(cdx_lookup.find(acct, "ARTRN", "DOCNUM", "IVP42400239")) == len(first) + 1
        S.reuse_clear()   # 写盘以后：说过的、记下的都不算
        before = len(asked)
        cdx_lookup.find(acct, "ARTRN", "DOCNUM", "IVP42400239")
        assert len(asked) == before + 1


def test_a_code_just_given_out_is_not_looked_for_on_disk(acct, asked):  # noqa: F811
    with S.reuse_reads():
        cdx_lookup.expect("DOCNUM", ["IVP42400239", "NEW1"])
        cdx_lookup.not_on_disk("DOCNUM", "NEW1")
        assert cdx_lookup.find(acct, "ARTRN", "DOCNUM", "NEW1") == [] and not asked
        assert cdx_lookup.find(acct, "ARTRN", "DOCNUM", "IVP42400239") and asked == [["IVP42400239"]]


def test_a_long_list_is_asked_in_parts_and_only_what_is_missing_is_looked_up_with_leading_spaces(acct, asked, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cdx_lookup, "MAX_SPACED", 12)
    values = ["IVP42400239", *(f"MISSING{n:02d}" for n in range(20))]
    found = cdx_lookup.find_long(acct, "ARTRN", "DOCNUM", values)
    assert list(found) == values and found["IVP42400239"] and not any(found[value] for value in values[1:])
    assert max(len(call) for call in asked) <= 12 and not cdx_lookup.WHOLE_READS.get("ARTRN.DOCNUM@test_cdx_lookup")


def test_a_row_added_while_the_drive_still_shows_the_old_size_and_time_is_seen(acct, asked, monkeypatch):  # noqa: F811
    """网络盘的大小与修改时间可能是客户端缓存的旧值：隔一会儿核表头行数，对不上就重问。"""
    monkeypatch.setattr(S, "reuse_file_value", lambda path, kind, compute: S.reuse_value((kind, str(path)), compute))
    monkeypatch.setattr(cdx_lookup, "FRESH_SECONDS", 0.0)
    with S.reuse_reads():
        cdx_lookup.expect("DOCNUM", ["IVP42400239"])
        first = cdx_lookup.find(acct, "ARTRN", "DOCNUM", "IVP42400239")
        cdx_lookup.find(acct, "ARTRN", "DOCNUM", "IVP42400239")
        assert len(asked) == 1   # 行数没变：不重问
        raw = bytearray((acct / "ARTRN.DBF").read_bytes())
        width, start = int.from_bytes(raw[10:12], "little"), int.from_bytes(raw[8:10], "little")
        count, at = int.from_bytes(raw[4:8], "little"), start + (first[0] - 1) * int.from_bytes(raw[10:12], "little")
        raw[start + count * width:] = raw[at:at + width] + b"\x1a"
        raw[4:8] = (count + 1).to_bytes(4, "little")
        (acct / "ARTRN.DBF").write_bytes(bytes(raw))
        assert cdx_lookup.find(acct, "ARTRN", "DOCNUM", "IVP42400239") == [*first, count + 1] and len(asked) == 2


def test_rows_read_once_are_not_read_again_while_the_document_is_worked_out(acct, monkeypatch):  # noqa: F811
    """同一件热门货的行，取价、回链各要一遍：算清单那一段里只从文件读一遍。"""
    import os

    monkeypatch.setattr(S, "SMALL_TABLE_BYTES", 0)
    monkeypatch.setattr(S, "_TEMP_ROOTS", ("?",))   # 临时目录里的副本平常不计量

    def rows(numbers):
        t = S.Table(str(acct / "ARTRN.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        t.open(dbf.READ_ONLY)
        try:
            return [str(r["DOCNUM"]).strip() for r in cdx_lookup.records(t, numbers)]
        finally:
            t.close()

    def cost(numbers) -> int:
        start = S.meter_snapshot()
        rows(numbers)
        return sum(cell["reads"] for cell in S.meter_since(start).values())

    outside = cost([1, 2, 3])
    with S.reuse_reads():   # 写单入口的其余部分（读回、丢行补齐的几次确认）：每次都从文件读
        assert cost([1, 2, 3]) == outside and cost([1, 2, 3]) == outside
        with S.keep_windows():
            whole = rows([1, 2, 3])
            again = cost([1, 2, 3])
            assert again < outside and cost([2, 3]) == again and rows([2, 3]) == whole[1:]
            with S.keep_windows():   # 提交前的整件重算自己一段：重新读
                assert cost([1, 2, 3]) == outside
            os.utime(acct / "ARTRN.DBF", ns=(1, 1))   # 文件变了：留着的不算
            assert cost([1, 2, 3]) == outside


def test_bytes_read_while_the_file_was_changing_are_not_kept(acct, monkeypatch):  # noqa: F811
    keys = iter([("a", 1, 1), ("a", 1, 2)])
    with S.keep_windows():
        monkeypatch.setattr(S, "_window_key", lambda _name: next(keys))
        S._hold_window("a", ("a", 1, 0), 0, b"old")
        assert not S._windows.get()
        S._hold_window("a", ("a", 1, 2), 0, b"same")
        assert S._held_window(("a", 1, 2), 1, 3) == b"am"


def test_rows_far_apart_are_read_in_a_bounded_number_of_pieces_without_the_long_gaps(monkeypatch):
    class Table:
        class _meta:
            class header:
                record_length = 400

    monkeypatch.setattr(cdx_lookup, "MAX_CLUSTERS", 4)
    assert len(cdx_lookup._clusters(Table, [1, 60, 130, 200, 290])) == 1   # 一共没多少：并成一段，不多跑几趟
    monkeypatch.setattr(cdx_lookup, "WIDE_BYTES", 50_000)
    numbers = [1, 2, 60, 61, 130, 131, 200, 201, 290, 291, 5000]
    pieces = cdx_lookup._clusters(Table, numbers)
    assert [n for piece in pieces for n in piece] == numbers and len(pieces) <= 4
    assert pieces[-1] == [5000]   # 隔得最远的先断开
