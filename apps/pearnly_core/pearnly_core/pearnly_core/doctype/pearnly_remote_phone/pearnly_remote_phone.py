"""远程控制（ADR-030）：一部绑到一台电脑的手机。只经 `remote.service` 写。

原生读写与分享一律拒绝（`pearnly_core.cc_desktop.documents`）。
"""
from pearnly_core.cc_desktop.documents import ChannelDocument


class PearnlyRemotePhone(ChannelDocument):
    pass
