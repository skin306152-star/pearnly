# -*- coding: utf-8 -*-
"""Tomo 桌面窗口（同 Claude 桌面端）：自己的窗口里打开 Tomo 对话页，外加快捷输入条。

- 窗口里是网页版同一个对话页（入口 fatcc.com → 登录 → 公司自己的 /assistant），登录状态存在本机，
  下次打开直接回到上次的对话页；只开 Pearnly 自己的 https 页面，别的链接交给系统浏览器（tomo_links.py）。页面开的新窗口与对话页
  同一站点时在 CC 自己的子窗口里开（_SiteWindow，同一份登录，2026-11-04），别的交给系统浏览器。
- 窗口在自己的进程里（``companion.exe --window``，window_main.py，2026-10-18 轻量化）：托盘打开窗口时才拉起，关窗口这个进程就
  退出、网页内核随之释放（正在回复时先藏起来等回复完）；Express 推送、文件夹录入在托盘进程里照常。回复完成时对话页发网页
  通知，这里交给托盘弹系统通知，点一下回到窗口。
- 定时任务的对话提醒（页面实时收到，或文件夹同步带来）按 ``notice:<编号>`` 只弹一次，点一下打开那段对话（open_conversation）。
- 对话页里下载的文件存进「下载」文件夹，完成后通知，点一下在资源管理器里选中它。
- 快捷输入条（Ctrl+Alt+Space，tomo_hotkey.py）在托盘进程里（gui_quick.py）：输入一句回车，Tomo 窗口开新对话发出去。
- 网页内核只在 CC 窗口开着时在（开机自启、窗口关着时都不占内存、不占 CPU）；窗口开着却没人看得见时对话页停画
  （锁屏、屏幕关了、被完全挡住，window_main 里的 visibility_watch.py）。
- 没有「文件 / 视图」菜单栏（同 Claude 桌面端）：设置在对话页左下角菜单里，「此电脑」一栏经 tomo_bridge 读写本机；
  快捷键 Ctrl+N 新对话、Ctrl+, 设置、Ctrl+R 重新加载、Ctrl+= / Ctrl+- / Ctrl+0 缩放。
- 没有系统标题栏（同 Claude 桌面端，用户 2026-10-12）：对话页自己在顶上画菜单 / 侧栏 / 后退 / 前进与最小化 / 最大化 / 关闭，
  按钮经 tomo_bridge 的 window 调这里的 `window_action`。登录页等别的页面没有那一排，由这里画一条简洁标题栏（_ChromeBar）；
  最外几像素是盖在网页上的透明拉伸边（_Edges，最大化时去掉），贴边分屏照常。
"""
from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QEvent, QFile, QIODevice, QLocale, QPoint, QRect, QSettings, QStandardPaths, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QGuiApplication, QKeySequence, QPalette, QRegion, QShortcut
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import (
    QWebEngineDownloadRequest,
    QWebEnginePage,
    QWebEnginePermission,
    QWebEngineProfile,
    QWebEngineScript,
    QWebEngineSettings,
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QProgressBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import tomo_links, window_size
from .config import APPDATA_DIR
from .gui_quick import Reveal
from .i18n import t
from .logger import get_logger

log = get_logger(__name__)

CACHE_MAX_BYTES = 200 * 1024 * 1024  # 窗口网页缓存上限（只是缓存，登录信息在 web 目录，不受它管）

GRANTED = (QWebEnginePermission.PermissionType.Notifications, QWebEnginePermission.PermissionType.ClipboardReadWrite)


def _channel_script() -> QWebEngineScript:
    """把 QWebChannel 的网页端接上，连好后在页面上放 window.tomoDesktop 并发 tomo-desktop 事件。"""
    source = QFile(":/qtwebchannel/qwebchannel.js")
    source.open(QIODevice.OpenModeFlag.ReadOnly)
    code = bytes(source.readAll().data()).decode("utf-8")
    source.close()
    script = QWebEngineScript()
    script.setName("tomo-desktop")
    script.setSourceCode(code + "\nnew QWebChannel(qt.webChannelTransport,function(c){window.tomoDesktop=c.objects.tomoDesktop;"
                         "window.dispatchEvent(new Event('tomo-desktop'))});")
    script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
    script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
    script.setRunsOnSubFrames(False)
    return script


class _Popup(QWebEnginePage):
    """target=_blank / window.open：与打开它的页面同一站点的在 CC 子窗口里开（同一份登录，`_SiteWindow`），别的交给系统浏览器
    （`tomo_links.popup_route`）。新窗口要去哪，第一次导航时才知道，所以先接住再分。"""

    def __init__(self, profile, opener) -> None:
        super().__init__(profile, opener)
        self._opener = opener

    def acceptNavigationRequest(self, url, _type, _main):
        where = tomo_links.popup_route(url.toString(), self._opener.url().toString())
        if where == "window":
            view = QWebEngineView.forPage(self._opener)
            _SiteWindow(self.profile(), url, view.window() if view is not None else None)
        elif where == "external":
            QDesktopServices.openUrl(url)
        self.deleteLater()
        return False


class TomoPage(QWebEnginePage):
    def __init__(self, profile, parent=None) -> None:
        super().__init__(profile, parent)
        self.permissionRequested.connect(self._permission)

    def acceptNavigationRequest(self, url, nav_type, is_main_frame):
        if not is_main_frame:
            return True   # 对话页自己的预览框
        target = tomo_links.route(url.toString())
        if target == "external":
            QDesktopServices.openUrl(url)
        return target == "load"

    def createWindow(self, _type):
        return _Popup(self.profile(), self)   # 打开它的就是这一页：同站点的在 CC 子窗口里开

    def _permission(self, permission) -> None:
        if permission.permissionType() in GRANTED and tomo_links.is_own(permission.origin().toString()):
            permission.grant()
        else:
            permission.deny()


class _SiteWindow(QMainWindow):
    """站点页的子窗口（ERP 公司页、单据页、Cowork 录入页等，2026-11-04）：同一个网页配置，所以是同一份登录，不用再登录。
    用系统标题栏（最小化 / 最大化 / 关闭、拉伸都是系统的），标题跟页面；关了就释放网页内核（不常驻）。窗口里的链接、再开的新窗口
    照主窗口的规则（`TomoPage`）。主窗口所在的进程退出时一起关。"""

    def __init__(self, profile, url, parent=None) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setWindowTitle("CC")
        if parent is not None:
            self.setWindowIcon(parent.windowIcon())
        self.view = QWebEngineView(self)
        self.page = TomoPage(profile, self.view)
        self.page.setBackgroundColor(QColor(APP_BG[_scheme()]))
        self.view.setPage(self.page)
        self.page.titleChanged.connect(lambda title: self.setWindowTitle(title or "CC"))
        self.page.windowCloseRequested.connect(self.close)
        self.setCentralWidget(self.view)
        # 开在打开它的 CC 窗口所在的那块屏幕上（多屏时不跳到主屏幕）
        _place_default(self, window_size.SITE_DEFAULT, parent.frameGeometry() if parent is not None else None)
        self.page.setUrl(url)
        self.show()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event) -> None:
        self.view.setPage(None)
        self.page.deleteLater()
        super().closeEvent(event)


