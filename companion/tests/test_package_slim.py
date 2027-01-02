# -*- coding: utf-8 -*-
"""安装包瘦身的规则（packaging/slim.py）：在用的不被去掉、去多了会报、启动检查真看页面画没画出来。"""
import importlib.util
import re
from pathlib import Path

import pytest

COMPANION = Path(__file__).resolve().parent.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(name, COMPANION / "packaging" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


slim = _load("slim")
NEEDS = {
    "PySide6\\QtCore.pyd": ["qt6core.dll"],
    "PySide6\\QtWebEngineCore.pyd": ["qt6webenginecore.dll"],
    "PySide6\\Qt6WebEngineCore.dll": ["qt6quick.dll", "kernel32.dll"],
    "PySide6\\Qt6Quick.dll": ["qt6core.dll"],
    "PySide6\\Qt6Core.dll": [],
    "PySide6\\QtQuick.pyd": ["qt6quick.dll"],
    "PySide6\\Qt6Charts.dll": ["qt6core.dll"],
    "PySide6\\Qt6ChartsQml.dll": ["qt6charts.dll"],
}


def _whole_package():
    files = {name.replace("/", "\\"): 1000 for name in slim.REQUIRED}
    needs = {name: [] for name in files if slim._is_program(name)}
    needs["PySide6\\QtWebEngineCore.pyd"] = ["qt6webenginecore.dll"]
    return files, needs


def test_every_pyside_module_the_source_imports_is_kept():
    used = set()
    for folder in ("src", "packaging"):
        for path in (COMPANION / folder).rglob("*.py"):
            used |= set(re.findall(r"^\s*(?:from|import) PySide6\.(\w+)", path.read_text(encoding="utf-8"), re.M))
    assert used and used <= set(slim.MODULES), used - set(slim.MODULES)


def test_qt_libraries_nothing_reaches_are_dropped_and_indirect_ones_stay():
    assert slim.unreachable(NEEDS) == {"PySide6\\QtQuick.pyd", "PySide6\\Qt6Charts.dll", "PySide6\\Qt6ChartsQml.dll"}


def test_only_qt_files_are_ever_dropped_for_being_unreachable():
    assert slim.unreachable({"_ssl.pyd": [], "PySide6\\MSVCP140.dll": [], "PySide6\\plugins\\styles\\qmodernwindowsstyle.dll": [],
                             "PySide6\\QtWebEngineProcess.exe": []}) == set()


@pytest.mark.parametrize("name", [*slim.REQUIRED, "libcrypto-3.dll", "libssl-3.dll", "PySide6\\plugins\\tls\\qschannelbackend.dll",
                                  "PySide6\\plugins\\imageformats\\qjpeg.dll", "src\\companion\\remote_control\\cc_remote_media.dll"])
def test_what_cc_needs_is_not_on_the_fixed_list(name):
    assert slim.dropped(name) == ""


@pytest.mark.parametrize("name", ["PySide6\\qml\\QtQuick\\qmldir", "PySide6/translations/qt_th.qm", "libcrypto-3-x64.dll",
                                  "PySide6\\resources\\qtwebengine_devtools_resources.debug.pak", "PySide6\\opengl32sw.dll",
                                  "PySide6\\plugins\\position\\qtposition_winrt.dll"])
def test_the_fixed_list_matches_either_slash(name):
    assert slim.dropped(name)


def test_locale_packs_stay_until_the_switch_is_turned_on(monkeypatch):
    german, thai = ("PySide6\\translations\\qtwebengine_locales\\%s.pak" % code for code in ("de", "th"))
    assert slim.OUR_LOCALES_ONLY is False and slim.dropped(german) == ""
    monkeypatch.setattr(slim, "OUR_LOCALES_ONLY", True)
    assert slim.dropped(german) and slim.dropped(thai) == ""


def test_a_whole_package_passes():
    files, needs = _whole_package()
    assert slim.problems(files, needs, 100_000_000) == []


def test_a_missing_library_a_missing_file_and_a_fat_package_are_reported():
    files, needs = _whole_package()
    needs["PySide6\\Qt6WebEngineCore.dll"] = ["qt6quick.dll", "kernel32.dll"]
    del files["PySide6\\resources\\icudtl.dat"]
    files["PySide6\\qml\\QtQuick\\qmldir"] = 1
    found = "\n".join(slim.problems(files, needs, 158_000_000))
    assert "needs qt6quick.dll" in found and "kernel32" not in found
    assert "missing: PySide6/resources/icudtl.dat" in found and "should have been dropped: PySide6/qml" in found
    assert "installer is 158 MB" in found
    assert "files, the limit" in "\n".join(slim.problems({**files, **{f"x{i}": 1 for i in range(slim.MAX_FILES)}}, needs))


def test_the_build_filters_and_then_checks_the_package():
    spec = (COMPANION / "packaging" / "companion.spec").read_text(encoding="utf-8")
    assert spec.index("a = Analysis(") < spec.index("slim.keep(") < spec.index("COLLECT(")
    release = (COMPANION / "packaging" / "release.ps1").read_text(encoding="utf-8")
    assert release.index("installer.iss") < release.index(r"packaging\slim.py dist\companion dist\CC-Setup.exe") < release.index("dist\\release.json")


def test_the_launch_check_reads_the_words_the_window_really_logs():
    smoke = _load("smoke_launch")
    source = (COMPANION / "src" / "companion" / "render_safety.py").read_text(encoding="utf-8")
    assert smoke.PAINTED in source and "绘制：%s" in source and '"软件绘制"' in source


def test_the_launch_check_fails_on_a_window_that_stays_blank(tmp_path, monkeypatch):
    smoke = _load("smoke_launch")
    monkeypatch.setattr(smoke, "PAINT_SECONDS", 0.2)
    run = smoke.Smoke(tmp_path / "companion.exe")
    log = run.log.with_name("window.log")
    log.parent.mkdir(parents=True)
    assert run.painted(0) is False
    log.write_text("CC 窗口页面加载完成 · https://x · 绘制：显卡\nCC 窗口页面已有内容，加载完成 10 秒后仍是一整片空白\n", encoding="utf-8")
    assert run.painted(0) is False
    log.write_text("CC 窗口页面加载完成 · https://x · 绘制：显卡\nCC 窗口页面已画出\n", encoding="utf-8")
    assert run.painted(0) is True and run.painted(0, software=True) is False and run.painted(2) is False
