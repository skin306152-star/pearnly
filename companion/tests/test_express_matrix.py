"""覆盖登记表（ADR-029）与代码一致：companion 里每个读写 Express 账套的入口（``@S.entry``）都在登记表里、登记表里的都存在；
写单派发（worker）与读账套的按需请求（request_worker）调的都是登记过的入口；每种单据类型都有回归插件、每格都展开得出来。
发版前另由 ``scripts/express-matrix.py check`` 要求每格都有绑定本次源码树的通过记录（companion-release 打包前跑）。"""
from __future__ import annotations

import importlib
import importlib.util
import json
import pkgutil
from pathlib import Path

import companion
from companion import dbf_schema as S

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = json.loads((ROOT / "companion" / "express_matrix.json").read_text(encoding="utf-8"))
READ_KINDS = ("express_read", "account_history", "express_masters", "express_marks", "express_doc_check", "express_ar_open")


def _all_modules():
    for info in pkgutil.walk_packages(companion.__path__, "companion."):
        try:
            importlib.import_module(info.name)
        except Exception:  # noqa: BLE001 —— 只在 Windows 上能导入的界面模块：它们不碰账套
            continue


def _matrix():
    spec = importlib.util.spec_from_file_location("express_matrix", ROOT / "scripts" / "express-matrix.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_entry_in_the_code_is_registered_and_every_registered_entry_exists():
    _all_modules()
    assert set(S.ENTRIES) == set(REGISTRY["entries"]), (
        f"代码里有、登记表没有：{sorted(set(S.ENTRIES) - set(REGISTRY['entries']))}；"
        f"登记表有、代码里没有：{sorted(set(REGISTRY['entries']) - set(S.ENTRIES))}")


def test_write_dispatch_and_book_reading_requests_go_through_registered_entries():
    """worker 的写单派发（``res = 函数(payload, st.account_dir, …)``）调的每个函数都是登记过的写单入口；读账套的按需请求同理。"""
    import re

    from companion import request_worker

    source = (ROOT / "companion" / "src" / "companion" / "worker.py").read_text(encoding="utf-8")
    called = set(re.findall(r"res = (\w+)\(payload, st\.account_dir", source))
    assert {"write_sale", "write_purchase", "write_receipt", "write_stock_entry", "write_transfer", "void_stock_entry"} <= called
    _all_modules()
    by_function = {path.rsplit(".", 1)[-1]: name for name, path in S.ENTRIES.items()}
    unregistered = sorted(name for name in called if name not in by_function)
    assert not unregistered, f"写单派发调了没登记的函数：{unregistered}"
    for kind in READ_KINDS:
        assert getattr(request_worker.HANDLERS[kind], "_pearnly_entry", None) == kind, kind


def test_every_type_has_a_write_entry_a_regression_plugin_and_all_its_cells():
    matrix = _matrix()
    ids = {cell["id"] for cell in matrix.cells(REGISTRY)}
    for name, spec in REGISTRY["types"].items():
        assert REGISTRY["entries"][spec["entry"]]["kind"] == "write", name
        assert (ROOT / "scripts" / "express_regression_types" / f"{name}.py").is_file(), name
        for suite in REGISTRY["type_suites"]:
            if suite == "multi_wh" and not spec["stock"]:
                continue
            assert f"{name}|{suite}" in ids
    for name, spec in REGISTRY["entries"].items():
        if spec["kind"] == "read":
            assert f"{name}|biga_read" in ids
    assert all(spec.get("text") for spec in REGISTRY["scenarios"].values())


def test_every_variant_has_its_plugin_and_belongs_to_one_type():
    names = [variant for found in REGISTRY["variants"].values() for variant in found]
    assert len(names) == len(set(names)) and not set(names) & set(REGISTRY["types"])
    assert set(REGISTRY["variants"]) <= set(REGISTRY["types"])
    for name in names:
        assert (ROOT / "scripts" / "express_regression_types" / f"{name}.py").is_file(), name
    for found in REGISTRY["variants"].values():
        for name, rule in found.items():   # 每个变体都要说清走到哪、至少哪一套要写成；写错套名等于没要求
            assert set(rule) == {"reads", "written_in"} and rule["reads"], name
            assert rule["written_in"] and set(rule["written_in"]) <= {"small", "b62", "nlt68", "biga"}, name


_READ = {"GLBAL@x": {"reads": 1}, "ARBAL@x": {"reads": 1}}


def _drive(tmp_path, *rows, suite="biga_run"):
    """rows: (类型, 这一行另外的栏)；受试的登记表把 GLBAL、ARBAL 当已声明，只看变体这几条规则。"""
    registry = json.loads(json.dumps(REGISTRY))
    registry["types"]["receipt"]["tables"] = ["GLBAL", "ARBAL"]
    path = tmp_path / "drive.jsonl"
    path.write_text("".join(json.dumps({"type": name, "i": i, "ok": True, "skipped": False, "sec": 1, "reads": _READ, **more}) + "\n"
                            for i, (name, more) in enumerate(rows)), encoding="utf-8")
    results = {"cells": {}}
    _matrix().record_drive(registry, results, suite, "0" * 40, [path], {})
    return results["cells"]["receipt|" + suite]


def test_a_big_book_cell_needs_the_type_and_each_of_its_variants(tmp_path):
    base, variant = ("receipt", {}), ("receipt_this_year", {})
    assert _drive(tmp_path, base, variant, variant)["pass"]
    assert _drive(tmp_path, base, variant, suite="biga_upgrade")["pass"]
    for rows in ([base], [variant, variant], [base, variant],   # 没跑变体；只跑变体；连写段只写了一张
                 [base, variant, ("receipt_this_year", {"state": "skip", "why": "none"})],
                 [base, variant, ("receipt_this_year", {"ok": False, "code": "X"})],
                 [base, variant, ("receipt_this_year", {"skipped": True})],   # 认成写过：回成功，一行没写
                 [base, variant, ("receipt_this_year", {"reads": {"GLBAL@x": {"reads": 1}}})]):   # 挑偏了，没走到客户余额
        assert not _drive(tmp_path, *rows)["pass"], rows


def test_a_regression_cell_needs_each_variant_run_on_as_many_books_without_a_failure(tmp_path):
    def cell(suite, **counts):
        path = tmp_path / "summary.log"
        path.write_text("".join(f"{name} books {json.dumps(dict(zip(('ok', 'fail', 'skip'), got)))} sec=1\n" for name, got in counts.items()), encoding="utf-8")
        results = {"cells": {}}
        _matrix().record_regression(REGISTRY, results, suite, "0" * 40, [path], {})
        return results["cells"][f"receipt|{suite}"]["pass"]

    assert cell("b62", receipt=(5, 0, 1), receipt_this_year=(3, 0, 3))
    assert not cell("b62", receipt=(5, 0, 1))
    assert not cell("b62", receipt=(5, 0, 1), receipt_this_year=(1, 0, 0))   # 只跑了一本
    assert not cell("b62", receipt=(5, 0, 1), receipt_this_year=(3, 1, 2))
    assert not cell("b62", receipt=(5, 0, 1), receipt_this_year=(0, 0, 6))
    assert not cell("small", receipt=(6, 0, 0), receipt_this_year=(0, 0, 0))
    assert cell("nlt68", receipt=(1, 0, 0), receipt_this_year=(0, 0, 1))


def test_a_variant_no_big_book_item_fits_may_be_skipped_there_but_must_be_run(tmp_path):
    def cell(*rows):
        registry = json.loads(json.dumps(REGISTRY))
        registry["types"]["stock_transfer"]["tables"] = ["ISACC", "STLOC"]
        path = tmp_path / "drive.jsonl"
        path.write_text("".join(json.dumps({"type": name, "i": i, "skipped": False, "sec": 1, "reads": {}, **more}) + "\n" for i, (name, more) in enumerate(rows)), encoding="utf-8")
        results = {"cells": {}}
        _matrix().record_drive(registry, results, "biga_upgrade", "0" * 40, [path], {})
        return results["cells"]["stock_transfer|biga_upgrade"]["pass"]

    base, none = ("stock_transfer", {"ok": True}), {"state": "skip", "why": "none"}
    mixed = ("stock_transfer_mixed", {"ok": True, "reads": {"ISACC@x": {"reads": 1}, "STLOC@x": {"reads": 1}}})
    assert cell(base, ("stock_transfer_refill", none), mixed)
    assert not cell(base, mixed)   # 没跑
    assert not cell(base, ("stock_transfer_refill", {"ok": False, "code": "X"}), mixed)
    assert not cell(base, ("stock_transfer_refill", none), ("stock_transfer_mixed", none))   # 这一种大账套上有，必须写成
    assert not cell(("stock_transfer_refill", none), mixed)


def test_a_read_entry_needs_each_of_its_cases(tmp_path):
    def cell(*rows):
        path = tmp_path / "drive.jsonl"
        path.write_text("".join(json.dumps({"type": "operator_readback", "i": 0, "note": note, "ok": ok, "sec": 1, "reads": {}}) + "\n" for note, ok in rows), encoding="utf-8")
        results = {"cells": {}}
        _matrix().record_drive(REGISTRY, results, "biga_read", "0" * 40, [path], {})
        return results["cells"]["operator_readback|biga_read"]["pass"]

    assert cell(("", True), ("payment_method_rows", True))
    assert not cell(("", True))   # 只读了表头：没有新增行
    assert not cell(("", True), ("payment_method_rows", False))


def test_a_result_recorded_without_the_variants_no_longer_counts():
    matrix = _matrix()
    tree = "0" * 40
    full = {"cells": {c["id"]: {"tree": tree, "pass": True} for c in matrix.cells(REGISTRY) if c["kind"] != "note"}}
    problems = matrix.check(REGISTRY, full, tree)
    assert len(problems) == len(REGISTRY["variants"]) * len(matrix.VARIANT_SUITES) and all("without the variants" in one for one in problems)


def test_the_release_check_reports_a_missing_or_stale_cell():
    matrix = _matrix()
    tree = "0" * 40
    ids = [c["id"] for c in matrix.cells(REGISTRY) if c["kind"] != "note"]
    done = {name: {variant: 1 for variant in found} for name, found in REGISTRY["variants"].items()}
    full = {"cells": {i: {"tree": tree, "pass": True, "detail": {"variants": done.get(i.split("|")[0], {})}} for i in ids}}
    assert matrix.check(REGISTRY, full, tree) == []
    stale = {"cells": dict(full["cells"], **{ids[0]: {"tree": "1" * 40, "pass": True}})}
    del stale["cells"][ids[1]]
    problems = matrix.check(REGISTRY, stale, tree)
    assert len(problems) == 2 and ids[0] in problems[0] + problems[1] and ids[1] in problems[0] + problems[1]


def test_the_multi_pc_cell_needs_two_machines_unique_numbers_and_a_verify(tmp_path):
    """两台电脑同账套格（12-10）：两台的驱动结果都写成、单号合起来不重复、有写后核对才算过。"""
    import importlib.util
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("express_matrix", root / "scripts" / "express-matrix.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    reg, res = m.load(), {"cells": {}}

    def write(name, rows):
        path = tmp_path / name
        path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        return str(path)

    one = write("drv-M1.jsonl", [{"type": "sales", "i": i, "ok": True, "docnum": f"IV{i}", "sec": 9} for i in range(3)])
    two = write("drv-M2.jsonl", [{"type": "sales", "i": i, "ok": True, "docnum": f"IV{i + 3}", "sec": 9} for i in range(3)])
    check = write("verify.jsonl", [{"type": "verify", "problems": []}])
    m.record_multi_pc(reg, res, "t", [one, two], [check])
    assert res["cells"]["multi_pc|biga"]["pass"]
    clash = write("drv-M3.jsonl", [{"type": "sales", "i": 0, "ok": True, "docnum": "IV1", "sec": 9}])
    m.record_multi_pc(reg, res, "t", [one, clash], [check])
    assert not res["cells"]["multi_pc|biga"]["pass"]
    m.record_multi_pc(reg, res, "t", [one], [check])
    assert not res["cells"]["multi_pc|biga"]["pass"]
    m.record_multi_pc(reg, res, "t", [one, two], [])
    assert not res["cells"]["multi_pc|biga"]["pass"]


def test_old_and_new_writes_are_redone_when_the_day_changes_between_them(tmp_path):
    """D-279：旧、新两遍跨过换日（GitHub 机器按 UTC，泰国 07:00），建单日期差一天，原来判成「rows differ」。换了日子两份还原、两遍重写；
    同一天的只写一遍；真差别照样看得出。"""
    import datetime as dt

    spec = importlib.util.spec_from_file_location("receipt_regression", ROOT / "scripts" / "express-receipt-shared-regression.py")
    reg = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reg)
    pristine, old, new = (tmp_path / name for name in ("pristine", "old", "new"))
    for folder in (pristine, old, new):
        folder.mkdir()
        (folder / "ARTRN").write_text("before\n")
    first, second = dt.date(2026, 12, 31), dt.date(2027, 1, 1)

    def run(days, mark=""):
        clock, written = iter(days), []

        def write(folder, extra=""):
            day = next(clock)
            written.append(day)
            with open(folder / "ARTRN", "a") as out:
                out.write(f"{day}{extra}\n")
            return day

        now = {"day": days[0]}

        def today():
            return written[-1] if written else now["day"]

        reg.on_one_day(lambda: (write(old), write(new, mark)), pristine, (old, new), today=today)
        return (old / "ARTRN").read_text(), (new / "ARTRN").read_text(), len(written)

    a, b, writes = run([first, second, second, second])
    assert (a, b, writes) == ("before\n2027-01-01\n", "before\n2027-01-01\n", 4)
    for folder in (old, new):
        (folder / "ARTRN").write_text("before\n")
    a, b, writes = run([second, second], mark=" other")
    assert writes == 2 and a != b
