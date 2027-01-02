#!/usr/bin/env python3
"""共享增量写（照写全路径，12-04）真账副本离线回归——按单据类型挂插件，所有直写路径同一套标准。只在测试机的测试副本上跑，源账套只读。

每本账套、每个类型（``--type``，插件 ``scripts/express_regression_types/<类型>.py``）：
1. **新旧逐字节**：同一份载荷，一份副本用旧源码写（``--old``，整表备份 + 重建；用开发回落只改 DBF），一份用新源码 + 新 runner（``--new`` +
   ``--runner``，记录器 → APPLY）。插件 ``TABLES`` 里每张表的未删行原始字节相同（录入时刻 CHGTIM 抹掉）；其它文件逐字节不变。
2. **索引 = 整表重建**：新写法那份副本每张写到的表按每个标签列「行号 + 键值」（runner ``DUMP``），与复制后整表重建的逐行相同。
3. **撤回**：另一份副本用新写法写、读回强制失败 → 按撤销日志撤回；未删行与写前相同、索引同第 2 条。
4. **CALSTA**：新单分录（GLJNLIT VOUCHER = 单号）对应的 GLBAL 格写后不得还是「已算好」。
6. **文件读层计量**（12-10）：读取层（``dbf_schema.Table`` / ``open_raw``）按表记读次数与字节，新写法这一张大表读超预算
   （``dbf_schema.over_budget``）判失败——不管调用方怎么读，只要从文件读了就算上。
5. **不整表读**（12-06）：新写法这一张退回整表读的次数（``cdx_lookup.unexpected_whole_reads``，白名单只留发号查重、补齐查漏）必须为 0。
   逐字节比对测不出慢——退回整表读写出来的字节照样相同，这条补那个洞。

插件约定（各窗口只写自己的插件文件，互不冲突）：
- ``TABLES``：要逐字节比的表；
- ``plan(acct: Path) -> (载荷 | None, 原因)``：在副本里挑数据拼一份载荷（在主进程里跑，``sys.path`` 已有新源码）；
- ``write(payload, book: Path)``：调本类型的写入函数，回 ``DbfWriteResult``（在子进程里跑，``sys.path`` 是 ``--old`` 或 ``--new``）；
- ``READBACK = ("模块", "函数")``：强制读回失败时替换成抛错的那个读回函数（例：收款 ``("dbf_receipt", "_verify")``）。

    python scripts/express-shared-write-regression.py --type receipt --source <账套目录> --pattern "*" --work <工作目录> ^
        --old <旧 companion\\src> --new <新 companion\\src> --runner <新 runner.exe> --out result.jsonl
"""
from __future__ import annotations

import argparse
import fnmatch
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def plugin(kind: str):
    return _load(HERE / "express_regression_types" / f"{kind}.py", f"regtype_{kind}")


def common():
    """收款回归里的通用件（逐行原始字节、索引对整表重建、CALSTA 读回、文件摘要）。"""
    return _load(HERE / "express-receipt-shared-regression.py", "receipt_regression")


