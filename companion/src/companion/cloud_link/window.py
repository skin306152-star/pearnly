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
from . import rdp
from .session import CloudSession, Snapshot

log = get_logger(__name__)

# 窗口标题（还没有四语词条；接进界面前登记进 companion i18n，这里先只留常量）
WINDOW_TITLE = "CC · 云端 Express 连接"
# 依次试的高级设置子对象：要 RedirectClipboard（第 6 版起）与 AuthenticationLevel（第 4 版起）
ADVANCED_SETTINGS = ("AdvancedSettings9", "AdvancedSettings8", "AdvancedSettings7", "AdvancedSettings6")

try:
    from PySide6.QtCore import QEvent as _QEvent
    from PySide6.QtCore import QTimer as _QTimer
    from PySide6.QtWidgets import QWidget as _QWidget
    # 屏幕缩放变了（拖到另一块屏；Qt 6.6 起有 DevicePixelRatioChange，旧版用 ScreenChangeInternal）
    _SCREEN_CHANGE = getattr(_QEvent.Type, "DevicePixelRatioChange", None) or getattr(_QEvent.Type, "ScreenChangeInternal")
except Exception:  # noqa: BLE001 - 没装 PySide6（云端精简包）：只是不能用
    _QTimer = None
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
    # 窗口可拉伸：控件开 SmartSizing，画面等比缩放、居中（False = 窗口固定一比一）
    smart_sizing: bool = False
    # 连接前显式设的远端缩放百分比（0 = 不设，按服务器默认）
    scale: int = 0
    color_depth: int = 16
    # 位图缓存（BitmapPersistence）：None = 不设，保持控件默认
    bitmap_persistence: Optional[bool] = None

    @classmethod
    def make(cls, *, host: str, port: int, user: str, domain: str, tunnel_drive: str,
             width: int = rdp.DEFAULT_WIDTH, height: int = rdp.DEFAULT_HEIGHT,
             smart_sizing: bool = False, scale: int = 0, color_depth: int = 16,
             bitmap_persistence: Optional[bool] = None) -> "ConnectParams":
        user, domain = rdp.split_account(domain + "\\" + user if domain else user)
        if not rdp.MIN_SIZE <= int(width) <= rdp.MAX_WIDTH or not rdp.MIN_SIZE <= int(height) <= rdp.MAX_HEIGHT:
            raise rdp.RdpValueError("size")
        if int(scale) and not 100 <= int(scale) <= 500:
            raise rdp.RdpValueError("scale")
        if int(color_depth) not in (15, 16, 24, 32):
            raise rdp.RdpValueError("color_depth")
        return cls(rdp.host(host), rdp.port(port), user, domain, rdp.drive(tunnel_drive), int(width), int(height),
                   bool(smart_sizing), int(scale), int(color_depth),
                   None if bitmap_persistence is None else bool(bitmap_persistence))


@dataclass(frozen=True)
class NonScriptable:
    """交给 ``nonscriptable`` 函数做的两项：开 CredSSP；驱动器只映射 ``drive`` 这一个盘（其余全部关掉）。"""

    enable_credssp: bool
    drive: str
    scale: int = 0   # 远端缩放百分比（0 = 不设）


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


def program_for_connect(pending: Optional[str], was_set: bool) -> Optional[str]:
    """这一次连接要写进控件的启动程序：有待用的（安装连接）就用它；没有、但上一次设过 → 空串（清掉，回到服务器默认）；
    都没有 → None（不碰控件这一项）。待用的只用一次，由调用方取走。"""
    if pending is not None:
        return pending
    return "" if was_set else None


