"""进程不写日志就没了时留下原因（12-19 真机测试机 1：代录点发送后托盘与窗口一起没了，companion.log 没有一行报错）：
原生崩溃写 crash.log（faulthandler），没接住的异常（主线程、后台线程）写日志；窗口进程和托盘断开、托盘正常退出各记一行。"""
import faulthandler
import logging
import subprocess
import sys
import threading
from pathlib import Path

from companion import logger

SRC = Path(__file__).resolve().parents[1] / "src" / "companion"


def test_uncaught_exceptions_in_the_main_thread_and_threads_are_logged(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(logger, "CRASH_FILE", tmp_path / "crash.log")
    monkeypatch.setattr(logger, "_crash_stream", None)
    monkeypatch.setattr(sys, "excepthook", lambda *a: None)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    was = faulthandler.is_enabled()
    try:
        logger.install_exit_traces("tray")
        assert faulthandler.is_enabled()
        assert "tray pid=" in (tmp_path / "crash.log").read_text(encoding="utf-8")
        with caplog.at_level(logging.ERROR, logger="pearnly_companion.exit"):
            try:
                raise ValueError("boom")
            except ValueError:
                sys.excepthook(*sys.exc_info())
            worker = threading.Thread(target=lambda: 1 / 0, name="probe")
            worker.start()
            worker.join()
        text = caplog.text
        assert "主线程" in text and "boom" in text
        assert "线程 probe" in text and "ZeroDivisionError" in text
    finally:
        logger._crash_stream.close()
        faulthandler.enable() if was else faulthandler.disable()


def test_a_native_crash_leaves_the_thread_stacks_in_crash_log(tmp_path):
    crash = tmp_path / "crash.log"
    code = ("import sys; sys.path.insert(0, %r); from companion import logger; logger.CRASH_FILE = __import__('pathlib').Path(%r);"
            "logger.install_exit_traces('tray'); import faulthandler; faulthandler._sigsegv()") % (str(SRC.parent), str(crash))
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=60)
    assert done.returncode != 0
    text = crash.read_text(encoding="utf-8")
    assert "tray pid=" in text and ("Fatal Python error" in text or "fatal exception" in text.lower())


def test_the_window_logs_a_lost_tray_and_the_tray_logs_a_normal_quit():
    window = (SRC / "window_main.py").read_text(encoding="utf-8")
    assert "link.lost.connect(self._tray_lost)" in window and "和托盘的连接断了" in window
    tray = (SRC / "gui_tray.py").read_text(encoding="utf-8")
    quit_body = tray.split("    def _quit(self) -> None:", 1)[1].split("\n    def ", 1)[0]
    assert "CC 托盘退出" in quit_body