def one(args) -> int:
    sys.stdout.reconfigure(encoding="utf-8")   # 父进程按 UTF-8 读；以 -I 启动时 PYTHONIOENCODING 不生效，英文系统上打印泰文报错会崩
    sys.path.insert(0, args.companion)
    from companion import cdx_reindex

    if args.runner:
        exe = Path(args.runner)
        cdx_reindex.runner_path = lambda: exe
        cdx_reindex.runner_available = lambda: True
    else:
        cdx_reindex.runner_available = lambda: False
        os.environ[cdx_reindex.DBF_FALLBACK_ENV] = "1"
    kind = plugin(args.type)
    if args.break_readback:
        module_name, func = kind.READBACK
        module = __import__(f"companion.{module_name}", fromlist=[func])

        def broken(*_a, **_k):
            from companion.dbf_writer import ERR_VERIFY, _WriteError

            raise _WriteError("regression: readback forced to fail", ERR_VERIFY)

        setattr(module, func, broken)
    from companion import glbal_mark

    book = Path(args.book)
    payload = json.loads(Path(args.payload).read_text(encoding="utf-8"))
    from companion import dbf_schema as S

    before = S.meter_snapshot() if hasattr(S, "meter_snapshot") else None   # 旧写法那一份（旧源码）没有读取层计量
    with glbal_mark.collecting() as unmarked:
        res = kind.write(payload, book)
    out = {"ok": res.ok, "docnum": res.docnum, "code": res.error_code, "error": res.error}
    if args.runner:   # 新写法：本单退回整表读几次（白名单外的，12-06 起 > 0 判失败）；文件读层计量超预算（12-10 起判失败）
        from companion import cdx_lookup

        out["whole_reads"] = cdx_lookup.unexpected_whole_reads()
        # 只算产品自己的读：变体写完还要整表核每个仓的货值，那是本脚本插件的读（模块名 ``regtype_`` 打头），不是客户机上会发生的
        out["over_budget"] = {key: cell for key, cell in (S.over_budget(before) if before is not None else {}).items() if "@regtype_" not in key}
        # 超过预算一半的读（登记用途也列）：发版前逐个判是合理还是低效写法（12-11 主会话要求，只超预算才报漏看了半满的）
        out["hot_reads"] = {key: cell for key, cell in (S.meter_since(before) if before is not None else {}).items()
                            if "@regtype_" not in key and (cell["reads"] > S.READ_BUDGET_CALLS // 2 or cell["bytes"] > S.READ_BUDGET_BYTES // 2)}
    if res.ok and not args.break_readback and args.runner:
        out["calsta"] = common().calsta_left(book, res.docnum, list(unmarked))
    print(json.dumps(out, ensure_ascii=False, default=str))
    return 0


def write(args, companion, folder: Path, payload_file: Path, *, runner: str, break_readback=False) -> dict:
    cmd = [sys.executable, "-I", str(Path(__file__).resolve()), "--one", "--type", args.type, "--companion", companion,
           "--book", str(folder), "--payload", str(payload_file)]
    if runner:
        cmd += ["--runner", runner]
    if break_readback:
        cmd.append("--break-readback")
    # 子进程一律 UTF-8 输出：Windows 控制台默认 cp874，写路的中文 / 泰文报错原文会让 print 本身崩成 CRASH（12-04 测试机2）
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900, env=env)
    last = (done.stdout.strip().splitlines() or ["{}"])[-1]
    try:
        got = json.loads(last)
        return got if "ok" in got else {"ok": False, "code": "CRASH", "error": (done.stderr or done.stdout)[-1200:]}
    except ValueError:
        return {"ok": False, "code": "CRASH", "error": (done.stderr or done.stdout)[-1200:]}


def check(args, book: Path, base: Path, reg, kind) -> dict:
    pristine, old, new, undo = (base / name / book.name for name in ("pristine", "old", "new", "undo"))
    shutil.copytree(book, pristine)
    payload, why = kind.plan(pristine)
    if payload is None:
        return {"state": "skip", "why": why}
    for folder in (old, new, undo):
        shutil.copytree(pristine, folder)
    payload_file = base / "payload.json"
    payload_file.write_text(json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8")
    problems = []
    reg.TABLES = tuple(kind.TABLES)   # 写集以外文件的摘要、索引比对都按本类型的表（不是收款的）
    got_old, got_new = reg.on_one_day(lambda: (write(args, args.old, old, payload_file, runner=""),
                                               write(args, args.new, new, payload_file, runner=args.runner)), pristine, (old, new))
    if not got_old["ok"] or not got_new["ok"]:
        return {"state": "fail", "why": f"old {got_old} new {got_new}"}
    if got_new.get("over_budget"):
        # 文件读层计量（读取层 dbf_schema.Table / open_raw）：大表一张单读了 > 200 次或 > 16 MB，登记用途除外（12-10）
        problems.append(f"read large tables over budget: {got_new['over_budget']}")
    if got_new.get("whole_reads"):
        # 退回整表读：字节照样相同、比对测不出，但在客户机隔网就是几分钟一张（12-06 极端测试 STCRD / ISVAT）
        problems.append(f"read whole tables instead of by index: {got_new['whole_reads']}")
    if got_old["docnum"] != got_new["docnum"]:
        problems.append(f"docnum old {got_old['docnum']} new {got_new['docnum']}")
    for table in kind.TABLES:
        a, b = reg.live(old, table), reg.live(new, table)
        if a != b:
            problems.append(f"{table}: rows differ ({reg.first_difference(a, b)})")
    outside_new, outside_pristine = reg.digests(new), reg.digests(pristine)
    if outside_new != outside_pristine:
        problems.append(f"files outside the write set changed: {sorted(k for k in outside_new if outside_new[k] != outside_pristine.get(k))}")
    calsta = got_new.get("calsta") or {}
    if calsta.get("left"):
        problems.append(f"calsta: GLBAL cells still '1' after the write: {calsta['left'][:5]}")
    problems += reg.index_problems(args, new, base / "rebuilt_new", "")
    before = {table: reg.live(undo, table) for table in kind.TABLES}
    got_undo = write(args, args.new, undo, payload_file, runner=args.runner, break_readback=True)
    if got_undo["ok"] or got_undo["code"] != "READBACK_VERIFY_FAILED":
        problems.append(f"forced readback failure gave {got_undo}")
    for table in kind.TABLES:
        after = reg.live(undo, table)
        if after != before[table]:
            problems.append(f"undo: {table} live rows not restored ({reg.first_difference(before[table], after)})")
    problems += [f"undo: {text}" for text in reg.index_problems(args, undo, base / "rebuilt_undo", "")]
    return {"state": "fail" if problems else "ok", "why": "; ".join(problems[:8]), "docnum": got_new["docnum"],
            "calsta_cells": calsta.get("cells"), "calsta_unmarked": calsta.get("unmarked"), "hot_reads": got_new.get("hot_reads") or {}}


def main(argv=None) -> int:
    # Windows 控制台是 cp874：泰文能写、中文报错原文写不出会让本脚本自己崩（12-04 sales_new 新旧同崩）。写不出的字转成 \\u 转义
    try:
        sys.stdout.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass
    parser = argparse.ArgumentParser()
    parser.add_argument("--one", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--companion", help=argparse.SUPPRESS)
    parser.add_argument("--book", help=argparse.SUPPRESS)
    parser.add_argument("--payload", help=argparse.SUPPRESS)
    parser.add_argument("--break-readback", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--type", required=True)
    parser.add_argument("--source")
    parser.add_argument("--pattern", default="T*")
    parser.add_argument("--work")
    parser.add_argument("--old")
    parser.add_argument("--new")
    parser.add_argument("--runner", default="")
    parser.add_argument("--out")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args(argv)
    if args.one:
        return one(args)
    sys.path.insert(0, args.new)
    import dbf
    from companion import dbf_schema as S

    reg = common()
    reg.dbf, reg.S = dbf, S
    kind = plugin(args.type)
    books = sorted(p for p in Path(args.source).iterdir() if p.is_dir() and fnmatch.fnmatch(p.name, args.pattern))
    books = books[:args.limit] if args.limit else books
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    counts = {"ok": 0, "fail": 0, "skip": 0}
    with open(args.out, "w", encoding="utf-8") as out:
        for book in books:
            base = work / book.name
            shutil.rmtree(base, ignore_errors=True)
            try:
                result = check(args, book, base, reg, kind)
            except Exception:
                result = {"state": "fail", "why": traceback.format_exc()[-800:]}
            finally:
                shutil.rmtree(base, ignore_errors=True)
            result["book"], result["type"] = book.name, args.type
            counts[result["state"]] += 1
            out.write(json.dumps(result, ensure_ascii=False, default=str) + "\n")
            out.flush()
            print(result["state"], book.name, str(result.get("why", ""))[:200], flush=True)
    print(json.dumps(counts))
    return 1 if counts["fail"] else 0


if __name__ == "__main__":
    sys.exit(main())
