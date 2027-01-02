#!/usr/bin/env python3
"""收款共享增量写（12-03 NLT #1 / #4，``shared_write``）的真账副本离线回归。只在测试机的测试副本上跑，源账套只读（只 copytree 出来）。

对每本账套挑一张现成的、没收清的赊销发票（ARTRN RECTYP 3、未作废、余额 > 0、客户在 ARMAS），现金收一部分，然后：

1. **新旧写法逐字段比**：同一份载荷，一份副本用旧源码写（``--old``，整表备份 + 重建；用开发回落只改 DBF），一份用新源码 + 新 runner
   共享增量写（``--new`` + ``--runner``）。写到的各表（ISRUN ARTRN ARRCPIT ARRCPCQ GLJNL GLJNLIT ARBAL ARMAS GLBAL BKTRN）的未删行
   逐字段相同（录入时刻 CHGTIM 不比）；写入集合以外的文件逐字节不变。
0. **按索引 / 整表读结论相同**（写前检查提速，``cdx_lookup``）：同一批载荷（能收的、发票不在、余额不够、别的客户、作废的、
   写过一次再写）各按索引与整表读算一遍，检查结论（成功 / 拒写码与证据）与要交给 runner 的操作清单逐项相同。
2. **索引与整表重建逐行一致**：新写法那份副本，每张写到的表按每个标签的索引顺序列出「行号 + 键值」（runner ``DUMP``，共享只读），
   再复制一份整表重建（``REINDEX``）后同样列出，两份逐行相同（含泰文名称键、带筛选条件的标签、软删行）；新单在单头 DOCNUM 标签里查得到。
3. **撤回**：另一份副本用新写法写、读回时故意判不符 → 按撤销日志撤回；各表未删行与写前相同，索引同第 2 条一致。

    python scripts/express-receipt-shared-regression.py --source C:\\PearnlyExpress\\70EXP --pattern "T*" --work C:\\PearnlyStress\\_re_reg ^
        --old <旧源码>\\companion\\src --new <新源码>\\companion\\src --runner <新 runner.exe> --out result.jsonl
"""
from __future__ import annotations

import argparse
import datetime as _dt
import fnmatch
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import traceback
from decimal import Decimal
from pathlib import Path

TABLES = ("ISRUN", "ARTRN", "ARRCPIT", "ARRCPCQ", "GLJNL", "GLJNLIT", "ARBAL", "ARMAS", "GLBAL", "BKTRN")
IGNORED = {"CHGTIM"}


# ── 子进程：用给定源码写一张收款 ───────────────────────────────────────────────────────────────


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
    from companion import dbf_receipt as R

    payload = json.loads(Path(args.payload).read_text(encoding="utf-8"))
    if args.break_readback:
        def broken(*_a, **_k):
            from companion.dbf_writer import ERR_VERIFY, _WriteError

            raise _WriteError("regression: readback forced to fail", ERR_VERIFY)

        R._verify = broken
    from companion import glbal_mark

    book = Path(args.book)
    with glbal_mark.collecting() as unmarked:
        res = R.write_receipt(payload, book, allowed_sets=(book.name,), selected_dir=str(book))
    out = {"ok": res.ok, "docnum": res.docnum, "code": res.error_code, "error": res.error}
    if res.ok and not args.break_readback and args.runner:   # 只核新写法（旧源码 969ac4ca7 的 glbal_mark 没有 _wanted）
        out["calsta"] = calsta_left(book, res.docnum, list(unmarked))
    print(json.dumps(out, ensure_ascii=False))
    return 0


def calsta_left(book: Path, docnum: str, unmarked: list) -> dict:
    """科目余额标待重算的读回（11-12 修的缺陷：不标的话试算表不含这张单）：按新单的分录行（GLJNLIT VOUCHER = 单号）算出每个
    「科目 + 部门」这一期该标的位，读写后的 GLBAL，这些位不得还是「已算好」``'1'``；没标上的格必须已随回执报出（``unmarked``）。"""
    global dbf, S
    import dbf  # noqa: F401
    from companion import dbf_schema as S  # noqa: F401
    from companion import glbal_mark as G

    lines = [r for r in rows(book, "GLJNLIT") if text(r.get("VOUCHER")) == docnum]
    wanted, _skipped = G._wanted(book, G._cells(book, lines))
    state = {(text(r.get("ACCNUM")), text(r.get("DEPCOD"))): str(r.get(G.FIELD) or "") for r in rows(book, G.TABLE)}
    reported = {item.split(":")[0] for item in unmarked}
    left = []
    for (acc, dep), spots in sorted(wanted.items()):
        for index in sorted(spots):
            value = state.get((acc, dep), "")
            if len(value) >= index and value[index - 1] == G.DONE and f"{acc}|{dep}|{index}" not in reported:
                left.append(f"{acc}|{dep}|{index}")
    return {"lines": len(lines), "cells": sum(len(v) for v in wanted.values()), "left": left, "unmarked": unmarked}


