# -*- coding: utf-8 -*-
"""安装包瘦身（2027-01-02，用户 12-28 定）：打包时去掉 CC 用不到的 Qt 文件，并挡住「去多了」和「又变大了」。

PyInstaller 的 QtWebEngine 钩子把整套 QML、3D、图表、调试资源都带上：1.12.83 装好 609 MB、3,019 个文件，其中 2,800 多个没有任何在用的
程序引用。``companion.spec`` 在分析之后调 :func:`keep` 过滤；``release.ps1`` 打完包调本文件的命令行核对打出来的文件夹。

去掉的分两类：
- 固定名单（:func:`dropped`）：按用途一条条列，写明为什么用不到；
- Qt 的库与 PySide6 的模块（:func:`unreachable`）：从 CC 用的模块、留下的插件、网页内核进程出发逐个读 DLL 导入表，走不到的才去掉，
  不手写名单，升级 PySide6 后自动跟着变。

核对（:func:`problems`）：留下的每个文件要的库都还在；必需的文件都在；大小与文件数不超上限。只用标准库与 pefile（打包依赖里已有）。
"""
from __future__ import annotations

import ntpath
import os
import re
import sys
from pathlib import Path

# CC 直接 import 的 PySide6 模块，与它们在 C++ 里再 import 的 QtPrintSupport（tests/test_package_slim.py 拿源码核对）
MODULES = ("QtCore", "QtGui", "QtWidgets", "QtNetwork", "QtWebChannel", "QtWebEngineCore", "QtWebEngineWidgets", "QtPrintSupport")
# 网页内核自带的字（右键菜单、PDF 查看器）的语言包：只留四种的话包再小约 7 MB，等用户定；定了把这里改成 True
OUR_LOCALES_ONLY = False
LOCALES = ("en-US", "th", "zh-CN", "ja")

_RULES = (
    (r"PySide6/qml/", "没有 QML 界面"),
    (r"PySide6/translations/[^/]+\.qm$", "没有加载 Qt 自带的界面翻译"),
    (r"PySide6/resources/.*\.debug\.(pak|bin)$", "只给调试版内核用，正式版内核里没有这些名字"),
    (r"PySide6/resources/qtwebengine_devtools_resources\.pak$", "没有打开开发者工具的入口"),
    (r"PySide6/opengl32sw\.dll$", "画不出来时用的是 Direct3D 的软件绘制（render_safety.py），不走 OpenGL"),
    (r"PySide6/plugins/(qmltooling|position|platforminputcontexts|generic)/", "QML 调试、定位、虚拟键盘、特殊触摸屏，都没用到"),
    (r"PySide6/plugins/platforms/qdirect2d\.dll$", "另一套窗口后端，默认用 qwindows"),
    (r"PySide6/plugins/imageformats/qpdf\.dll$", "把 PDF 当图片读；对话页的 PDF 由网页内核显示"),
    (r"PySide6/plugins/tls/qopensslbackend\.dll$", "Qt 网络库只用来走本机管道，联网走 httpx 与网页内核"),
    (r"(^|/)lib(crypto|ssl)-3-x64\.dll$", "只给上一条的 Qt 插件用；Python 用的是 libcrypto-3.dll / libssl-3.dll"),
)
REQUIRED = (
    "PySide6/Qt6WebEngineCore.dll", "PySide6/QtWebEngineProcess.exe", "PySide6/plugins/platforms/qwindows.dll",
    "PySide6/resources/icudtl.dat", "PySide6/resources/qtwebengine_resources.pak",
    "PySide6/resources/qtwebengine_resources_100p.pak", "PySide6/resources/qtwebengine_resources_200p.pak",
    "PySide6/resources/v8_context_snapshot.bin",
) + tuple(f"PySide6/{name}.pyd" for name in MODULES) + tuple(f"PySide6/translations/qtwebengine_locales/{name}.pak" for name in LOCALES)
MAX_FILES = 260          # _internal 里瘦身后 208 个（只留四种语言包时 159 个）
MAX_UNPACKED_MB = 420    # 瘦身后 365 MB
MAX_INSTALLER_MB = 115   # 瘦身后约 103–107 MB


def _slash(name: str) -> str:
    return str(name).replace("\\", "/")


def dropped(name: str) -> str:
    """固定名单里要去掉的，回原因；要留的回空串。``name`` 是包里的路径（``PySide6/…``，斜杠方向不限）。"""
    path = _slash(name)
    for pattern, why in _RULES:
        if re.search(pattern, path):
            return why
    locale = re.search(r"PySide6/translations/qtwebengine_locales/([^/]+)\.pak$", path)
    if OUR_LOCALES_ONLY and locale and locale.group(1) not in LOCALES:
        return "只留泰、简中、英、日的内核语言包"
    return ""


