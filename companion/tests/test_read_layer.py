"""读取层与底层计量（12-10）：companion 读 Express 表只经过 ``dbf_schema.Table`` / ``dbf_schema.open_raw``，文件读那一层按表、
模块、用途计量；回归 / 极端测试按单用 :func:`dbf_schema.over_budget` 判失败。

静态关卡：读取层以外不许出现 ``dbf.Table(``、按字节打开文件读（``open(…, "rb")``）与 ``os.open(``——新写法绕不过计量。
白名单只放不读 Express 表的模块（用户上传 / 文件夹 / 云端传输的文件、单实例锁），以及按字节锁位的两处（发号文件锁、补齐的行锁探测）。"""
from __future__ import annotations

import re
from pathlib import Path

import dbf
import pytest

from companion import dbf_schema as S
from companion import shared_write as W

SRC = Path(__file__).resolve().parents[1] / "src" / "companion"
LAYER = "dbf_schema.py"
# 读的不是 Express 表：用户上传 / 文件夹同步 / 云端传输的文件，updater 核自己下载的安装包的 sha256；
# 远程控制（remote_control/）：component 核自己下载的组件安装包，service_pipe 开的是组件的本机管道
NOT_EXPRESS_READS = {"folder_client.py", "folder_fetch.py", "folder_plan.py", "updater.py", "component.py", "service_pipe.py"}
NOT_EXPRESS_DIRS = {"cloud_link"}
# os.open 只用来锁字节（不读内容）：发号文件锁、写者锁、单实例锁、补齐前探 Express 行锁
LOCK_ONLY = {"docno.py", "account_write_lock.py", "single_instance.py", "express_repair.py"}

TABLE_CALL = re.compile(r"\bdbf\.Table\(")
BINARY_READ = re.compile(r"(?<![\w.])open\([^)]*['\"]r\+?b['\"]")
OS_OPEN = re.compile(r"\bos\.open\(")
# 整份复制 / 绕过 open 的读法：复制账套表只许经读取层（express_read 复制快照用 open_raw 打开源、按块读）
COPY_OR_RAW = re.compile(r"\bshutil\.(copy|copy2|copyfile|copytree)\(|\bio\.FileIO\(|\bos\.read\(")
# pack_backup：12-03 照写起写路已不调用的旧整份快照（只剩设置项），留着不删；cloud_link 是云端隧道传文件
COPY_ALLOWED = {"pack_backup.py"}


def _sources():
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC)
        yield rel, [line.split("#", 1)[0] for line in path.read_text(encoding="utf-8").splitlines()]


def test_only_the_read_layer_opens_express_tables():
    hits = []
    for rel, lines in _sources():
        if rel.name == LAYER:
            continue
        for number, code in enumerate(lines, 1):
            if TABLE_CALL.search(code):
                hits.append(f"{rel}:{number}: dbf.Table( → S.Table(")
            if BINARY_READ.search(code) and rel.name not in NOT_EXPRESS_READS and rel.parts[0] not in NOT_EXPRESS_DIRS:
                hits.append(f"{rel}:{number}: open(…'rb') → S.open_raw(")
            if OS_OPEN.search(code) and rel.name not in LOCK_ONLY:
                hits.append(f"{rel}:{number}: os.open(")
            if COPY_OR_RAW.search(code) and rel.name not in COPY_ALLOWED and rel.parts[0] not in NOT_EXPRESS_DIRS:
                hits.append(f"{rel}:{number}: 复制 / 原始读 → S.open_raw(")
    assert not hits, "读 Express 表要经过读取层（dbf_schema.Table / open_raw）：\n" + "\n".join(hits)


def test_the_gate_patterns_catch_what_they_should():
    assert TABLE_CALL.search("t = dbf.Table(str(p), codepage=S.CODEPAGE)")
    assert not TABLE_CALL.search("t = S.Table(str(p))")
    assert BINARY_READ.search('with open(path, "rb") as f:') and BINARY_READ.search("open(p, 'r+b')")
    assert not BINARY_READ.search('with S.open_raw(path) as f:') and not BINARY_READ.search('open(target, "wb")')
    assert COPY_OR_RAW.search("shutil.copy2(src, dst)") and COPY_OR_RAW.search("shutil.copytree(a, b)")
    assert not COPY_OR_RAW.search("shutil.copyfileobj(reader, writer)")