def compare(args) -> int:
    """子进程：同一批载荷按索引与整表读各算一遍检查与操作清单（不写盘：交给 runner 那一步换成记下清单就停）。"""
    sys.stdout.reconfigure(encoding="utf-8")   # 同 one()
    sys.path.insert(0, args.companion)
    from companion import cdx_lookup, cdx_reindex

    exe = Path(args.runner)
    cdx_reindex.runner_path = lambda: exe
    cdx_reindex.runner_available = lambda: True
    from companion import dbf_receipt as R
    from companion import shared_write as W

    class Planned(Exception):
        pass

    def capture(account_dir, ops):
        raise Planned(W.plan_text(account_dir, ops))

    W.apply = capture
    real_find = cdx_lookup.find_many
    calls = {"indexed": 0}

    def counted(*a, **k):
        found = real_find(*a, **k)
        calls["indexed"] += found is not None
        return found

    book = Path(args.book)
    out = []
    for payload in json.loads(Path(args.payload).read_text(encoding="utf-8")):
        results = []
        for mode in ("index", "scan"):
            cdx_lookup.find_many = counted if mode == "index" else (lambda *a, **k: None)
            try:
                res = R.write_receipt(payload, book, allowed_sets=(book.name,), selected_dir=str(book))
                results.append({"ok": res.ok, "docnum": res.docnum, "code": res.error_code, "error": res.error,
                                "evidence": res.evidence, "skipped": getattr(res, "skipped", None)})
            except Planned as planned:
                results.append({"plan": str(planned)})
        out.append({"ref": payload["ref_no"], "same": _stampless(results[0]) == _stampless(results[1]), "index": results[0],
                    "scan": results[1]})
    print(json.dumps({"cases": out, "indexed_calls": calls["indexed"]}, ensure_ascii=False, default=str))
    return 0


def _stampless(result: dict) -> dict:
    """录入时刻（GLJNLIT ``CHGTIM`` 精确到分、``CHGDAT`` / ``CREDAT`` 到天）按生成清单那一刻取：按索引与整表读两次生成之间跨过整分
    就不同（12-03 100 套里 T7NATP、T8POLYM 各一次），比对时抹掉，同逐字段比对不比 ``CHGTIM``。"""
    import re

    if "plan" not in result:
        return result
    return {**result, "plan": re.sub(r"\b(CHGTIM|CHGDAT|CREDAT)=[0-9A-Fa-f]*", r"\1=*", result["plan"])}


def variants(acct: Path, payload: dict) -> list:
    """检查的各种结局：能收、发票不在、余额不够、别的客户、作废的发票（账里有才加）。"""
    first = payload["invoices"][0]
    out = [dict(payload)]
    out.append({**payload, "ref_no": "REG-RE-NF", "invoices": [{"docnum": "ZZNOSUCH01", "amount": first["amount"]}]})
    out.append({**payload, "ref_no": "REG-RE-SHORT", "invoices": [{"docnum": first["docnum"], "amount": "99999999.00"}],
                "cash": "99999999.00"})
    others = [text(r["CUSCOD"]) for r in rows(acct, "ARMAS") if text(r["CUSCOD"]) and text(r["CUSCOD"]) != payload["customer"]]
    if others:
        out.append({**payload, "ref_no": "REG-RE-OTHER", "customer": others[0]})
    void = next((r for r in rows(acct, "ARTRN") if text(r["RECTYP"]) == "3" and text(r.get("DOCSTAT")) == "C"
                 and text(r["CUSCOD"]) == payload["customer"]), None)
    if void is not None:
        out.append({**payload, "ref_no": "REG-RE-VOID", "invoices": [{"docnum": text(void["DOCNUM"]), "amount": "1.00"}],
                    "cash": "1.00"})
    return out


