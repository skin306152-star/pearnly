# -*- coding: utf-8 -*-
"""「正在控制此电脑」的提示条（ADR-030）：有手机连着时一直在屏幕最上方正中，带「断开」。

在托盘进程里（CC 窗口关着也看得到）；不抢焦点，不挡正在用的程序。用系统自己的按钮与配色，不另画样式。"""
from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton

from .i18n import t

SETTLE_MS = 300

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
        # 连着时电脑换了缩放、分辨率或主屏（D-302）：重新量、重新放回正中。一次改动会连着来好几个信号，合成一次、等系统换完再放
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(SETTLE_MS)
        self._settle.timeout.connect(self._again)
        self._screen = None
        QGuiApplication.instance().primaryScreenChanged.connect(self._watch)
        self._watch(QGuiApplication.primaryScreen())

    def _watch(self, screen) -> None:
        if self._screen is not None:
            try:
                for signal in self._signals(self._screen):
                    signal.disconnect(self._moved)
            except RuntimeError:   # 那块屏已经拔掉
                pass
        self._screen = screen
        if screen is not None:
            for signal in self._signals(screen):
                signal.connect(self._moved)
        self._moved()

    @staticmethod
    def _signals(screen) -> tuple:
        return screen.availableGeometryChanged, screen.geometryChanged, screen.logicalDotsPerInchChanged

    def _moved(self, *_args) -> None:
        if self.isVisible():
            self._settle.start()

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.DevicePixelRatioChange:
            self._moved()
        return super().event(event)

    def _again(self) -> None:
        """换完之后重放：先收起再放，系统窗口才会按新的缩放重新取大小（字没变时量出来的逻辑大小一样，不收起 Qt 不会再下发）。"""
        if self.isVisible():
            self.hide()
            self._place()

    def _place(self) -> None:
        if self._screen is None:   # 一块屏都没有（拔掉显示器的那一下）：有了屏再放
            self.show()
            return
        self.ensurePolished()
        self.layout().invalidate()
        self.layout().activate()
        size, area = self.sizeHint(), self._screen.availableGeometry()
        self.resize(size.width() + 1, size.height())   # 与上次一样大时 Qt 当没变、不改系统窗口
        self.resize(size)
        self.move(area.x() + max(0, (area.width() - size.width()) // 2), area.y())
        self.show()
        self.raise_()

    def update_from(self, active: Optional[dict]) -> None:
        if not active:
            self.hide()
            return
        lang = self._lang()
        phone = str(active.get("phone") or "") or t("remote_a_phone", lang)
        self.text.setText(t("remote_controlled_by", lang, phone=phone))
        self.button.setText(t("remote_disconnect", lang))
        self._place()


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
