#!/usr/bin/env python3
"""小票 / 油票「印了买方就要读到、票种要判对」的打分（12-03 补口子，评测规程 docs/development/verification.md「识别改动上线闸门」）。

答案文件（只在甲骨文语料里，不进仓库）：JSON ``{编号: {"own_tax": 本公司税号, "invoices": [{"total": "671.00",
"buyer_tax": "13 位" 或 null, "type": "tax_invoice" | "simplified_tax_invoice"}]}}``。
结果文件：``gate.py invoices`` 写的 ``<set>-<name>-cowork.jsonl``（Cowork 存下的记录，票种是产品判的）；同一批读几遍就给几份。

每份按合计配对（同合计几张按出现顺序）。两项门槛都是 0：
- 「印了买方却没读到」：答案有买方税号、读到的买方税号不同（空也算）；
- 「票种错」：产品判的票种与答案不同（完整税票 / 简易税票）。
另报：漏票（答案有、读不到这张合计）。任何一遍有一项不为 0 就算没过（漏读是概率性的，每份要读 3 遍）。

用法：python3 score_slip_buyer.py <答案.json> <结果1.jsonl> [<结果2.jsonl> ...]，退出码 0 = 过，1 = 没过。
"""
import json
import re
import sys
from decimal import Decimal, InvalidOperation


def money(value):
    try:
        return Decimal(str(value).replace(",", "")).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def digits(value):
    return re.sub(r"\D", "", str(value or ""))


def score(answers, rows):
    out = {"buyer_missed": [], "type_wrong": [], "missed": []}
    for key, want in answers.items():
        row = rows.get(key)
        got = list(((row or {}).get("read") or {}).get("invoices") or [])
        for index, invoice in enumerate(want["invoices"]):
            total = money(invoice["total"])
            hit = next((item for item in got if money(item.get("total")) == total), None)
            if hit is None:
                out["missed"].append((key, index, invoice["total"]))
                continue
            got.remove(hit)
            if invoice.get("buyer_tax") and digits(hit.get("buyer_tax")) != digits(invoice["buyer_tax"]):
                out["buyer_missed"].append((key, index, hit.get("buyer_tax")))
            if hit.get("document_type") != invoice["type"]:
                out["type_wrong"].append((key, index, hit.get("document_type")))
    return out


def main():
    answers = json.load(open(sys.argv[1], encoding="utf-8"))
    failed = False
    for path in sys.argv[2:]:
        rows = {}
        for line in open(path, encoding="utf-8"):
            if line.strip():
                item = json.loads(line)
                rows[item["id"]] = item
        found = score(answers, rows)
        count = sum(len(invoice["invoices"]) for invoice in answers.values())
        failed |= bool(found["buyer_missed"] or found["type_wrong"] or found["missed"])
        print(f"== {path}: {count} 张 | 印了买方却没读到 {len(found['buyer_missed'])} | 票种错 {len(found['type_wrong'])} | "
              f"漏票 {len(found['missed'])}")
        for name in ("buyer_missed", "type_wrong", "missed"):
            for entry in found[name]:
                print("   ", name, entry)
    print("RESULT:", "FAIL" if failed else "PASS")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