def compare_checks(args, folder: Path, payloads: list, base: Path) -> list:
    """按索引 / 整表读结论不同的条目（空 = 全相同）；一次都没走上索引也算问题（说明没测到索引那一路）。"""
    file = base / f"cmp-{folder.parent.name}.json"
    file.write_text(json.dumps(payloads, ensure_ascii=False), encoding="utf-8")
    cmd = [sys.executable, "-I", str(Path(__file__).resolve()), "--one", "--compare", "--companion", args.new, "--book", str(folder),
           "--payload", str(file), "--runner", args.runner]
    done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    try:
        got = json.loads((done.stdout.strip().splitlines() or ["{}"])[-1])
    except ValueError:
        return [f"compare crashed: {(done.stderr or done.stdout)[-300:]}"]
    problems = [f"{case['ref']}: index {str(case['index'])[:160]} vs scan {str(case['scan'])[:160]}"
                for case in got.get("cases", []) if not case["same"]]
    if not got.get("indexed_calls"):
        problems.append("no lookup went through the index")
    return problems


# ── 主程序 ──────────────────────────────────────────────────────────────────────────────────


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--one", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--companion", help=argparse.SUPPRESS)
    parser.add_argument("--book", help=argparse.SUPPRESS)
    parser.add_argument("--payload", help=argparse.SUPPRESS)
    parser.add_argument("--break-readback", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--compare", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--source")
    parser.add_argument("--pattern", default="T*")
    parser.add_argument("--work")
    parser.add_argument("--old", help="旧源码 companion/src（整表备份 + 重建那一版）")
    parser.add_argument("--new", help="新源码 companion/src（共享增量写）")
    parser.add_argument("--runner", default="", help="新 runner（带 APPLY / UNDO / DUMP 的 cdx_reindex_runner.exe）")
    parser.add_argument("--out")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args(argv)
    if args.one:
        return compare(args) if args.compare else one(args)
    sys.path.insert(0, args.new)
    global dbf, S
    import dbf  # noqa: F401
    from companion import dbf_schema as S  # noqa: F401

    books = sorted(path for path in Path(args.source).iterdir() if path.is_dir() and fnmatch.fnmatch(path.name, args.pattern))
    if args.limit:
        books = books[:args.limit]
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    counts = {"ok": 0, "fail": 0, "skip": 0}
    with open(args.out, "w", encoding="utf-8") as out:
        for book in books:
            base = work / book.name
            shutil.rmtree(base, ignore_errors=True)
            try:
                result = check(args, book, base)
            except Exception:
                result = {"state": "fail", "why": traceback.format_exc()[-800:]}
            finally:
                shutil.rmtree(base, ignore_errors=True)
            result["book"] = book.name
            counts[result["state"]] += 1
            out.write(json.dumps(result, ensure_ascii=False, default=str) + "\n")
            out.flush()
            print(result["state"], book.name, str(result.get("why", ""))[:200], flush=True)
    print(json.dumps(counts))
    return 1 if counts["fail"] else 0