class _Loading(QWidget):
    """网页内核还没交出第一页时盖在网页区域上的加载状态（CC 图标 + 系统原生的进度条，不写字）。

    老电脑（2014 年前后的赛扬 / 奔腾、机械硬盘）冷启动网页内核要几十秒，原来这段时间只露出页面底色，看着像整片空白
    （11-08 办公室老 Acer 一体机）。第一次加载结束（成功或失败都算：失败时要露出网页内核自己的错误页）就收起，之后不再出现；
    画不出来的判断（render_safety）在加载结束 3 秒后才截图，那时它已经收起。"""

    def __init__(self, view: QWidget, icon) -> None:
        super().__init__(view)
        self.setAutoFillBackground(True)
        column = QVBoxLayout(self)
        column.setAlignment(Qt.AlignmentFlag.AlignCenter)
        column.setSpacing(16)
        mark = QLabel(self)
        mark.setPixmap(icon.pixmap(48, 48))
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        column.addWidget(mark, 0, Qt.AlignmentFlag.AlignCenter)
        self.bar = QProgressBar(self)
        self.bar.setRange(0, 0)            # 不知道要多久：来回走的那种
        self.bar.setTextVisible(False)
        self.bar.setFixedWidth(160)
        column.addWidget(self.bar, 0, Qt.AlignmentFlag.AlignCenter)
        view.installEventFilter(self)
        self.setGeometry(view.rect())
        self.raise_()

    def recolor(self, color: QColor) -> None:
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, color)
        self.setPalette(palette)

    def eventFilter(self, watched, event) -> bool:
        if watched is self.parent() and event.type() == QEvent.Type.Resize:
            self.setGeometry(watched.rect())
            self.raise_()
        return False

    def finish(self) -> None:
        self.parent().removeEventFilter(self)
        self.hide()
        self.deleteLater()


