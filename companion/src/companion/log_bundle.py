# -*- coding: utf-8 -*-
"""取这台电脑的日志（按需请求 ``companion_logs``，NLT #9，12-03）：管理员在网页「连接」里点这台电脑「取日志」，
这里把最近 ``hours`` 小时的几份日志（含轮转下来的旧文件）截出来打成 zip 交回，不用再有人远程上客户电脑去取。

- 只读 ``LOG_DIR`` 里固定的几份（``FILES``），不读别处；
- 每行开头带时间的按时间截，没带时间的（异常堆栈的后续行）跟着上一行走；
- 密钥类内容在本机抹掉（``redact``：配对码、令牌、密码、Cookie、模型密钥）；账套路径、公司名照留（排查要用，主会话 12-03 定）；
- 打包后超过 ``LIMIT`` 就只留每份的最近部分（从后往前），``meta.truncated`` 记下；
- activity.log 记一句「已上传日志」，电脑前的人看得到。
"""

from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Tuple

from .request_contract import MAX_BYTES, RequestFailed, Result

# 日志文件 → 轮转留几份（`logger.py`：companion 8 份、activity 4 份、window 3 份）
FILES = (("companion.log", 7), ("activity.log", 3), ("window.log", 2))
HOURS = (6, 24, 72)
# 交回的 zip 最多这么大（留出余量，服务端上限 MAX_BYTES["companion_logs"]）
LIMIT = MAX_BYTES["companion_logs"] - 64 * 1024
_STAMP = re.compile(r"^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?)")
_SECRETS = (
    # 配对码 / 机器令牌：ERP 等 pcc_…、Cowork exp_…、只远程控制的 prc_…，绑手机的票 rcb_…、MR.ERP 授权的票 mrl_…（@站点 留着，看得出连的是哪个站点）
    (re.compile(r"\b(pcc|exp|prc|rcb|mrl)_[A-Za-z0-9_\-]{6,}"), r"\1_***"),
    # 远程控制的连接票（组件给的一整串）
    (re.compile(r"\bopenuu://[^\s'\"]+"), "openuu://***"),
    # 模型密钥
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{10,}"), "sk-***"),
    # Authorization: Bearer xxx / token xxx
    (re.compile(r"(?i)\b(bearer|token)(\s+)[A-Za-z0-9._\-+/=:]{8,}"), r"\1\2***"),
    # 键 = 值、"键": "值"；键名带前缀的也算（device_secret、bearer_token、x_api_key、signing_key…）
    (re.compile(r"(?i)\b(\w*?(?:password|passwd|pwd|secret|api_?key|device_key|signing_key|token|ticket|authorization|cookie)"
                r"|(?:host_)?pin|sid)(\s*[=:]\s*|['\"]\s*:\s*['\"]?)([^\s,;&'\"}]+)"),
     r"\1\2***"),
)


def redact(line: str) -> str:
    for pattern, replacement in _SECRETS:
        line = pattern.sub(replacement, line)
    return line


def _stamp(line: str) -> Optional[datetime]:
    found = _STAMP.match(line)
    if not found:
        return None
    text = found.group(1).replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _paths(folder: Path, name: str, rotated: int) -> List[Path]:
    """一份日志从旧到新：name.N … name.1、name。"""
    found = [folder / f"{name}.{index}" for index in range(rotated, 0, -1)]
    found.append(folder / name)
    return [path for path in found if path.is_file()]


def _lines(paths: Iterable[Path], since: datetime) -> List[str]:
    kept: List[str] = []
    keep = False
    for path in paths:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    moment = _stamp(line)
                    if moment is not None:
                        keep = moment >= since
                    if keep:
                        kept.append(redact(line.rstrip("\r\n")))
        except OSError:
            continue
    return kept


def _pack(parts: List[Tuple[str, List[str]]], note: str = "") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, lines in parts:
            archive.writestr(name, "\n".join(lines) + ("\n" if lines else ""))
        if note:
            archive.writestr("TRUNCATED.txt", note + "\n")
    return buffer.getvalue()


def bundle(folder: Path, hours: int, now: Optional[datetime] = None, limit: int = LIMIT) -> Tuple[bytes, dict]:
    """最近 ``hours`` 小时的日志 zip 与说明（时间按这台电脑的本地时间，同日志里写的）。"""
    now = now or datetime.now()
    since = now - timedelta(hours=hours)
    parts = [(name, _lines(_paths(folder, name, rotated), since)) for name, rotated in FILES]
    parts = [(name, lines) for name, lines in parts if lines]
    content = _pack(parts)
    truncated = False
    while len(content) > limit and any(len(lines) > 1 for _name, lines in parts):
        truncated = True
        parts = [(name, lines[len(lines) // 2:]) for name, lines in parts]  # 各留后一半（最近的）
        content = _pack(parts, f"Older lines dropped to stay under {limit} bytes.")
    if len(content) > limit:
        raise RequestFailed("too_large")
    meta = {"hours": hours, "files": [name for name, _lines in parts], "truncated": truncated,
            "since": since.strftime("%Y-%m-%d %H:%M"), "until": now.strftime("%Y-%m-%d %H:%M")}
    return content, meta


def read_logs(cfg, params: dict, *, folder: Optional[Path] = None,
              noted: Optional[Callable[..., None]] = None) -> Result:
    """``companion_logs`` 的处理函数（``request_worker.HANDLERS``）。"""
    hours = params.get("hours") if isinstance(params, dict) else None
    if hours not in HOURS:
        raise RequestFailed("params_invalid")
    if folder is None:
        from .config import LOG_DIR

        folder = LOG_DIR
    content, meta = bundle(Path(folder), hours)
    if noted is None:
        from .logger import activity as noted
    try:
        noted("log_uploaded", hours=hours)
    except Exception:  # noqa: BLE001 — 记活动失败不挡交回
        pass
    return Result(content=content, meta=meta)
