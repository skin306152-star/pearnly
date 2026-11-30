#!/usr/bin/env python3
"""公开扫描（仓库公开）：扫提交新增的行，命中拦截规则就以 1 退出。共享 pre-push 钩子逐提交调用。

用法：
  python3 scripts/public-scan.py [--base origin/main] [--ref HEAD]   # 扫 base...ref 新增的行
  python3 scripts/public-scan.py --commits SHA [SHA ...]              # 逐个提交扫（相对第一个父提交）
  加 --require-dict：本机字典缺失或为空时以 2 退出（钩子用）。
规则两层：
1. 通用规则（本文件内，只有正则，不含真实名字）：内网 IP、私钥头、令牌 / 密码赋值、TSplus .rdp 原文行、Bearer、
   13 位数字（只报不拦）。
2. 本机字典 ~/.config/pearnly-public-scan/dictionary.txt（不入库，600）：云端主机地址、账号名、主机名、目录名等具体值，
   每行一条正则。真实值只放这里，不写进仓库。
只看新增行，输出文件名、行号和规则名，不打印命中的原值。每次扫描的最后一行是机器可读的
``public-scan: blocked=N warned=N dict=loaded|missing``。
测试里故意写的假值：同一行末尾加注释 ``scan: fake``（# 或 //），只豁免「令牌赋值」「Bearer」两条通用规则，字典规则不豁免。
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

GIT = ["git", "-c", "core.quotepath=off"]
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
DICT = os.path.join("~", ".config", "pearnly-public-scan", "dictionary.txt")

GENERIC = [
    ("内网IP", r"\b(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b", True),
    ("私钥", r"-----BEGIN [A-Z ]*PRIVATE KEY-----", True),
    ("令牌赋值", r"(?i)\b(?:token|secret|api[_-]?key|password|passwd)\b\s*[:=]\s*['\"][^'\"\s]{8,}['\"]", True),
    ("rdp原文", r"(?i)^\+?\s*(?:full address|username|domain|server port):s?:", True),
    ("Bearer", r"Bearer\s+[A-Za-z0-9._-]{20,}", True),
    ("13位数字", r"(?<!\d)\d{13}(?!\d)", False),
]


def load_dict(path):
    rules = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                line = line.rstrip("\n")
                if line.strip() and not line.lstrip().startswith("#"):
                    rules.append(("字典#%d" % (len(rules) + 1), line, True))
    return rules


def git_diff(repo, *spec):
    return subprocess.run([*GIT, "-C", repo, "diff", "--unified=0", "--no-color", "--no-ext-diff", *spec],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", check=True).stdout


def scan_diff(diff, rules, label=""):
    path, line_no, blocked, warned = None, 0, 0, 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else raw[4:]
            continue
        m = re.match(r"@@ -\S+ \+(\d+)", raw)
        if m:
            line_no = int(m.group(1))
            continue
        if raw.startswith("+") and not raw.startswith("+++"):
            fake = "scan: fake" in raw
            for name, rx, block in rules:
                if fake and name in ("令牌赋值", "Bearer"):
                    continue
                if rx.search(raw):
                    print(f"{label}{'拦截' if block else '提示'} {name} {path}:{line_no}")
                    blocked += block
                    warned += not block
            line_no += 1
    return blocked, warned


def commit_diff(repo, sha):
    parents = subprocess.run([*GIT, "-C", repo, "rev-list", "--parents", "-n", "1", sha],
                             capture_output=True, text=True, check=True).stdout.split()[1:]
    return git_diff(repo, parents[0] if parents else EMPTY_TREE, sha)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="origin/main")
    ap.add_argument("--ref", default="HEAD")
    ap.add_argument("--commits", nargs="+", metavar="SHA")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--require-dict", action="store_true")
    a = ap.parse_args()
    dict_path = os.path.expanduser(DICT)
    dictionary = load_dict(dict_path)
    dict_state = "loaded" if dictionary else "missing"
    if a.require_dict and not dictionary:
        print(f"public-scan: 本机字典缺失或为空：{dict_path}（不入库，权限 600）")
        print(f"public-scan: blocked=0 warned=0 dict={dict_state}")
        sys.exit(2)
    rules = [(n, re.compile(p), block) for n, p, block in GENERIC + dictionary]
    blocked = warned = 0
    if a.commits:
        for sha in a.commits:
            short = sha[:10]
            b, w = scan_diff(commit_diff(a.repo, sha), rules, label=f"{short} ")
            print(f"{short} 结果：拦截 {b} · 提示 {w}")
            blocked += b
            warned += w
    else:
        blocked, warned = scan_diff(git_diff(a.repo, f"{a.base}...{a.ref}"), rules)
    print(f"结果：拦截 {blocked} · 提示 {warned} · 字典 {'已加载' if dictionary else '缺失'}")
    print(f"public-scan: blocked={blocked} warned={warned} dict={dict_state}")
    sys.exit(1 if blocked else 0)


if __name__ == "__main__":
    main()
