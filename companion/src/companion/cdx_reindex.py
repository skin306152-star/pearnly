"""随包 runner（``cdx_reindex_runner.exe``，Harbour DBFCDX · GTNUL 编译）的调用：按 Express 自己的索引回查（``SEEK`` / ``SSEEK``）、
列标签（``TAGS``）、自检（:func:`runner_status`）。写账一律经共享增量写（``shared_write``：runner ``APPLY``，索引随写增量维护）；
12-04 照写起不再整表重建索引（旧的整表重建与批末重建都已删，机器闸 ``check_express_direct_writes`` 零容忍拦回来）。
runner 不在（未发版 / 兼容机）→ :func:`runner_available` 返 False，正式包整单拒写转人工；开发 / 测试见 :func:`dbf_fallback_allowed`。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

from .logger import get_logger

log = get_logger(__name__)

_RUNNER_NAME = "cdx_reindex_runner.exe"
_TIMEOUT_S = 90  # 一次回查 / 列标签;网络盘上留余量
_NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW:不闪控制台窗

# Express 固定索引(真 DATAT 实测·跨 AR/AP 同构):回查用。
TAG_AR_DOCNUM = ("ARTRN", "ARTRN1")  # 销项单头按 DOCNUM
TAG_AP_DOCNUM = ("APTRN", "APTRN1")  # 采购单头按 DOCNUM
TAG_STCRD_DOC = ("STCRD", "STCRD3")  # 明细按 DOCNUM+SEQNUM(前缀 DOCNUM 即命中首行)
TAG_STMAS_CODE = ("STMAS", "STMAS1")  # 商品主档按 STKCOD


class CdxReindexError(Exception):
    """runner 在但回查 / 列标签失败 —— 调用方撤回 + 转 needs_review/failed。"""


class CdxBusyError(CdxReindexError):
    """runner 超时（多半是 Express 正独占着这张表）→ 调用方撤回 + 转 waiting_lock 重试。"""


@dataclass
class SeekResult:
    found: bool
    recno: int = 0
    stkcod: str = ""
    docnum: str = ""
    seqnum: str = ""


def runner_path() -> Path:
    """frozen 打包后与主 exe 同目录;开发/测试走仓库 packaging/native/。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / _RUNNER_NAME
    return Path(__file__).resolve().parents[2] / "packaging" / "native" / _RUNNER_NAME


def runner_available() -> bool:
    return runner_path().is_file()


# 开发回落（``shared_write.apply_with_dbf``：Python 执行器只改 DBF、不碰 CDX）只给开发 / 测试（合成表没有 Express 结构化 CDX）：正式包缺 runner 时整单拒写、
# 转人工（``REINDEX_UNAVAILABLE``）。10-25 测试机：用仓库源码离线写真 T 账套走了回落，Express 开单据报 -330 后退出。
DBF_FALLBACK_ENV = "PEARNLY_ALLOW_DBF_REINDEX"
_status_cache: dict = {}


def dbf_fallback_allowed() -> bool:
    return os.environ.get(DBF_FALLBACK_ENV) == "1"


def runner_status() -> str:
    """心跳报给服务端的「重建程序在不在、能不能跑」：``ok`` / ``missing`` / ``broken``。在临时目录建一张一列的空表让它列标签，
    打开了（``used=.T.``）才算能跑——表不存在时程序走 Harbour 默认错误处理直接退出，不写 ``error=``（10-25 测试机实测）。
    每次启动只试跑一次（缓存），不每拍心跳都起进程。"""
    if "value" in _status_cache:
        return _status_cache["value"]
    if not runner_available():
        value = "missing"
    else:
        try:
            from . import dbf_schema as S

            with tempfile.TemporaryDirectory() as folder:
                S.Table(str(Path(folder) / "PROBE.DBF"), "PROBE C(1)", dbf_type="db3")   # 建表即落盘（建完是关着的）
                out = _run("TAGS", Path(folder), "PROBE")
            value = "ok" if "used=.T." in out else "broken"
        except Exception:  # noqa: BLE001  起不来、超时都算不能跑
            value = "broken"
    _status_cache["value"] = value
    return value


