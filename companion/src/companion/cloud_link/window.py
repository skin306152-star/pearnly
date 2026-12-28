# -*- coding: utf-8 -*-
"""云端 Express 连接窗口（只在 Windows 上用）：CC 自己的一个**可见**窗口，任务栏有图标，标题写明是云端 Express 连接，
默认最小化；人随时可以还原查看、随时关掉——关掉就是断开，不自动重开（用户 11-16）。

窗口里放 Windows 自带的远程桌面 ActiveX 控件，由 ``ax_host`` 用系统 ATL 宿主（atl.dll 的 ``AtlAxWin``）建在本窗口的
原生子窗口里（不用 ``QAxWidget``：它拿不到控件的 IUnknown，非脚本两项做不了，原因见 ``ax_host``）：
- 连接参数只经控件的正式属性给（``Server``、``UserName``、``Domain``、``AdvancedSettingsN`` 的 ``RDPPort`` /
  ``ClearTextPassword`` / 各项重定向 / ``AuthenticationLevel``，comtypes IDispatch 动态调用），不写、不打开 .rdp 文件；
- 控件自己弹的任何确认框（重定向确认、证书、会话争用……）照常弹给人看，本模块不去点；
- 断开、登录失败、被挤只看控件自己的事件（``OnConnected`` / ``OnLoginComplete`` / ``OnDisconnected`` /
  ``OnLogonError`` / ``OnFatalError``，加 ``ExtendedDisconnectReason`` 与 ``GetErrorDescription``），判定见 ``reasons``，
  状态与重连见 ``session``；控件自带的自动重连关掉，只由 ``session`` 一处决定重连。
- 密码：每次起连接时向注入的 ``password_provider`` 要一次，只经 ``ClearTextPassword`` 属性交给控件，随即丢掉局部变量；
  不写日志、不存成员变量。

驱动器只映射隧道盘、开网络级身份验证（CredSSP）这两项在控件的**非脚本接口**上（``IMsRdpClientNonScriptable3``
的 ``DriveCollection``、``EnableCredSspSupport``），IDispatch 够不着，由注入的 ``nonscriptable`` 函数拿控件的 IUnknown
按 vtable 做并读回核对（实现见 ``nonscriptable.for_widget``）；没给、没做成就不连（绝不退回「映射全部盘」）。

本模块与 ``ax_host`` / ``nonscriptable`` / comtypes 都只在打开云端连接时才导入（``host.start``）；CC 启动、空闲、托盘、
对话页都不导入（tests/test_cloud_lazy_import.py）。不是 Windows、没有 comtypes：导入本模块不报错，构造窗口时抛
:class:`WindowUnavailable`。
"""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from ..logger import get_logger
from . import own_session, rdp
from .session import CONNECT_SECONDS, CloudSession, Snapshot, State

log = get_logger(__name__)

# 窗口标题（还没有四语词条；接进界面前登记进 companion i18n，这里先只留常量）
WINDOW_TITLE = "CC · 云端 Express 连接"
# 依次试的高级设置子对象：要 RedirectClipboard（第 6 版起）与 AuthenticationLevel（第 4 版起）
ADVANCED_SETTINGS = ("AdvancedSettings9", "AdvancedSettings8", "AdvancedSettings7", "AdvancedSettings6")

try:
    from PySide6.QtCore import QEvent as _QEvent
    from PySide6.QtCore import QTimer as _QTimer
    from PySide6.QtCore import Signal as _Signal
    from PySide6.QtWidgets import QWidget as _QWidget
    # 屏幕缩放变了（拖到另一块屏；Qt 6.6 起有 DevicePixelRatioChange，旧版用 ScreenChangeInternal）
    _SCREEN_CHANGE = getattr(_QEvent.Type, "DevicePixelRatioChange", None) or getattr(_QEvent.Type, "ScreenChangeInternal")
except Exception:  # noqa: BLE001 - 没装 PySide6（云端精简包）：只是不能用
    _QTimer = None
    _Signal = None
    _QWidget = object  # type: ignore[assignment,misc]
    _SCREEN_CHANGE = None