def check(args, book: Path, base: Path) -> dict:
    pristine, old, new, undo = base / "pristine" / book.name, base / "old" / book.name, base / "new" / book.name, base / "undo" / book.name
    shutil.copytree(book, pristine)
    payload, why = plan(pristine)
    seeded = False
    if payload is None and why == "no open invoice":
        failed = seed_invoice(args, pristine)
        if failed:
            return {"state": "skip", "why": f"no open invoice; {failed}"}
        payload, why = plan(pristine)
        seeded = payload is not None
    if payload is None:
        return {"state": "skip", "why": why}
    for folder in (old, new, undo):
        shutil.copytree(pristine, folder)
    payload_file = base / "payload.json"
    payload_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    problems = []

    problems += [f"checks: {text}" for text in compare_checks(args, new, variants(pristine, payload), base)]
    got_old, got_new = on_one_day(lambda: (write(args, args.old, old, payload_file, runner=""),
                                           write(args, args.new, new, payload_file, runner=args.runner)), pristine, (old, new))
    if not got_old["ok"] or not got_new["ok"]:
        return {"state": "fail", "why": f"old {got_old} new {got_new}"}
    calsta = got_new.get("calsta") or {}
    if not calsta.get("lines"):
        problems.append(f"calsta: no journal lines read back for {got_new['docnum']}")
    if calsta.get("left"):
        problems.append(f"calsta: GLBAL cells still '1' after the write: {calsta['left'][:5]}")
    if got_old["docnum"] != got_new["docnum"]:
        problems.append(f"docnum old {got_old['docnum']} new {got_new['docnum']}")
    for table in TABLES:
        a, b = live(old, table), live(new, table)
        if a != b:
            problems.append(f"{table}: rows differ ({first_difference(a, b)})")
    outside_old, outside_new, outside_pristine = digests(old), digests(new), digests(pristine)
    if outside_new != outside_pristine:
        problems.append(f"files outside the write set changed: {sorted(k for k in outside_new if outside_new[k] != outside_pristine.get(k))}")
    del outside_old
    problems += index_problems(args, new, base / "rebuilt_new", got_new["docnum"])
    problems += [f"checks after write: {text}" for text in compare_checks(args, new, [payload], base)]

    before = {table: live(undo, table) for table in TABLES}
    got_undo = write(args, args.new, undo, payload_file, runner=args.runner, break_readback=True)
    if got_undo["ok"] or got_undo["code"] != "READBACK_VERIFY_FAILED":
        problems.append(f"forced readback failure gave {got_undo}")
    for table in TABLES:
        after = live(undo, table)
        if after != before[table]:
            problems.append(f"undo: {table} live rows not restored ({first_difference(before[table], after)})")
    problems += [f"undo: {text}" for text in index_problems(args, undo, base / "rebuilt_undo", "")]
    return {"state": "fail" if problems else "ok", "why": "; ".join(problems[:8]), "docnum": got_new["docnum"],
            "invoice": payload["invoices"][0]["docnum"], "seeded": seeded,
            "calsta_cells": calsta.get("cells"), "calsta_unmarked": calsta.get("unmarked")}


def on_one_day(pair, pristine: Path, folders, today=_dt.date.today):
    """旧、新两遍必须写在同一天：建单 / 改单日期（CREDAT / CHGDAT）取机器当天，两遍之间过了零点就只差这一天，判成「rows differ」
    （D-279：GitHub 机器按 UTC，泰国 07:00 换日）。跨了日子就把两份副本还原、两遍都重写；日期栏照旧逐字节比，不抹。"""
    day = today()
    got = pair()
    if today() == day:
        return got
    for folder in folders:
        shutil.rmtree(folder)
        shutil.copytree(pristine, folder)
    return pair()


def write(args, companion, folder: Path, payload_file: Path, *, runner: str, break_readback=False) -> dict:
    cmd = [sys.executable, "-I", str(Path(__file__).resolve()), "--one", "--companion", companion, "--book", str(folder),
           "--payload", str(payload_file)]
    if runner:
        cmd += ["--runner", runner]
    if break_readback:
        cmd.append("--break-readback")
    done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    last = (done.stdout.strip().splitlines() or ["{}"])[-1]
    try:
        return json.loads(last)
    except ValueError:
        return {"ok": False, "code": "CRASH", "error": (done.stderr or done.stdout)[-400:]}


# ── 选发票、拼载荷 ────────────────────────────────────────────────────────────────────────────


def _value(record, name):
    try:
        return record[name]
    except Exception:   # 真账里有坏日期等读不了的栏：当空值（只用来挑发票，比对用原始字节）
        return None


def rows(acct: Path, table: str, live_only=True):
    path = Path(acct) / f"{table}.DBF"
    if not path.is_file():
        return []
    t = dbf.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        source = S.live_rows(t) if live_only else t
        return [{f.upper(): _value(r, f) for f in t.field_names} for r in source]
    finally:
        t.close()


def text(value) -> str:
    return str(value or "").strip()