def apply_settings(ax: Any, params: ConnectParams, password: str, *,
                   nonscriptable: Optional[Callable[[Any, NonScriptable], None]],
                   start_program: Optional[str] = None) -> None:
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
    _set(ax, "ColorDepth", params.color_depth)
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
    if params.bitmap_persistence is not None:
        # 控件两个版本的属性名不同（IMsTscAdvancedSettings 拼作 BitmapPeristence）：先试正确拼法，不认再试旧拼法
        value = 1 if params.bitmap_persistence else 0
        if not adv.setProperty("BitmapPersistence", value):
            _set(adv, "BitmapPeristence", value)
    if params.smart_sizing:
        _set(adv, "SmartSizing", True)        # 画面缩放到控件大小（只在本机缩放，会话分辨率不变）
    nonscriptable(ax, NonScriptable(enable_credssp=True, drive=params.tunnel_drive, scale=params.scale))
    if start_program is not None:
        set_start_program(ax, start_program)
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


def content_rect(client_w: int, client_h: int, remote_w: int, remote_h: int) -> tuple:
    """可拉伸窗口里控件子窗口的位置（物理像素 ``(x, y, 宽, 高)``）：按远程画面宽高比等比放进客户区、居中，余下留底色。"""
    client_w, client_h = max(1, int(client_w)), max(1, int(client_h))
    remote_w, remote_h = max(1, int(remote_w)), max(1, int(remote_h))
    if client_w * remote_h <= client_h * remote_w:      # 客户区更「高」：宽占满
        width, height = client_w, max(1, round(client_w * remote_h / remote_w))
    else:                                               # 客户区更「宽」：高占满
        width, height = max(1, round(client_h * remote_w / remote_h)), client_h
    return (client_w - width) // 2, (client_h - height) // 2, width, height


# 可拉伸窗口能缩到的最小逻辑尺寸
MIN_STRETCH = (320, 200)