class WindowUnavailable(RuntimeError):
    """这台电脑上建不了云端连接窗口（不是 Windows、没有 PySide6 / comtypes、控件建不出来）。"""


class ControlSettingError(RuntimeError):
    """控件某项属性设不进去（文本只带属性名，不带值）。设不全就不连。"""


class NonScriptableUnavailable(RuntimeError):
    """没有可用的非脚本接口设置（只映射隧道盘、CredSSP）。"""


def available() -> bool:
    """只看平台、PySide6 与 comtypes 是否装着（不导入 comtypes）。"""
    if sys.platform != "win32" or _QTimer is None:
        return False
    import importlib.util

    return importlib.util.find_spec("comtypes") is not None


@dataclass(frozen=True)
class ConnectParams:
    """一次连接的参数（不含密码）。构造时按 ``rdp`` 的规则校验。"""

    host: str
    port: int
    user: str
    domain: str
    tunnel_drive: str
    width: int = rdp.DEFAULT_WIDTH
    height: int = rdp.DEFAULT_HEIGHT

    @classmethod
    def make(cls, *, host: str, port: int, user: str, domain: str, tunnel_drive: str,
             width: int = rdp.DEFAULT_WIDTH, height: int = rdp.DEFAULT_HEIGHT) -> "ConnectParams":
        user, domain = rdp.split_account(domain + "\\" + user if domain else user)
        if not rdp.MIN_SIZE <= int(width) <= rdp.MAX_WIDTH or not rdp.MIN_SIZE <= int(height) <= rdp.MAX_HEIGHT:
            raise rdp.RdpValueError("size")
        return cls(rdp.host(host), rdp.port(port), user, domain, rdp.drive(tunnel_drive), int(width), int(height))


@dataclass(frozen=True)
class NonScriptable:
    """交给 ``nonscriptable`` 函数做的两项：开 CredSSP；驱动器只映射 ``drive`` 这一个盘（其余全部关掉）。"""

    enable_credssp: bool
    drive: str


def _set(obj: Any, name: str, value: Any) -> None:
    if obj is None or not obj.setProperty(name, value):
        raise ControlSettingError(name)


# 连接时启动的程序（``StartProgram`` / ``WorkDir``）所在的子对象，依次试（IMsRdpClientSecuredSettings 起都有这两项）
SECURED_SETTINGS = ("SecuredSettings3", "SecuredSettings2", "SecuredSettings")


def set_start_program(ax: Any, program: str) -> None:
    """连接时在远端启动的程序（段 ③ a 路径 A：云端会话没有桌面外壳也能把安装脚本跑起来；空串 = 清掉、回到服务器默认的外壳 /
    发布应用）。设不进去抛 :class:`ControlSettingError`。值里有一次性令牌：不进日志、不留引用。"""
    secured = None
    for name in SECURED_SETTINGS:
        secured = ax.querySubObject(name)
        if secured is not None:
            break
    if secured is None:
        raise ControlSettingError("SecuredSettings")
    _set(secured, "StartProgram", program)
    _set(secured, "WorkDir", "")


def set_remote_app(ax: Any) -> None:
    """连成 RemoteApp 类型的会话（没有桌面）。设不进去抛 :class:`ControlSettingError`。"""
    _set(ax.querySubObject("RemoteProgram"), "RemoteProgramMode", True)


def start_app(ax: Any, app: tuple) -> None:
    """在已经登录的 RemoteApp 会话里起一个程序：``app`` = (程序, 参数)，参数里的环境变量由主机展开。要登录成功以后才能调
    （ITSRemoteProgram::ServerStartProgram；只设 RemoteApplicationProgram 属性主机不会起，12-27 真机）。"""
    remote = ax.querySubObject("RemoteProgram")
    if remote is None:
        raise ControlSettingError("RemoteProgram")
    remote.call("ServerStartProgram", app[0], "", "", False, app[1], True)


def install_app(command: str) -> tuple:
    """安装命令（一行 PowerShell，含一次性令牌）→ RemoteApp 类型里要起的程序与参数。"""
    return own_session.APP[0], "/c " + command