def plan(acct: Path):
    """挑一张能收的发票 → (载荷, None)；没有 → (None, 原因)。"""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from companion import account_rules
    from companion import dbf_receipt as R

    if R.run_row(acct) is None:
        return None, "no RE book in ISRUN"
    cash = account_rules.default_account(acct, "ACCNUM00")
    if not cash or not account_rules.postable_account(acct, cash):
        return None, "no postable cash account (ISINFO.ACCNUM00)"
    customers = {text(r["CUSCOD"]) for r in rows(acct, "ARMAS")}
    for r in rows(acct, "ARTRN"):
        if text(r["RECTYP"]) == R.INVOICE_RECTYP and text(r.get("DOCSTAT")) != R.CANCELLED and text(r["CUSCOD"]) in customers \
                and Decimal(repr(float(r["REMAMT"] or 0))) > 0 and text(r.get("SRV_VATTYP")) != R.CASH_BASIS_VAT and r["DOCDAT"]:
            amount = min(Decimal(repr(float(r["REMAMT"]))), Decimal("100.00")).quantize(Decimal("0.01"))
            return {"direction": "receipt", "payload_version": 20, "account_set": acct.name, "ref_no": "REG-RE-0001",
                    "company": {"tax_id": "", "branch": ""}, "doc_date": r["DOCDAT"].isoformat(), "customer": text(r["CUSCOD"]),
                    "salesman": "", "department": "", "invoices": [{"docnum": text(r["DOCNUM"]), "amount": format(amount, "f")}],
                    "cash": format(amount, "f"), "methods": [], "user": "REG"}, None
    return None, "no open invoice"


# 清空过的测试账套（T 账套多数）没有发票可收：先在原始副本里用这份源码写一张赊销发票（开发回落只改 DBF），
# 再用 runner 把写到的表整表重建索引，让新旧两份的起点索引一致
SEEDED_TABLES = ("ARTRN", "ARTRNRM", "STCRD", "GLJNL", "GLJNLIT", "ISVAT", "ARBAL", "ARMAS", "ISRUN", "GLBAL", "STMAS", "STLOC")


def seed_invoice(args, acct: Path) -> str:
    """写一张赊销发票（100 + 税）；写不了回原因，写成回空串。"""
    import datetime as dt

    from companion import account_rules, cdx_reindex, fiscal_period
    from companion import dbf_receipt as R
    from companion import dbf_sales as WS

    calendar = fiscal_period.load(acct)
    if not calendar:
        return "no ISPRD"
    if not any(text(r["DOCTYP"]) == "IV" and text(r["PREFIX"]) for r in rows(acct, "ISRUN")):
        return "no ISRUN book IV"
    chart = [r for r in rows(acct, "GLACC") if text(r["ACCTYP"]) == "0"]
    revenue = next((text(r["ACCNUM"]) for r in chart if text(r["ACCNUM"]).startswith("4")), "")
    vat_acc = next((text(r["ACCNUM"]) for r in chart if "ภาษีขาย" in text(r["ACCNAM"])), "")
    customer = next((text(r["CUSCOD"]) for r in rows(acct, "ARMAS") if text(r["CUSCOD"])), "")
    if not revenue or not customer:
        return "no revenue account or customer"
    try:
        receivable = R.receivable_account(acct, customer)
    except R.Refused as exc:
        return str(exc)
    if not account_rules.postable_account(acct, receivable):
        return f"receivable account {receivable} not postable"
    first = calendar.periods[0]
    day = first.beg + dt.timedelta(days=min(14, (first.end - first.beg).days - 1))
    rate = 7 if vat_acc else 0
    base = Decimal("100.00")
    vat = (base * rate / 100).quantize(Decimal("0.01"))
    lines = [{"acc": receivable, "side": "D", "amount": f"{base + vat:.2f}", "desc": customer},
             {"acc": revenue, "side": "C", "amount": f"{base:.2f}", "desc": "รายได้จากการขาย"}]
    if rate:
        lines.append({"acc": vat_acc, "side": "C", "amount": f"{vat:.2f}", "desc": "ภาษีขาย"})
    be = f"{(day.year + 543) % 100:02d}{day.month:02d}{day.day:02d}"
    payload = {"payload_version": 4, "direction": "sales", "doctype": "IV", "account_set": acct.name, "docdate_be": be,
               "vat_period_be": be[:4] + "01", "ref_no": "REG-IV-000001",
               "customer": {"code": customer, "name": customer, "tax_id": "", "prename": "", "customer_new": False},
               "vat_rate": float(rate), "base_amount": f"{base:.2f}", "vat_amount": f"{vat:.2f}", "total_amount": f"{base + vat:.2f}",
               "lines": lines}
    cdx_reindex.runner_available = lambda: False
    os.environ[cdx_reindex.DBF_FALLBACK_ENV] = "1"
    res = WS.write_sale(payload, acct, allowed_sets=(acct.name,), selected_dir=str(acct), make_backup=False)
    if not res.ok:
        return f"seed IV {res.error_code}: {res.error}"[:200]
    for table in SEEDED_TABLES:
        if (acct / f"{table}.CDX").is_file():
            done = runner_text(args, "REINDEX", acct, table)
            if "reindex_done=.T." not in done:
                return f"seed reindex {table} failed {done.strip()[:120]}"
    return ""