# ── 计量 ─────────────────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def metered(monkeypatch):
    """测试的账套在系统临时目录里（平时当本机副本不计）：这里照网络盘计。"""
    monkeypatch.setattr(S, "_local_copy", lambda _name: False)
    monkeypatch.setattr(S, "SMALL_TABLE_BYTES", 1024)


def _table(folder: Path, rows: int) -> Path:
    path = folder / "BIGT.DBF"
    t = dbf.Table(str(path), "CODE C(20); NAME C(60)", dbf_type="vfp", codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        for i in range(rows):
            t.append((f"C{i:05d}", f"name {i}"))
    finally:
        t.close()
    return path


def _readall(path, **kw):
    t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        return [str(r["CODE"]).strip() for r in t]
    finally:
        t.close()


def test_a_direct_row_by_row_read_is_counted_however_it_iterates(tmp_path, metered):
    path = _table(tmp_path, 300)
    before = S.meter_snapshot()
    codes = _readall(path)
    assert len(codes) == 300
    got = S.meter_since(before)
    (key, cell), = got.items()
    assert key == "BIGT@test_read_layer" and cell["reads"] >= 300
    assert S.over_budget(before) == got   # 300 次往返 > 预算 200


def test_reads_under_a_registered_purpose_are_reported_but_not_over_budget(tmp_path, metered):
    path = _table(tmp_path, 300)
    before = S.meter_snapshot()
    with S.purpose("docno"):
        _readall(path)
    assert list(S.meter_since(before)) == ["BIGT@test_read_layer#docno"]
    assert S.over_budget(before) == {}


def test_a_preload_reads_the_file_once_and_rows_come_from_memory(tmp_path, metered):
    path = _table(tmp_path, 300)
    t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    before = S.meter_snapshot()
    try:
        codes = [str(r["CODE"]).strip() for r in S.live_rows(t)]
    finally:
        t.close()
    assert codes == [f"C{i:05d}" for i in range(300)]
    cell, = S.meter_since(before).values()
    assert cell["reads"] <= 3 and S.over_budget(before) == {}


def test_column_block_reads_and_raw_header_reads_are_counted(tmp_path, metered):
    path = _table(tmp_path, 300)
    t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    before = S.meter_snapshot()
    try:
        assert [r["CODE"] for r in S.field_rows(t, ["CODE"])] == [f"C{i:05d}" for i in range(300)]
    finally:
        t.close()
    with S.open_raw(path) as f:
        assert len(f.read(8)) == 8
    cells = S.meter_since(before)
    assert sum(c["reads"] for c in cells.values()) <= 6 and S.over_budget(before) == {}


def test_local_copies_in_the_temp_folder_are_not_metered(tmp_path):
    path = _table(tmp_path, 50)
    before = S.meter_snapshot()
    _readall(path)
    assert S.meter_since(before) == {}


def test_values_through_the_layer_equal_plain_dbf_reads(tmp_path, metered):
    path = _table(tmp_path, 120)
    plain = dbf.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    plain.open(dbf.READ_ONLY)
    try:
        want = [tuple(r) for r in plain]
    finally:
        plain.close()
    layered = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    layered.open(dbf.READ_ONLY)
    try:
        assert [tuple(r) for r in layered] == want
        assert [tuple(r) for r in S.all_rows(layered)] == want
    finally:
        layered.close()


def test_a_prefetched_row_range_reads_once_and_gives_the_same_rows(tmp_path, metered):
    """按行号区间预取（补齐查漏读尾部，12-10）：区间一次读进内存，逐条值与直接读相同；区间外照常读文件。"""
    path = _table(tmp_path, 400)
    plain = dbf.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    plain.open(dbf.READ_ONLY)
    try:
        want = [tuple(plain[i]) for i in range(len(plain))]
    finally:
        plain.close()
    monkeypatch_size = S.SMALL_TABLE_BYTES   # 夹具里小表门槛 1 KB：这张表按大表走区间预取
    assert path.stat().st_size > monkeypatch_size
    t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    before = S.meter_snapshot()
    try:
        assert S.prefetch(t, 300)
        assert [tuple(t[i]) for i in range(300, 400)] == want[300:]
        reads_in = sum(c["reads"] for c in S.meter_since(before).values())
        assert tuple(t[5]) == want[5]   # 区间外照常读文件
    finally:
        t.close()
    assert reads_in <= 2


def test_small_tables_are_read_into_memory_too(tmp_path, monkeypatch):
    """小表也一次读进内存（12-10：几百 KB 的配置表逐行读是几千次往返，曾被小表豁免漏掉）；逐行读次数进预算，不分大小。"""
    monkeypatch.setattr(S, "_local_copy", lambda _name: False)
    path = _table(tmp_path, 300)
    t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    before = S.meter_snapshot()
    try:
        assert len(list(S.live_rows(t))) == 300
    finally:
        t.close()
    assert sum(c["reads"] for c in S.meter_since(before).values()) <= 3
    before = S.meter_snapshot()
    _readall(path)   # 直接逐行读一张小表：300 次往返照样超预算
    assert S.over_budget(before)


def test_one_entry_call_reads_a_table_file_once_however_often_it_is_opened(tmp_path, metered):
    """入口一次调用内同一份表文件只读一次（12-10：主档上报把科目表整读了 190 次）；入口外照常每次读。"""
    path = _table(tmp_path, 300)

    def scan():
        t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        t.open(dbf.READ_ONLY)
        try:
            return len(list(S.live_rows(t)))
        finally:
            t.close()

    try:
        @S.entry("test_read_entry")
        def report():
            return [scan() for _ in range(5)]

        before = S.meter_snapshot()
        assert report() == [300] * 5
        inside = sum(c["bytes"] for c in S.meter_since(before).values())
    finally:
        S.ENTRIES.pop("test_read_entry", None)   # 只为这条测试登记，别留给入口一致性测试
    before = S.meter_snapshot()
    for _ in range(5):
        scan()
    outside = sum(c["bytes"] for c in S.meter_since(before).values())
    assert outside >= 5 * path.stat().st_size and inside < 2 * path.stat().st_size


def test_index_hits_are_read_in_clusters_with_the_same_records(tmp_path, metered):
    """按索引命中的行（库存链读一个物料的几百行，12-10）：相邻的合成一段一次读；取到的记录与逐行读相同。"""
    from companion import cdx_lookup

    path = _table(tmp_path, 400)
    numbers = list(range(1, 400, 3)) + [399, 400]
    t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        want = [tuple(t[n - 1]) for n in sorted(set(numbers))]
    finally:
        t.close()
    t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_WRITE)   # 读写打开：不预取，照旧逐行（开发回落）
    try:
        assert [tuple(r) for r in cdx_lookup.records(t, numbers)] == want
    finally:
        t.close()
    t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    before = S.meter_snapshot()
    try:
        assert [tuple(r) for r in cdx_lookup.records(t, numbers)] == want
    finally:
        t.close()
    assert sum(c["reads"] for c in S.meter_since(before).values()) <= 3


