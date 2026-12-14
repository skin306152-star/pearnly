#!/usr/bin/env python3
"""同一行直写与代录落同一个物料码（12-10 用户定「已定科目为准」）的真账副本离线回放：新旧两份 CC 代码逐行比。

对每本账套（只读；只在复制出来的工作副本上跑，用完删掉），取账套里每一件活的非库存品（STKTYP 3 / 4 / 5，品名非空，每本最多
``--limit-items`` 件）造三种行：
- ``A-other``：直接科目行（``direct_account``），科目已定、是这本科目表里另一个费用科目（与这件物料挂的科目不同）；
- ``A-own``：直接科目行，科目就是这件物料自己挂的科目（经 ISACC 联到的）；
- ``B``：没定科目的非库存行（``non_stock_item``，单据默认科目）。
每一行分别用旧代码、新代码求直写的落码（``dbf_detail.resolve_line``，建档函数换成只查不建的影子）与代录开工前建档的计划码
（``express_operator.masters._plan``，只读），记下四个值，逐行归类：
- ``same``：新旧代录、新旧直写四个值相同；
- ``expected``：旧代录与直写不同、新代录与直写相同（本批要修的情形）；
- ``direct_aligned``：开了「按商品记增值税」的账套，直写改成与代录相同（物料税码要对得上，代录 10-29 起就这样取）；
- ``unexpected``：其余（新代码两条路仍不同，或直写变了却不是上面这一种）。
有 ``unexpected`` 时退出码 1。

    python3 scripts/express-line-decision-replay.py --old <旧 companion/src> --new <新 companion/src> \\
        --work <工作目录> --out result.jsonl <账套目录…>
不连网络、不碰服务器、不写源账套。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CASES = ("A-other", "A-own", "B")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--old", required=True)
    parser.add_argument("--new", required=True)
    parser.add_argument("--work", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--limit-items", type=int, default=200)
    parser.add_argument("--emit", default="", help=argparse.SUPPRESS)  # 子进程：用 --emit 指定的代码求一本账套的落码
    parser.add_argument("books", nargs="*")
    args = parser.parse_args(argv)
    if args.emit:
        return emit(Path(args.emit), Path(args.books[0]), args.limit_items)
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    totals = {"same": 0, "expected": 0, "direct_aligned": 0, "unexpected": 0}
    with open(args.out, "w", encoding="utf-8") as out:
        for book in map(Path, args.books):
            found = {}
            for label, src in (("old", args.old), ("new", args.new)):
                copy = Path(tempfile.mkdtemp(dir=work)) / book.name
                try:
                    shutil.copytree(book, copy)
                    run = subprocess.run([sys.executable, __file__, "--old", "-", "--new", "-", "--work", "-", "--out", "-",
                                          "--limit-items", str(args.limit_items), "--emit", src, str(copy)],
                                         capture_output=True, text=True, encoding="utf-8", timeout=1800)
                    if run.returncode:
                        raise RuntimeError(run.stderr[-800:])
                    found[label] = json.loads(run.stdout)
                finally:
                    shutil.rmtree(copy.parent, ignore_errors=True)
            counts = {key: 0 for key in totals}
            for old, new in zip(found["old"]["rows"], found["new"]["rows"]):
                row = {"book": book.name, "case": old["case"], "item": old["item"], "account": old["account"],
                       "exempt": new["exempt"], "direct_old": old["direct"], "direct_new": new["direct"],
                       "operator_old": old["operator"], "operator_new": new["operator"]}
                row["verdict"] = verdict(row, new)
                counts[row["verdict"]] += 1
                if row["verdict"] != "same":
                    out.write(json.dumps(row, ensure_ascii=False) + "\n")
            for key in totals:
                totals[key] += counts[key]
            summary = {"book": book.name, "per_item_vat": found["new"]["per_item_vat"], "items": found["new"]["items"], **counts}
            out.write(json.dumps({"summary": summary}, ensure_ascii=False) + "\n")
            print(json.dumps(summary, ensure_ascii=False), flush=True)
    print(json.dumps({"total": totals}, ensure_ascii=False))
    return 1 if totals["unexpected"] else 0


def verdict(row, new) -> str:
    """``same`` 四个值相同；``expected`` 代录改成与直写相同（已定科目为准）；``direct_aligned`` 直写改成与代录相同（开了「按商品记
    增值税」的账套里物料税码要对得上，代录早就这样取）；其余 ``unexpected``（新代码两条路仍不同）。"""
    values = {row["direct_old"], row["direct_new"], row["operator_old"], row["operator_new"]}
    if len(values) == 1:
        return "same"
    if row["direct_new"] != row["operator_new"]:
        return "unexpected"
    if row["direct_old"] == row["direct_new"]:
        return "expected"
    if row["operator_old"] == row["operator_new"] and row["exempt"] is not None:
        return "direct_aligned"
    return "unexpected"


# ── 子进程：在一份工作副本上用指定的代码求落码 ─────────────────────────────────

def emit(src: Path, acct: Path, limit: int) -> int:
    sys.path.insert(0, str(src))
    import dbf
    from companion import dbf_detail, product_master
    from companion import dbf_schema as S
    from companion.express_operator import masters

    def rows(table, fields):
        """只取要的几列（真账里别的列有坏日期，整行读会抛）。"""
        path = acct / f"{table}.DBF"
        if not path.is_file():
            return []
        t = dbf.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        t.open(dbf.READ_ONLY)
        try:
            out = []
            for row in S.live_rows(t):
                found = {}
                for name in fields:
                    try:
                        value = row[name]
                    except Exception:  # noqa: BLE001 — 缺列 / 坏值当空
                        value = ""
                    found[name] = value.strip() if isinstance(value, str) else value
                out.append(found)
            return out
        finally:
            t.close()

    isacc = {str(r.get("ACCCOD") or ""): str(r.get("ACCNUM01") or "") for r in rows("ISACC", ("ACCCOD", "ACCNUM01"))}
    chart = [str(r.get("ACCNUM") or "") for r in rows("GLACC", ("ACCNUM",))]
    expense = [code for code in chart if code[:1] == "5"]
    items = [r for r in rows("STMAS", ("STKCOD", "STKDES", "STKTYP", "ACCCOD", "VATCOD")) if str(r.get("STKTYP") or "") in ("3", "4", "5") and str(r.get("STKDES") or "")]
    items = items[:limit]
    per_item_vat = masters._per_item_vat(acct)

    # 直写的落码：建档函数换成只查不建的影子（不写账套），判定本身照原函数
    def account_item(account_dir, account, **_kw):
        kind = product_master.account_item_type(account_dir, account)
        if kind is not None and kind not in product_master._NONSTOCK_TYPES:
            raise product_master.AccountItemIsStock(account)
        return account, kind is None

    def named_item(account_dir, name, target_account, **kw):
        return product_master.find_item_code(account_dir, name, exempt=kw.get("exempt")) or f"<new:{name}>"

    product_master.ensure_account_item = account_item
    product_master.ensure_item = named_item

    out = []
    for item in items:
        name, own = str(item["STKDES"]), isacc.get(str(item.get("ACCCOD") or ""), "")
        other = next((code for code in expense if code != own), "")
        exempt_line = str(item.get("VATCOD") or "") == product_master.EXEMPT_VATCOD
        for case, mode, account in (("A-other", "direct_account", other), ("A-own", "direct_account", own),
                                    ("B", "non_stock_item", "")):
            if case != "B" and not account:
                continue
            default = account or (expense[0] if expense else "")
            line = {"name": name, "qty": "1", "unit_price": "100", "amount": "100.00", "unit": "", "item_mode": mode}
            if account:
                line["account"] = account
            if exempt_line and per_item_vat:
                line["vat_exempt"] = True  # 没开的账套：整单免税在 prepare 里改成不标免税、混着的交人，这里不造
            shared = getattr(product_master, "line_exempt", None)
            kwargs = {"exempt": shared(line, per_item_vat)} if shared else {}
            try:
                direct = dbf_detail.resolve_line(acct, mode, name, account or default, "", None, S.PEARNLY_USERID,
                                                 **kwargs)[0]
            except product_master.AccountItemIsStock:
                direct = "<stock-code:to-person>"
            payload = {"doctype": "RR", "supplier": {"code": "REPLAY", "name": "replay"}, "items": [line],
                       "items_account": default, "account_set": "DATAT", "docdate_be": "690115", "vat_period_be": "690101",
                       "ref_no": "REPLAY", "vat_rate": 7.0, "base_amount": "100.00", "vat_amount": "7.00",
                       "total_amount": "107.00", "items_status": "ok", "lines": []}
            try:
                plan = masters._plan(payload, acct, "purchase")
                planned = next((p for p in plan.lines if p["index"] == 0), None) if plan else None
                operator = (planned["code"] or (f"<new:{account}>" if planned["mode"] == masters.ACCOUNT_MODE
                                                else f"<new:{name}>")) if planned else "<no-line>"
                if planned and planned["mode"] == masters.ACCOUNT_MODE and planned["code"] == "":
                    operator = account  # 编码 = 科目码的物料随后按这个码建（同直写）
            except product_master.AccountItemIsStock:
                operator, planned = "<stock-code:to-person>", None
            exempt = (True if line.get("vat_exempt") else False) if per_item_vat else None
            out.append({"case": case, "item": name, "account": account, "exempt": exempt, "direct": direct,
                        "operator": operator})
    sys.stdout.reconfigure(encoding="utf-8")  # 父进程按 UTF-8 读（Windows 默认代码页解不了泰文）
    print(json.dumps({"rows": out, "items": len(items), "per_item_vat": per_item_vat}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
