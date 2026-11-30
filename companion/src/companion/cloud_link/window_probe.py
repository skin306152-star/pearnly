# -*- coding: utf-8 -*-
"""云端连接窗口尺寸试验的本机开关（只为真机矩阵，见 docs/work/2026-11-30-cloud-window-size-evaluation.md）。

开关是一个本机文件 ``%APPDATA%\\Pearnly\\cloud_window_probe.json``（没有就用默认），只在打开云端连接时读一次，不做界面::

    {"mode": "stretch", "size": [1920, 1080], "suppress_when_minimized": false}

- ``mode``：
  - ``stretch``（默认，路线甲）：会话 1280×800 不变；窗口可拉大、可最大化，画面按 SmartSizing 等比缩放、居中，四周留黑底；
  - ``fixed``（对照，原来的做法）：窗口固定为远程分辨率一比一，不能拉大；
  - ``screen``（路线乙）：会话分辨率取本机主屏物理像素（下限 1280×768、上限 3840×2160），远端缩放固定 100%（96 DPI），
    连接期间不变；窗口同 ``stretch`` 可拉大拉小。
- ``size``：只为试验：直接指定会话宽高（任何模式都生效，按控件允许范围夹住），用来测四档分辨率。
- ``color_depth``：16 / 24 / 32（不写 = 原来的 16）；``bitmap_persistence``：true / false（不写 = 不设，控件默认）。11-30 黑屏判因用。
- ``suppress_when_minimized``：``true`` 时连接前写当前用户的
  ``HKCU\\Software\\Microsoft\\Terminal Server Client\\RemoteDesktop_SuppressWhenMinimized = 2``（远程桌面客户端最小化时不停画）；
  默认 ``false``，什么都不写（已写过的不会被删，删用 ``reg delete``，见真机步骤）。

纯函数（:func:`parse`、:func:`session_size`）不依赖 Windows 与 Qt，便于在任何平台上测。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Tuple

from ..logger import get_logger
from . import rdp

log = get_logger(__name__)

FILE_NAME = "cloud_window_probe.json"
MODES = ("stretch", "fixed", "screen")
DEFAULT_MODE = "stretch"
SCREEN_MIN = (1280, 768)
SCALE_PERCENT = 100   # 远端缩放 100% = 96 DPI
REG_KEY = r"Software\Microsoft\Terminal Server Client"
REG_VALUE = "RemoteDesktop_SuppressWhenMinimized"
MAX_FILE = 4096
COLOR_DEPTHS = (16, 24, 32)


@dataclass(frozen=True)
class ProbeConfig:
    mode: str = DEFAULT_MODE
    size: Optional[Tuple[int, int]] = None
    suppress_when_minimized: bool = False
    # 色深（16 / 24 / 32）：None = 原来的 16；位图缓存（BitmapPersistence）：None = 不设，保持控件默认（11-30 黑屏判因）
    color_depth: Optional[int] = None
    bitmap_persistence: Optional[bool] = None

    @property
    def smart_sizing(self) -> bool:
        """窗口可拉伸（SmartSizing + 等比居中）。"""
        return self.mode != "fixed"

    @property
    def scale(self) -> int:
        """连接前显式设的远端缩放百分比；0 = 不设（保持原来的做法）。"""
        return SCALE_PERCENT if self.mode == "screen" else 0


def parse(data: Any) -> ProbeConfig:
    """文件内容（已解析的 JSON）→ 配置；认不出的项按默认，不抛错。"""
    if not isinstance(data, dict):
        return ProbeConfig()
    mode = str(data.get("mode") or DEFAULT_MODE).strip().lower()
    if mode not in MODES:
        mode = DEFAULT_MODE
    size = None
    raw = data.get("size")
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        try:
            size = (int(raw[0]), int(raw[1]))
        except (TypeError, ValueError):
            size = None
    depth = data.get("color_depth")
    depth = depth if type(depth) is int and depth in COLOR_DEPTHS else None
    cache = data.get("bitmap_persistence")
    cache = cache if type(cache) is bool else None
    return ProbeConfig(mode=mode, size=size, suppress_when_minimized=data.get("suppress_when_minimized") is True,
                       color_depth=depth, bitmap_persistence=cache)


def config_path() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home()) / "Pearnly" / FILE_NAME


def load(path: Optional[Path] = None) -> ProbeConfig:
    """读本机开关文件；没有、太大、读不了、不是 JSON 都回默认。"""
    path = path or config_path()
    try:
        if not path.is_file() or path.stat().st_size > MAX_FILE:
            return ProbeConfig()
        return parse(json.loads(path.read_text(encoding="utf-8-sig")))
    except (OSError, ValueError):
        return ProbeConfig()


def _clamp(width: int, height: int, low: Tuple[int, int]) -> Tuple[int, int]:
    return (min(max(int(width), low[0]), rdp.MAX_WIDTH), min(max(int(height), low[1]), rdp.MAX_HEIGHT))


def session_size(config: ProbeConfig, screen: Optional[Tuple[int, int]]) -> Tuple[int, int]:
    """这次连接的会话宽高（物理像素）：指定了 ``size`` 用它（夹在控件允许范围内）；``screen`` 模式用本机主屏
    （夹在 1280×768 – 3840×2160），拿不到屏幕时用默认；其余模式用默认 1280×800。"""
    if config.size is not None:
        return _clamp(config.size[0], config.size[1], (rdp.MIN_SIZE, rdp.MIN_SIZE))
    if config.mode == "screen" and screen and screen[0] > 0 and screen[1] > 0:
        return _clamp(screen[0], screen[1], SCREEN_MIN)
    return rdp.DEFAULT_WIDTH, rdp.DEFAULT_HEIGHT


def screen_pixels() -> Optional[Tuple[int, int]]:
    """本机主屏的物理像素（Qt 逻辑尺寸 × 缩放）；没有 Qt 界面时回 None。"""
    try:
        from PySide6.QtGui import QGuiApplication

        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return None
        ratio = float(screen.devicePixelRatio() or 1.0)
        size = screen.size()
        return int(round(size.width() * ratio)), int(round(size.height() * ratio))
    except Exception:  # noqa: BLE001 - 拿不到就按默认
        return None


def _write_registry() -> None:
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, REG_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, REG_VALUE, 0, winreg.REG_DWORD, 2)


def apply_registry(config: ProbeConfig, write: Optional[Callable[[], None]] = None) -> bool:
    """只在开关为真时写注册表（回写没写）；写失败记日志、不挡连接。"""
    if not config.suppress_when_minimized:
        return False
    try:
        (write or _write_registry)()
        return True
    except Exception as error:  # noqa: BLE001
        log.info("云端窗口试验：%s 没写上：%s", REG_VALUE, type(error).__name__)
        return False