def _run(action: str, account_dir: Path, table: str, tag: str = "x", key: str = "x") -> str:
    """调 runner 一次,返回它写进本地临时 log 的文本(cp874 容错解码)。

    log 走本地临时文件(不在共享账套留垃圾、避并发干扰)。无关动作的 tag/key
    传占位 "x"(runner 忽略),只为保证显式 log 路径落在第 6 个位置参数上。
    """
    exe = runner_path()
    if not exe.is_file():
        raise CdxReindexError(f"runner missing: {exe}")
    with tempfile.NamedTemporaryFile(suffix=".log", delete=False) as tf:
        logpath = tf.name  # with 退出即关闭,Windows 下 runner 才能独占写
    try:
        cmd = [str(exe), action, str(account_dir), table, tag or "x", key or "x", logpath]
        try:
            subprocess.run(
                cmd, timeout=_TIMEOUT_S, capture_output=True, creationflags=_NO_WINDOW
            )
        except subprocess.TimeoutExpired as e:
            # 超时多半是 EXCLUSIVE 被 Express 占着阻塞 → 当占用,转 waiting_lock 重试。
            raise CdxBusyError(
                f"{action} {table} 超时 {_TIMEOUT_S}s(Express 可能正占用账套)"
            ) from e
        return Path(logpath).read_text(encoding="cp874", errors="replace")
    finally:
        try:
            Path(logpath).unlink()
        except OSError:
            pass


def _runner_error(out: str) -> Optional[str]:
    m = re.search(r"^error=(.+)$", out, re.MULTILINE)
    return m.group(1).strip() if m else None


def tags(account_dir: Path, table: str) -> Tuple[int, Tuple[Tuple[str, str], ...]]:
    """用 Express 的 CDX 打开表：返回（打开时看到的记录数，（标签名，键表达式）列表）。打不开（CDX 与 DBF 对不上等）抛
    CdxReindexError。离线回归据此核「写完后标签没变、索引能打开」。"""
    out = _run("TAGS", Path(account_dir), table)
    err = _runner_error(out)
    if err:
        raise CdxReindexError(f"TAGS {table} failed: {err}")
    m = re.search(r"records=(\d+)", out)
    if not m:
        raise CdxReindexError(f"TAGS {table}: no record count in {out.strip()[:200]}")
    found = tuple((name.strip(), key.strip()) for name, key in re.findall(r"^ord \d+ name=(\S*) key=(.*)$", out, re.MULTILINE))
    return int(m.group(1)), found


def seek(account_dir: Path, table: str, tag: str, key: str, *, shared: bool = False) -> SeekResult:
    """按 Express 索引 key 回查。命中返 found=True + 字段;未命中 found=False。``shared``:共享只读打开(``SSEEK``,共享增量写之后
    用——Express 这时可能已开着这张表,独占打不开)。"""
    out = _run("SSEEK" if shared else "SEEK", Path(account_dir), table, tag, key)
    if "seek_found=.T." not in out:
        return SeekResult(False)
    recno = 0
    m = re.search(r"recno=(\d+)", out)
    if m:
        recno = int(m.group(1))

    def _grab(field: str) -> str:
        mm = re.search(rf"{field}=([^\s].*?)(?:\s+\w+=|$)", out)
        return mm.group(1).strip() if mm else ""

    return SeekResult(
        True, recno=recno, stkcod=_grab("stkcod"), docnum=_grab("doc"), seqnum=_grab("seq")
    )


def verify_indexed(account_dir: Path, header: tuple, docnum: str, *, shared: bool = False) -> None:
    """回查单头按 DOCNUM 索引必须命中(确认 Express 能查到)。失败抛 CdxReindexError。

    header = TAG_AR_DOCNUM(销项)/ TAG_AP_DOCNUM(采购)。``shared`` 见 :func:`seek`。
    """
    table, tag = header
    r = seek(Path(account_dir), table, tag, docnum, shared=shared)
    if not r.found:
        raise CdxReindexError(
            f"重建后 {table}.{tag} 回查不到 {docnum}(Express 仍查不到该单)"
        )
