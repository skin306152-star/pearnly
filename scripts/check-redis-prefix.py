# -*- coding: utf-8 -*-
"""Redis 键前缀闸门（12-04 NLT 真机 #5：LINE 兜底后的结果一次都没推出去）。

Frappe 的 ``RedisWrapper``（``frappe.cache`` / ``execution.state.store()``）有两类方法：
- 自己加站点前缀的：``exists`` ``sadd`` ``smembers`` ``hset`` ``hget`` ``hgetall`` ``lpush`` ``set_value`` ……（:data:`PREFIXED`），传**未加前缀**的名；
- 原生方法：``get`` ``set`` ``getdel`` ``delete`` ``expire`` ``incr`` ``eval`` ……，传 ``make_key`` 过的完整键。
把 ``make_key(...)`` 的结果（或同一函数里由它赋值的变量）交给第一类，键被加两次前缀：查永远查不到、写的和别处读的不是一个键。
这里逐函数找这种调用，有就拦。确实要这么写的（读别人用双前缀写下的旧键）在行尾写 ``# redis-prefix: <原因>``。

用法：python3 scripts/check-redis-prefix.py [文件…]；不给文件就扫全仓跟踪的 .py（tests/ 除外）。退出码：有 = 1。
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# frappe/utils/redis_wrapper.py（16.x）里先 make_key 再调原生命令的方法
PREFIXED = frozenset({
    "exists", "hset", "hexists", "hgetall", "hget", "hdel", "hkeys", "sadd", "srem", "sismember", "spop", "srandmember",
    "smembers", "lpush", "rpush", "lpop", "rpop", "blpop", "llen", "lrange", "ltrim", "set_value", "get_value",
    "expire_key", "get_keys", "delete_keys", "sugadd", "suglen", "sugdel", "sugget"})
WAIVER = "# redis-prefix:"


def _is_made(node, names) -> bool:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "make_key":
        return True
    return isinstance(node, ast.Name) and node.id in names


def _scopes(tree):
    yield tree
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            yield node


def scan(source: str, path: str = "<src>") -> list:
    """回 ``[(行号, 方法名)]``：把已加前缀的键交给会再加前缀的方法。"""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    lines = source.splitlines()
    found = set()
    for scope in _scopes(tree):
        names = set()
        for node in ast.walk(scope):
            if isinstance(node, ast.Assign) and _is_made(node.value, ()):
                names |= {target.id for target in node.targets if isinstance(target, ast.Name)}
        for node in ast.walk(scope):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in PREFIXED):
                continue
            args = node.args if node.func.attr == "exists" else node.args[:1]
            if any(_is_made(arg, names) for arg in args):
                line = lines[node.lineno - 1] if node.lineno <= len(lines) else ""
                if WAIVER not in line:
                    found.add((node.lineno, node.func.attr))
    return sorted(found)


def files() -> list:
    out = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [path for path in out.splitlines() if not path.startswith("tests/")]


def main(argv=None) -> int:
    paths = (argv if argv is not None else sys.argv[1:]) or files()
    bad = 0
    for path in paths:
        full = path if os.path.isabs(path) else os.path.join(ROOT, path)
        with open(full, encoding="utf-8") as handle:
            for lineno, method in scan(handle.read(), path):
                bad += 1
                print(f"FAIL {path}:{lineno}：.{method}() 自己会加站点前缀，传进去的键已经 make_key 过（键被加两次，查不到 / 写错键）")
    if bad:
        print("传未加前缀的名给这些方法；原生方法（get / set / delete / expire …）才传 make_key 后的完整键。")
        return 1
    print(f"OK Redis 键前缀：{len(paths)} 个文件没有把已加前缀的键交给会再加前缀的方法")
    return 0


if __name__ == "__main__":
    sys.exit(main())
