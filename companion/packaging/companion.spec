# -*- mode: python ; coding: utf-8 -*-
"""64 位主程序:PySide6 托盘 + Tomo 窗口(QtWebEngine)+ DBF 直写 + queue(httpx)· onedir · 无控制台窗。

2026-10-10 起打成文件夹(onedir):Tomo 窗口带网页内核(QtWebEngineProcess + 资源约两百 MB),
onefile 每次启动都要先解包到临时目录,打开慢;装进程序目录后直接启动。

DBF 直写 + 后台 CDX 索引重建即全部录入路径,无 GUI 自动化 → exclude pywinauto
(也免 64 位未装的 warn)。comtypes 只给云端 Express 连接窗口用(见下),随包带上、点「连接」才导入。从 repo 根跑:python -m PyInstaller packaging/companion.spec
"""

import os  # noqa: E402

# T7 防逆向:PEARNLY_OBF_DIR 指向 PyArmor 混淆输出(含 src/ + pyarmor_runtime)。
# 关键:源码 ".." 排在前 → PyInstaller 按【源码】静态分析抓全依赖(stdlib/PySide6/httpx/...);
# _obf 仅供 pyarmor_runtime。分析后再把 src.companion.* 的字节码换成混淆版(见下 swap)。
# 未设 → 纯源码构建(默认·单测/调试)。
_obf = os.environ.get("PEARNLY_OBF_DIR", "")
_use_obf = bool(_obf) and os.path.isdir(os.path.join(_obf, "src"))
_pathex = [".."]  # 始终纯【源码】分析(抓全依赖);混淆只在分析后替换字节码(见下 swap),
_hidden = ["httpx", "dbf"]  # 故不把 _obf 放 pathex(否则分析的是看不见 import 的混淆码)。
# Windows 应用通知(toast.py 用时才导入 windows_toasts)。winrt 的原生模块(.pyd)在运行时再导入 foundation /
# collections 等,静态分析看不见;hooks-contrib 也没有 winrt 的钩子,这里逐个列出。
_hidden += [
    "windows_toasts",
    "winrt._winrt",
    "winrt.runtime",
    "winrt.runtime._internals",
    "winrt.system",
    "winrt.windows.foundation",
    "winrt.windows.foundation.collections",
    "winrt.windows.data.xml.dom",
    "winrt.windows.ui.notifications",
    # Microsoft Store 版的开机自启(autostart.py 用 StartupTask,只在以包身份运行时导入)
    "winrt.windows.applicationmodel",
]

# 代录 Express（10-26，src/companion/express_operator）：领到代录单才按需导入（不代录零占用），静态分析看得见函数里的导入，
# 这里再逐个列一遍兜底；配方是数据文件（每种表单怎么录），随包放在模块旁边。只用 ctypes，排除名单不动。
_hidden += [f"src.companion.express_operator.{name}" for name in (
    "contract", "draft", "recipe", "desk", "win32_desk", "bg_desk", "echo_keys", "engine", "helper", "book", "precheck", "trail", "session",
    "credentials", "presence", "probe", "batch", "evidence", "host", "login_dialog", "scheduler", "menu", "payment", "payment_page", "program", "book_holders")]
_datas_operator = [("../src/companion/express_operator/recipes/*.json", "src/companion/express_operator/recipes")]
# 代录 MR.ERP 网页（ADR-026，src/companion/mrerp_operator）：同样按需导入；网页内核只在 --mrerp-desk 子进程里用（已在包里，
# 不加依赖）；配方是数据文件。
_hidden += [f"src.companion.mrerp_operator.{name}" for name in (
    "draft", "recipe", "web_desk", "web_driver", "session", "book", "engine", "presence", "host", "login")]
_datas_operator += [("../src/companion/mrerp_operator/recipes/*.json", "src/companion/mrerp_operator/recipes")]
# 云端 Express（src/companion/cloud_link）：设置页点「连接」才按需导入；连接窗口用 Windows 自带的远程桌面 ActiveX 控件，
# 由系统 ATL 宿主（atl.dll）承载、经 comtypes 做 IDispatch 与事件（ax_host.py），非脚本接口只用 ctypes。
# comtypes 只列用到的子模块（client / server / tools 不用）。
_hidden += ["comtypes", "comtypes.automation", "comtypes.connectionpoints"]
_hidden += [f"src.companion.cloud_link.{name}" for name in (
    "host", "window", "ax_host", "nonscriptable", "session", "reasons", "tunnel_relay", "tunnel_protocol", "cloud_package")]
