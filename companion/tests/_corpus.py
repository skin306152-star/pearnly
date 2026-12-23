"""和 Express 原生单比对的测试用的账套语料（12-23）。

语料是客户账套与测试账套的副本，不进仓库。以前这类测试各认各的环境变量，本机和 GitHub 都没设，**一直默认跳过、没人知道**——其中一条写着
「原生的税表票号 = 单号」，正好和直写的写法相反，却从没跑过。现在：

- 目录与 ``scripts/express-native-parity.py`` 同一处：``PEARNLY_EXPRESS_CORPUS``，缺省 ~/pearnly-devtools/1222/corpus-62；
- 有语料就真跑；没有就标「没跑（缺语料）」，跑完在末尾单列一行（``conftest.pytest_terminal_summary``），不混在一堆 skipped 里。
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest

NOT_RUN = "没跑（缺语料）"


def corpus_dir() -> Path:
    return Path(os.environ.get("PEARNLY_EXPRESS_CORPUS") or Path.home() / "pearnly-devtools" / "1222" / "corpus-62")


def books() -> list:
    """语料里的小套（测试账套与小账本），每本都有 Express 界面录的单。"""
    root = corpus_dir()
    found = [p.parent for group in ("books", "books_real") if (root / group).is_dir()
             for p in sorted((root / group).rglob("*")) if p.name.upper() == "ARTRN.DBF"]
    return sorted(set(found))


def real_book() -> str:
    """要一本真账副本的测试用哪一本：``PEARNLY_REAL_ACCT`` 指的，没指就用语料里那本 70EXP 测试账套（这两组测试当初照它写）。没有回空串。"""
    given = os.environ.get("PEARNLY_REAL_ACCT", "")
    if given:
        return given
    ours = [b for b in books() if b.name == "TEST70"]
    return str(ours[0]) if ours else ""


requires_corpus = pytest.mark.skipif(not books(), reason=f"{NOT_RUN}：设 PEARNLY_EXPRESS_CORPUS=<语料目录>")


def _parity():
    """读表用比对脚本那一套（只读、快），不另写一份。"""
    path = Path(__file__).resolve().parents[2] / "scripts" / "express-native-parity.py"
    spec = importlib.util.spec_from_file_location("express_native_parity", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def native_documents(table: str, wanted, limit: int = 20) -> list:
    """语料里 Express 自己录的有效单（剔除直写的，见比对脚本的 ``is_ours``），每本最多 ``limit`` 张：
    ``[(哪本 单号, 单头, 税记录行, 分录行)]``，行是 {栏: 值}。``wanted``：挑哪些单头。"""
    parity, out = _parity(), []
    read = parity.read
    for book in books():
        vouchers = {r["VOUCHER"]: r for _, r in read(book, "GLJNL")}
        heads = [r for _, r in read(book, table) if r["DOCNUM"] and not parity.is_ours(r, vouchers.get(r["DOCNUM"]))
                 and r["DOCSTAT"] == "N" and wanted(r)][:limit]
        if not heads:
            continue
        taxes, lines = [r for _, r in read(book, "ISVAT")], [r for _, r in read(book, "GLJNLIT")]
        out += [(f"{book.name} {h['DOCNUM']}", h, [r for r in taxes if r["DOCNUM"] == h["DOCNUM"]],
                 [r for r in lines if r["VOUCHER"] == h["DOCNUM"] and r["AMOUNT"]]) for h in heads]
    return out
