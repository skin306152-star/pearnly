# -*- coding: utf-8 -*-
"""发号水位（12-04 主会话方案 F，``docno``；进货等经 ``dbf_writer._next_docnum(..., account_dir=, name=)``）：每个情形都与整表扫
（不给 ``account_dir``，标准答案，连软删行）比号；新增段收集（``docno.collect``）与整表认值比。"""

from __future__ import annotations

import json
from pathlib import Path

import dbf
import pytest

from companion import cdx_lookup, dbf_schema as S, dbf_writer as W, docno
from test_stock_location import _append, acct  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def no_index(monkeypatch):
    monkeypatch.setattr(cdx_lookup, "find_prefix", lambda *a, **k: None)


def _add(folder: Path, *numbers):
    _append(folder / "APTRN.DBF", [{"RECTYP": "1", "DOCNUM": n} for n in numbers])


def _table(folder: Path, mode=dbf.READ_ONLY):
    t = dbf.Table(str(folder / "APTRN.DBF"), codepage=S.CODEPAGE)
    t.open(mode)
    return t


def _delete(folder: Path, number: str):
    t = _table(folder, dbf.READ_WRITE)
    try:
        for r in t:
            if r["DOCNUM"].strip() == number:
                dbf.delete(r)
    finally:
        t.close()


def _both(folder: Path, prefix="RR", day="690531"):
    """(水位取号, 整表扫取号)"""
    t = _table(folder)
    try:
        return (W._next_docnum(t, prefix, day, account_dir=folder, name="APTRN"),
                W._next_docnum(t, prefix, day))
    finally:
        t.close()


def _file(folder: Path) -> dict:
    return json.loads((folder / docno.FILE).read_text(encoding="utf-8"))


def _same(folder: Path, expected: str, **kw):
    ours, scan = _both(folder, **kw)
    assert ours == scan == expected


def test_no_file_seeds_from_the_whole_table_deleted_rows_included(acct):
    _add(acct, "RR690531-001", "RR690531-004", "HP690531-009", "RR690601-002")
    _delete(acct, "RR690531-004")
    _same(acct, "RR690531-005")
    entry = _file(acct)["tables"]["APTRN"]["max:DOCNUM"]
    assert entry["rows"] == 4 and entry["max"]["RR690531-"] == 4 and entry["max"]["HP690531-"] == 9


def test_a_trusted_watermark_reads_only_the_rows_after_it(acct):
    _add(acct, "RR690531-001")
    _same(acct, "RR690531-002")
    data = _file(acct)
    data["tables"]["APTRN"]["max:DOCNUM"]["max"]["RR690531-"] = 50   # 证明水位之前的行不再读：信文件里的数
    (acct / docno.FILE).write_text(json.dumps(data), encoding="utf-8")
    assert _both(acct)[0] == "RR690531-051"


def test_rows_an_old_cc_wrote_without_the_file_are_read_after_the_watermark(acct):
    _add(acct, "RR690531-001")
    _same(acct, "RR690531-002")
    _add(acct, "RR690531-002", "RR690531-003")   # 旧版 CC / Express 写了、文件没更新
    _same(acct, "RR690531-004")
    assert _file(acct)["tables"]["APTRN"]["max:DOCNUM"]["rows"] == 3


def test_our_undone_row_stays_used(acct):
    _add(acct, "RR690531-001")
    _same(acct, "RR690531-002")
    _add(acct, "RR690531-002")
    _delete(acct, "RR690531-002")   # 读回不符撤回：追加行留成删除行
    _same(acct, "RR690531-003")


def test_express_deleting_our_document_keeps_its_number_used(acct):
    _add(acct, "RR690531-001", "RR690531-002")
    _same(acct, "RR690531-003")
    _delete(acct, "RR690531-002")
    _same(acct, "RR690531-003")


def test_a_pack_reseeds(acct):
    _add(acct, "RR690531-001", "RR690531-002", "RR690531-003")
    _same(acct, "RR690531-004")
    _delete(acct, "RR690531-003")
    t = _table(acct, dbf.READ_WRITE)
    try:
        t.pack()
    finally:
        t.close()
    _add(acct, "RR690531-007")   # PACK 后又追加：行数没少，但水位那一行换了单
    _same(acct, "RR690531-008")
    _delete(acct, "RR690531-007")
    t = _table(acct, dbf.READ_WRITE)
    try:
        t.pack()
    finally:
        t.close()
    _same(acct, "RR690531-003")   # PACK 后行数变少：重新播种，与整表扫一致


