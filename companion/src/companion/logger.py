"""Rotating logger 配置

输出:
  控制台(stdout)+ 文件(%APPDATA%/Pearnly/logs/companion.log,日轮转 7 天)

(补丁 3)调试模式启用 DEBUG 级别 + 输出 score / fallback 计数到日志
"""

from __future__ import annotations

import faulthandler
import logging
import os
import sys
import threading
import time
from logging.handlers import RotatingFileHandler

from .config import LOG_DIR, CompanionConfig

LOG_FILE = LOG_DIR / "companion.log"
# 面向客户的「活动记录」:只记人话事件(随 ui_lang 出泰/中/英/日),与技术日志分离。
# 客户点托盘「打开日志文件夹」主要看它;companion.log 留给技术排错。
ACTIVITY_FILE = LOG_DIR / "activity.log"

_FMT = "%(asctime)s [%(levelname)s] %(name)s :: %(message)s"
_ACT_FMT = "%(asctime)s  %(message)s"


def setup_logging(cfg: CompanionConfig | None = None) -> logging.Logger:
    cfg = cfg or CompanionConfig.load()
    _setup_activity()
    root = logging.getLogger("pearnly_companion")
    if root.handlers:
        return root  # 已配置
    level = (
        logging.DEBUG
        if cfg.debug_mode
        else getattr(logging, cfg.log_level.upper(), logging.INFO)
    )
    root.setLevel(level)

    fmt = logging.Formatter(_FMT)
    if sys.stderr is not None:  # frozen windowed(无控制台)时 stderr=None → 只写文件
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)

    fh = RotatingFileHandler(
        LOG_FILE, maxBytes=2 * 1024 * 1024, backupCount=7, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    root.addHandler(fh)
    install_exit_traces("tray")
    return root


# 进程不写日志就没了时留下原因（12-19 真机测试机 1：代录点发送后托盘与窗口一起没了，companion.log 没有一行报错）：
# 原生崩溃（ctypes / Qt / 系统库里出错，Python 管不到）由 faulthandler 把各线程的堆栈写进 crash.log；没接住的 Python 异常
# （主线程、后台线程）写进本进程的日志。只加记录，不改任何行为。
CRASH_FILE = LOG_DIR / "crash.log"
CRASH_MAX_BYTES = 1024 * 1024  # crash.log 超过这么大时启动先清空（只留最近的）
_crash_stream = None  # faulthandler 要一直拿着这个文件（进程活着就不关）


def install_exit_traces(process: str) -> None:
    """托盘（``tray``）与窗口进程（``window``）启动时各装一次：原生崩溃写 crash.log，未捕获异常写日志。"""
    global _crash_stream
    log = logging.getLogger("pearnly_companion.exit")
    if _crash_stream is None:
        try:
            if CRASH_FILE.exists() and CRASH_FILE.stat().st_size > CRASH_MAX_BYTES:
                CRASH_FILE.unlink()
            _crash_stream = open(CRASH_FILE, "a", encoding="utf-8")
            _crash_stream.write(f"== {time.strftime('%Y-%m-%d %H:%M:%S')} {process} pid={os.getpid()} started\n")
            _crash_stream.flush()
            faulthandler.enable(file=_crash_stream, all_threads=True)
        except Exception:  # noqa: BLE001 — 记不了崩溃也照常启动
            log.exception("装不上崩溃记录")
    previous = sys.excepthook

    def on_uncaught(kind, value, trace):
        log.critical("没接住的异常（%s 进程主线程）", process, exc_info=(kind, value, trace))
        previous(kind, value, trace)

    def on_thread(args):
        if args.exc_type is SystemExit:
            return
        name = args.thread.name if args.thread is not None else "?"
        log.error("没接住的异常（线程 %s）", name, exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = on_uncaught
    threading.excepthook = on_thread


WINDOW_LOG_FILE = LOG_DIR / "window.log"


def setup_window_logging() -> logging.Logger:
    """CC 窗口进程（window_main.py）的日志：单独一个小文件，不和托盘进程抢着轮转 companion.log / activity.log。"""
    root = logging.getLogger("pearnly_companion")
    if root.handlers:
        return root
    root.setLevel(logging.INFO)
    fh = RotatingFileHandler(WINDOW_LOG_FILE, maxBytes=1024 * 1024, backupCount=2, encoding="utf-8")
    fh.setFormatter(logging.Formatter(_FMT))
    root.addHandler(fh)
    install_exit_traces("window")
    return root


def _setup_activity() -> logging.Logger:
    act = logging.getLogger("pearnly_companion.activity")
    if act.handlers:
        return act
    afh = RotatingFileHandler(
        ACTIVITY_FILE, maxBytes=1024 * 1024, backupCount=3, encoding="utf-8"
    )
    afh.setFormatter(logging.Formatter(_ACT_FMT, datefmt="%Y-%m-%d %H:%M"))
    act.addHandler(afh)
    act.setLevel(logging.INFO)
    act.propagate = False  # 独立文件 · 不混进 companion.log 也不重复
    return act


def activity(key: str, lang: str | None = None, **fmt) -> None:
    """记一条人话活动事件到 activity.log(随 ui_lang 出泰/中/英/日)。低频事件 · 失败不抛。"""
    from .i18n import default_lang, normalize, t

    if not lang:
        try:
            lang = CompanionConfig.load().ui_lang or default_lang()
        except Exception:
            lang = default_lang()
    try:
        _setup_activity().info(t(key, normalize(lang), **fmt))
    except Exception:
        pass


def get_logger(name: str = "pearnly_companion") -> logging.Logger:
    """方便子模块拿到已配置的 logger"""
    clean = str(name or "").strip()
    # 打包后模块叫 src.companion.<模块>，测试里也有按 companion.<模块> 导入的：都挂到 pearnly_companion 下（日志文件只挂在它上面）
    for prefix in ("src.companion", "companion"):
        if clean == prefix:
            clean = "pearnly_companion"
        elif clean.startswith(prefix + "."):
            clean = "pearnly_companion." + clean.removeprefix(prefix + ".")
    return logging.getLogger(clean or "pearnly_companion")
