"""CC 窗口普通大小（window_size.py，12-18 真机：还原后约 380 宽、默认大小比老办公机屏幕高，设置弹窗下半截落在屏幕外）。"""
import ast
from pathlib import Path

from src.companion import window_size as ws

SRC = Path(__file__).resolve().parents[1] / "src" / "companion"
# 屏幕可用区（逻辑像素，去掉任务栏）
SMALL_150 = (0, 0, 1280, 672)      # 1920×1080 按 150%（测试机 2 那类笔记本）
OLD_125 = (0, 0, 1093, 566)        # 1366×768 按 125%
OLD_100 = (0, 0, 1366, 728)        # 1366×768 按 100%
TINY = (0, 0, 910, 464)            # 1366×768 按 150%：比最小高还矮


def test_default_fits_small_screens_and_is_centered():
    for area in (SMALL_150, OLD_125, OLD_100, TINY):
        x, y, w, h = ws.default_rect(area, ws.MAIN_DEFAULT)
        assert x >= area[0] and y >= area[1] and x + w <= area[0] + area[2] and y + h <= area[1] + area[3]
        assert abs((x - area[0]) - (area[0] + area[2] - x - w)) <= 1      # 左右居中
        assert abs((y - area[1]) - (area[1] + area[3] - y - h)) <= 1      # 上下居中
        assert (w, h) >= ws.min_size(area)
    assert ws.default_rect(SMALL_150, ws.MAIN_DEFAULT)[2:] == (1152, 604)
    assert ws.default_rect((0, 0, 2560, 1400), ws.MAIN_DEFAULT)[2:] == ws.MAIN_DEFAULT   # 大屏照想要的大小
    assert ws.default_rect((1920, 0, 1280, 672), ws.SITE_DEFAULT)[0] >= 1920            # 第二块屏幕上按那块屏幕的坐标


def test_min_size_and_its_basis():
    assert ws.MIN_SIZE == (480, 520)
    assert ws.MIN_SIZE[0] / 1.1 >= 420      # 缩放 110% 时网页仍不窄于真机核过的 420 宽
    assert ws.min_size(OLD_100) == ws.MIN_SIZE
    assert ws.min_size(TINY) == (480, 464)  # 可用区比最小高矮：让到可用区，窗口不伸出屏幕


def test_fit_restored_rect():
    # 上次被外部程序缩到很小（12-18 驱动「提到前面」）：夹到最小值，位置不动
    assert ws.fit_rect((10, 20, 380, 300), OLD_100) == (10, 20, 480, 520)
    # 上次在大屏上的尺寸，这次在小屏：缩进可用区并推回屏内
    assert ws.fit_rect((100, 50, 1180, 800), SMALL_150) == (100, 0, 1180, 672)
    assert ws.fit_rect((900, 300, 1180, 800), SMALL_150) == (100, 0, 1180, 672)
    # 伸出右下边：推回来
    assert ws.fit_rect((1000, 500, 600, 600), OLD_100) == (766, 128, 600, 600)
    # 正常的原样不动
    assert ws.fit_rect((40, 30, 900, 600), OLD_100) == (40, 30, 900, 600)


def test_windows_use_the_one_definition():
    """主窗口与站点子窗口的大小都走 window_size（定义只留一份），不在 gui_tomo 里写死尺寸。"""
    tree = ast.parse((SRC / "gui_tomo.py").read_text(encoding="utf-8"))
    sized = {"resize", "setMinimumSize", "setGeometry"}   # 窗口尺寸（标题栏按钮的 setFixedSize 不算）
    literal = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call)
               and isinstance(node.func, ast.Attribute) and node.func.attr in sized
               and any(isinstance(arg, ast.Constant) and isinstance(arg.value, int) for arg in node.args)]
    assert literal == []
    source = (SRC / "gui_tomo.py").read_text(encoding="utf-8")
    assert "_place_default(self, window_size.SITE_DEFAULT, parent.frameGeometry()" in source   # 子窗口跟打开它的窗口同一块屏幕
    assert "_place_default(self, window_size.MAIN_DEFAULT)" in source
    assert "_fit_restored(self)" in source