# 云端那份 CC 的安装脚本：桥配对前把它连同 CC-Cloud.zip、cloud.json 放进隧道盘 cc\（cloud_link/cloud_package.py 在模块旁边找它）
_datas_operator += [("cloud_install.ps1", "src/companion/cloud_link")]
# 远程控制(ADR-030):CC 里看另一台电脑的画面用的解码库(remote_control/viewer.py 在模块旁边找它)与它的许可证
_hidden += [f"src.companion.remote_control.{name}" for name in ("component", "host", "line", "panel", "seal", "service_pipe", "viewer")]
_datas_operator += [("native/cc_remote_media.dll", "src/companion/remote_control"),
                    ("../remote-host/THIRD-PARTY-LICENSE.txt", "src/companion/remote_control")]

a = Analysis(
    ["launcher_companion.py"],
    pathex=_pathex,
    binaries=[],
    datas=[("../assets/cc.png", "assets"), ("../assets/pearnly.png", "assets")] + _datas_operator,  # 托盘/窗口图标(spec 相对路径=packaging/·故 ..)
    hiddenimports=_hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pywinauto",  # 无 GUI 自动化(DBF 直写 + 后台 CDX 索引)
        # T6 瘦身:cv2/numpy(~60MB)+ 纯模拟录入(RPA)/校准依赖 —— 直录(DBF)主路不用,
        # 已懒加载、启动不触发(故可排除);RPA 上线用另一套 build profile 重新 include。
        "cv2", "numpy", "pyautogui", "pytesseract", "mss",
        # 未用 Qt 模块(用到 QtCore/QtGui/QtWidgets、QtNetwork 本地管道,以及 Tomo 窗口的 QtWebEngine 及其依赖)
        "PySide6.Qt3DCore",
        "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets", "PySide6.QtCharts",
        "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtBluetooth", "PySide6.QtSensors",
        "PySide6.QtSerialPort", "PySide6.QtSvg", "PySide6.QtDesigner",
    ],
    noarchive=False,
)

if _use_obf:
    # 源码分析已抓全依赖;此处只把 src.companion.* 的源码字节码替换成 PyArmor 混淆版。
    # 模块名 src.companion.X 本身含 src → 路径基准用 _obf(非 _obf/src),否则 src/src 双重错位不命中。
    _patched = []
    for _m in a.pure:
        _name = _m[0]
        if _name == "src" or _name.startswith("src."):
            _parts = _name.split(".")
            _cand = os.path.join(_obf, *_parts) + ".py"
            _pkg = os.path.join(_obf, *_parts, "__init__.py")
            _osrc = _cand if os.path.exists(_cand) else (_pkg if os.path.exists(_pkg) else None)
            if _osrc:
                _patched.append((_name, _osrc, "PYMODULE"))
                continue
        _patched.append(_m)
    a.pure = _patched
    # 分析未见 pyarmor_runtime(混淆码后注入)→ 手动把运行时包打进 _MEIPASS(可 import 解密)。
    a.datas += Tree(os.path.join(_obf, "pyarmor_runtime_000000"), prefix="pyarmor_runtime_000000")

# 程序的名称信息（2026-10-12 改名 CC）：任务管理器、开机启动列表、文件属性里显示「CC」，不再是文件名 companion.exe。
# exe 文件名不改：已装的电脑自动更新时旧安装程序只会关掉 companion.exe，改名会出现两份、开机启动两次。
import re as _re  # noqa: E402
from PyInstaller.utils.win32.versioninfo import (  # noqa: E402
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

with open(os.path.join(SPECPATH, "..", "src", "companion", "version.py"), encoding="utf-8") as _f:
    _ver = _re.search(r'VERSION = "([0-9.]+)"', _f.read()).group(1)
_nums = tuple(int(x) for x in (_ver.split(".") + ["0", "0", "0"])[:4])
_version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=_nums, prodvers=_nums),
    kids=[
        StringFileInfo([StringTable("040904B0", [
            StringStruct("CompanyName", "Pearnly"),
            StringStruct("FileDescription", "CC"),
            StringStruct("FileVersion", _ver),
            StringStruct("InternalName", "CC"),
            StringStruct("OriginalFilename", "companion.exe"),
            StringStruct("ProductName", "CC"),
            StringStruct("ProductVersion", _ver),
        ])]),
        VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
    ],
)

# 瘦身（2027-01-02）：去掉 CC 用不到的 Qt 文件；规则、理由与打完包后的核对都在 slim.py
import sys as _sys  # noqa: E402

_sys.path.insert(0, SPECPATH)
import slim  # noqa: E402

a.binaries, a.datas = slim.keep(list(a.binaries), list(a.datas))

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="companion",
    icon="../assets/cc.ico",
    version=_version_info,  # 桌面/任务栏图标 = CC（各尺寸都带胡须，用户 2026-10-10 定）
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="companion",
)