def _area(near: QRect | None = None) -> window_size.Rect:
    """屏幕可用区（去掉任务栏，逻辑像素）：``near`` 所在的那块屏幕，不在任何屏幕上 / 没给时用主屏幕。"""
    screen = QGuiApplication.screenAt(near.center()) if near is not None else None
    screen = screen or QGuiApplication.primaryScreen()
    g = screen.availableGeometry()
    return g.x(), g.y(), g.width(), g.height()


def _place_default(window: QMainWindow, want: tuple[int, int], near: QRect | None = None) -> None:
    """第一次打开的普通大小：最小值、默认大小按屏幕可用区定，在可用区里居中（window_size.py）；``near`` 给了就用它所在的屏幕。"""
    area = _area(near)
    window.setMinimumSize(*window_size.min_size(area))
    window.setGeometry(QRect(*window_size.default_rect(area, want)))


def _fit_restored(window: QMainWindow) -> None:
    """读回上次的窗口后：普通大小夹到最小值以上、可用区以内并挪进屏幕（换了小屏幕、上次被外部程序缩小过）。上次是最大化的，
    改的是「还原」后的那个大小，仍然最大化打开。"""
    maximized = bool(window.windowState() & Qt.WindowState.WindowMaximized)
    normal = window.normalGeometry() if maximized and window.normalGeometry().isValid() else window.geometry()
    area = _area(normal)
    window.setMinimumSize(*window_size.min_size(area))
    rect = (normal.x(), normal.y(), normal.width(), normal.height())
    fitted = window_size.fit_rect(rect, area)
    if fitted == rect:
        return
    if maximized:
        window.setWindowState(window.windowState() & ~Qt.WindowState.WindowMaximized)
    window.setGeometry(QRect(*fitted))
    if maximized:
        window.setWindowState(window.windowState() | Qt.WindowState.WindowMaximized)


RESIZE_MARGIN = 4    # 无边框窗口最外一圈能拉伸的宽度（像素，盖在网页上，不占网页的位置）
# 窗口底色 / 字色跟对话页一致（frontend/assistant/src/globals.css 的 --cc-bg-app / --cc-ink，浅 / 深各一个），登录页标题栏
# 与页面画出来之前的底色用它
APP_BG = {"light": "#fcfcfb", "dark": "#151515"}
APP_INK = {"light": "#0b0b0b", "dark": "#f0efec"}


def _scheme() -> str:
    try:
        return "dark" if QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark else "light"
    except AttributeError:
        return "light"


def _edges(widget: QWidget, pos: QPoint):
    """鼠标在窗口哪条边 / 哪个角上（拉伸用）。"""
    m, w, h = RESIZE_MARGIN, widget.width(), widget.height()
    edges = Qt.Edge(0)
    if pos.x() <= m:
        edges |= Qt.Edge.LeftEdge
    if pos.x() >= w - m:
        edges |= Qt.Edge.RightEdge
    if pos.y() <= m:
        edges |= Qt.Edge.TopEdge
    if pos.y() >= h - m:
        edges |= Qt.Edge.BottomEdge
    return edges


_CURSORS = {
    Qt.Edge.LeftEdge: Qt.CursorShape.SizeHorCursor, Qt.Edge.RightEdge: Qt.CursorShape.SizeHorCursor,
    Qt.Edge.TopEdge: Qt.CursorShape.SizeVerCursor, Qt.Edge.BottomEdge: Qt.CursorShape.SizeVerCursor,
    Qt.Edge.LeftEdge | Qt.Edge.TopEdge: Qt.CursorShape.SizeFDiagCursor,
    Qt.Edge.RightEdge | Qt.Edge.BottomEdge: Qt.CursorShape.SizeFDiagCursor,
    Qt.Edge.RightEdge | Qt.Edge.TopEdge: Qt.CursorShape.SizeBDiagCursor,
    Qt.Edge.LeftEdge | Qt.Edge.BottomEdge: Qt.CursorShape.SizeBDiagCursor,
}