class CloudWindow(_QWidget):  # type: ignore[misc,valid-type]
    """云端 Express 连接窗口。构造后调 :meth:`start` 以最小化显示并开始连接。

    ``password_provider``：每次起连接时调一次，回这次要用的密码（例如请人输入，或由上层从它自己的保管处取）。
    ``nonscriptable``：见模块说明。``on_change(snapshot, description)``：状态变了时通知上层（托盘、对话页）。
    ``host_factory``：建控件宿主（默认 ``ax_host.AxHost``；测试注入假的）。"""

    def __init__(self, params: ConnectParams, *, password_provider: Callable[[], str],
                 nonscriptable: Optional[Callable[[Any, NonScriptable], None]],
                 on_change: Optional[Callable[[Snapshot, str], None]] = None,
                 clock: Callable[[], float] = time.monotonic, icon: Any = None,
                 host_factory: Optional[Callable[..., Any]] = None):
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
        # 不改窗口底色：11-30 真机 1.12.28 探针加了黑底（setPalette + setAutoFillBackground）后 fixed / stretch 都全黑，
        # 1.12.27 原窗口正常；疑为顶层窗口铺底色盖住了控件画面，先回到原样
        if params.smart_sizing:
            # 可拉大、可最大化；开出来先是一比一大小（按物理像素）
            self.setMinimumSize(*MIN_STRETCH)
            self.resize(*fitted_size(params.width, params.height, float(self.devicePixelRatioF() or 1.0)))
        else:
            self._fit()
        self.session = CloudSession(self._open, self._close, clock)
        self.events = EventRouter(self.session,
                                  read_extended=lambda: self._control().property("ExtendedDisconnectReason"),
                                  describe=self._error_description, on_change=self._on_change)
        width, height = self._pixels()
        try:
            self._host = (host_factory or ax_host.AxHost)(int(self.winId()), width, height, router=self.events)
        except ax_host.AxUnavailable as error:
            raise WindowUnavailable(str(error)) from None
        self._timer = _QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._retry_due)
        # 下一次连接时远端启动的程序（段 ③ a 安装连接，只用一次：起连接时取走）；控件上设过的话下一次连接要清掉
        self._start_program: Optional[str] = None
        self._program_set = False
        self._reconnect = _QTimer(self)
        self._reconnect.setSingleShot(True)
        self._reconnect.timeout.connect(self._reconnect_due)

    # ---- 对外 ----
    def start(self) -> None:
        """最小化显示（任务栏有图标）并开始连接。"""
        self.showMinimized()
        self.connect_now()

    def start_idle(self) -> None:
        """最小化显示、先不连（首装：第一次连接由 :meth:`run_program_once` 带安装命令起）。"""
        self.showMinimized()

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
        """安装连接结束后回到平常的连接：还连着（程序没跑完）先断开，过 ``delay_ms`` 再连（这次不带启动程序，控件上的清掉）。"""
        self._start_program = None
        self.session.user_close()
        self._schedule()
        self._later(delay_ms)

    def _later(self, delay_ms: int) -> None:
        """过 ``delay_ms`` 再连：计时器挂在本窗口上（窗口关了、销毁了随之停，不会落到已删的对象上）。"""
        self._reconnect.start(int(delay_ms))

    def _reconnect_due(self) -> None:
        try:
            self.connect_now()
        except Exception as error:  # noqa: BLE001 - 设不进去：停在未连接，等人点「连接」
            log.info("云端 Express 再连没起来：%s", type(error).__name__)
            self._notify(self.session.snapshot(), "")

    # ---- 注入 session 的两个动作 ----
    def _open(self) -> None:
        control = self._control()
        password = self._password_provider()
        program = program_for_connect(self._start_program, self._program_set)
        self._start_program = None   # 只用一次：重连、下一次连接都不再带
        try:
            apply_settings(control, self._params, password, nonscriptable=self._nonscriptable, start_program=program)
            if program is not None:
                self._program_set = bool(program)
        finally:
            del password
            program = None
        control.call("Connect")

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

    def _client_pixels(self) -> tuple:
        ratio = float(self.devicePixelRatioF() or 1.0)
        return int(round(self.width() * ratio)), int(round(self.height() * ratio))

    def _layout(self) -> None:
        """控件子窗口摆放：可拉伸 → 等比居中；固定 → 远程分辨率一比一，放在左上角。"""
        host = getattr(self, "_host", None)   # 构造中途（宿主还没建好）的尺寸事件不管
        if host is None:
            return
        if self._params.smart_sizing:
            client_w, client_h = self._client_pixels()
            host.place(*content_rect(client_w, client_h, self._params.width, self._params.height))
        else:
            host.resize(*self._pixels())

    def _fit(self) -> None:
        """窗口大小贴合远程画面（11-28 用户：去掉四周灰边、不像画中画，点击准优先、不缩放）：逻辑尺寸 = 远程分辨率 ÷ 屏幕缩放，
        固定大小（不能拉大、不能最大化，拉大只会多出灰边）。以前按逻辑像素开 1280×800，150% 缩放的屏幕上窗口是 1920×1200
        物理像素、画面只有 1280×800。"""
        width, height = fitted_size(self._params.width, self._params.height, float(self.devicePixelRatioF() or 1.0))
        self.setFixedSize(width, height)

    def _error_description(self, disc_reason: int, extended: int) -> str:
        return str(self._control().call("GetErrorDescription", disc_reason, extended) or "")

    def _on_change(self, snapshot: Snapshot, description: str) -> None:
        if description:
            self.last_description = description
        self._schedule()
        self._notify(snapshot, description)

    def _schedule(self) -> None:
        wait = self.session.seconds_until_retry()
        if wait is None:
            self._timer.stop()
        else:
            self._timer.start(int(wait * 1000) + 50)

    def _retry_due(self) -> None:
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
        self._layout()

    def changeEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        """拖到缩放不同的另一块屏上：按新屏的缩放重新贴合。"""
        super().changeEvent(event)
        if getattr(self, "_params", None) is not None and event is not None and \
                getattr(event, "type", lambda: None)() == _SCREEN_CHANGE:
            if self._params.smart_sizing:
                self._layout()
            else:
                self._fit()

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt 命名
        """关窗 = 断开，不重连；随后退订控件事件、销毁控件。"""
        self._timer.stop()
        self._reconnect.stop()
        self._start_program = None
        self.session.user_close()
        self._host.close()
        self._notify(self.session.snapshot(), "")
        super().closeEvent(event)