def apply_settings(ax: Any, params: ConnectParams, password: str, *,
                   nonscriptable: Optional[Callable[[Any, NonScriptable], None]],
                   start_program: Optional[str] = None, remote_app: bool = False) -> None:
    """把参数写进控件（``ax`` 需有 ``setProperty`` / ``querySubObject``，即 ``ax_host.Control``）。任何一项设不进去就抛错、不连。
    ``start_program``：None 不碰；字符串（含空串 = 清掉上一次的）写进 :func:`set_start_program`。

    密码只进 ``ClearTextPassword``；本函数不记日志、不留引用。"""
    if not isinstance(password, str) or not password:
        raise ValueError("password")
    if nonscriptable is None:
        raise NonScriptableUnavailable("drive redirection / CredSSP")
    _set(ax, "Server", params.host)
    _set(ax, "UserName", params.user)
    _set(ax, "Domain", params.domain)
    _set(ax, "DesktopWidth", params.width)
    _set(ax, "DesktopHeight", params.height)
    _set(ax, "ColorDepth", 16)
    adv = None
    for name in ADVANCED_SETTINGS:
        adv = ax.querySubObject(name)
        if adv is not None:
            break
    if adv is None:
        raise ControlSettingError("AdvancedSettings")
    _set(adv, "RDPPort", params.port)
    _set(adv, "AuthenticationLevel", 0)       # 同 .rdp 的 authentication level:i:0（11-15 实测，同 TSplus）
    _set(adv, "EnableAutoReconnect", False)   # 重连只由 session 决定
    _set(adv, "RedirectClipboard", False)
    _set(adv, "RedirectPrinters", False)
    _set(adv, "RedirectPorts", False)
    _set(adv, "RedirectSmartCards", False)
    _set(adv, "RedirectDrives", False)        # 不整体映射；隧道盘由 nonscriptable 在 DriveCollection 里单独打开
    nonscriptable(ax, NonScriptable(enable_credssp=True, drive=params.tunnel_drive))
    if start_program is not None:
        set_start_program(ax, start_program)
    if remote_app:
        set_remote_app(ax)
    _set(adv, "ClearTextPassword", password)


class EventRouter:
    """控件事件 → ``CloudSession``（不依赖 Qt，便于在非 Windows 上测）。

    ``read_extended``：当场读控件的 ``ExtendedDisconnectReason``；``describe``：控件的 ``GetErrorDescription``，
    结果只交给 ``on_change``（给界面显示），不进日志（系统文案里可能带主机名）。"""

    def __init__(self, session: CloudSession, *, read_extended: Callable[[], int],
                 describe: Callable[[int, int], str], on_change: Callable[[Snapshot, str], None]):
        self._session = session
        self._read_extended = read_extended
        self._describe = describe
        self._on_change = on_change

    def _changed(self, description: str = "") -> None:
        self._on_change(self._session.snapshot(), description)

    def on_connecting(self) -> None:
        self._changed()

    def on_connected(self) -> None:
        self._session.on_connected()
        self._changed()

    def on_login_complete(self) -> None:
        self._session.on_login_complete()
        log.info("云端 Express 已登录")
        self._changed()

    def on_disconnected(self, disc_reason: int) -> None:
        try:
            extended = int(self._read_extended() or 0)
        except Exception:  # noqa: BLE001 - 读不到扩展原因就按 0
            extended = 0
        outcome = self._session.on_disconnected(int(disc_reason), extended)
        try:
            description = str(self._describe(int(disc_reason), extended) or "")
        except Exception:  # noqa: BLE001
            description = ""
        log.info("云端 Express 断开：%s → %s", self._session.snapshot().last_reason or f"{disc_reason}/{extended}",
                 outcome.value)
        self._changed(description)

    def on_logon_error(self, code: int) -> None:
        self._session.on_logon_error(int(code))
        log.info("云端 Express 登录事件 %d", int(code))
        self._changed()

    def on_fatal_error(self, code: int) -> None:
        self._session.on_fatal_error(int(code))
        log.info("云端 Express 控件出错 %d", int(code))
        self._changed()


