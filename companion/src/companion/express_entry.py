# -*- coding: utf-8 -*-
"""读写 Express 账套的入口登记（ADR-029）。不依赖 dbf：服务端与代录的纯逻辑模块也能导入（``dbf_schema.entry`` 是同一个东西）。

每个入口挂 ``@entry("名字")``（写单入口 ``write=True``：同时套读取层「整张单同一份大表只读一次、写盘即清」，用到时才导入读取层）。
``ENTRIES`` 由 companion 测试与覆盖登记表 ``companion/express_matrix.json`` 一一核对。"""
from __future__ import annotations

import contextvars
import functools

ENTRIES: dict = {}   # 名字 → 「模块.函数」
_entry: "contextvars.ContextVar[str]" = contextvars.ContextVar("pearnly_express_entry", default="")


class entry:
    def __init__(self, name: str, *, write: bool = False):
        self.name, self.write = name, write

    def __call__(self, func):
        ENTRIES[self.name] = f"{func.__module__}.{func.__qualname__}"

        @functools.wraps(func)
        def run(*args, **kwargs):
            token = _entry.set(self.name) if not _entry.get() else None
            try:
                # 每个入口一次调用里同一份大表只读一次（写单入口写盘即清；只读入口整次有效，12-10：主档上报把科目表整读了 190 次）
                from .dbf_schema import reuse_reads

                with reuse_reads():
                    if self.write:
                        _expect(args[0] if args else kwargs.get("payload"))
                    return func(*args, **kwargs)
            finally:
                if token is not None:
                    _entry.reset(token)

        run._pearnly_entry = self.name
        return run


def _expect(payload) -> None:
    """写单的载荷里各行的存货码先说给取行那一层（:func:`cdx_lookup.expect`）：各写路逐行处理，第一次问到时整张单一次问齐。"""
    lines = payload.get("items") if isinstance(payload, dict) else None
    codes = {str(line.get("code") or "").strip() for line in lines if isinstance(line, dict)} if isinstance(lines, (list, tuple)) else ()
    if codes:
        from . import cdx_lookup

        cdx_lookup.expect("STKCOD", codes)


def current_entry() -> str:
    return _entry.get()