def test_a_zap_reseeds(acct):
    _add(acct, "RR690531-005")
    _same(acct, "RR690531-006")
    t = _table(acct, dbf.READ_WRITE)
    try:
        t.zap()
    finally:
        t.close()
    _same(acct, "RR690531-001")


@pytest.mark.parametrize("content", ["", "not json", '{"v": 2, "tables": {}}', '{"v": 1, "tables": {"APTRN": {"max:DOCNUM": {"rows": "x"}}}}',
                                     '{"v": 1, "tables": {"APTRN": {"max:DOCNUM": {"rows": 1, "tail": "", "max": {"RR690531-": "9"}}}}}',
                                     '{"v": 1, "tables": {"APTRN": {"rows": 1, "tail": "", "max": {"RR690531-": 99}}}}',
                                     '{"v": 1, "tables": {"APTRN": []}}'])
def test_a_broken_file_reseeds(acct, content):
    _add(acct, "RR690531-003")
    (acct / docno.FILE).write_text(content, encoding="utf-8")
    _same(acct, "RR690531-004")
    assert _file(acct)["v"] == 1


def test_prefixes_dates_and_tables_do_not_mix(acct):
    _add(acct, "RR690531-003", "HP690531-008", "RR690601-011", "RR690531-X", "XR690531-020")
    _same(acct, "RR690531-004")
    _same(acct, "HP690531-009", prefix="HP")
    _same(acct, "RR690601-012", day="690601")
    _same(acct, "RR690602-001", day="690602")
    data = _file(acct)
    data["tables"]["ARTRN"] = {"max:DOCNUM": {"rows": 1, "tail": "", "max": {"RR690531-": 90}}}
    (acct / docno.FILE).write_text(json.dumps(data), encoding="utf-8")
    _same(acct, "RR690531-004")   # 别的表的水位不串
    assert _file(acct)["tables"]["ARTRN"]["max:DOCNUM"]["max"]["RR690531-"] == 90


def test_a_live_row_renumbered_below_the_watermark_is_found_through_the_index(acct, monkeypatch):
    _add(acct, "RR690531-001", "RR690531-002")
    _same(acct, "RR690531-003")
    t = _table(acct, dbf.READ_WRITE)
    try:
        with t[0] as r:
            r.DOCNUM = "RR690531-009"   # Express 改了水位之前那张单的号
    finally:
        t.close()
    monkeypatch.setattr(cdx_lookup, "find_prefix",
                        lambda account_dir, table, field, prefix, *, deleted=False: [1] if not deleted else None)
    _same(acct, "RR690531-010")


def test_an_unwritable_folder_still_numbers(acct, monkeypatch):
    _add(acct, "RR690531-002")

    def refuse(*a, **k):
        raise OSError("read-only share")

    monkeypatch.setattr(docno.tempfile, "mkstemp", refuse)
    _same(acct, "RR690531-003")
    assert not (acct / docno.FILE).exists()


# ── 别的栏（GLJNL.VOUCHER）、待落盘的号、新增段收集 ─────────────────────────────────────────────────────────────


def _vouchers(folder: Path, rows):
    _append(folder / "GLJNL.DBF", rows)


