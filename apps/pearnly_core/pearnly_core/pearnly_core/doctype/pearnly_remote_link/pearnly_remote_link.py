"""远程控制（ADR-030）：一个账号添加的一台电脑。只经 `remote.service` 写。

原生读写与分享一律拒绝（`pearnly_core.cc_desktop.documents`）。
"""
from pearnly_core.cc_desktop.documents import ChannelDocument


class PearnlyRemoteLink(ChannelDocument):
    pass