# ── 核对 ────────────────────────────────────────────────────────────────────────────────────


def live(acct: Path, table: str):
    """未删行的原始字节（录入时刻 CHGTIM 那一段抹成空格），按行号排：比逐字段更严，也不怕真账里读不了的坏日期。"""
    from dbf.constants import LENGTH, START

    path = Path(acct) / f"{table}.DBF"
    if not path.is_file():
        return []
    t = dbf.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        spans = [(t[0]._meta[name][START], t[0]._meta[name][LENGTH]) for name in t.field_names
                 if name.upper() in IGNORED] if len(t) else []
        # 双精度栏（B）按数值比到 6 位小数：Harbour 撤回时按文字写回，与原值可能差最后一位二进制（约 1e-10，到分位完全相同）
        doubles = [t[0]._meta[name][START] for name in t.field_names if t.field_info(name)[0] == ord("B")] if len(t) else []
        out = []
        for r in t:
            if dbf.is_deleted(r):
                continue
            data = bytearray(bytes(r._data))
            for start, length in spans:
                data[start:start + length] = b" " * length
            for start in doubles:
                value = struct.unpack("<d", bytes(data[start:start + 8]))[0]
                data[start:start + 8] = struct.pack("<d", round(value, 6))
            out.append((dbf.recno(r) + 1, bytes(data)))
        return out
    finally:
        t.close()


def first_difference(a, b) -> str:
    if len(a) != len(b):
        return f"{len(a)} vs {len(b)} rows"
    for (na, x), (nb, y) in zip(a, b):
        if na != nb or x != y:
            at = next((i for i, (p, q) in enumerate(zip(x, y)) if p != q), -1)
            return f"row {na}/{nb} byte {at}: {x[max(0, at - 8):at + 16]!r} vs {y[max(0, at - 8):at + 16]!r}"
    return "?"


def digests(acct: Path) -> dict:
    """写集以外各文件的摘要。CC 自己放在账套目录的旁路文件（``PEARNLY.LCK`` 写锁、``PEARNLY.DOCNO`` 取号水位，12-04 方案 F）不算 Express 的文件，
    不比。"""
    return {p.name.upper(): hashlib.sha256(p.read_bytes()).hexdigest() for p in acct.iterdir()
            if p.is_file() and p.stem.upper() not in TABLES and p.stem.upper() != "PEARNLY"}


def runner_text(args, action: str, folder: Path, table: str, tag="x", key="x") -> str:
    log = folder.parent / f"_{action}_{table}.log"
    try:
        subprocess.run([args.runner, action, str(folder), table, tag, key, str(log)], capture_output=True, timeout=900)
        return log.read_text(encoding="cp874", errors="replace") if log.exists() else ""
    finally:
        try:
            log.unlink()
        except OSError:
            pass


def index_problems(args, folder: Path, rebuilt: Path, docnum: str) -> list:
    """增量维护的索引（folder）与整表重建（rebuilt = folder 的复制 + REINDEX）逐标签逐行相同；新单在 ARTRN1 查得到。"""
    out = []
    shutil.copytree(folder, rebuilt)
    for table in TABLES:
        if not (folder / f"{table}.CDX").is_file():
            continue
        incremental = runner_text(args, "DUMP", folder, table)
        done = runner_text(args, "REINDEX", rebuilt, table)
        if "reindex_done=.T." not in done:
            out.append(f"{table}: reindex of the copy failed {done.strip()[:120]}")
            continue
        full = runner_text(args, "DUMP", rebuilt, table)
        if "dump_done=.T." not in incremental or incremental != full:
            a, b = incremental.splitlines(), full.splitlines()
            diff = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
            out.append(f"{table}: index differs from a full rebuild at line {diff + 1} "
                       f"({a[diff] if diff < len(a) else '-'} vs {b[diff] if diff < len(b) else '-'})")
    if docnum and "seek_found=.T." not in runner_text(args, "SSEEK", folder, "ARTRN", "ARTRN1", docnum):
        out.append(f"{docnum} not found by ARTRN1")
    return out


if __name__ == "__main__":
    sys.exit(main())