def _gl_both(folder: Path, head, pending=()):
    t = dbf.Table(str(folder / "GLJNL.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        scan = docno.scan_max([*t, *({"VOUCHER": v} for v in pending)], head, "VOUCHER")
        return docno.next_number(folder, "GLJNL", head, field="VOUCHER", opened=t, pending=pending), f"{head}{scan + 1:03d}"
    finally:
        t.close()


def test_a_voucher_number_reads_its_own_field_and_counts_pending_rows(acct):
    _vouchers(acct, [{"VOUCHER": "JV690531-004"}, {"VOUCHER": "JV690531-001"}])
    ours, scan = _gl_both(acct, "JV690531-", pending=["JV690531-005"])
    assert ours == scan == "JV690531-006"
    _vouchers(acct, [{"VOUCHER": "JV690531-006"}])
    assert _gl_both(acct, "JV690531-") == ("JV690531-007", "JV690531-007")
    assert "max:VOUCHER" in _file(acct)["tables"]["GLJNL"]


def test_numbers_and_a_collection_on_one_table_keep_their_own_marks(acct):
    _vouchers(acct, [{"VOUCHER": "JV690531-001", "CREBY": "PEARNLY"}, {"VOUCHER": "JV690531-002", "CREBY": "somchai"}])
    _gl_both(acct, "JV690531-")
    _vouchers(acct, [{"VOUCHER": "JV690531-003", "CREBY": "PEARNLY"}])
    pick = _pick_cc
    assert docno.collect(acct, "GLJNL", "mine", pick, field="VOUCHER") == _whole_cc(acct) == {"JV690531-001", "JV690531-003"}
    assert _gl_both(acct, "JV690531-") == ("JV690531-004", "JV690531-004")   # 取号的水位没被收集推过去
    parts = _file(acct)["tables"]["GLJNL"]
    assert parts["set:mine"]["rows"] == parts["max:VOUCHER"]["rows"] == 3


def _pick_cc(record):
    return [] if dbf.is_deleted(record) or str(record["CREBY"] or "").strip() != "PEARNLY" else [str(record["VOUCHER"]).strip()]


def _whole_cc(folder: Path):
    t = dbf.Table(str(folder / "GLJNL.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        return {v for r in t for v in _pick_cc(r)}
    finally:
        t.close()


def test_a_collection_reads_only_the_new_rows_and_reseeds_after_a_pack(acct):
    _vouchers(acct, [{"VOUCHER": "JV690531-001", "CREBY": "PEARNLY"}])
    assert docno.collect(acct, "GLJNL", "mine", _pick_cc, field="VOUCHER") == {"JV690531-001"}
    data = _file(acct)
    data["tables"]["GLJNL"]["set:mine"]["items"].append("FROM-THE-FILE")   # 证明水位之前不再读
    (acct / docno.FILE).write_text(json.dumps(data), encoding="utf-8")
    _vouchers(acct, [{"VOUCHER": "JV690531-002", "CREBY": "PEARNLY"}, {"VOUCHER": "JV690531-003", "CREBY": "x"}])
    assert docno.collect(acct, "GLJNL", "mine", _pick_cc, field="VOUCHER") == {"JV690531-001", "JV690531-002", "FROM-THE-FILE"}
    t = dbf.Table(str(acct / "GLJNL.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        dbf.delete(t[2])
        t.pack()
    finally:
        t.close()
    assert docno.collect(acct, "GLJNL", "mine", _pick_cc, field="VOUCHER") == _whole_cc(acct) == {"JV690531-001", "JV690531-002"}


def test_a_collection_reseeds_with_the_callers_own_whole_read(acct):
    _vouchers(acct, [{"VOUCHER": "JV690531-001", "CREBY": "PEARNLY"}])
    seeded = []

    def seed():
        seeded.append(1)
        return _whole_cc(acct)

    assert docno.collect(acct, "GLJNL", "mine", _pick_cc, field="VOUCHER", seed=seed) == {"JV690531-001"}
    _vouchers(acct, [{"VOUCHER": "JV690531-002", "CREBY": "PEARNLY"}])
    assert docno.collect(acct, "GLJNL", "mine", _pick_cc, field="VOUCHER", seed=seed) == {"JV690531-001", "JV690531-002"}
    assert seeded == [1]


# ── 计数器出号判占用（收款 RE、库存单原生流水号）：与整表读（连软删行）比 ─────────────────────────────────────────────


def _run_reference(folder: Path, prefix: str, current: str):
    t = _table(folder)
    try:
        used = {str(r["DOCNUM"] or "").strip() for r in t}
    finally:
        t.close()
    number, width = int(current), len(current)
    while True:
        docnum = f"{prefix}{str(number).zfill(width)}"
        if docnum not in used:
            return docnum, str(number + 1).zfill(width)
        number += 1


def _run_same(folder: Path, prefix: str, current: str, expected: str):
    ours = docno.counter_number(folder, "APTRN", prefix, current)
    assert ours == _run_reference(folder, prefix, current)
    assert ours[0] == expected


def test_a_counter_number_seeds_and_skips_used_numbers_deleted_ones_included(acct):
    _add(acct, "RE00041", "RE00042", "RE00043", "RE00001", "XX00044")
    _delete(acct, "RE00043")
    _run_same(acct, "RE", "00041", "RE00044")
    entry = _file(acct)["tables"]["APTRN"]["run:DOCNUM:RE"]
    assert entry["floor"] == 41 and entry["items"] == ["RE00041", "RE00042", "RE00043"]   # 低于计数器的号不记


def test_a_counter_number_reads_only_new_rows_after_the_mark(acct):
    _add(acct, "RE00041")
    _run_same(acct, "RE", "00041", "RE00042")
    data = _file(acct)
    data["tables"]["APTRN"]["run:DOCNUM:RE"]["items"].append("RE00042")   # 证明水位之前不再读：信文件
    (acct / docno.FILE).write_text(json.dumps(data), encoding="utf-8")
    assert docno.counter_number(acct, "APTRN", "RE", "00041")[0] == "RE00043"


def test_our_undone_row_and_express_taking_a_number_meanwhile_are_seen(acct):
    _add(acct, "RE00041")
    _run_same(acct, "RE", "00042", "RE00042")
    _add(acct, "RE00042")
    _delete(acct, "RE00042")                       # 我们撤回：追加行留成删除行
    _run_same(acct, "RE", "00042", "RE00043")
    _add(acct, "RE00043")                          # Express 同时用计数器出了 -43（计数器还没推到这里）
    _run_same(acct, "RE", "00042", "RE00044")


def test_express_voiding_a_low_number_does_not_matter(acct):
    _add(acct, "RE00010", "RE00041")
    _run_same(acct, "RE", "00042", "RE00042")
    _delete(acct, "RE00010")
    _run_same(acct, "RE", "00042", "RE00042")


def test_a_counter_set_back_or_a_pack_reseeds(acct):
    _add(acct, "RE00041", "RE00042")
    _run_same(acct, "RE", "00043", "RE00043")
    _run_same(acct, "RE", "00041", "RE00043")      # 计数器被调回：文件里低于 43 的号已丢 → 不信文件、整表重播
    _delete(acct, "RE00042")
    t = _table(acct, dbf.READ_WRITE)
    try:
        t.pack()
    finally:
        t.close()
    _add(acct, "RE00050")
    _run_same(acct, "RE", "00041", "RE00042")


def test_a_counter_number_that_cannot_fit_gives_none(acct):
    _add(acct, "RE99")
    assert docno.counter_number(acct, "APTRN", "RE", "99", fits=lambda n: len(n) <= 4) is None


def test_a_counter_number_counts_live_rows_the_index_finds(acct, monkeypatch):
    _add(acct, "RE00041", "RE00001")
    _run_same(acct, "RE", "00042", "RE00042")
    t = _table(acct, dbf.READ_WRITE)
    try:
        with t[1] as r:
            r.DOCNUM = "RE00042"   # Express 把水位之前的一张单原地改成了候选号（未删行）
    finally:
        t.close()

    def by_index(account_dir, table, field, values, *, deleted=False, **_kw):
        return {v: ([2] if v == "RE00042" else []) for v in values}

    monkeypatch.setattr(cdx_lookup, "find_many", by_index)
    _run_same(acct, "RE", "00042", "RE00043")


# ── writer_id.cc_written 按需查凭证头（不再存全量集合）：与整表按字节快读逐项比 ─────────────────────────────────────


def _cc_rows(acct):
    _vouchers(acct, [{"VOUCHER": "RR690531-001", "CREBY": S.PEARNLY_USERID}, {"VOUCHER": "JV690531-001", "CREBY": "somchai"},
                     {"VOUCHER": "RR690531-002", "CREBY": S.PEARNLY_USERID}, {"VOUCHER": "RR690531-003", "CREBY": S.PEARNLY_USERID}])
    t = dbf.Table(str(acct / "GLJNL.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        dbf.delete(t[-1])   # CC 写过、后来删了：不算
    finally:
        t.close()


def _live_index(monkeypatch, asked):
    def by_index(account_dir, table, field, values, deleted=False, **_kw):
        asked.append((table, field, tuple(values)))
        t = dbf.Table(str(Path(account_dir) / f"{table}.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_ONLY)
        try:
            return {v: [dbf.recno(r) + 1 for r in t if not dbf.is_deleted(r) and str(r[field]).strip() == v] for v in values}
        finally:
            t.close()

    monkeypatch.setattr(cdx_lookup, "find_many", by_index)


ASKED = ["RR690531-001", "JV690531-001", "RR690531-003", "RR690531-404", ""]


@pytest.mark.parametrize("indexed", [True, False])
def test_cc_written_matches_the_whole_scan_item_by_item(acct, monkeypatch, indexed):
    from companion import writer_id

    _cc_rows(acct)
    asked = []
    if indexed:
        _live_index(monkeypatch, asked)
    else:
        monkeypatch.setattr(cdx_lookup, "find_many", lambda *a, **k: None)
    whole = writer_id._scan_cc_vouchers(acct)
    assert whole == writer_id.cc_vouchers(acct) == {"RR690531-001", "RR690531-002"}
    for one in ASKED:
        assert writer_id.cc_written(acct, [one]) == whole & {one}
    assert writer_id.cc_written(acct, ASKED) == whole & set(ASKED) == {"RR690531-001"}
    assert writer_id.cc_written(acct, []) == set()
    assert bool(asked) is indexed
    assert not (acct / docno.FILE).exists()   # 按需查不落文件


def test_too_many_candidates_read_the_whole_table_instead_of_the_index(acct, monkeypatch):
    from companion import writer_id

    _cc_rows(acct)
    monkeypatch.setattr(cdx_lookup, "find_many", lambda *a, **k: pytest.fail("index asked"))
    many = [f"X{i:05d}" for i in range(writer_id._INDEX_MAX)] + ["RR690531-002"]
    assert writer_id.cc_written(acct, many) == {"RR690531-002"}


def test_too_many_candidates_share_the_whole_read_with_cc_vouchers_in_one_entry_call(acct, monkeypatch):
    """候选 > 500 的整读退路与 ``cc_vouchers`` 共用入口一次调用内的那一份（12-11：以前绕过缓存，同一请求里 ``input_vat.history``
    再整读 GLJNL 一遍）；结论同整读。"""
    from companion import writer_id

    _cc_rows(acct)
    monkeypatch.setattr(cdx_lookup, "find_many", lambda *a, **k: pytest.fail("index asked"))
    scans = []
    real = writer_id._scan_cc_vouchers
    monkeypatch.setattr(writer_id, "_scan_cc_vouchers", lambda d: scans.append(d) or real(d))
    many = [f"X{i:05d}" for i in range(writer_id._INDEX_MAX)] + ["RR690531-002"]
    with S.reuse_reads():
        assert writer_id.cc_written(acct, many) == {"RR690531-002"}
        assert writer_id.cc_vouchers(acct) == {"RR690531-001", "RR690531-002"}
        assert writer_id.cc_written(acct, many + ["RR690531-001"]) == {"RR690531-001", "RR690531-002"}
    assert len(scans) == 1


def test_an_old_file_drops_the_cc_set_on_the_next_write(acct):
    _vouchers(acct, [{"VOUCHER": "JV690531-001"}])
    assert _gl_both(acct, "JV690531-") == ("JV690531-002", "JV690531-002")
    data = _file(acct)
    data["tables"]["GLJNL"]["set:cc"] = {"rows": 1, "tail": "JV690531-001", "items": [f"RR{i:09d}" for i in range(5000)]}
    (acct / docno.FILE).write_text(json.dumps(data), encoding="utf-8")
    assert _gl_both(acct, "JV690531-") == ("JV690531-002", "JV690531-002")   # 本用途水位没变，也写回一次
    assert "set:cc" not in _file(acct)["tables"]["GLJNL"]
    assert (acct / docno.FILE).stat().st_size < 300


def test_the_file_does_not_grow_with_cc_vouchers(acct):
    from companion import service_vat, writer_id

    def write_cc(first, n):
        _vouchers(acct, [{"VOUCHER": f"JV690531-{i:03d}", "CREBY": S.PEARNLY_USERID} for i in range(first, first + n)])
        assert _gl_both(acct, "JV690531-")[0] == f"JV690531-{first + n:03d}"
        service_vat._cache.clear()
        service_vat.history(acct)
        writer_id.cc_written(acct, [f"JV690531-{first:03d}"])

    write_cc(1, 20)
    small = (acct / docno.FILE).stat().st_size
    write_cc(21, 400)
    assert (acct / docno.FILE).stat().st_size - small < 40   # 只有水位行号与那一行的号变长
    assert "set:cc" not in json.dumps(_file(acct))


def test_a_head_without_a_six_digit_date_scans_the_whole_table(acct):
    _add(acct, "RR6905-007", "RR6905-002")
    _delete(acct, "RR6905-007")
    t = _table(acct)
    try:
        assert docno.next_number(acct, "APTRN", "RR6905-", opened=t) == "RR6905-008"
        assert docno.next_number(acct, "APTRN", "RR6905-", opened=t, pending=["RR6905-009"]) == "RR6905-010"
    finally:
        t.close()


def test_an_unchanged_watermark_is_not_written_again(acct, monkeypatch):
    _add(acct, "RR690531-001")
    _same(acct, "RR690531-002")

    def refuse(*a, **k):
        raise AssertionError("rewrote an unchanged watermark")

    monkeypatch.setattr(docno.tempfile, "mkstemp", refuse)
    _same(acct, "RR690531-002")


# ── 用不了索引（find_* 回 None：没有 runner / 缺标签）：水位之前原地改号的未删行由整表未删行兜住 ─────────────────────────


def _rename(folder: Path, index: int, number: str):
    t = _table(folder, dbf.READ_WRITE)
    try:
        with t[index] as r:
            r.DOCNUM = number
    finally:
        t.close()


def test_without_an_index_a_live_row_renumbered_below_the_watermark_is_still_seen(acct):
    _add(acct, "RR690531-001", "RR690531-002")
    _same(acct, "RR690531-003")
    _rename(acct, 0, "RR690531-009")   # 水位之前那张单被原地改号；find_prefix 回 None（autouse 打桩）
    _same(acct, "RR690531-010")


def test_without_an_index_a_counter_candidate_renumbered_below_the_watermark_is_taken(acct, monkeypatch):
    monkeypatch.setattr(cdx_lookup, "find_many", lambda *a, **k: None)
    _add(acct, "RE00041", "RE00001")
    _run_same(acct, "RE", "00042", "RE00042")
    _rename(acct, 1, "RE00042")
    _run_same(acct, "RE", "00042", "RE00043")


# ── 文件大小与历史长度无关、旧文件裁剪、并发写不丢段（12-04 提速验收） ─────────────────────────────────────────────

import datetime as _dt  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402


def _be(day: _dt.date) -> str:
    return f"{(day.year + 543) % 100:02d}{day.month:02d}{day.day:02d}"


def _history(days: int, per_day: int, prefixes=("RR", "HP", "JV")):
    """今天往前 ``days`` 天、每天每个前缀 ``per_day`` 张的号（连软删行的整表，假表：dict 的列表）。"""
    today = _dt.date.today()
    return [{"DOCNUM": f"{p}{_be(today - _dt.timedelta(days=d))}-{n:03d}"}
            for d in range(days) for p in prefixes for n in range(1, per_day + 1)]


@pytest.fixture
def no_live_index(monkeypatch):
    monkeypatch.setattr(cdx_lookup, "find_prefix", lambda *a, **k: [])


def test_a_hundred_thousand_documents_over_three_years_keep_the_file_bounded(tmp_path, no_live_index):
    rows = _history(1100, 30)                     # 99,000 张，三年多
    assert len(rows) >= 99000
    today = _dt.date.today()
    recent, old = f"RR{_be(today)}-", f"HP{_be(today - _dt.timedelta(days=1000))}-"
    for head in (recent, old):
        assert docno.max_used(tmp_path, "APTRN", head, opened=rows) == docno.scan_max(rows, head) == 30
    size = (tmp_path / docno.FILE).stat().st_size
    heads = _file(tmp_path)["tables"]["APTRN"]["max:DOCNUM"]["max"]
    assert len(heads) <= 3 * (docno.WINDOW_DAYS + 1) and old not in heads
    assert size < 100_000                         # 上限：MAX_HEADS 4000 个 × 约 22 字节
    rows.append({"DOCNUM": f"{recent}031"})
    began = time.perf_counter()
    assert docno.max_used(tmp_path, "APTRN", recent, opened=rows) == 31
    assert time.perf_counter() - began < 0.5      # 一次读 + 写回（只读新增的 1 行）
    assert (tmp_path / docno.FILE).stat().st_size - size < 40
    assert docno.max_used(tmp_path, "APTRN", old, opened=rows) == 30   # 窗口外：整表扫，不写回
    assert old not in _file(tmp_path)["tables"]["APTRN"]["max:DOCNUM"]["max"]


def test_too_many_heads_in_the_window_drop_whole_old_days(tmp_path, no_live_index, monkeypatch):
    monkeypatch.setattr(docno, "MAX_HEADS", 100)
    rows = _history(200, 2, prefixes=("RR", "HP", "JV", "SR"))
    today = _dt.date.today()
    for back in (0, 10, 24, 25, 150):
        head = f"SR{_be(today - _dt.timedelta(days=back))}-"
        assert docno.max_used(tmp_path, "APTRN", head, opened=rows) == docno.scan_max(rows, head) == 2
        assert len(_file(tmp_path)["tables"]["APTRN"]["max:DOCNUM"]["max"]) <= 100


def test_an_old_oversized_file_is_trimmed_on_read_without_errors(acct):
    _add(acct, "RR690531-004")
    today = _dt.date.today()
    old = {f"RR{_be(today - _dt.timedelta(days=d))}-": 9 for d in range(3650)}
    old["RR690531-"] = 4
    t = _table(acct)
    try:
        rows = len(t)
    finally:
        t.close()
    data = {"v": 1, "tables": {
        "APTRN": {"max:DOCNUM": {"rows": rows, "tail": "RR690531-004", "max": old}},
        "GLJNL": {"set:cc": {"rows": 0, "tail": "", "items": [f"RR{i:09d}" for i in range(5000)]}},
        "ARTRN": {"run:DOCNUM:RE": {"rows": 0, "tail": "", "floor": 1, "items": [f"RE{i:05d}" for i in range(5000)]}}}}
    (acct / docno.FILE).write_text(json.dumps(data), encoding="utf-8")
    _same(acct, "RR690531-005")
    after = _file(acct)["tables"]
    assert "set:cc" not in after.get("GLJNL", {}) and "run:DOCNUM:RE" not in after.get("ARTRN", {})
    kept = after["APTRN"]["max:DOCNUM"]
    assert len(kept["max"]) <= docno.WINDOW_DAYS + 2 and isinstance(kept["since"], int)
    assert (acct / docno.FILE).stat().st_size < 40_000


def test_two_threads_writing_keep_each_others_parts(tmp_path):
    from companion import account_write_lock

    def write(table):
        for i in range(60):
            docno._save(tmp_path, docno._load(tmp_path), table, "use:t", {"rows": i, "tail": "", "n": i})

    with account_write_lock.held(str(tmp_path)):   # 账套写者锁在别处持着：水位照样能写（锁的是另一个字节）
        threads = [threading.Thread(target=write, args=(name,)) for name in ("APTRN", "ARTRN", "GLJNL")]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
    tables = _file(tmp_path)["tables"]
    assert {name: tables[name]["use:t"]["n"] for name in ("APTRN", "ARTRN", "GLJNL")} == {"APTRN": 59, "ARTRN": 59, "GLJNL": 59}


# ── 带日期的新增段收集（collect_since，12-11 退货判重） ─────────────────────────────────────────────────────────────


def _dated_rows(days: int, per_day: int, first: _dt.date):
    """假表（dict 的列表）：从 ``first`` 起 ``days`` 天、每天 ``per_day`` 行，值 ``V<行号>``、日期栏 ``DAY``（公历 YYYYMMDD 整数）。"""
    out = []
    for d in range(days):
        day = first + _dt.timedelta(days=d)
        for _ in range(per_day):
            out.append({"DOCNUM": f"V{len(out) + 1:06d}", "DAY": day.year * 10000 + day.month * 100 + day.day})
    return out


def _reader(starts):
    def rows_from(table, start):
        starts.append(start)
        for row in table[start:]:
            yield row["DOCNUM"], row["DAY"]
    return rows_from


def test_collect_since_drops_whole_old_days_over_the_cap_and_moves_since(tmp_path, monkeypatch):
    monkeypatch.setattr(docno, "_today", lambda: _dt.date(2026, 12, 11))
    monkeypatch.setattr(docno, "MAX_ITEMS", 100)
    rows = _dated_rows(60, 7, _dt.date(2026, 9, 1))               # 420 行 > 100
    rows[:0] = _dated_rows(3, 2, _dt.date(2020, 1, 1))              # 窗口（今天往前 740 天）之前的不记
    starts = []
    items, since = docno.collect_since(tmp_path, "ARTRN", "t", _reader(starts), field="DOCNUM", opened=rows)
    kept_days = {row["DAY"] for row in rows if row["DAY"] >= since}
    assert starts == [0] and len(items) <= 100 and len(items) == 7 * len(kept_days)   # 整天整天地丢
    assert items == {row["DOCNUM"] for row in rows if row["DAY"] >= since}
    assert since == min(kept_days) and since > 20260901
    entry = _file(tmp_path)["tables"]["ARTRN"]["dated:t"]
    assert entry["since"] == since and entry["rows"] == len(rows) and len(entry["items"]) == len(items)
    rows += _dated_rows(1, 3, _dt.date(2026, 12, 11))              # 新增 3 行：只读这 3 行，最早的一天再丢一整天
    items2, since2 = docno.collect_since(tmp_path, "ARTRN", "t", _reader(starts), field="DOCNUM", opened=rows)
    assert starts == [0, len(rows) - 3] and since2 >= since and len(items2) <= 100
    assert items2 == {row["DOCNUM"] for row in rows if row["DAY"] >= since2}


def test_collect_since_reseeds_when_rows_shrink_or_the_mark_row_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(docno, "_today", lambda: _dt.date(2026, 12, 11))
    rows = _dated_rows(5, 4, _dt.date(2026, 12, 1))
    starts = []
    docno.collect_since(tmp_path, "ARTRN", "t", _reader(starts), field="DOCNUM", opened=rows)
    docno.collect_since(tmp_path, "ARTRN", "t", _reader(starts), field="DOCNUM", opened=rows)
    assert starts == [0, len(rows)]
    fewer = rows[:-3]                                              # 行数比水位少（PACK）
    assert docno.collect_since(tmp_path, "ARTRN", "t", _reader(starts), field="DOCNUM", opened=fewer)[0] == \
        {row["DOCNUM"] for row in fewer}
    assert starts[-1] == 0
    packed = [dict(row, DOCNUM=f"P{i}") for i, row in enumerate(fewer)] + rows[-3:]   # 行数没少、水位那一行换了
    assert docno.collect_since(tmp_path, "ARTRN", "t", _reader(starts), field="DOCNUM", opened=packed)[0] == \
        {row["DOCNUM"] for row in packed}
    assert starts[-1] == 0


def test_an_old_unbounded_refund_set_is_dropped_on_read(tmp_path, monkeypatch):
    """旧版的 ``set:refund-sr``（不分日期的全集合）读到即删，换成按日期有界的 ``dated:refund-sr``。"""
    monkeypatch.setattr(docno, "_today", lambda: _dt.date(2026, 12, 11))
    rows = _dated_rows(2, 2, _dt.date(2026, 12, 1))
    (tmp_path / docno.FILE).write_text(json.dumps({"v": 1, "tables": {"ARTRN": {"set:refund-sr": {
        "rows": 0, "tail": "", "items": ["S\tHS1\t1"]}}}}), encoding="utf-8")
    docno.collect_since(tmp_path, "ARTRN", "refund-sr", _reader([]), field="DOCNUM", opened=rows)
    parts = _file(tmp_path)["tables"]["ARTRN"]
    assert "set:refund-sr" not in parts and "dated:refund-sr" in parts


def test_a_single_day_over_the_limit_keeps_that_day_instead_of_moving_since_past_it():
    """一天的退货判重键就超过 MAX_ITEMS：留住最近这一天（略超上限），``since`` 不越过它（否则之后每次都整表读）。"""
    items = {f"k{i}": 20261211 for i in range(docno.MAX_ITEMS + 5)}
    items.update({"old": 20261210})
    kept, since = docno._trim_days(items, 20250101)
    assert since == 20261211 and len(kept) == docno.MAX_ITEMS + 5 and "old" not in kept
