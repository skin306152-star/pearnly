"""再打开一次 CC：通知正在跑的那个显示窗口后自己退出（`instance_channel.ask_running_to_show`）。

11-11 发布日志：窗口出来了，第二个进程 30 秒内没退——在跑的那个读到「show」马上断开，Windows 命名管道上
`waitForBytesWritten` 这时可能回 False（数据其实已送到），于是落到「已在运行」框等人点。写出去了就算成功。
"""
import pytest

from src.companion import instance_channel


class _Socket:
    def __init__(self, connected=True, written=False, left=0):
        self.connected, self.written, self.left, self.sent = connected, written, left, b""

    def connectToServer(self, name):
        pass

    def waitForConnected(self, ms):
        return self.connected

    def write(self, data):
        self.sent += data

    def waitForBytesWritten(self, ms):
        return self.written

    def bytesToWrite(self):
        return self.left

    def disconnectFromServer(self):
        pass


@pytest.mark.parametrize("written,left,expected", [
    (True, 0, True),     # 正常写出
    (False, 0, True),    # 对方读完马上断开：等写出回 False，但已没有待写的数据——交接成功，不弹框
    (False, 5, False),   # 真没写出去：照旧弹框
])
def test_a_written_show_counts_as_handed_over(monkeypatch, written, left, expected):
    sock = _Socket(written=written, left=left)
    monkeypatch.setattr(instance_channel, "QLocalSocket", lambda: sock)
    assert instance_channel.ask_running_to_show() is expected
    assert sock.sent == b"show\n"


def test_no_running_instance_is_not_a_handover(monkeypatch):
    monkeypatch.setattr(instance_channel, "QLocalSocket", lambda: _Socket(connected=False))
    assert instance_channel.ask_running_to_show() is False
