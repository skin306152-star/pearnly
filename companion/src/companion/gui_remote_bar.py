# -*- coding: utf-8 -*-
"""「正在控制此电脑」的提示条（ADR-030）：有手机连着时一直在屏幕最上方正中，带「断开」。

在托盘进程里（CC 窗口关着也看得到）；不抢焦点，不挡正在用的程序。用系统自己的按钮与配色，不另画样式。"""
from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton

from .i18n import t


class RemoteBar(QFrame):
    def __init__(self, *, lang: Callable[[], str], disconnect: Callable[[], object]) -> None:
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint
                         | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self._lang = lang
        self.text = QLabel(self)
        self.button = QPushButton(self)
        self.button.clicked.connect(lambda: disconnect())
        row = QHBoxLayout(self)
        row.addWidget(self.text)
        row.addWidget(self.button)

    def update_from(self, active: Optional[dict]) -> None:
        if not active:
            self.hide()
            return
        lang = self._lang()
        phone = str(active.get("phone") or "") or t("remote_a_phone", lang)
        self.text.setText(t("remote_controlled_by", lang, phone=phone))
        self.button.setText(t("remote_disconnect", lang))
        self.adjustSize()
        from PySide6.QtGui import QGuiApplication

        area = QGuiApplication.primaryScreen().availableGeometry()
        self.move(area.x() + (area.width() - self.width()) // 2, area.y())
        self.show()
        self.raise_()


class RemoteNotice(QObject):
    """被控状态在自己的线程上变：排回界面线程再动提示条。"""

    changed = Signal(object)

    def __init__(self, host, *, lang: Callable[[], str], on_change: Callable[[], None] = lambda: None) -> None:
        super().__init__()
        self._host, self._lang, self._after, self._bar = host, lang, on_change, None
        self.changed.connect(self._show, Qt.ConnectionType.QueuedConnection)
        host.on_change(self.changed.emit)

    def _show(self, active) -> None:
        if active and self._bar is None:
            self._bar = RemoteBar(lang=self._lang, disconnect=self._disconnect)
        if self._bar is not None:
            self._bar.update_from(active)
        self._after()

    def _disconnect(self) -> None:
        import threading

        # 关要等组件答话：不占界面线程
        threading.Thread(target=self._host.refuse, name="pearnly-remote-close", daemon=True).start()