def test_block_rows_give_exactly_what_the_row_by_row_read_gives(tmp_path):
    """整表内容型读取（ADR-029）：4 MB 块读出的每一行，每一栏的取值与类型都与 dbf 逐行读相同（字符 / 日期含空 / 数值 / 双精度 /
    逻辑 / 整数 / 备注、软删行、行号），缺栏同样报 FieldMissingError。"""
    import datetime as dt

    import dbf
    import pytest

    from companion import dbf_schema as S

    path = tmp_path / "MIX.DBF"
    t = dbf.Table(str(path), "CODE C(10); DAY D; AMT N(13,2); RATE B; FLAG L; QTY I; NOTE M; NAME C(40)",
                  dbf_type="vfp", codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    for i in range(3000):
        t.append((f" C{i:04d}", dt.date(2026, 1 + i % 12, 1 + i % 28) if i % 7 else None, i * 1.25 - 100,
                  i / 3.0, bool(i % 2), i - 1500, "บันทึก %d" % i if i % 5 == 0 else "", "ชื่อ %d" % i))
    for i in (3, 1500, 2999):
        dbf.delete(t[i])
    t.close()

    def dump(rows):
        out = []
        for r in rows:
            values = [r[name] for name in ("CODE", "DAY", "AMT", "RATE", "FLAG", "QTY", "NOTE", "NAME")]
            out.append((dbf.is_deleted(r), dbf.recno(r), values, [type(v) for v in values]))
        return out

    plain = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    plain.open(dbf.READ_ONLY)
    want = dump(iter(plain))
    plain.close()
    table = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    try:
        got = list(S.block_rows(table))
        assert dump(got) == want and len(got) == 3000
        with pytest.raises(dbf.FieldMissingError):
            got[0]["NOPE"]
    finally:
        table.close()


def test_block_reads_survive_short_reads_from_a_network_share(tmp_path, monkeypatch):
    """网络盘上不缓冲的 read 可能只回一部分：块读要读满再按整行切，不错位（code review 12-10）。"""
    import io

    import dbf

    from companion import dbf_schema as S

    path = tmp_path / "T.DBF"
    t = dbf.Table(str(path), "CODE C(7); AMT N(9,2)", dbf_type="vfp", codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    for i in range(500):
        t.append((f"K{i:05d}", i / 4))
    t.close()

    class Dribble(io.RawIOBase):   # 每次最多回 37 字节（不是行宽的整数倍）
        def __init__(self, raw):
            self._raw = raw

        def readinto(self, b):
            data = self._raw.read(min(len(b), 37))
            b[:len(data)] = data
            return len(data)

        def seek(self, *a):
            return self._raw.seek(*a)

        def readable(self):
            return True

    real = S.open_raw
    monkeypatch.setattr(S, "open_raw", lambda p, mode="rb", buffering=-1: Dribble(open(p, "rb", 0)))
    table = S.Table(str(path), codepage=S.CODEPAGE)
    table.open(dbf.READ_ONLY)
    try:
        assert [(r["CODE"].strip(), r["AMT"]) for r in S.block_rows(table)] == [(f"K{i:05d}", i / 4) for i in range(500)]
    finally:
        table.close()
    monkeypatch.setattr(S, "open_raw", real)


def _iterate_as_product_module(path, code: str):
    """在一个名为 ``companion.probe`` 的模块里跑 ``code``（变量 ``t`` 是读取层打开的表），模拟产品模块的写法。"""
    t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    scope = {"__name__": "companion.probe", "t": t, "S": S, "dbf": dbf, "x": False}
    try:
        exec(compile(code, "probe.py", "exec"), scope)
    finally:
        t.close()
    return scope.get("out")


def test_a_product_module_iterating_a_table_directly_is_flagged_whatever_the_shape(tmp_path):
    path = _table(tmp_path, 5)
    shapes = ("out = [r for r in t]", "out = list(t)", "out = [r for r in (t if not x else [])]", "out = sorted(t, key=id)",
              "out = t[0:3]", "out = sum(1 for _ in (x or t))", "out = [r for _i, r in enumerate(t)]")
    try:
        for code in shapes:
            before = S.meter_snapshot()
            _iterate_as_product_module(path, code)
            assert S.direct_iterations(before) == {"BIGT@probe": 1}, code
            assert "BIGT@probe#direct-iteration" in S.over_budget(before), code
        for code in ("out = [r for r in S.live_rows(t)]", "out = list(S.all_rows(t))", "out = [t[i] for i in range(len(t))]",
                     "out = list(S.range_rows(t, 0, 3))", "out = len(t)"):
            before = S.meter_snapshot()
            _iterate_as_product_module(path, code)
            assert S.direct_iterations(before) == {}, code
    finally:
        with S._METER_LOCK:   # 本用例故意造的记录不留给 conftest 的守卫
            S.METER.pop(("BIGT", "probe", S.DIRECT_ITERATION), None)


def test_tests_and_the_read_layer_may_iterate_directly(tmp_path):
    path = _table(tmp_path, 5)
    before = S.meter_snapshot()
    assert len(_readall(path)) == 5            # 测试代码自己迭代：不是产品模块，不记
    t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        assert len(list(S.live_rows(t))) == 5 and isinstance(t, dbf.Table)
    finally:
        t.close()
    assert S.direct_iterations(before) == {}


def test_range_rows_prefetches_only_the_head_it_is_asked_to(tmp_path, metered):
    path = _table(tmp_path, 300)
    t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        before = S.meter_snapshot()
        rows = S.range_rows(t, ahead=50)
        head = [str(next(rows)["CODE"]).strip() for _ in range(50)]
        cell, = S.meter_since(before).values()
        assert head == [f"C{i:05d}" for i in range(50)] and cell["reads"] <= 3
        assert len(list(rows)) == 250   # 预取段之后照常逐条读完
    finally:
        t.close()


def test_repair_reads_the_single_isinfo_row_once_not_once_per_field(tmp_path, metered):
    """12-11 BIGA：补齐的 ``_info`` 逐栏 ``t[0][n]``，ISINFO 约 500 栏 = 498 次往返。只取一次行，往返与栏数无关。"""
    from companion import express_repair

    spec = "; ".join(f"F{i:03d} C(10)" for i in range(60))
    t = dbf.Table(str(tmp_path / "ISINFO.DBF"), spec, dbf_type="vfp", codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        t.append(tuple(f"v{i}" for i in range(60)))
    finally:
        t.close()
    before = S.meter_snapshot()
    info = express_repair._info(tmp_path)
    assert info["F059"].strip() == "v59" and len(info) == 60
    cell, = S.meter_since(before).values()
    assert cell["reads"] <= 5, cell


# ── 超过 PRELOAD_MAX_BYTES 的只读表：live_rows / all_rows 按 4 MB 块读（12-11 BIGA：STCRD 147 MB 逐行读约 34 万次往返） ──────────


def _mixed(folder: Path, rows: int) -> Path:
    import datetime as dt

    path = folder / "MIXT.DBF"
    t = dbf.Table(str(path), "CODE C(20); DAY D; QTY N(12,2); AMT B; OK L; NAME C(40)", dbf_type="vfp", codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        for i in range(rows):
            t.append((f"C{i:05d}", dt.date(2026, 1, 1) + dt.timedelta(days=i % 300) if i % 7 else None,
                      i * 1.25, i / 3.0, bool(i % 2), "ชื่อ " + str(i)))
        for i in range(0, rows, 9):
            dbf.delete(t[i])
    finally:
        t.close()
    return path


def _plain_rows(path):
    t = dbf.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        return [(dbf.recno(r), dbf.is_deleted(r), tuple(r), r.CODE, r["DAY"], r[2], len(r)) for r in t]
    finally:
        t.close()


def test_a_large_read_only_table_is_read_in_blocks_by_live_rows_and_all_rows(tmp_path, metered, monkeypatch):
    path = _mixed(tmp_path, 3000)
    want = _plain_rows(path)
    monkeypatch.setattr(S, "PRELOAD_MAX_BYTES", 1000)           # 测试表就当「太大不往内存搬」
    for reader, keep in ((S.all_rows, lambda row: True), (S.live_rows, lambda row: not row[1])):
        t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        t.open(dbf.READ_ONLY)
        S.BULK_READS.clear(); S.ROW_SCANS.clear()
        before = S.meter_snapshot()
        try:
            got = [(dbf.recno(r), dbf.is_deleted(r), tuple(r), r.CODE, r["DAY"], r[2], len(r)) for r in reader(t)]
        finally:
            t.close()
        assert got == [row for row in want if keep(row)]       # 取值、软删、行号与逐行读逐字相同
        cell, = S.meter_since(before).values()
        assert cell["reads"] <= 4 and S.over_budget(before) == {}   # 表头 + 一块，不是一行一次
        assert list(S.BULK_READS) and not S.ROW_SCANS
    t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_WRITE)                                       # 读写打开的照旧逐行（可能有没落盘的改动）
    S.ROW_SCANS.clear()
    try:
        assert len(list(S.live_rows(t))) == sum(1 for row in want if not row[1]) and list(S.ROW_SCANS)
    finally:
        t.close()
    S.ROW_SCANS.clear(); S.BULK_READS.clear()


def test_block_records_behave_like_dbf_records(tmp_path):
    path = _mixed(tmp_path, 20)
    t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        for plain, block in zip([t[i] for i in range(len(t))], S.block_rows(t)):
            assert tuple(block) == tuple(plain) and block[1:3] == plain[1:3] and block[-1] == plain[-1]
            assert block.qty == plain.qty and ("C00003" in block) == ("C00003" in plain)
            assert bytes(block._data) == bytes(plain._data) and dbf.recno(block) == dbf.recno(plain)
            with pytest.raises(dbf.FieldMissingError):
                block["NOPE"]
            with pytest.raises(dbf.FieldMissingError):
                block.nope
            with pytest.raises(dbf.DbfError):
                with block:
                    pass
    finally:
        t.close()


def test_column_block_reads_give_date_columns_as_their_raw_text(tmp_path, metered):
    path = _mixed(tmp_path, 50)
    t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    before = S.meter_snapshot()
    try:
        got = [(row["CODE"], row["DAY"]) for row in S.field_rows(t, ["CODE", "DAY"])]
    finally:
        t.close()
    assert got == [(row[2][0].strip(), row[4].strftime("%Y%m%d") if row[4] else "") for row in _plain_rows(path)]
    cell, = S.meter_since(before).values()
    assert cell["reads"] <= 4


def test_a_whole_item_may_be_read_once_and_a_second_pass_is_over_budget(tmp_path, metered, monkeypatch):
    """整件重算要把一件货的行都读到：读一遍不算超，再大也不算；同样的行从文件读第二遍就是重复读，只读了小半张表也判得出。"""
    path = _table(tmp_path, 3000)
    monkeypatch.setattr(S, "READ_BUDGET_BYTES", 100)
    monkeypatch.setattr(S, "READ_BUDGET_CALLS", 10_000)
    monkeypatch.setattr(S, "REPEAT_BYTES", 1000)

    def rows(start, stop):
        t = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        t.open(dbf.READ_ONLY)
        try:
            with S.purpose("whole-item"):
                return [r.CODE.strip() for r in S.range_rows(t, start, stop)]
        finally:
            t.close()

    key = "BIGT@test_read_layer#whole-item"
    before = S.meter_snapshot()
    assert rows(0, 500)[0] == "C00000"
    rows(500, 1000)   # 别的货：接着读，不算重复
    cell = S.meter_since(before)[key]
    assert S.over_budget(before) == {} and cell["repeated"] == 0 and cell["bytes"] > 50_000
    rows(0, 500)   # 又读一遍，一共还不到整张表
    cell = S.meter_since(before)[key]
    assert cell["bytes"] < cell["size"] and cell["repeated"] > 30_000 and list(S.over_budget(before)) == [key]
    later = S.meter_snapshot()   # 下一张单从这里算起：各管各的
    rows(0, 500)
    assert S.over_budget(later) == {}
    later = S.meter_snapshot()
    rows(0, 1000)
    rows(995, 1500)   # 两段挨着、带上了几行
    assert S.over_budget(later) == {}
    later = S.meter_snapshot()   # 撞上别人刚改的格，整张重新计划：再读一遍是应该的；同一次计划里读两遍照样判
    for _attempt in range(2):
        with W.recording(None):
            pass
        rows(0, 500)
    assert S.over_budget(later) == {} and S.meter_since(later)[key]["repeated"] == 0
    rows(0, 500)
    assert list(S.over_budget(later)) == [key]


def test_the_spans_of_a_one_pass_read_do_not_pile_up(tmp_path, metered, monkeypatch):
    """CC 一直开着：只留最近若干段；一张单多得记不下时退回按整张表的大小管。"""
    monkeypatch.setattr(S, "READ_BUDGET_BYTES", 100)
    monkeypatch.setattr(S, "READ_BUDGET_CALLS", 10 ** 9)
    key = ("PILED", "probe", "whole-item")
    try:
        before = S.meter_snapshot()
        with S.purpose("whole-item"):
            for n in range(S.SPANS_KEPT * 2):
                S._note_read("PILED", "probe", 10, 200_000, at=n * 10)
        assert len(S._SPANS[key][1]) == S.SPANS_KEPT
        assert S.meter_since(before)["PILED@probe#whole-item"]["repeated"] is None and S.over_budget(before) == {}
        with S.purpose("whole-item"):
            for n in range(S.SPANS_KEPT * 4):
                S._note_read("PILED", "probe", 10, 200_000, at=n * 10)
        assert "PILED@probe#whole-item" in S.over_budget(before)
    finally:
        S.METER.pop(key, None), S._SPANS.pop(key, None)
