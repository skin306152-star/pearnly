#!/usr/bin/env python3
"""校验并上传 LINE「使用手册」教程目录（`infrastructure/line-tutorials/<产品>.json` → R2 `pearnly-media/line-tutorials/<产品>.json`）。

    python3 scripts/publish-line-tutorials.py erp            # 只校验，列出用户会看到的分类与主题（四语）
    python3 scripts/publish-line-tutorials.py erp --upload   # 校验通过后用 wrangler 上传（站外写入，由主会话执行）

校验规则与服务端读目录时同一套（`pearnly_core.line_ui.tutorials.problems`），另核分类格是这个产品富菜单的功能格。
上传用本机 wrangler（`WRANGLER` 环境变量可指定命令，默认 `npx -y wrangler@4`）。目录不进镜像，上传后最多 10 分钟生效，不用部署。
"""
import argparse
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))
sys.path.insert(0, str(ROOT / "scripts"))

import line_menu_text  # noqa: E402
from pearnly_core.line_ui import tutorials  # noqa: E402

PRODUCTS = {"erp": ("pearnly_erp_portal", "integrations/line_menu.py"), "cowork": ("pearnly_cowork", "line/menu.py"),
            "dms": ("pearnly_dms", "menu/manual.py")}
BUCKET = "pearnly-media"


def cells(product) -> set:
    app, menu = PRODUCTS[product]
    module = ROOT / "apps" / app / app / menu
    if product == "dms":  # DMS 的分类是 `menu/manual.CELLS`（DMS 菜单卡上的项）
        return set(line_menu_text.literal(module, "CELLS"))
    names, _text = line_menu_text.declared(module)
    manual = [name for name in names if name == "manual"]
    return set(names) - set(manual)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("product", choices=sorted(PRODUCTS))
    parser.add_argument("--upload", action="store_true")
    args = parser.parse_args(argv)
    source = ROOT / "infrastructure/line-tutorials" / f"{args.product}.json"
    catalog = json.loads(source.read_text(encoding="utf-8"))
    found = tutorials.problems(catalog, cells(args.product))
    for line in found:
        print("FAIL", line)
    if found:
        return 1
    shown = tutorials.shelves(catalog, cells(args.product))
    print(f"OK {source.relative_to(ROOT)}: {sum(len(t) for _c, t, _n in shown)} playable topic(s) in {len(shown)} categor(y/ies)")
    for cell, topics, name in shown:
        print(f"  {cell}" + ("  " + " | ".join(name[lang] for lang in tutorials.LANGS) if name else ""))
        for number, topic in enumerate(topics, 1):
            print(f"    {number} {topic['youtube']}  " + " | ".join(topic["title"][lang] for lang in tutorials.LANGS))
    if not args.upload:
        return 0
    command = shlex.split(os.environ.get("WRANGLER", "npx -y wrangler@4")) + [
        "r2", "object", "put", f"{BUCKET}/line-tutorials/{args.product}.json", "--file", str(source),
        "--content-type", "application/json; charset=utf-8", "--cache-control", "no-cache", "--remote"]
    print("UPLOAD", " ".join(shlex.quote(part) for part in command))
    return subprocess.call(command)


if __name__ == "__main__":
    sys.exit(main())
