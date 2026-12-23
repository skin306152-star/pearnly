#!/usr/bin/env python3
"""读原件字节的闸门（12-24；起因：网页一个文件拆出第 2 张单时，复制出的小图打不开）。

官方 ``File.get_content()`` 默认会拿 UTF-8 / 1250 / 1252 去试，恰好解得开的内容（很小的图、没压缩的 PDF）回来的是文字；再存回去、
发给浏览器、算指纹、交给解析，就不是原来那份了。规则，查 ``apps/`` 里的产品 Python（测试不查）：

- ``x.get_content(...)`` 必须写明不转码：``encodings=()``（或 ``[]``）。原件可能在原件层的，用 ``registered.content(file)``。
- 不用 ``frappe.utils.file_manager.get_file``：它同样会转成文字。
- 不拿文字方式读 File 的盘上路径：``open(doc.get_full_path())`` / ``get_files_path`` 要带 ``"b"``，不用 ``read_text``。

确实要当文字读的，在那次调用的行上写 ``# text-read-ok: 理由``；没写理由的不算。

    python3 scripts/check-raw-file-reads.py
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOWED = re.compile(r"#\s*text-read-ok:\s*\S")
PATHS = {"get_full_path", "get_files_path"}


def _name(node):
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def _empty(node):
    return isinstance(node, (ast.Tuple, ast.List)) and not node.elts


def _on_file_path(node):
    return any(isinstance(part, ast.Call) and _name(part.func) in PATHS for part in ast.walk(node))


def problems(source: str) -> list:
    """``[(行号, 说明)]``。"""
    tree, lines, out = ast.parse(source), source.splitlines(), []

    def add(node, text):
        if not any(ALLOWED.search(line) for line in lines[node.lineno - 1:node.end_lineno]):
            out.append((node.lineno, text))

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("file_manager") \
                and any(item.name == "get_file" for item in node.names):
            add(node, "file_manager.get_file 会把内容转成文字")
        if not isinstance(node, ast.Call):
            continue
        name = _name(node.func)
        if name == "get_content" and isinstance(node.func, ast.Attribute):
            given = node.args[:1] or [item.value for item in node.keywords if item.arg == "encodings"]
            if not (given and _empty(given[0])):
                add(node, "get_content 没写 encodings=()，会把恰好能解开的内容转成文字")
        elif name == "get_file" and isinstance(node.func, ast.Attribute) and _name(node.func.value) == "file_manager":
            add(node, "file_manager.get_file 会把内容转成文字")
        elif name == "read_text" and isinstance(node.func, ast.Attribute) and _on_file_path(node.func.value):
            add(node, "按文字读 File 的盘上文件")
        elif name == "open" and _on_file_path(node):
            direct = isinstance(node.func, ast.Attribute)  # Path(...).open(mode)
            mode = next((item.value for item in node.keywords if item.arg == "mode"), None) \
                or (node.args[0 if direct else 1] if len(node.args) > (0 if direct else 1) else None)
            if not (isinstance(mode, ast.Constant) and "b" in str(mode.value)):
                add(node, "按文字打开 File 的盘上文件，要带 \"b\"")
    return sorted(out)


def files():
    for path in sorted((ROOT / "apps").rglob("*.py")):
        if not path.name.startswith("test_") and "node_modules" not in path.parts:
            yield path


def main() -> int:
    found, count = [], 0
    for path in files():
        count += 1
        found += [f"{path.relative_to(ROOT)}:{line}: {text}" for line, text in problems(path.read_text(encoding="utf-8"))]
    print("\n".join(found))
    print(f"Raw file reads: {'FAIL' if found else 'PASS'}（查了 {count} 个文件，{len(found)} 处）")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
