# -*- coding: utf-8 -*-
"""CC 桌面版写账回报的错误码都要有四语正式文案（12-03 NLT：网页把 CC 回的中文技术信息原样给泰国用户看）。

CC 桌面版写 Express 失败时回 ``[码] 原文``；原文是给排查看的，界面只按码给文案：
- ERP（收款与单据，`express.pending.known_label`）：``express.error.<码>``，或 `express.pending.CODES` 里另有说法的码；
- Cowork（录入，`push.export_facts.reason_text` / 网页 ``p.intake_push_reason``）：``intake.error.<码>``（大小写都认）。
没有文案的码界面只能说「失败」。这道闸把 CC 桌面版源码里登记的错误码常量（``ERR_* = "码"``）与回报里直接写的码（``error_code="码"``）与两个产品的术语表对一遍，
缺了就拦：CC 新增码时同一提交补上两边的四语词条。

用法：python3 scripts/check-express-error-copy.py [--list]
退出码：有缺 = 1。
"""
from __future__ import annotations

import argparse
import ast
import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCES = "companion/src/companion/**/*.py"
# 错误码常量（``ERR_X = "码"``）与直接写在回报里的（``error_code="码"``）
PATTERNS = (re.compile(r"^\s*ERR_[A-Z0-9_]+\s*=\s*\"([A-Za-z][A-Za-z0-9_]*)\"", re.M),
            re.compile(r"\berror_code=\"([A-Za-z][A-Za-z0-9_]*)\""))
ERP_TSV = "apps/pearnly_erp_portal/pearnly_erp_portal/i18n/messages.tsv"
COWORK_TSV = "apps/pearnly_cowork/pearnly_cowork/i18n/messages.tsv"
ERP_PENDING = "apps/pearnly_erp_portal/pearnly_erp_portal/express/pending.py"
LANGS = 4  # en zh th ja


def codes(root=ROOT) -> dict:
    """CC 桌面版源码里的错误码 → 第一次出现的文件。"""
    found = {}
    for path in sorted(glob.glob(os.path.join(root, SOURCES), recursive=True)):
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
            for pattern in PATTERNS:
                for code in pattern.findall(text):
                    found.setdefault(code, os.path.relpath(path, root))
    return found


def keys(path) -> dict:
    """术语表里带键的行：键 → 四语是否都有。"""
    out = {}
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            parts = line.rstrip("\n").split("\t")
            if len(parts) > LANGS and parts[LANGS].strip():
                out[parts[LANGS].strip()] = all(part.strip() for part in parts[:LANGS])
    return out


def erp_aliases(path) -> set:
    """`express.pending.CODES`：另有说法（`express.reason.*`）的码。"""
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(target, "id", "") == "CODES" for target in node.targets):
            return {key.value for key in node.value.keys if isinstance(key, ast.Constant)}
    return set()


def missing(root=ROOT) -> list:
    erp = keys(os.path.join(root, ERP_TSV))
    cowork = keys(os.path.join(root, COWORK_TSV))
    aliases = erp_aliases(os.path.join(root, ERP_PENDING))
    out = []
    for code, source in sorted(codes(root).items()):
        if code not in aliases and not erp.get(f"express.error.{code}"):
            out.append((code, source, f"{ERP_TSV}: express.error.{code}"))
        if not (cowork.get(f"intake.error.{code}") or cowork.get(f"intake.error.{code.lower()}")):
            out.append((code, source, f"{COWORK_TSV}: intake.error.{code}"))
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)
    if args.list:
        for code, source in sorted(codes().items()):
            print(f"{code}\t{source}")
    gaps = missing()
    for code, source, where in gaps:
        print(f"FAIL {code}（{source}）缺四语词条：{where}")
    if gaps:
        print("CC 桌面版的错误码要在同一提交补上 ERP 与 Cowork 的四语词条（界面只按码给文案，不显示原文）。")
        return 1
    print(f"OK {len(codes())} 个 CC 桌面版错误码都有 ERP / Cowork 四语词条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
