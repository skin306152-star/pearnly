#!/usr/bin/env python3
"""独立页要先登记（12-28，D-203）：产品界面统一用原生 Frappe Desk 组件，不在 Desk 里、自己出整页的每一张都要在
`scripts/standalone-pages.toml` 写明用什么做法、谁哪天同意的（或哪份 ADR）；没登记的拦下。

起因：ERP 的旧 LINE 手机盘点页单独手写了一套样子，三个月没有给负责人看过，也没有检查会发现它。

认四种来源（只看被 git 跟踪或已暂存的文件，测试不算）：
  · 网址页：`apps/*/*/www/` 下的 .html / .md；
  · 前端单页：`frontend/` 下的 .html，和 `frontend/src/router.ts` 里的每条路由（写作 `文件#路由`）；
  · 代码里拼的整页：apps 的 .py 里有 `<!doctype html` 或回 `text/html`；
  · 整页模板：apps 的其余 .html 里有 `<!doctype html`（打印、邮件也登记，免得漏判）。

    python3 scripts/check-standalone-pages.py      没登记、登记不全、登记了却不在的，非零退出
"""
from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = "scripts/standalone-pages.toml"
ROUTER = "frontend/src/router.ts"
WHOLE = re.compile(r"<!doctype html", re.I)
ANSWERS = re.compile(r"""mimetype\s*=\s*["']text/html|["']Content-Type["']\s*:\s*["']text/html""", re.I)
ROUTE = re.compile(r"""\bpath:\s*["'`]([^"'`]+)["'`]""")
TEST = re.compile(r"(^|/)(test_[^/]*|tests?/)")
AGREED = re.compile(r"ADR-\d{3,4}|\d{4}-\d{2}-\d{2}")  # 能查到出处：ADR 号，或哪天


def tracked(root: Path) -> list[str]:
    out = subprocess.run(["git", "-c", "core.quotepath=off", "ls-files", "apps", "frontend"], cwd=root, capture_output=True, text=True, check=True).stdout
    return [name for name in out.splitlines() if (root / name).is_file()]


def discover(root: Path, names: list[str] | None = None) -> dict[str, str]:
    """{页: 是哪种来源}。"""
    found = {}
    for name in tracked(root) if names is None else names:
        if TEST.search(name):
            continue
        read = lambda: (root / name).read_text(encoding="utf-8", errors="replace")  # noqa: E731,B023
        if name.startswith("apps/"):
            if re.match(r"apps/[^/]+/[^/]+/www/.+\.(html|md)$", name):
                found[name] = "网址页"
            elif name.endswith(".html") and WHOLE.search(read()):
                found[name] = "整页模板"
            elif name.endswith(".py"):
                text = read()
                if WHOLE.search(text) or ANSWERS.search(text):
                    found[name] = "代码里拼的整页"
        elif name.endswith(".html"):
            found[name] = "前端单页"
        elif name == ROUTER:
            for route in ROUTE.findall(read()):
                found[f"{name}#{route}"] = "前端单页的路由"
    return found


def problems(found: dict[str, str], rows: list[dict]) -> list[str]:
    out, seen = [], set()
    for row in rows:
        page = str(row.get("page") or "")
        if page in seen:
            out.append(f"{page}：登记了两次")
        seen.add(page)
        if page not in found:
            out.append(f"{page or '（没写 page）'}：登记了，但没有这一页（删了或改了名），把这条删掉")
        if not str(row.get("how") or "").strip():
            out.append(f"{page}：没写用什么做法（how）")
        if not AGREED.search(str(row.get("agreed") or "")):
            out.append(f"{page}：没写谁哪天同意的（agreed，要有日期 YYYY-MM-DD 或 ADR 号）")
    for page, kind in sorted(found.items()):
        if page not in seen:
            out.append(f"{page}（{kind}）：没登记。产品界面用原生 Desk 页；确实要单独一页，先给负责人看样子，"
                       f"同意后在 {REGISTRY} 写明做法与谁哪天同意")
    return out


def main(root: Path = ROOT) -> int:
    rows = tomllib.loads((root / REGISTRY).read_text(encoding="utf-8")).get("page", [])
    found = discover(root)
    bad = problems(found, rows)
    if bad:
        print(f"独立页登记：不通过（{len(bad)} 处）")
        for line in bad:
            print("  - " + line)
        return 1
    print(f"独立页登记：通过（{len(found)} 张都登记了）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