def _is_program(name: str) -> bool:
    return name.lower().endswith((".dll", ".pyd", ".exe"))


def _can_drop(name: str) -> bool:
    """走不到就去掉的范围：只有 PySide6 文件夹最外层的 Qt 库与 PySide6 自己的模块。"""
    return bool(re.search(r"(^|/)PySide6/(Qt6[^/]*\.dll|Qt[^/]*\.pyd|pyside6qml[^/]*\.dll)$", _slash(name)))


def imports_of(path) -> list:
    """一个 PE 文件要的库名（小写，含延迟加载的）；不是 PE 就当没有。"""
    import pefile

    try:
        pe = pefile.PE(str(path), fast_load=True)
    except pefile.PEFormatError:
        return []
    try:
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
                                               pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"]])
        entries = list(getattr(pe, "DIRECTORY_ENTRY_IMPORT", [])) + list(getattr(pe, "DIRECTORY_ENTRY_DELAY_IMPORT", []))
        return [entry.dll.decode("ascii", "replace").lower() for entry in entries if entry.dll]
    finally:
        pe.close()


def unreachable(needs: dict) -> set:
    """``needs`` 是 {包里的路径: [要的库名]}。回 Qt 库与 PySide6 模块里从 CC 用到的那些出发走不到的。"""
    by_name: dict = {}
    for name in needs:
        by_name.setdefault(ntpath.basename(name).lower(), []).append(name)
    roots = {f"{module}.pyd".lower() for module in MODULES}
    todo = [name for name in needs if not _can_drop(name) or ntpath.basename(name).lower() in roots]
    seen = set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        for library in needs[name]:
            todo.extend(by_name.get(library, ()))
    return {name for name in needs if name not in seen}


def keep(binaries: list, datas: list) -> tuple:
    """PyInstaller 分析出的两张清单（每项 ``(包里的路径, 来源, 类型)``），回过滤后的两张。"""
    binaries = [item for item in binaries if not dropped(item[0])]
    datas = [item for item in datas if not dropped(item[0])]
    useless = unreachable({item[0]: imports_of(item[1]) for item in binaries + datas if _is_program(item[0])})
    print(f"slim: {len(useless)} Qt libraries are not reachable from what CC uses")
    return [item for item in binaries if item[0] not in useless], [item for item in datas if item[0] not in useless]


def problems(files: dict, needs: dict, installer: int = 0) -> list:
    """打出来的文件夹有没有问题。``files`` 是 {相对 _internal 的路径: 字节数}，``needs`` 同 :func:`unreachable`，``installer`` 是安装包字节数。"""
    found = []
    names = {_slash(name) for name in files}
    found += [f"missing: {name}" for name in REQUIRED if name not in names]
    found += [f"should have been dropped: {name}" for name in sorted(names) if dropped(name)]
    have = {ntpath.basename(name).lower() for name in files}
    for name, libraries in sorted(needs.items()):
        # Qt 与 PySide6 的库只可能来自包里；别的（系统库）包里没有是正常的
        found += [f"{_slash(name)} needs {library}, which is not in the package" for library in libraries
                  if re.match(r"(qt6|pyside6|shiboken6|libcrypto|libssl|python3)", library) and library not in have]
    found += [f"not used by anything: {_slash(name)}" for name in sorted(unreachable(needs))]
    total = sum(files.values()) / 1e6
    if len(files) > MAX_FILES:
        found.append(f"{len(files)} files, the limit is {MAX_FILES}")
    if total > MAX_UNPACKED_MB:
        found.append(f"{total:.0f} MB unpacked, the limit is {MAX_UNPACKED_MB}")
    if installer / 1e6 > MAX_INSTALLER_MB:
        found.append(f"installer is {installer / 1e6:.0f} MB, the limit is {MAX_INSTALLER_MB}")
    return found


def main(argv: list) -> int:
    if len(argv) != 2:
        print("usage: python packaging/slim.py dist/companion dist/CC-Setup.exe")
        return 2
    folder, setup = Path(argv[0]) / "_internal", Path(argv[1])
    # cloud-bundle 是测试构建随包带的云端包（release.ps1 -BundleCloud），正式包没有，不算进来
    files = {os.path.relpath(path, folder): path.stat().st_size for path in folder.rglob("*") if path.is_file()}
    needs = {name: imports_of(folder / name) for name in files if _is_program(name)}
    bundled = (Path(argv[0]) / "cloud-bundle").is_dir()
    size = setup.stat().st_size
    found = problems(files, needs, 0 if bundled else size)
    print(f"package: {len(files)} files, {sum(files.values()) / 1e6:.1f} MB unpacked, installer {size / 1e6:.1f} MB")
    for line in found:
        print(f"FAIL: {line}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
