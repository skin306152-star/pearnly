# -*- coding: utf-8 -*-
"""再打开一次 CC：把「打开窗口」交给正在跑的那个（instance_channel）。正在跑的那个刚启动、管道还没开，或界面线程正忙时，
也要交到，不弹「已在运行」。对面放在另一个进程里，照真实情形。"""
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path

import pytest

from companion import instance_channel

SRC = Path(__file__).resolve().parents[1] / "src"

SERVER = textwrap.dedent("""
    import sys, time
    sys.path.insert(0, {src!r})
    from PySide6.QtCore import QCoreApplication, QTimer
    from companion import instance_channel as channel
    channel._name = lambda: {name!r}
    app = QCoreApplication([])
    print("up", flush=True)
    time.sleep({late})
    shown = []
    def show():
        print("show", flush=True)
        QTimer.singleShot(300, app.quit)
    server = channel.listen(show)
    print("listening", flush=True)
    QTimer.singleShot(0, lambda: time.sleep({busy}))
    QTimer.singleShot(30000, app.quit)
    app.exec()
""")


@pytest.fixture
def running(monkeypatch):
    name = "PearnlyTest-" + uuid.uuid4().hex[:12]
    monkeypatch.setattr(instance_channel, "_name", lambda: name)
    started = []

    def start(late=0.0, busy=0.0, until="listening"):
        code = SERVER.format(src=str(SRC), name=name, late=late, busy=busy)
        process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        started.append(process)
        while process.stdout.readline().strip() != until:
            assert process.poll() is None
        return process

    yield start
    for process in started:
        process.kill()
        process.wait()


@pytest.mark.parametrize("late, busy, until", [(0, 0, "listening"), (3.0, 0, "up"), (0, 3.0, "listening")],
                         ids=["ready", "pipe opens late", "tray busy"])
def test_the_window_request_is_handed_over(running, late, busy, until):
    process = running(late=late, busy=busy, until=until)
    assert instance_channel.ask_running_to_show(gone=lambda: False) is True
    assert "show" in process.communicate(timeout=20)[0]


def test_one_that_dies_before_reading_is_not_taken_for_shown(running):
    """退出途中再双击：管道还连得上、那个进程没读就没了，不能当成窗口已打开。"""
    process = running(busy=30)
    dead = []

    def gone():
        dead.append(process.poll() is not None)
        return dead[-1]

    import threading
    threading.Timer(1.0, process.kill).start()
    if sys.platform == "win32":   # 别的系统的本地管道有缓冲，写了就算交到，分不出
        assert instance_channel.ask_running_to_show(gone=gone) is None


def test_nobody_answering_gives_up_in_time(running):
    running(late=30, until="up")
    assert instance_channel.ask_running_to_show(wait_ms=700, gone=lambda: False) is False


def test_the_running_one_exits_while_waiting(running):
    running(late=30, until="up")
    answers = iter([False, True])
    assert instance_channel.ask_running_to_show(gone=lambda: next(answers)) is None
