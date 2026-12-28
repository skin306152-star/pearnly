"""远程控制（ADR-030）：一次连接的记录（谁、哪部手机、哪台电脑、起止）。只经 `remote.service` 写。

原生读写与分享一律拒绝（`pearnly_core.cc_desktop.documents`）。
"""
from pearnly_core.cc_desktop.documents import ChannelDocument


class PearnlyRemoteSession(ChannelDocument):
    pass