class _Edges(QWidget):
    """盖在网页最外一圈上的透明拉伸边：鼠标在边上时给拉伸光标，按下交给系统拉伸（窗口没有系统边框）。

    网页铺满整个窗口、不给拉伸边让位置：让出来的那一圈网页画不到，开弹窗时遮罩盖不住它，四周留一圈亮边（用户 12-27）。
    中间用遮罩（mask）挖空，不挡网页的点击；最大化时没有拉伸边，收起。"""

    def __init__(self, window: "TomoWindow", over: QWidget) -> None:
        super().__init__(over)
        self._window = window
        self.setMouseTracking(True)
        over.installEventFilter(self)
        self._cover()

    def _cover(self) -> None:
        rect = self.parentWidget().rect()
        self.setGeometry(rect)
        m = RESIZE_MARGIN
        self.setMask(QRegion(rect).subtracted(QRegion(rect.adjusted(m, m, -m, -m))))
        self.raise_()

    def eventFilter(self, watched, event) -> bool:
        if watched is self.parent() and event.type() == QEvent.Type.Resize:
            self._cover()
        return False

    def mouseMoveEvent(self, event) -> None:
        self.setCursor(_CURSORS.get(_edges(self, event.position().toPoint()), Qt.CursorShape.ArrowCursor))

    def mousePressEvent(self, event) -> None:
        edges = _edges(self, event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and edges:
            self._window.windowHandle().startSystemResize(edges)


class _ChromeBar(QWidget):
    """登录页等非对话页上的简洁标题栏（对话页自己画标题栏，进了对话页这条就藏起来）。"""

    def __init__(self, window: "TomoWindow", icon) -> None:
        super().__init__(window)
        self._window = window
        self.setFixedHeight(36)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 0, 0, 0)
        row.setSpacing(8)
        mark = QLabel(self)
        mark.setPixmap(icon.pixmap(16, 16))
        row.addWidget(mark)
        self.title = QLabel("CC", self)
        row.addWidget(self.title)
        row.addStretch(1)
        self.buttons = []
        for glyph, action, name in (("\u2014", lambda: window.showMinimized(), "min"),
                                    ("\u2610", window.toggle_maximized, "max"),
                                    ("\u2715", window.close, "close")):
            button = QToolButton(self)
            button.setText(glyph)
            button.setObjectName(name)
            button.setFixedSize(46, 36)
            button.clicked.connect(action)
            row.addWidget(button)
            self.buttons.append(button)
        self.restyle()

    def restyle(self) -> None:
        scheme = _scheme()
        self.setStyleSheet(
            f"QWidget {{ background: {APP_BG[scheme]}; color: {APP_INK[scheme]}; }}"
            "QToolButton { border: none; font-size: 12px; }"
            "QToolButton:hover { background: rgba(127,127,127,0.18); }"
            "QToolButton#close:hover { background: #c42b1c; color: #ffffff; }")

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._window.windowHandle().startSystemMove()

    def mouseDoubleClickEvent(self, event) -> None:
        self._window.toggle_maximized()


