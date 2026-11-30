"""流程用例：手机上ERP 物料列表照电脑显示全部列、内容区横滑、选择列（显示 / 冻结）并记住（共用模块 `desk_list_scroll.py`）。"""
from __future__ import annotations

import desk_list_scroll as base

TITLE = base.TITLE


def prepare(lab, manifest):
    return base.prepare(lab, manifest, "pearnly-products")


steps, judge, verify, cleanup = base.steps, base.judge, base.verify, base.cleanup
