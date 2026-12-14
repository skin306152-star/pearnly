#!/usr/bin/env python3
"""进项费用科目「这一行没记过就问、对方记的只作预选」（12-14 用户「第三方 ERP 怎么做我们就怎么做」）的真账副本离线回放。

对每本账套（只读），取全部只有非库存行的进项单（APTRN RECTYP 3、STCRD POSOPR 0），按日期顺序当成一张张来票：对方 = SUPCOD，
每一行品名 = 这一行物料的 STKDES，原生科目 = 这件物料经 ISACC 挂的 ACCNUM01（真账统计：总账借方 98.8% 就是它）。用给定的几份
``pearnly_core`` 各跑一遍共用写账规则 ``choices.resolve``：
- 出题时模拟人照原生答（按对方问的那一题答这张票第一行的原生科目；按行问的答那一行的）；
- 落账科目 = 这一行按行定的（``line_accounts``）> 单据科目；
- 写成后按该版本的回执口径记忆（有 ``written_line_accounts`` 的版本按行记实际落的科目；没有的只有对方那一条）。
逐版统计：问了几题、几行落的科目与原生不同（``wrong``）。不读物料目录（票面品名与 Express 品名对不上的最坏情形）。

    python3 scripts/express-account-by-line-replay.py --core main=<main 的 apps/pearnly_core> --core new=<本分支的> \\
        --out result.json <账套目录…>
不连网络、不写账套。
"""
from __future__ import annotations

import argparse
import collections
import importlib
import json
import sys
from pathlib import Path


def rows(book: Path, table: str, cols):
    import dbf

    path = book / f"{table}.DBF"
    if not path.exists():
        return []
    found = dbf.Table(str(path), codepage="cp874")
    found.open(dbf.READ_ONLY)
    try:
        return [{col: (str(rec[col]).strip() if rec[col] is not None else "") for col in cols}
                for rec in found if not dbf.is_deleted(rec)]
    finally:
        found.close()


def tickets(book: Path):
    stm = {r["STKCOD"]: r for r in rows(book, "STMAS", ["STKCOD", "STKTYP", "ACCCOD", "STKDES"])}
    isacc = {r["ACCCOD"]: r["ACCNUM01"] for r in rows(book, "ISACC", ["ACCCOD", "ACCNUM01"])}
    heads = {r["DOCNUM"]: r for r in rows(book, "APTRN", ["DOCNUM", "SUPCOD", "RECTYP", "DOCDAT"]) if r["RECTYP"] == "3"}
    lines = collections.defaultdict(list)
    for r in rows(book, "STCRD", ["DOCNUM", "STKCOD", "POSOPR"]):
        if r["POSOPR"] == "0" and r["DOCNUM"] in heads:
            lines[r["DOCNUM"]].append(r["STKCOD"])
    out = []
    for doc, codes in lines.items():
        items = [stm.get(code) for code in codes]
        if not items or any(item is None or item["STKTYP"] not in ("3", "4", "5") for item in items):
            continue
        named = [(item["STKDES"][:50], isacc.get(item["ACCCOD"], "")) for item in items if item["STKDES"]]
        if named and all(acc for _, acc in named):
            out.append((heads[doc]["DOCDAT"], doc, heads[doc]["SUPCOD"], named))
    return sorted(out)


def run(core: Path, found):
    for name in [key for key in sys.modules if key == "pearnly_core" or key.startswith("pearnly_core.")]:
        del sys.modules[name]
    sys.path.insert(0, str(core))
    try:
        choices = importlib.import_module("pearnly_core.express_rules.push.choices")
    finally:
        sys.path.remove(str(core))
    by_line = hasattr(choices, "written_line_accounts")
    memory, counts = {}, collections.Counter()
    for _date, _doc, supplier, named in found:
        fields = {"seller_name": supplier, "seller_tax": "", "subtotal": "100.00", "vat": "7.00",
                  "posting_item_type_manual": "goods",
                  "items": [{"name": label, "qty": "1", "subtotal": "1"} for label, _ in named]}
        native = {choices.norm_name(label): acc for label, acc in named}
        for _round in range(len(named) + 2):
            out = choices.resolve(fields, direction="purchase", posting_kind="service", config={},
                                  remembered={"account": memory})
            asked = [row for row in out["needed"] if row["kind"] == "account"]
            if not asked:
                break
            for row in asked:
                counts["questions"] += 1
                label = row.get("label") or ""
                answer = native.get(choices.norm_name(label)) if row["subject"] != choices.supplier_subject(
                    "purchase", "", supplier) else named[0][1]
                memory[row["subject"]] = answer or named[0][1]
        applied = out["applied"]
        lines = applied.get("line_accounts") or {}
        document = applied.get("account") or ""
        for label, acc in named:
            landed = lines.get(choices.norm_name(label)) or document
            counts["lines"] += 1
            counts["wrong" if landed != acc else "right"] += 1
            if by_line:
                memory[choices.item_subject("purchase", "", supplier, label)] = landed
        counts["tickets"] += 1
    return counts


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--core", action="append", required=True, help="名字=apps/pearnly_core 目录")
    parser.add_argument("--out", required=True)
    parser.add_argument("books", nargs="+")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # Windows 默认代码页印不了账套路径里的中文 / 泰文
    cores = [item.split("=", 1) for item in args.core]
    result = {"books": {}, "total": {name: collections.Counter() for name, _ in cores}}
    for book in map(Path, args.books):
        try:
            found = tickets(book)
        except Exception as error:  # 坏表 / 缺表的账套跳过、记下
            result["books"][str(book)] = {"error": str(error)[:200]}
            continue
        if not found:
            continue
        per = {name: run(Path(path), found) for name, path in cores}
        result["books"][str(book)] = per
        for name in per:
            result["total"][name].update(per[name])
        print(json.dumps({"book": str(book), **per}, ensure_ascii=False), flush=True)
    Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(result["total"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
