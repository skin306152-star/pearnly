#!/usr/bin/env python3
"""未定义名闸门（同 pyflakes F821 的保守版，只用标准库）：一个 Python 文件里读了某个名字，而整个文件里哪儿都没定义它
（赋值、import、def / class、参数、for / with / except / 推导式目标、global / nonlocal 都算定义），也不是内置名，就报。

保守：只要文件里任何作用域定义过同名就放过，所以不会误报作用域细节；漏网的是「别的作用域里恰好有同名」那种，换来零误报、
零依赖。12-04 起因：`purchasing.service.LIST_FIELDS` 10-09 被误删，两个白名单接口一调就 NameError，两个月没人发现。

用法：python3 scripts/check-undefined-names.py [路径 ...]（默认 apps/ 与 scripts/）；有问题退出码 1。
"""
import ast
import builtins
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT = ("apps", "scripts")
# 运行时由框架 / 解释器注入、静态看不到定义的名字
INJECTED = {"__file__", "__name__", "__doc__", "__spec__", "__loader__", "__package__", "__path__", "__builtins__",
            "__annotations__", "__dict__", "__module__", "__qualname__", "__class__", "_"}
SKIP_PARTS = {"node_modules", "__pycache__", ".venv", "dist", "build"}


def defined(tree) -> set:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                names.add("*" if alias.name == "*" else (alias.asname or alias.name).split(".")[0])
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            names.update(node.names)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            names.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            names.add(node.rest)
        elif type(node).__name__ in ("TypeVar", "ParamSpec", "TypeVarTuple"):
            names.add(node.name)
    return names


def undefined(path: pathlib.Path) -> list:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (SyntaxError, UnicodeDecodeError, ValueError):
        return []  # 语法错误由别的检查管（模板、片段等）
    known = defined(tree)
    if "*" in known:
        return []  # import * 引进的名字静态看不全
    known |= set(dir(builtins)) | INJECTED
    loaded = {(node.lineno, node.id) for node in ast.walk(tree)
              if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id not in known}
    return sorted(loaded | {(line, name) for line, name in exported(tree) if name not in known})


def exported(tree) -> list:
    """模块顶层 ``__all__`` 里写的名字（同 pyflakes「undefined name in __all__」）：删了函数却留在 ``__all__`` 里，
    ``import *`` 会报 AttributeError（12-04：companies.ledger 的 proposals 10-19 已删仍列着）。"""
    names = []
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AugAssign) else []
        if any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets) and isinstance(node.value, (ast.List, ast.Tuple)):
            names += [(item.lineno, item.value) for item in node.value.elts
                      if isinstance(item, ast.Constant) and isinstance(item.value, str)]
    return names


def files(args):
    for root in (ROOT / arg for arg in (args or DEFAULT)):
        for path in ([root] if root.is_file() else sorted(root.rglob("*.py"))):
            if not SKIP_PARTS.intersection(path.parts):
                yield path


def main(argv) -> int:
    problems = [(path, line, name) for path in files(argv) for line, name in undefined(path)]
    for path, line, name in problems:
        print(f"{path.relative_to(ROOT)}:{line}: 未定义名 {name}")
    print(f"未定义名闸门：{'通过' if not problems else f'{len(problems)} 处'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