def fitted_size(width: int, height: int, ratio: float) -> tuple:
    """远程画面 ``width × height`` 物理像素在缩放 ``ratio`` 的屏幕上要多大的逻辑窗口（向上取整，至多多出 1 个物理像素）。"""
    import math

    ratio = ratio if ratio and ratio > 0 else 1.0
    return max(1, math.ceil(int(width) / ratio)), max(1, math.ceil(int(height) / ratio))


HOLD_MS = 10_000   # 会计在本机用着时，隔这么久再看一次


class CloudWindow(_QWidget):  # type: ignore[misc,valid-type]
    """云端 Express 连接窗口。构造后调 :meth:`start` 以最小化显示并开始连接。

    ``password_provider``：每次起连接时调一次，回这次要用的密码（例如请人输入，或由上层从它自己的保管处取）。
    ``nonscriptable``：见模块说明。``on_change(snapshot, description)``：状态变了时通知上层（托盘、对话页）。
    ``host_factory``：建控件宿主（默认 ``ax_host.AxHost``；测试注入假的）。``hidden``：连接放到看不见的后台画面进程里。"""

    ran = _Signal(object) if _Signal is not None else None   # 别的线程把一件事排到界面线程做

    def __init__(self, params: ConnectParams, *, password_provider: Callable[[], str],
                 nonscriptable: Optional[Callable[[Any, NonScriptable], None]],
                 on_change: Optional[Callable[[Snapshot, str], None]] = None,
                 clock: Callable[[], float] = time.monotonic, icon: Any = None,
                 host_factory: Optional[Callable[..., Any]] = None, hidden: bool = False):
        if not available():
            raise WindowUnavailable("cloud Express window needs Windows with PySide6 and comtypes")
        super().__init__()
        from . import ax_host

        self._params = params
        self._password_provider = password_provider
        self._nonscriptable = nonscriptable
        self._notify = on_change or (lambda snapshot, description: None)
        self.last_description = ""
        self.setWindowTitle(WINDOW_TITLE)
        if icon is None:
            from ..gui_icon import pearnly_icon
            icon = pearnly_icon()
        self.setWindowIcon(icon)
        self._fit()
        # CC 自己的 RemoteApp 会话：连接在后台画面进程里（``screen``），这个窗口从不显示，只用它的计时器与事件循环
        self.hidden = bool(hidden)
        if self.hidden and host_factory is None:
            from . import screen

            host_factory = lambda parent, w, h, router: screen.ScreenHost(parent, w, h, router=router, post=self.ran.emit)  # noqa: E731
            self._nonscriptable = screen.nonscriptable
        if _Signal is not None:
            self.ran.connect(lambda action: action())
        self.session = CloudSession(self._open, self._close, clock)
        self.session.keep = self.hidden
        self.events = EventRouter(self.session,
                                  # 后台画面的随事件一起交来：进程没了时不能为了问原因再拉起一个
                                  read_extended=lambda: self._host.last[0] if self.hidden else self._control().property("ExtendedDisconnectReason"),
                                  describe=self._error_description, on_change=self._on_change)
        width, height = self._pixels()
        try:
            self._host = (host_factory or ax_host.AxHost)(int(self.winId()), width, height, router=self.events)
        except ax_host.AxUnavailable as error:
            raise WindowUnavailable(str(error)) from None
        self._timer = _QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._retry_due)
        # 下一次连接时远端启动的程序（段 ③ a 安装连接，只用一次：起连接时取走；平常回到 CC 自己的会话）
        self._start_program: Optional[str] = None
        self.install_connection = False     # 最近一次起的连接带没带安装命令（自动重试的不带）
        self._app: Optional[tuple] = None   # 这次登录上以后要在 RemoteApp 会话里起的程序
        self._reconnect = _QTimer(self)
        self._reconnect.setSingleShot(True)
        self._reconnect.timeout.connect(self._reconnect_due)
        # 「正在连接」的总超时（session.CONNECT_SECONDS）：每次起连接时开，到点问 session 一次
        self._deadline = _QTimer(self)
        self._deadline.setSingleShot(True)
        self._deadline.timeout.connect(self._connect_due)
        # 断线后到了重连时刻先问一句：本机有别的程序正连着这台主机（会计在用）就过一会儿再看（host 接上 busy_here）
        self.hold: Callable[[], bool] = lambda: False
        self.own_program: Callable[[], str] = lambda: own_session.program(1)   # 兜底桌面会话的启动程序（host 接上，带现在的编号）

    # ---- 对外 ----
    def start(self) -> None:
        """最小化显示（任务栏有图标）并开始连接；后台画面的不显示，起不来就过一会儿再试。"""
        if self.hidden:
            self._attempt(self.connect_now)
            return
        self.showMinimized()
        self.connect_now()

    def start_idle(self) -> None:
        """最小化显示、先不连（首装：第一次连接由 :meth:`run_program_once` 带安装命令起）。"""
        if not self.hidden:
            self.showMinimized()

    def _attempt(self, action: Callable[[], Any]) -> None:
        """后台画面：这一次没连起来（子进程没起来、属性设不进）按断线算，照常退避重试，不停下来等人。"""
        try:
            action()
        except Exception as error:  # noqa: BLE001
            log.info("云端连接没起来，过一会儿再试：%s", type(error).__name__)
            self._schedule()   # 会话已按断线排好下一次（CloudSession.keep）
            self._notify(self.session.snapshot(), "")

    def connect_now(self) -> bool:
        """人点「连接」：停住 / 等重连时也立刻连。"""
        return self.session.connect()

    def disconnect_now(self) -> None:
        """人点「断开」：断开、不重连，窗口留着。"""
        self.session.user_close()
        self._schedule()

    def run_program_once(self, program: str, delay_ms: int = 3000) -> None:
        """段 ③ a 路径 A：断开当前连接，过 ``delay_ms`` 再连一次、这一次让远端登录后直接跑 ``program``（不经桌面外壳、不发键，
        窗口保持原来的最小化 / 位置，不抢前台）。程序跑完会话随之注销；之后由调用方 :meth:`connect_now` 回到平常的连接。"""
        self.session.user_close()
        self._schedule()
        self._start_program = str(program)
        self._later(delay_ms)

    def resume(self, delay_ms: int = 3000) -> None:
        """安装连接结束后回到平常的连接：还连着（程序没跑完）先断开，过 ``delay_ms`` 再连（这次带回 CC 自己会话的那一串）。"""
        self._start_program = None
        self.session.user_close()
        self._schedule()
        self._later(delay_ms)

    def _later(self, delay_ms: int) -> None:
        """过 ``delay_ms`` 再连：计时器挂在本窗口上（窗口关了、销毁了随之停，不会落到已删的对象上）。"""
        self._reconnect.start(int(delay_ms))

    def _again(self) -> None:
        """程序自己再连（``CloudSession.reconnect``）：正因说不清在等的不提前，照原定时刻等。"""
        if not self.session.reconnect():
            self._schedule()
            self._notify(self.session.snapshot(), "")

    def _reconnect_due(self) -> None:
        if self.hidden:
            self._attempt(self._again)
            return
        try:
            self._again()
        except Exception as error:  # noqa: BLE001 - 设不进去：停在未连接，等人点「连接」
            log.info("云端 Express 再连没起来：%s", type(error).__name__)
            self._notify(self.session.snapshot(), "")

    # ---- 注入 session 的两个动作 ----
    def _open(self) -> None:
        control = self._control()
        password = self._password_provider()
        self.install_connection = self._start_program is not None
        install, self._start_program = self._start_program, None   # 安装命令只用一次：重连、下一次连接都回到 CC 自己的会话
        try:
            if self.hidden:
                self._app = own_session.APP if install is None else install_app(install)
                apply_settings(control, self._params, password, nonscriptable=self._nonscriptable, remote_app=True)
            else:
                apply_settings(control, self._params, password, nonscriptable=self._nonscriptable,
                               start_program=self.own_program() if install is None else install)
        finally:
            del password
            install = None
        control.call("Connect")
        self._deadline.start(int(CONNECT_SECONDS * 1000) + 500)

    def _connect_due(self) -> None:
        """连接总超时到点：还在「正在连接」就关掉这次连接（停住还是再试由 session 定），通知上层。"""
        progress = self.session.progress
        if self.session.connect_overdue():
            snapshot = self.session.snapshot()
            log.info("云端 Express 连接超时（%d 秒没有登录完成也没有断开）· %s → %s 再试=%s 秒", CONNECT_SECONDS, progress,
                     snapshot.state.value, int(self.session.seconds_until_retry() or 0) or "-")
            self._on_change(snapshot, "")

    def _close(self) -> None:
        control = self._host.control
        if control is None:
            return
        try:
            if int(control.property("Connected") or 0):
                control.call("Disconnect")
        except Exception:  # noqa: BLE001 - 控件已经不在了
            pass

    # ---- 内部 ----
    def _control(self) -> Any:
        control = self._host.control
        if control is None:
            raise WindowUnavailable("control closed")
        return control

    def _pixels(self) -> tuple:
        """远程画面的物理像素：始终是远程桌面分辨率本身（一比一，不缩放：代录按坐标点，点击要准）。"""
        return max(1, int(self._params.width)), max(1, int(self._params.height))

    def _fit(self) -> None:
        """窗口大小贴合远程画面（11-28 用户：去掉四周灰边、不像画中画，点击准优先、不缩放）：逻辑尺寸 = 远程分辨率 ÷ 屏幕缩放，
        固定大小（不能拉大、不能最大化，拉大只会多出灰边）。以前按逻辑像素开 1280×800，150% 缩放的屏幕上窗口是 1920×1200
        物理像素、画面只有 1280×800。"""
        width, height = fitted_size(self._params.width, self._params.height, float(self.devicePixelRatioF() or 1.0))
        self.setFixedSize(width, height)

    def _error_description(self, disc_reason: int, extended: int) -> str:
        if self.hidden:
            return self._host.last[1]
        return str(self._control().call("GetErrorDescription", disc_reason, extended) or "")

    def _on_change(self, snapshot: Snapshot, description: str) -> None:
        if description:
            self.last_description = description
        self._schedule()
        if snapshot.state is not State.CONNECTING:
            self._deadline.stop()
        app, self._app = (self._app, None) if snapshot.state is State.CONNECTED else (None, self._app)
        if app is not None:   # 每次登录上都起一次：云端 CC 还在跑的话，多起的那份由单实例锁挡掉、自己退出
            try:
                start_app(self._control(), app)
            except Exception as error:  # noqa: BLE001 - 没起来：云端一直没回音，上层换兜底
                log.info("云端程序没能起：%s", type(error).__name__)
        self._notify(snapshot, description)

    def _schedule(self) -> None:
        wait = self.session.seconds_until_retry()
        if wait is None:
            self._timer.stop()
        else:
            self._timer.start(int(wait * 1000) + 50)

    def _retry_due(self) -> None:
        if self.hold():
            self._timer.start(HOLD_MS)
            return
        if self.hidden:
            self._attempt(self.session.tick)
            if self.session.seconds_until_retry() is not None:
                self._schedule()
            return
        try:
            started = self.session.tick()
        except Exception as error:  # noqa: BLE001 - 设不进去：停在未连接，等人点「连接」
            log.info("云端 Express 重连没起来：%s", type(error).__name__)
            self._notify(self.session.snapshot(), "")
            return
        if not started:
            self._schedule()

    def resizeEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        host = getattr(self, "_host", None)   # 构造中途（宿主还没建好）的尺寸事件不管
        if host is not None:
            host.resize(*self._pixels())

    def changeEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        """拖到缩放不同的另一块屏上：按新屏的缩放重新贴合。"""
        super().changeEvent(event)
        if getattr(self, "_params", None) is not None and event is not None and \
                getattr(event, "type", lambda: None)() == _SCREEN_CHANGE:
            self._fit()

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        """关窗 = 断开，不重连；随后退订控件事件、销毁控件。"""
        self._timer.stop()
        self._reconnect.stop()
        self._deadline.stop()
        self._start_program = None
        self.session.user_close()
        self._host.close()
        self._notify(self.session.snapshot(), "")
        super().closeEvent(event)
