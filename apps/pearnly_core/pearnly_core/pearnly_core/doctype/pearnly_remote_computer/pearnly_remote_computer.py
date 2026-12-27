"""远程控制（ADR-030）：一台只能用于远程控制的电脑（登录的人没有写账权限，走不了产品的机器通道）。只经 `remote.computers` 写。

原生读写与分享一律拒绝（`pearnly_core.cc_desktop.documents`）。
"""
from pearnly_core.cc_desktop.documents import ChannelDocument


class PearnlyRemoteComputer(ChannelDocument):
    pass
