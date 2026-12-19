# -*- coding: utf-8 -*-
"""CC 窗口的普通大小（不最大化时）：最小尺寸、默认尺寸、读回上次尺寸时怎么放进屏幕。只在这里定义一份，主窗口（``gui_tomo.TomoWindow``）
与站点子窗口（``gui_tomo._SiteWindow``）共用。单位是 Qt 的逻辑像素（Windows 缩放之后），不依赖 Qt，纯函数可单测。

为什么要它（12-18 真机）：
- 默认 1180×800 比老办公机屏幕的可用区还高（1920×1080 按 150% 缩放 = 1280×约 672，1366×768 按 125% = 约 1093×566），
  窗口下沿压在任务栏下、伸出屏幕；设置弹窗按网页可见高居中，下半截跟着落在屏幕外，内容区滚到底也看不见；
- 原来最小 420 宽：从最大化「还原」到被缩小过的尺寸时落在 420，网页再按缩放只剩约 380 宽。

取值依据：
- 最小宽 ``MIN_SIZE[0]`` = 480：对话页 / 设置弹窗窄于 768（``globals.css`` 的 ``--breakpoint-md``）走单栏布局，真机核过 360 / 420 宽
  （``.cc-field-pick`` 注释，12-18）；480 比核过的 420 留出缩放 110% 的余量（480 / 1.1 ≈ 436 仍 ≥ 420），最小的 1366×768 按 150%
  （910 宽）也放得下。
- 最小高 ``MIN_SIZE[1]`` = 520：沿用原值；设置弹窗高 = min(680, 可见高 × 0.92)，内容区自己滚动，520 时也完整在窗口里。
- 屏幕可用区比最小值还小（极少见的高缩放小屏）时最小值让到可用区，窗口不伸出屏幕。
- 默认大小不超过可用区的 ``SCREEN_SHARE``（90%），在可用区里居中。
"""
from __future__ import annotations

MIN_SIZE = (480, 520)          # 普通大小的最小宽、高
MAIN_DEFAULT = (1180, 800)     # 主窗口第一次打开（没有记住的尺寸）时想要的大小
SITE_DEFAULT = (1100, 760)     # 站点子窗口想要的大小
SCREEN_SHARE = 0.9             # 默认大小最多占屏幕可用区的份额

Rect = tuple[int, int, int, int]   # x, y, 宽, 高


def min_size(area: Rect) -> tuple[int, int]:
    """这块可用区上的最小宽高：``MIN_SIZE``，可用区更小就让到可用区。"""
    return min(MIN_SIZE[0], area[2]), min(MIN_SIZE[1], area[3])


def default_rect(area: Rect, want: tuple[int, int]) -> Rect:
    """第一次打开：想要的大小，最多占可用区的 ``SCREEN_SHARE``、不小于最小值，在可用区里居中。"""
    low_w, low_h = min_size(area)
    width = max(low_w, min(want[0], int(area[2] * SCREEN_SHARE)))
    height = max(low_h, min(want[1], int(area[3] * SCREEN_SHARE)))
    return area[0] + (area[2] - width) // 2, area[1] + (area[3] - height) // 2, width, height


def fit_rect(rect: Rect, area: Rect) -> Rect:
    """读回上次的普通大小：宽高夹在最小值与可用区之间，位置挪进可用区（伸出去的部分推回来），没出界、没太小的原样不动。"""
    low_w, low_h = min_size(area)
    width = min(max(rect[2], low_w), area[2])
    height = min(max(rect[3], low_h), area[3])
    x = min(max(rect[0], area[0]), area[0] + area[2] - width)
    y = min(max(rect[1], area[1]), area[1] + area[3] - height)
    return x, y, width, height