class TomoWindow(QMainWindow):
    def __init__(self, *, lang: str, icon, notify, bridge=None, on_close=None) -> None:
        super().__init__()
        self.lang = lang
        self._notify = notify          # notify(title, body, on_click, tag="")
        self._watching = bridge.watching if bridge is not None else lambda: False   # 正在看另一台电脑的画面
        self._on_close = on_close      # 窗口藏起来以后（window_main 决定窗口进程什么时候退）
        self._pending_ask: str | None = None
        self._pending_settings: str | None = None
        self._ready = False            # 页面至少打开成功过一次（之后才把「打开对话」交给页面脚本）
        self._settings = QSettings("Pearnly", "Tomo")
        self.setWindowTitle("CC")
        self.setWindowIcon(icon)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)

        folder = APPDATA_DIR / "tomo"
        self.profile = QWebEngineProfile("tomo", self)
        self.profile.setPersistentStoragePath(str(folder / "web"))
        self.profile.setCachePath(str(folder / "cache"))
        self.profile.setHttpCacheMaximumSize(CACHE_MAX_BYTES)   # 不设时由网页内核按剩余磁盘自己定；超出的由内核删最久没用的
        self.profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
        # 网页的浏览器语言跟 Windows 的显示语言（不设时网页内核按 Qt 的本机区域设置，不一定是显示语言）：登录页按它显示，
        # 新电脑第一次登录后它就是对话页的语言（用户 2026-10-13，泰文系统的新电脑登录后不能变成账号里存的中文）
        accept = tomo_links.accept_language(QLocale.system().uiLanguages())
        if accept:
            self.profile.setHttpAcceptLanguage(accept)
        self.profile.setNotificationPresenter(self._present)
        self.profile.downloadRequested.connect(self._download)
        # 结果面板里的 PDF 用内置查看器显示：Qt 的 PDF 查看器要开插件才工作，不开就当成下载、预览一片空白
        # （2026-10-10 测试：图片、表格能预览，PDF 空白）
        for attribute in (QWebEngineSettings.WebAttribute.PluginsEnabled, QWebEngineSettings.WebAttribute.PdfViewerEnabled):
            self.profile.settings().setAttribute(attribute, True)

        self.view = QWebEngineView(self)
        self.page = TomoPage(self.profile, self.view)
        # 页面还没画出第一帧时（网页内核刚起、登录页 / 对话页还在路上）露出来的是页面底色：网页内核默认白色，打开窗口先白屏
        # 一两秒（教程问题第 9 条，10-20）。设成对话页的底色（跟随亮 / 暗），之后页面自己的底色接上，看不出切换
        self.page.setBackgroundColor(QColor(APP_BG[_scheme()]))
        self.view.setPage(self.page)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._context_menu)
        self.page.urlChanged.connect(self._remember)
        self.page.urlChanged.connect(self._chrome_for)
        self.page.loadFinished.connect(self._loaded)
        # 控制另一台电脑时工具栏上的「全屏」：不开这个设置，网页里 document.fullscreenEnabled 是 false，按钮不出（D-212）
        self.page.settings().setAttribute(QWebEngineSettings.WebAttribute.FullScreenSupportEnabled, True)
        self.page.fullScreenRequested.connect(self._full_screen)
        self._back_to_maximized = False   # 退出全屏后回到最大化还是普通大小
        self.loading: _Loading | None = _Loading(self.view, icon)
        self.frame = QWidget(self)
        column = QVBoxLayout(self.frame)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self.chrome = _ChromeBar(self, icon)
        column.addWidget(self.chrome)
        column.addWidget(self.view, 1)
        self.setCentralWidget(self.frame)
        self.edges = _Edges(self, self.frame)
        self._fit_frame()
        if bridge is not None:
            self.channel = QWebChannel(self.page)
            self.channel.registerObject("tomoDesktop", bridge)
            self.page.setWebChannel(self.channel)
            self.page.scripts().insert(_channel_script())
        self._shortcuts()

        # 先定最小值再读回：Qt 读回上次最大化的窗口时，「还原」后的大小只在这时一起按最小值夹住
        self.setMinimumSize(*window_size.min_size(_area()))
        if self.restoreGeometry(self._settings.value("geometry", b"")):
            _fit_restored(self)
        else:
            _place_default(self, window_size.MAIN_DEFAULT)
        self.page.setUrl(QUrl(tomo_links.resume_url(str(self._settings.value("last_url", "") or ""),
                                                    self._settings.value("last_entry", None))))

    def _shortcuts(self) -> None:
        for keys, action in (("Ctrl+N", lambda: self.ask("")), ("Ctrl+,", lambda: self.open_settings("")),
                             ("Ctrl+R", self.view.reload), ("Ctrl+=", lambda: self._zoom(0.1)),
                             ("Ctrl++", lambda: self._zoom(0.1)), ("Ctrl+-", lambda: self._zoom(-0.1)),
                             ("Ctrl+0", lambda: self._zoom(0))):
            QShortcut(QKeySequence(keys), self, activated=action)

    # ── 无边框窗口（页面画的标题栏经 tomo_bridge 调这里） ──
    def window_action(self, action: str, args: dict) -> dict:
        if action == "minimize":
            self.showMinimized()
        elif action == "maximize":
            self.toggle_maximized()
        elif action == "close":
            self.close()
        elif action == "move":
            self.windowHandle().startSystemMove()
        elif action == "zoom":
            step = int(args.get("step") or 0)
            self._zoom(0.1 * step if step else 0)
        elif action != "state":
            return {"ok": False}
        return {"ok": True, "maximized": self.isMaximized()}

    def toggle_maximized(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _full_screen(self, request) -> None:
        request.accept()
        if request.toggleOn():
            self._back_to_maximized = self.isMaximized()
            self.showFullScreen()
        elif self.isFullScreen():
            self._leave_full_screen()

    def _leave_full_screen(self) -> None:
        if self._back_to_maximized:
            self.showMaximized()
        else:
            self.showNormal()

    def event(self, event) -> bool:
        """正在看另一台电脑时，窗口自己的快捷键（Ctrl+R 刷新、Ctrl+N 新对话……）让给网页：按键要送到那台电脑，
        不然按 Ctrl+R 刷掉的是 CC 这一页，控制就断了。"""
        if event.type() == QEvent.Type.ShortcutOverride and self._watching():
            event.accept()
            return True
        return super().event(event)

    def _fit_frame(self) -> None:
        self.edges.setVisible(not (self.isMaximized() or self.isFullScreen()))
        palette = self.frame.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(APP_BG[_scheme()]))
        self.frame.setAutoFillBackground(True)
        self.frame.setPalette(palette)
        self.page.setBackgroundColor(QColor(APP_BG[_scheme()]))
        if self.loading is not None:
            self.loading.recolor(QColor(APP_BG[_scheme()]))
        self.chrome.restyle()

    def _chrome_for(self, url: QUrl) -> None:
        self.chrome.setVisible(not tomo_links.is_chat(url.toString()))

    def changeEvent(self, event) -> None:
        if event.type() in (QEvent.Type.WindowStateChange, QEvent.Type.ThemeChange, QEvent.Type.PaletteChange) \
                and hasattr(self, "chrome"):
            self._fit_frame()
        super().changeEvent(event)

    def _zoom(self, step: float) -> None:
        factor = 1.0 if not step else min(2.0, max(0.5, round(self.view.zoomFactor() + step, 2)))
        self.view.setZoomFactor(factor)
        self._settings.setValue("zoom", factor)

    def _context_menu(self, pos) -> None:
        """右键只留编辑类（剪切 / 复制 / 粘贴 / 全选 / 复制链接），不出「查看源码」「返回」这些浏览器项。"""
        request = self.view.lastContextMenuRequest()
        menu = self.view.createStandardContextMenu()
        keep = {self.page.action(a) for a in (QWebEnginePage.WebAction.Cut, QWebEnginePage.WebAction.Copy,
                                              QWebEnginePage.WebAction.Paste, QWebEnginePage.WebAction.SelectAll,
                                              QWebEnginePage.WebAction.CopyLinkToClipboard)}
        for action in menu.actions():
            if action not in keep and not action.isSeparator():
                menu.removeAction(action)
        if request is None or not any(a.isEnabled() and not a.isSeparator() for a in menu.actions()):
            return
        menu.exec(self.view.mapToGlobal(pos))

    # ── 打开 / 提问 ──
    def show_front(self) -> None:
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)   # 原来最大化、全屏的照旧
        self.show()
        self.raise_()
        self.activateWindow()

    def ask(self, text: str) -> None:
        """快捷输入条或「新对话」：拿到前面，开新对话（有文字就发出去）。"""
        self.show_front()
        if tomo_links.is_chat(self.page.url().toString()) and not self.page.isLoading():
            self.page.runJavaScript(tomo_links.ask_script(text))
        else:
            self._pending_ask = text   # 还在登录 / 加载：进了对话页再交过去

    def open_conversation(self, url: str, session: str = "") -> None:
        """托盘的对话提醒点开：拿到前面并打开那段对话或那一页（``session`` 是 ``tomo_links.open_target`` 的结果：对话编号、
        公司主档页 / 待处理的页内深链接，空 = 定时任务页）。对话页已在同一站点开着就交给页面（不重新加载），否则直接打开地址
        （刚建的窗口也一样，顶掉正在打开的上次页面）。"""
        self.show_front()
        current = self.page.url().toString()
        if self._ready and tomo_links.is_chat(current) and tomo_links.same_site(current, url) \
                and not self.page.isLoading():
            self.page.runJavaScript(tomo_links.open_script(session, url))
        else:
            self._pending_ask = self._pending_settings = None
            self.page.setUrl(QUrl(url))

    def open_settings(self, section: str = "") -> None:
        """托盘「连接与设置」/ Ctrl+,：拿到前面并打开对话页的设置（section 为空 = 常规）。"""
        self.show_front()
        script = "(function f(n){if(window.tomo&&window.tomo.settings){window.tomo.settings(%s);return}" \
                 "if(n>0)setTimeout(function(){f(n-1)},250)})(40)" % json.dumps(section or "")
        if tomo_links.is_chat(self.page.url().toString()) and not self.page.isLoading():
            self.page.runJavaScript(script)
        else:
            self._pending_settings = script

    def _loaded(self, ok: bool) -> None:
        if self.loading is not None:   # 第一次加载结束：收起加载状态（失败也收，露出网页内核的错误页）
            self.loading.finish()
            self.loading = None
        self._ready = self._ready or ok
        zoom = float(self._settings.value("zoom", 1.0) or 1.0)
        if abs(self.view.zoomFactor() - zoom) > 0.001:
            self.view.setZoomFactor(zoom)
        if ok and self._pending_ask is not None and tomo_links.is_chat(self.page.url().toString()):
            text, self._pending_ask = self._pending_ask, None
            self.page.runJavaScript(tomo_links.ask_script(text))
        if ok and self._pending_settings and tomo_links.is_chat(self.page.url().toString()):
            script, self._pending_settings = self._pending_settings, None
            self.page.runJavaScript(script)

    def _remember(self, url: QUrl) -> None:
        value = url.toString()
        if tomo_links.is_chat(value):
            # 连同当时的入口一起记：下次入口相同才回这一页（tomo_links.resume_url）
            self._settings.setValue("last_url", value)
            self._settings.setValue("last_entry", tomo_links.entry_url())

    def closeEvent(self, event) -> None:
        """关窗口：先藏起来（托盘进程里的 Express 推送照常），再交给 window_main 决定窗口进程何时退出；第一次关时提示一次
        CC 还在后台。"""
        self._remember_size()
        event.ignore()
        self.hide()
        if not self._settings.value("told_background", False, type=bool):
            self._settings.setValue("told_background", True)
            self._notify("CC", t("tomo_still_running", self.lang), self.show_front)
        if self._on_close is not None:
            self._on_close()

    def _remember_size(self) -> None:
        if self.isFullScreen():   # 不把全屏当成窗口大小记下，下次打开还是原来的大小；页面也一起退出全屏
            self._leave_full_screen()
            self.page.triggerAction(QWebEnginePage.WebAction.ExitFullScreen)
        self._settings.setValue("geometry", self.saveGeometry())

    def shutdown(self) -> None:
        self._remember_size()
        self.view.setPage(None)
        self.page.deleteLater()

    # ── 通知 / 下载 ──
    def _present(self, notification) -> None:
        self._last_notification = notification   # 留引用，点了才能回调网页

        def clicked(n=notification) -> None:
            self.show_front()
            n.click()

        # 带上网页通知的 tag：对话提醒（notice:<编号>）页面实时收到一次、文件夹同步又带来一次，托盘只弹一次
        log.info("网页通知：%s", str(notification.tag() or "")[:80])
        self._notify(notification.title() or "CC", notification.message(), clicked, tag=notification.tag())

    def _download(self, request: QWebEngineDownloadRequest) -> None:
        folder = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation) or Path.home())
        path = tomo_links.unique_path(folder, request.downloadFileName())
        request.setDownloadDirectory(str(path.parent))
        request.setDownloadFileName(path.name)
        request.accept()

        def finished(r=request, p=path) -> None:
            if r.state() == QWebEngineDownloadRequest.DownloadState.DownloadCompleted:
                self._notify("CC", t("tomo_downloaded", self.lang, name=p.name), Reveal(p))
            elif r.state() == QWebEngineDownloadRequest.DownloadState.DownloadInterrupted:
                log.warning("Tomo 下载中断：%s", r.interruptReasonString())

        request.isFinishedChanged.connect(finished)
