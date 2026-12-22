#!/usr/bin/env python3
"""CC 桌面版日志里「为什么没写进 Express」的原因：从两产品术语表的 ``express.error.<码>`` / ``intake.error.<码>`` 取词，生成
``companion/src/companion/write_reasons.py``。桌面版不另写一套说法，网页、LINE、桌面版同一件事同一句。

用法：python3 scripts/build-companion-reasons.py          写文件
      python3 scripts/build-companion-reasons.py --check  只比对（tests/test_companion_contract.py 也比）
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPANION = ROOT / "companion" / "src" / "companion"
OUT = COMPANION / "write_reasons.py"
# 先 ERP 后 Cowork：Cowork 的「收款科目不能记账」只对收款贴切，ERP 那句各种单都通
GLOSSARIES = (("express", ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/i18n/messages.tsv"),
              ("intake", ROOT / "apps/pearnly_cowork/pearnly_cowork/i18n/messages.tsv"))


def words() -> dict:
    """{码: (zh, th, en, ja)}：只收桌面版源码里出现的码；带占位符的不收（日志里没有值可填）。"""
    used = set()
    for path in COMPANION.glob("*.py"):
        if path != OUT:
            used |= set(re.findall(r'"([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)"', path.read_text(encoding="utf-8")))
    found = {}
    for prefix, path in GLOSSARIES:
        for line in path.read_text(encoding="utf-8").splitlines():
            cells = line.split("\t")
            if len(cells) < 5 or "{" in line:
                continue
            match = re.fullmatch(prefix + r"\.error\.([A-Z0-9_]+)", cells[4].strip())
            if match and match[1] in used:
                en, zh, th, ja = (cell.strip().rstrip("。.") for cell in cells[:4])
                found.setdefault(match[1], (zh, th, en, ja))
    return found


def text() -> str:
    lines = ["# -*- coding: utf-8 -*-",
             '"""由 scripts/build-companion-reasons.py 从两产品术语表生成，不手改。{错误码: (zh, th, en, ja)}。"""', "", "REASONS = {"]
    for code, row in sorted(words().items()):
        lines.append(f'    "{code}": (')
        lines += [f"        {cell!r}," for cell in row]
        lines.append("    ),")
    return "\n".join(lines + ["}", ""])


if __name__ == "__main__":
    if "--check" in sys.argv:
        same = OUT.exists() and OUT.read_text(encoding="utf-8") == text()
        print("companion write reasons:", "ok" if same else "out of date, run scripts/build-companion-reasons.py")
        sys.exit(0 if same else 1)
    OUT.write_text(text(), encoding="utf-8")
    print(f"{OUT.relative_to(ROOT)}: {len(words())} reasons")
