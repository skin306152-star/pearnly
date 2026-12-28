"""CC 的样式规范「ccs」（docs/development/ccs.md，教程问题清单第 12 条）的检查。

· globals.css 的 --ccs-* 与 Anthropic 官方公开的 Claude 样式变量表逐项一致（浅色 / 深色），旧的另配状态色不再出现；
· --code-* 与 Claude 设计系统实测（docs/work/2026-10-16-cc-shell-design.md 第 2 节）逐项一致（浅色 / 深色），--cc-* 的结构色、
  尺寸、阴影、动效引用它，状态色等仍引用官方表；三个变体（网页 / 桌面窗口 / 手机）的取值；抄在别处的页面底色与之一致；
· scripts/check-frontend-tokens.py 的判据：写死的颜色 / 圆角 / 阴影都拦、引用变量的写法都放行，注释不算；当前源码通过；
· 对话里卡片的规矩：步骤详情不在卡内套滚动（长内容收起、点一下展开）、发送中的附件用骨架不用转圈、手机点按区不小于 44pt。
要跑 clipText 的那一条需要 node 与前端依赖（npm ci --prefix frontend/assistant），没有就跳过。
"""
import importlib.util
import json
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from test_assistant_ui import ESBUILD, NODE, run_ts  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend/assistant/src"
GATE = ROOT / "scripts/check-frontend-tokens.py"


def _gate():
    spec = importlib.util.spec_from_file_location("check_frontend_tokens", GATE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gate = _gate()


def declared_asks():
    """各产品工具声明的「允许」卡片问话（``ask`` / ``ask_when``，英文原文）连同服务端词条表里的中、泰、日译文。"""
    found = set()
    for path in (ROOT / "apps").glob("*/*/**/*.py"):
        text = path.read_text(encoding="utf-8")
        for block in re.findall(r'"ask(?:_when)?": (\{[^{}]*\}|"[^"]*")', text):
            found.update(re.findall(r'"([^"]+\?)"', block))
    asks = set(found)
    for table in (ROOT / "apps").glob("*/*/i18n/messages.tsv"):
        for line in table.read_text(encoding="utf-8").splitlines():
            cells = line.split("\t")
            if cells[0] in found:
                asks.update(cell for cell in cells[1:] if cell)
    return sorted(asks)


def css_block(css, selector):
    """globals.css 里第一个以 selector 开头、含 --ccs- 的块，解析成 {变量: 值}。"""
    for m in re.finditer(r"^" + re.escape(selector) + r" \{\n(.*?)\n\}", css, re.M | re.S):
        if "--ccs-" in m.group(1):
            body = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.S)
            return dict(re.findall(r"(--[\w-]+):\s*([^;]+);", body))
    raise AssertionError(f"no ccs block for {selector}")


def cc_block(css, selector):
    """--cc-* 的定义：主块（含 --cc-brand）连同刻度层、用途层、运行时层几块同名块合在一起（标准化记录 1.1 分层）。"""
    blocks = [m.group(1) for m in re.finditer(r"^" + re.escape(selector) + r" \{\n(.*?)\n\}", css, re.M | re.S)]
    assert any("--cc-brand:" in b for b in blocks), selector
    out = {}
    for body in blocks:
        body = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
        defs = dict(re.findall(r"(--[\w-]+):\s*([^;]+);", body))
        if any(name.startswith("--cc-") for name in defs):
            for name in defs:
                assert name not in out, f"{name} 在 {selector} 里定义了两次"
            out.update(defs)
    return out


def code_block(css, selector):
    """--code-* 那一块（含 --code-ink-1 的同名块）。"""
    for m in re.finditer(r"^" + re.escape(selector) + r" \{\n(.*?)\n\}", css, re.M | re.S):
        if "--code-ink-1:" in m.group(1):
            body = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.S)
            return dict(re.findall(r"(--[\w-]+):\s*([^;]+);", body))
    raise AssertionError(f"no code block for {selector}")


def variant_block(css, name):
    m = re.search(r'^:root\[data-cc-variant="' + name + r'"\] \{\n(.*?)\n\}', css, re.M | re.S)
    assert m, name
    return dict(re.findall(r"(--[\w-]+):\s*([^;]+);", re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.S)))


def hex_alpha(value, alpha=None):
    r, g, b = (int(value[i:i + 2], 16) for i in (1, 3, 5))
    return f"rgb({r} {g} {b} / {alpha})" if alpha is not None else value.lower()


# 官方表照录（https://claude.com/docs/connectors/building/mcp-apps/design-guidelines「Style variables」，2026-10-15）
OFFICIAL = {
    "bg-primary": ("#FFFFFF", "#30302E"), "bg-secondary": ("#F5F4ED", "#262624"), "bg-tertiary": ("#FAF9F5", "#141413"),
    "bg-inverse": ("#141413", "#FAF9F5"), "bg-info": ("#D6E4F6", "#253E5F"), "bg-danger": ("#F7ECEC", "#602A28"),
    "bg-success": ("#E9F1DC", "#1B4614"), "bg-warning": ("#F6EEDF", "#483A0F"),
    "text-primary": ("#141413", "#FAF9F5"), "text-secondary": ("#3D3D3A", "#C2C0B6"), "text-tertiary": ("#73726C", "#9C9A92"),
    "text-inverse": ("#FFFFFF", "#141413"), "text-info": ("#3266AD", "#80AADD"), "text-danger": ("#7F2C28", "#EE8884"),
    "text-success": ("#265B19", "#7AB948"), "text-warning": ("#5A4815", "#D1A041"),
    "text-disabled": (("#141413", 0.5), ("#FAF9F5", 0.5)),
    "border-primary": (("#1F1E1D", 0.4), ("#DEDCD1", 0.4)), "border-secondary": (("#1F1E1D", 0.3), ("#DEDCD1", 0.3)),
    "border-tertiary": (("#1F1E1D", 0.15), ("#DEDCD1", 0.15)), "border-info": ("#4682D5", "#4682D5"),
    "border-danger": ("#A73D39", "#CD5C58"), "border-success": ("#437426", "#599130"), "border-warning": ("#805C1F", "#A87829"),
    "ring-primary": (("#141413", 0.7), ("#FAF9F5", 0.7)), "ring-info": (("#3266AD", 0.5), ("#80AADD", 0.5)),
    "ring-danger": (("#A73D39", 0.5), ("#CD5C58", 0.5)),
}
SHARED = {
    "radius-xs": "4px", "radius-sm": "6px", "radius-md": "8px", "radius-lg": "10px", "radius-xl": "12px", "radius-full": "9999px",
    "border-width": "0.5px",
    "shadow-hairline": "0 1px 2px 0 rgba(0, 0, 0, 0.05)",
    "shadow-sm": "0 1px 3px 0 rgba(0, 0, 0, 0.1), 0 1px 2px -1px rgba(0, 0, 0, 0.1)",
    "shadow-md": "0 4px 6px -1px rgba(0, 0, 0, 0.1), 0 2px 4px -2px rgba(0, 0, 0, 0.1)",
    "shadow-lg": "0 10px 15px -3px rgba(0, 0, 0, 0.1), 0 4px 6px -4px rgba(0, 0, 0, 0.1)",
    "text-xs-size": "12px", "text-xs-line-height": "1.4", "text-sm-size": "14px", "text-sm-line-height": "1.4",
    "text-md-size": "16px", "text-md-line-height": "1.4", "text-lg-size": "20px", "text-lg-line-height": "1.25",
    "heading-xl-size": "24px", "heading-2xl-size": "28px", "heading-2xl-line-height": "1.1",
    "heading-3xl-size": "36px", "heading-3xl-line-height": "1",
}


# Claude 设计系统实测（设计文档 2.1 颜色、2.4 阴影）：(浅色, 深色)；「黑 / 白 N%」= rgb(0 0 0 / N) / rgb(255 255 255 / N)
BLACK, WHITE = "rgb(0 0 0 / {})", "rgb(255 255 255 / {})"
CODE_COLORS = {
    "ink-1": ("#0b0b0b", "#f0efec"), "ink-2": ("#52514e", "#c3c2b7"), "ink-3": ("#898781", "#898781"),
    "ink-disabled": (BLACK.format(0.35), WHITE.format(0.35)),
    "surface-0": ("#f9f9f7", "#0b0b0b"), "surface-1": ("#fcfcfb", "#151515"), "surface-2": ("#ffffff", "#1a1a19"),
    "surface-3": ("#ffffff", "#20201f"), "surface-popover": ("#ffffff", "#20201f"),
    "sidebar-web": ("#fafaf9", "#111111"), "sidebar-desktop": ("#ffffff", "#262626"),
    "alpha-1": (BLACK.format(0.05), WHITE.format(0.05)), "alpha-2": (BLACK.format(0.1), WHITE.format(0.1)),
    "alpha-3": (BLACK.format(0.2), WHITE.format(0.2)),
    "fill-hover": (BLACK.format(0.05), WHITE.format(0.075)), "fill-selected": (BLACK.format(0.1), WHITE.format(0.15)),
    "row-hover": ("#f0efec", WHITE.format(0.075)), "row-selected": ("#edece8", WHITE.format(0.15)),
    "line": (BLACK.format(0.1), WHITE.format(0.1)), "line-strong": (BLACK.format(0.2), WHITE.format(0.2)),
    "line-stronger": (BLACK.format(0.4), WHITE.format(0.4)),
    "link": ("#184f95", "#6da7ec"), "code-ink": ("#8e2626", "#ec7e7e"), "code-bg": (BLACK.format(0.05), WHITE.format(0.05)),
    "danger": ("#8e2626", "#ec7e7e"), "success": ("#006300", "#0ca30c"), "warning": ("#734500", "#db9300"),
    "focus": ("#2a78d6", "#2a78d6"), "clay": ("#d97757", "#d97757"),
    "backdrop": (BLACK.format(0.4), BLACK.format(0.5)),
    "tooltip-bg": ("#0b0b0b", "#20201f"), "tooltip-ink": ("#ffffff", "#f0efec"),
    "search-bg": (WHITE.format(0.5), WHITE.format(0.05)),
    "shadow-card": ("0 0 0 1px rgb(0 0 0 / 0.06), 0 4px 24px rgb(0 0 0 / 0.04)",
                    "inset 0 0 0 1px rgb(255 255 255 / 0.06), 0 4px 24px rgb(0 0 0 / 0.08)"),
    "shadow-float": ("0 0 0 0.5px #0000000d, 0 2px 8px #0000000a, 0 12px 32px #00000008",
                     "0 0 0 0.5px #ffffff0f, 0 2px 8px #0000004d, 0 12px 32px #00000040"),
    "shadow-pop": ("0 0 0 0.5px #0000000f, 0 4px 12px #0000000f, 0 16px 40px #00000014",
                   "0 0 0 0.5px #ffffff14, 0 4px 12px #00000066, 0 16px 40px #00000080"),
    "shadow-composer": ("0 0 0 1px var(--code-line), 0 4px 20px rgb(0 0 0 / 0.035)",
                        "0 0 0 1px var(--code-line), 0 4px 20px rgb(0 0 0 / 0.25)"),
    "shadow-search": ("0 1px 2px rgb(0 0 0 / 0.05)", "0 1px 2px rgb(0 0 0 / 0.05)"),
}
# 设计文档 2.2 字号、2.3 尺寸、3.6 菜单、2.4 动效（深浅色同一套）
CODE_SHARED = {
    "text-caption": "12px", "text-caption-lh": "17px", "text-footnote": "13px", "text-footnote-lh": "17px", "text-panel-lh": "19px",
    "text-body": "14px", "text-body-lh": "20px", "text-heading": "15px", "text-heading-lh": "20px",
    "text-prose": "16px", "text-prose-lh": "24px", "text-title": "22px", "text-title-lh": "28px",
    "text-page": "24px", "text-page-lh": "31px", "text-page-weight": "500", "text-group": "13px", "text-group-lh": "16px",
    "control": "32px", "control-nested": "22px", "control-xs": "24px", "control-sm": "28px", "control-lg": "40px",
    "radius-code": "5px", "radius-6": "6px", "radius-7": "7px", "radius-8": "8px", "radius-10": "10px", "radius-menu": "12px",
    "radius-input": "14px",
    "gap-1": "8px", "gap-2": "12px", "gap-3": "16px", "gap-4": "28px", "gap-5": "40px",
    "pad-1": "6px", "pad-2": "8px", "pad-3": "12px", "pad-4": "16px", "pad-5": "24px", "icon": "20px", "icon-sm": "16px",
    "sidebar-w": "288px", "sidebar-head": "44px", "search-h": "32px", "search-h-desktop": "28px", "row": "32px", "row-desktop": "30px", "row-phone": "44px",
    "row-gap": "2px", "row-radius": "8px", "row-pad": "10px", "row-ctl": "24px", "row-lead": "28px",
    "group-band": "32px", "group-band-phone": "44px", "group-top": "16px", "group-top-desktop": "14px", "group-chevron": "12px", "row-pulse": "6px",
    "tray": "48px", "tray-btn": "32px",
    "menu-pad": "4px", "menu-min-w": "128px", "menu-item": "32px", "menu-item-py": "6px", "menu-item-px": "10px",
    "menu-sep-inset": "10px", "menu-sep-gap": "4px", "menu-sep": "1px",
    # 标题栏（3.9）、右侧会话栏（3.13）、列表页（3.14）
    "titlebar": "32px", "titlebar-btn": "26px",
    "panel-w": "280px", "panel-gap": "10px", "panel-pad": "8px", "panel-head": "26px", "panel-row": "26px", "panel-btn": "20px",
    "list-w": "960px", "list-search-h": "36px", "list-btn": "24px", "list-card-w": "314px", "list-card-h": "108px",
    "ease": "cubic-bezier(0.32, 0.72, 0, 1)", "ease-fast": "cubic-bezier(0.2, 0, 0, 1)",
    "ease-out": "cubic-bezier(0.165, 0.84, 0.44, 1)",
    "dur-1": "60ms", "dur-2": "120ms", "dur-3": "200ms", "dur-4": "300ms", "dur-5": "450ms", "pulse": "1.2s",
    # 对话区（设计文档 3.10–3.12）
    "prose-block": "0.75em", "prose-heading": "1.25em",
    "step-h": "24px", "step-py": "2px", "step-px": "4px", "step-chevron": "12px", "step-row-py": "6px", "step-row-px": "8px",
    "ring": "1px", "composer-h": "44px", "composer-pad": "8px", "composer-btn": "28px",
    "chin-h": "46px", "chin-h-phone": "48px", "chin-out": "8px", "chin-pad": "8px", "chin-btn": "24px", "radius-5": "5px",
}
PAGE_BG = {"light": "#fcfcfb", "dark": "#151515"}


class OfficialValuesTests(unittest.TestCase):
    def setUp(self):
        self.css = (SRC / "globals.css").read_text(encoding="utf-8")
        self.light = css_block(self.css, ":root")
        self.dark = css_block(self.css, ".dark")

    def test_ccs_matches_the_official_table_in_both_themes(self):
        for name, (light, dark) in OFFICIAL.items():
            for theme, want in ((self.light, light), (self.dark, dark)):
                expected = hex_alpha(*want) if isinstance(want, tuple) else want.lower()
                self.assertEqual(theme.get("--ccs-" + name), expected, name)
        for name, value in SHARED.items():
            self.assertEqual(self.light.get("--ccs-" + name), value, name)

    def test_cc_names_point_at_the_official_values(self):
        cc = cc_block(self.css, ":root")
        # 状态色、细线宽、圆角档位、官方阴影、字号表仍引用官方表
        for name, target in {
            "--cc-hairline": "--ccs-border-width",
            "--cc-danger": "--ccs-text-danger", "--cc-danger-soft": "--ccs-bg-danger", "--cc-success": "--ccs-text-success",
            "--cc-warning": "--ccs-text-warning", "--cc-info": "--ccs-text-info",
            "--cc-status-online": "--ccs-border-success", "--cc-status-processing": "--ccs-border-info",
            "--cc-status-attention": "--ccs-border-warning", "--cc-status-offline": "--ccs-border-danger",
            "--cc-radius-md": "--ccs-radius-md", "--cc-radius-xl": "--ccs-radius-xl", "--cc-shadow-sm": "--ccs-shadow-sm",
            "--cc-text-sm": "--ccs-text-sm-size",
        }.items():
            self.assertEqual(cc.get(name), f"var({target})", name)
        # 强调色仍是 CC 橘黄；手机外壳实测值、侧栏宽保留（输入框圆角改指设计系统 14，见 test_cc_structure_points_at_the_code_layer）
        self.assertEqual(cc["--cc-brand"], "#f28c28")
        for name, value in {"--cc-mbtn-bg": "#f6f6f4", "--cc-menu-max-list": "20rem"}.items():
            self.assertEqual(cc[name], value, name)
        self.assertIn("外壳实测", self.css)
        # 另配的旧状态色、旧页面底色不再出现
        for old in ("#27ae60", "#b7950b", "#d35400", "#c0392b", "#1a1a1a", "#2f7d4f", "#c4373a", "#fbfbfb", "#fbfaf8"):
            self.assertNotIn(old, self.css.lower(), old)

    def test_code_layer_matches_the_measured_design_system(self):
        light, dark = code_block(self.css, ":root"), code_block(self.css, ".dark")
        for name, (want_light, want_dark) in CODE_COLORS.items():
            self.assertEqual(light.get("--code-" + name), want_light, name)
            self.assertEqual(dark.get("--code-" + name, light.get("--code-" + name)), want_dark, name)
        for name, value in CODE_SHARED.items():
            self.assertEqual(light.get("--code-" + name), value, name)
            self.assertNotIn("--code-" + name, dark, name)
        self.assertEqual(light["--code-sidebar-w"], "288px")
        self.assertEqual(cc_block(self.css, ":root")["--cc-sidebar-w"], "var(--code-sidebar-w)")  # 只有一处 288

    def test_only_variables_read_the_code_layer(self):
        # 分层：--code-* 只给 --cc-* 变量取值，样式规则与组件一律用 --cc-*（设计文档 4.1）
        for line in self.css.splitlines():
            if "var(--code-" in line:
                self.assertTrue(line.strip().startswith("--"), line)
        for path in SRC.rglob("*.ts*"):
            self.assertNotIn("--code-", path.read_text(encoding="utf-8"), path)

    def test_cc_structure_points_at_the_code_layer(self):
        cc = cc_block(self.css, ":root")
        for name, target in {
            "--cc-ink": "--code-ink-1", "--cc-ink-2": "--code-ink-2", "--cc-ink-3": "--code-ink-3", "--cc-ink-4": "--code-ink-disabled",
            "--cc-bg-app": "--code-surface-1", "--cc-bg-sidebar": "--code-sidebar-web", "--cc-bg-surface": "--code-surface-2",
            "--cc-bg-popover": "--code-surface-popover", "--cc-bg-subtle": "--code-alpha-1",
            "--cc-bg-hover": "--code-fill-hover", "--cc-bg-selected": "--code-fill-selected",
            "--cc-bg-overlay": "--code-backdrop",
            "--cc-alpha-1": "--code-alpha-1", "--cc-alpha-2": "--code-alpha-2", "--cc-alpha-3": "--code-alpha-3",
            "--cc-row-hover": "--code-row-hover", "--cc-row-selected": "--code-row-selected",
            "--cc-line": "--code-line", "--cc-line-strong": "--code-line-strong",
            "--cc-link": "--code-link", "--cc-code-ink": "--code-code-ink", "--cc-code-bg": "--code-code-bg",
            "--cc-tooltip-bg": "--code-tooltip-bg", "--cc-tooltip-ink": "--code-tooltip-ink", "--cc-search-bg": "--code-search-bg",
            "--cc-focus-ring": "--code-focus", "--cc-bubble-bg": "--cc-alpha-1",
            "--cc-shadow-card": "--code-shadow-card", "--cc-shadow-float": "--code-shadow-float", "--cc-shadow-pop": "--code-shadow-pop",
            "--cc-shadow-composer": "--code-shadow-composer", "--cc-shadow-search": "--code-shadow-search",
            "--cc-radius-bubble": "--code-radius-10", "--cc-radius-code": "--code-radius-code", "--cc-radius-menu": "--code-radius-menu",
            "--cc-radius-row": "--code-row-radius", "--cc-radius-row-ctl": "--code-radius-6",
            "--cc-body-size": "--code-text-body", "--cc-body-lh": "--code-text-body-lh",
            "--cc-row-h": "--code-row", "--cc-group-h": "--code-group-band", "--cc-group-top": "--code-group-top",
            "--cc-group-font": "--code-text-group", "--cc-group-lh": "--code-text-group-lh", "--cc-row-ctl": "--code-row-ctl",
            "--cc-row-lead": "--code-row-lead", "--cc-icon": "--code-icon", "--cc-control": "--code-control",
            "--cc-search-h": "--code-search-h", "--cc-menu-pad": "--code-menu-pad", "--cc-menu-min-w": "--code-menu-min-w",
            "--cc-menu-item-h": "--code-menu-item", "--cc-menu-item-py": "--code-menu-item-py", "--cc-menu-item-px": "--code-menu-item-px",
            "--cc-menu-sep": "--code-menu-sep", "--cc-menu-sep-gap": "--code-menu-sep-gap", "--cc-menu-sep-inset": "--code-menu-sep-inset",
            "--cc-ease": "--code-ease", "--cc-ease-fast": "--code-ease-fast", "--cc-ease-out": "--code-ease-out",
            "--cc-dur-fast": "--code-dur-2", "--cc-dur": "--code-dur-3",
            "--cc-dur-slow": "--code-dur-4", "--cc-dur-pop": "--code-dur-5", "--cc-reveal": "--cc-dur-fast",
            "--cc-radius-composer": "--code-radius-input",
            "--cc-md-block": "--code-prose-block", "--cc-md-heading": "--code-prose-heading",
            "--cc-step-h": "--code-step-h", "--cc-step-py": "--code-step-py", "--cc-step-px": "--code-step-px",
            "--cc-step-chevron": "--code-step-chevron", "--cc-step-row-py": "--code-step-row-py",
            "--cc-step-row-px": "--code-step-row-px", "--cc-ring-w": "--code-ring", "--cc-radius-step": "--code-radius-6",
            "--cc-radius-step-card": "--code-radius-10", "--cc-composer-h": "--code-composer-h",
            "--cc-composer-pad": "--code-composer-pad", "--cc-composer-btn": "--code-composer-btn", "--cc-chin-h": "--code-chin-h",
            "--cc-chin-h-phone": "--code-chin-h-phone", "--cc-chin-out": "--code-chin-out", "--cc-chin-pad": "--code-chin-pad",
            "--cc-chin-btn": "--code-chin-btn", "--cc-chin-font": "--code-text-footnote", "--cc-radius-chin": "--code-radius-5",
        }.items():
            self.assertEqual(cc.get(name), f"var({target})", name)
        # 2.4：没人用的纯同义变量删掉（--cc-bg-active 并到 --cc-bg-selected）
        for gone in ("--cc-bg-active", "--cc-fill-hover", "--cc-fill-selected", "--cc-dur-instant", "--cc-line-stronger", "--cc-titlebar-h"):
            self.assertNotIn(gone, self.css, gone)
        # 聚焦：内描 1px 页面色 + 外 1px 蓝描边，没有光晕（用户 2026-10-16「全局这种光晕取消掉，可以用边框，但是不能有光晕」）；
        # 光晕变量浅色、深色都删掉，不留不用的变量
        self.assertEqual(cc["--cc-shadow-focus"], "inset 0 0 0 1px var(--cc-bg-app), 0 0 0 1px var(--cc-focus-ring)")
        self.assertEqual(cc["--cc-shadow-focus-inset"], "inset 0 0 0 var(--cc-focus-w) var(--cc-focus-ring)")
        self.assertNotIn("halo", self.css)
        self.assertEqual(cc["--cc-reveal-rest"], "0")
        self.assertNotIn("sidebar-float", self.css)  # 侧栏不再浮成卡片（用户 10-27：照 Claude 整张铺开）
        # 结构色只在 --code-* 里分深浅：--cc-* 深色块不再另给底色、叠色与弹层阴影；页面底色所有变体（含手机）同一个
        dark = [b for b in re.findall(r"^\.dark \{\n(.*?)\n\}", self.css, re.M | re.S) if "--cc-brand:" in b][0]
        for name in ("--cc-bg-app", "--cc-bg-sidebar", "--cc-bg-subtle", "--cc-bg-hover", "--cc-bg-selected", "--cc-shadow-pop",
                     "--cc-shadow-composer:", "--cc-shadow-focus"):
            self.assertNotIn(name, dark, name)
        self.assertEqual(self.css.count("--cc-bg-app:"), 1)
        self.assertNotIn("@media (max-width: 767px) { :root", self.css)

    def test_three_variants(self):
        self.assertEqual(variant_block(self.css, "desktop"), {
            "--cc-bg-sidebar": "var(--code-sidebar-desktop)", "--cc-row-h": "var(--code-row-desktop)",
            "--cc-group-top": "var(--code-group-top-desktop)",
            # 桌面窗口的侧栏搜索框 28（Claude 桌面版截图约 27.4；第 11 轮按钮排查 G9）
            "--cc-search-h": "var(--code-search-h-desktop)",
        })
        # 手机：菜单项、侧栏 / 抽屉搜索框到点按区下限 44（第 11 轮按钮排查 G1 / G9）；触屏平板（粗指针，非桌面窗口）同样
        self.assertEqual(variant_block(self.css, "phone"), {
            # 手机问候、形象（外壳实测；用途层登记，标准化记录 2.2）
            "--cc-greeting-font": "20px", "--cc-mascot-h": "var(--cc-mascot-h-sm)",
            "--cc-row-h": "var(--code-row-phone)", "--cc-group-h": "var(--code-group-band-phone)", "--cc-reveal-rest": "1",
            "--cc-body-size": "var(--code-text-prose)", "--cc-body-lh": "var(--code-text-prose-lh)",
            # 对话上沿：手机顶栏自己淡出，滚动区不加淡出层，内容离上沿仍是 16（用户 11-06）
            "--cc-thread-fade": "0px", "--cc-thread-top": "var(--cc-space-16)",
        })
        # 触屏（手机变体，或粗指针且不是桌面窗口：data-cc-touch，标准化记录 B1 合成一份）的菜单项、搜索框 44；触屏平板（网页布局，
        # 第 11 轮 D26）的对话顶栏高也在这个不分层的变量块里（写在 components 层敌不过 :root，合并审查）
        # 引导卡金额框触屏加宽到放得下九位数带分隔与分（A2 11-17，同一块不分层的变量）
        self.assertIn(':root[data-cc-touch] { --cc-menu-item-h: var(--cc-tap); --cc-search-h: var(--cc-tap); '
                      '--cc-guide-amount-w: var(--cc-guide-amount-w-touch); }\n'
                      ':root[data-cc-touch][data-cc-variant="web"] { --cc-topbar-h: var(--cc-tap); }', self.css)
        self.assertNotIn("@media (pointer: coarse) {\n  :root", self.css)
        # 桌面窗口与网页同一个外壳：侧栏整张贴边、靠右边 1px 分隔线隔开主栏，不浮成卡片（用户 10-27：照 Claude 整张铺开、区域之间划线）
        self.assertNotIn('[data-cc-variant="desktop"] [data-slot="sidebar-container"]', self.css)
        self.assertNotIn('[data-cc-variant="desktop"] [data-slot="sidebar-inner"]', self.css)
        sidebar = (SRC / "components/ui/sidebar.tsx").read_text(encoding="utf-8")
        self.assertIn("group-data-[collapsible=offcanvas]:-start-(--cc-sidebar-w) border-e", sidebar)
        # 启动时写一次（窄屏分界与手机外壳同一条），先于首帧
        variant = (SRC / "lib/variant.ts").read_text(encoding="utf-8")
        self.assertIn('import { MOBILE_QUERY } from "@/hooks/use-mobile";', variant)
        self.assertIn('import { isDesktopApp } from "@/lib/desktop";', variant)
        self.assertIn("const variant = pickVariant(desktop, narrow.matches);\n    root.dataset.ccVariant = variant;", variant)
        self.assertIn('  apply();\n  narrow.addEventListener("change", apply);', variant)  # 桌面窗口拉窄也跟着换
        # 触屏标记（标准化记录 3.4）：同一次写入、先于首帧；外接鼠标、平板主指针变了跟着换；与原来 @media (pointer: coarse) 同一条查询
        self.assertIn('export const COARSE_QUERY = "(pointer: coarse)";', variant)
        self.assertIn('if (pickTouch(variant, coarse.matches)) root.dataset.ccTouch = "";\n    else delete root.dataset.ccTouch;', variant)
        self.assertIn('  coarse.addEventListener("change", apply);', variant)
        mobile = (SRC / "hooks/use-mobile.ts").read_text(encoding="utf-8")
        self.assertIn("window.matchMedia(MOBILE_QUERY)", mobile)
        self.assertEqual(mobile.count("setIsMobile(mql.matches);"), 2)  # 与变体同一个判断，不用 innerWidth
        self.assertNotIn("window.innerWidth", mobile)
        main = (SRC / "main.tsx").read_text(encoding="utf-8")
        self.assertLess(main.index("installVariant();"), main.index("createRoot("))

    @unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
    def test_pick_variant(self):
        run_ts(r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { pickTouch, pickVariant } from "@/lib/variant";
assert.equal(pickVariant(true, false), "desktop");
assert.equal(pickVariant(true, true), "phone");  // 桌面窗口拉到分界以下换手机外壳，密度跟着换
assert.equal(pickVariant(false, true), "phone");
assert.equal(pickVariant(false, false), "web");
// 触屏标记：手机变体一定是；粗指针且不是桌面窗口（平板、触屏笔记本上的网页）是；桌面窗口在触屏上也不是；鼠标的网页不是
assert.equal(pickTouch("phone", false), true);
assert.equal(pickTouch("phone", true), true);
assert.equal(pickTouch("web", true), true);
assert.equal(pickTouch("web", false), false);
assert.equal(pickTouch("desktop", true), false);
assert.equal(pickTouch("desktop", false), false);
(globalThis as any).done();
""", stubs={"@/lib/desktop": "export const isDesktopApp = () => false;"})

    @unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
    def test_install_variant_writes_the_touch_marker_and_follows_the_pointer(self):
        run_ts(r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { MOBILE_QUERY } from "@/hooks/use-mobile";
import { installVariant } from "@/lib/variant";
const g = globalThis as any;
const listeners: Record<string, Array<() => void>> = {};
const state: Record<string, boolean> = { [MOBILE_QUERY]: false, "(pointer: coarse)": true };
g.window.matchMedia = (query: string) => ({
  get matches() { return state[query] ?? false; },
  addEventListener: (_: string, f: () => void) => { (listeners[query] ??= []).push(f); },
});
const root = { dataset: {} as Record<string, string> } as unknown as HTMLElement;
installVariant(root);
assert.equal(root.dataset.ccVariant, "web");
assert.equal(root.dataset.ccTouch, "");             // 平板上的网页：粗指针、不是桌面窗口
state["(pointer: coarse)"] = false;                 // 接上鼠标
for (const f of listeners["(pointer: coarse)"]) f();
assert.equal("ccTouch" in root.dataset, false);
state[MOBILE_QUERY] = true;                         // 窗口拉窄成手机外壳：鼠标也按触屏尺寸
for (const f of listeners[MOBILE_QUERY]) f();
assert.equal(root.dataset.ccVariant, "phone");
assert.equal(root.dataset.ccTouch, "");
g.done();
""", stubs={"@/lib/desktop": "export const isDesktopApp = () => false;"})

    def test_shared_classes_use_the_design_values(self):
        css = self.css
        def rule(selector):
            return css.split("\n  " + selector + " {", 1)[1].split("}", 1)[0]
        nav = rule(".cc-nav-item")
        for part in ("height: var(--cc-row-h);", "border-radius: var(--cc-radius-row);", "color: var(--cc-ink-2);",
                     "font-size: var(--cc-row-font);"):
            self.assertIn(part, nav)
        # 悬停只换底不换字色；当前页选中底 + 主色字；键盘焦点蓝环
        self.assertIn(".cc-nav-item:hover { background: var(--cc-row-hover); }", css)
        self.assertIn('.cc-nav-item[data-active], .cc-nav-item[data-active="true"] { background: var(--cc-row-selected); color: var(--cc-ink); }', css)
        self.assertIn(".cc-nav-item:focus-visible { box-shadow: var(--cc-shadow-focus); color: var(--cc-ink); }", css)
        self.assertIn(".cc-nav-item svg { width: var(--cc-icon); height: var(--cc-icon); flex-shrink: 0; }", css)
        self.assertIn("width: var(--cc-row-lead); height: var(--cc-row-lead);", rule(".cc-nav-icon"))
        label = css.split(".cc-section-label {", 1)[1].split("}", 1)[0]
        for part in ("color: var(--cc-ink-3);", "font-size: var(--cc-group-font);", "line-height: var(--cc-group-lh);"):
            self.assertIn(part, label)
        # 可折叠的组标题都是 .cc-group-*（ERP / DMS 的日期组第 11 轮起也用 GroupHeader）：.cc-section-label 只是标题，不再有开关样式；
        # 鼠标在组标题上才变次要色（设计文档 3.4），鼠标进侧栏只淡入箭头
        self.assertNotIn(".cc-section-toggle", css)
        self.assertNotIn('[data-slot="sidebar-inner"]:hover .cc-section-label', css)
        self.assertIn(".cc-group-row:hover .cc-group-toggle, .cc-group-toggle:focus-visible { color: var(--cc-ink-2); }", css)
        self.assertIn('[data-slot="sidebar-inner"]:hover .cc-group-caret', css)
        search = rule(".cc-search")
        for part in ("height: var(--cc-search-h);", "border-radius: var(--cc-radius-row);", "background: var(--cc-search-bg);",
                     "box-shadow: inset 0 0 0 var(--cc-hairline) var(--cc-line), var(--cc-shadow-search);"):
            self.assertIn(part, search)
        # 侧栏搜索框的聚焦是紧凑的 1.5px 里描边（2026-10-16 验收：6px 光晕贴着侧栏边与下面的列表）
        self.assertIn(".cc-search:focus-within { box-shadow: var(--cc-shadow-focus-inset); }", css)
        self.assertIn(".cc-search input::placeholder { color: var(--cc-ink-3); }", css)
        self.assertIn("font-size: var(--cc-text-caption);", rule(".cc-search-hint"))
        row_btn = rule(".cc-row-btn")
        self.assertIn("width: var(--cc-row-ctl); height: var(--cc-row-ctl); border-radius: var(--cc-radius-row-ctl);", row_btn)
        menu = rule(".cc-menu")
        for part in ("min-width: var(--cc-menu-min-w);", "padding: var(--cc-menu-pad);", "background: var(--cc-bg-popover);",
                     "border-radius: var(--cc-radius-menu);", "box-shadow: inset 0 0 0 1px var(--cc-line), var(--cc-shadow-pop);"):
            self.assertIn(part, menu)
        item = rule(".cc-menu-item")
        for part in ("min-height: var(--cc-menu-item-h);", "padding: var(--cc-menu-item-py) var(--cc-menu-item-px);",
                     "border-radius: var(--cc-radius-row);", "font-size: var(--cc-row-font); line-height: var(--cc-row-lh);"):
            self.assertIn(part, item)
        self.assertIn(".cc-menu-item[data-disabled] { opacity: var(--cc-disabled-opacity); pointer-events: none; }", css)
        # 不可用统一一档 40%（实测菜单不可用项，V6）：共用类里不再写别的不可用透明度
        self.assertRegex(css, r"--cc-disabled-opacity: 0\.4;")
        self.assertEqual(re.findall(r":disabled \{ opacity: (?!var\(--cc-disabled-opacity\))[^;]+;", css), [])
        self.assertIn("font-size: var(--cc-text-footnote);", rule(".cc-menu-value"))
        self.assertIn(".cc-menu-sep { height: 0; margin: var(--cc-menu-sep-gap) var(--cc-menu-sep-inset); "
                      "border-top: var(--cc-menu-sep) solid var(--cc-line); }", css)
        self.assertIn(".cc-input:focus { box-shadow: var(--cc-shadow-focus); }", css)
        self.assertIn(".cc-btn:focus-visible { box-shadow: var(--cc-shadow-focus); }", css)
        # 对话正文 14/20（手机 16/24，变体切），字体仍按设置；用户气泡叠色 1、圆角 10、内边距 8/12
        self.assertIn("font-size: var(--cc-body-size); line-height: var(--cc-body-lh);", rule(".cc-reply"))
        self.assertIn("font-family: var(--cc-font-reply);", rule(".cc-reply"))
        bubble = rule(".cc-bubble-user")
        self.assertIn("padding: var(--cc-space-8) var(--cc-space-12);", bubble)
        self.assertIn("font-size: var(--cc-body-size); line-height: var(--cc-body-lh);", bubble)
        self.assertIn("--cc-radius-code: var(--code-radius-code);", css)
        theme = css.split("@theme inline {", 1)[1].split("\n}", 1)[0]
        for line in ("--shadow-focus: var(--cc-shadow-focus);", "--shadow-float: var(--cc-shadow-float);",
                     "--radius-code: var(--cc-radius-code);", "--color-link: var(--cc-link);",
                     "--color-row-hover: var(--cc-row-hover);", "--color-tooltip: var(--cc-tooltip-bg);"):
            self.assertIn(line, theme)

    def test_components_use_the_focus_shadow_and_body_tokens(self):
        read = lambda rel: (SRC / rel).read_text(encoding="utf-8")
        # 侧栏只有容器，自己没有可聚焦的控件（侧栏里的按钮都是 cc-* 类，聚焦见 globals.css）。
        # 用户 11-10 定 shadcn/ui 整套搬进来作唯一标准组件库（docs/development/cc-ui-kit.md）：B2 / B8 删掉的输入框、Sheet、头像、
        # 分隔线、Button 回到库里，聚焦一律 --cc-shadow-focus（组件里不写 ring，闸门与本文件 ring 检查照旧拦）
        self.assertNotIn("focus-visible:", read("components/ui/sidebar.tsx"))
        for rel in ("input", "sheet", "avatar", "separator", "button"):
            self.assertNotRegex(read(f"components/ui/{rel}.tsx"), r"focus-visible:ring|\bring-\[", rel)
        # 弹窗默认的 × 第 11 轮起是图标按钮（.cc-icon-btn 的聚焦就是 --cc-shadow-focus）
        self.assertIn('className="cc-icon-btn cc-tap absolute end-(--cc-space-12) top-(--cc-space-12)"', read("components/ui/dialog.tsx"))
        self.assertIn(".cc-icon-btn:focus-visible { box-shadow: var(--cc-shadow-focus); }", self.css)
        # 聚焦不带光晕（用户 10-16）：整个 CC 前端不再有 ring 光晕写法（ring-[3px]、半透明 ring、ring-offset、focus 时的 ring-2）
        halo = re.compile(r"ring-\[\d|ring-ring|ring-offset|(?:focus|focus-visible|aria-invalid):ring-|ring-[a-z-]+/\d|outline-ring/\d")
        for path in sorted(SRC.rglob("*.ts*")) + [SRC / "globals.css"]:
            self.assertIsNone(halo.search(path.read_text(encoding="utf-8")), path)
        self.assertIn("shadow-pop", read("components/ui/dialog.tsx"))
        self.assertIn("bg-tooltip text-tooltip-ink", read("components/ui/tooltip.tsx"))
        # V18：提示框字号实测 caption 12/17、进出场 .cc-pop（快档、主缓动），不用 tw-animate
        self.assertIn('"cc-pop bg-tooltip text-tooltip-ink z-(--cc-z-tooltip) w-fit', read("components/ui/tooltip.tsx"))
        self.assertIn(" text-caption text-balance", read("components/ui/tooltip.tsx"))
        self.assertNotRegex(read("components/ui/tooltip.tsx"), r"animate-(?:in|out)\b|\b(?:fade|zoom|slide)-(?:in|out)|text-xs")
        thread = (SRC / "components/assistant-ui/thread.tsx").read_text(encoding="utf-8")
        self.assertIn('className="cc-reply px-(--cc-space-8) wrap-break-word"', thread)
        md = read("components/assistant-ui/markdown-text.tsx")
        # 块之间只用上外边距（设计文档 3.10）：段落、列表、表格、代码、引用、分隔线 0.75em，标题前 1.25em，第一块 0
        self.assertIn('"aui-md-p mt-(--cc-md-block) first:mt-0"', md)
        self.assertNotRegex(md, r"\bm[yb]-\d|last:mb-0")
        self.assertNotIn("aui-md-p leading-relaxed", md)
        for tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.assertRegex(md, r'"aui-md-' + tag + r' mt-\(--cc-md-heading\)[^"]* first:mt-0"', tag)
        for cls in ("aui-md-blockquote", "aui-md-hr", "aui-md-table-wrap", "aui-code-header-root"):
            self.assertRegex(md, cls + r'[^"]* mt-\(--cc-md-block\)[^"]* first:mt-0', cls)
        self.assertEqual(md.count("mt-(--cc-md-block) ps-(--cc-md-list-indent)"), 2)
        self.assertIn('<li className={cn("aui-md-li", className)} {...props} />', md)
        self.assertIn("[&>li]:ps-(--cc-md-li-indent)", md)
        # 表格：外圈 1px 环加圆角（10），里面细线
        self.assertIn("overflow-x-auto rounded-lg border-(length:--cc-ring-w) border-line first:mt-0", md)
        # 单元格（V13 统一一套 .cc-table）：最窄 96、左右 12、上下 6、靠起始边，表头字重 500；组件只留细线
        self.assertIn('"aui-md-table cc-table w-full border-separate border-spacing-0"', md)
        self.assertIn('"aui-md-th border-line border-b not-first:border-s', md)
        self.assertIn('"aui-md-td border-line border-b not-first:border-s', md)
        self.assertIn("min-width: var(--cc-cell-min-w); max-width: var(--cc-cell-max-w); padding: var(--cc-cell-py) var(--cc-cell-px); text-align: start;", self.css)
        self.assertIn(".cc-table th { font-weight: var(--cc-weight-medium); }", self.css)
        self.assertNotIn("bg-muted px-3", md)
        self.assertIn('"aui-md-a text-link hover:text-link/80 underline underline-offset-(--cc-link-offset)"', md)
        self.assertIn('"aui-md-inline-code bg-code-bg text-code-ink rounded-code px-(--cc-space-4) py-(--cc-space-2) font-mono text-(length:--cc-code-inline-size)"', md)
        self.assertIn("--cc-md-list-indent: 28px;", self.css)
        self.assertIn("--cc-md-li-indent: 7px;", self.css)
        self.assertNotIn("--cc-md-list-top", self.css)
        # 回复里的块（正文、步骤、文件卡）之间同样只用上外边距；回复下的操作行悬停淡入、没有悬停的设备常显
        self.assertIn("  .cc-reply > :where(:not(:first-child)) { margin-top: var(--cc-md-block); }", self.css)
        self.assertIn("  .cc-reply-actions { opacity: var(--cc-reveal-rest); transition: opacity var(--cc-reveal) var(--cc-ease); }",
                      self.css)
        self.assertIn('  [data-role="assistant"]:hover .cc-reply-actions, .cc-reply-actions:focus-within { opacity: 1; }', self.css)
        self.assertIn("  @media (hover: none) { .cc-reply-actions { opacity: 1; } }", self.css)
        bar = thread.split("const AssistantActionBar: FC = () => {", 1)[1].split("\n};", 1)[0]
        self.assertIn('autohide="never"', bar)
        self.assertIn("hideWhenRunning", bar)
        self.assertIn("cc-reply-actions", bar)
        # 栏宽 768：内容区左右各一份 --cc-thread-gutter（16），正文与输入框正好 --cc-thread-w 48rem；不再另设 --thread-max-width
        self.assertIn("max-w-[calc(var(--cc-thread-w)+var(--cc-thread-gutter)*2)] flex-1 flex-col px-(--cc-thread-gutter) pt-(--cc-thread-top)", thread)
        # 上沿（用户 11-06，照 Claude 桌面端）：滚动区顶上一段淡出层，不占版面；内容离上沿不小于淡出高；手机顶栏自己淡出，这里为 0；
        # 发出后组件库把提问顶到上沿，提问的外框往上多出淡出高（版面不变、那一截不接指针），气泡停在淡出区下面
        self.assertIn("pointer-events-none sticky top-0 z-(--cc-z-raise) -mb-(--cc-thread-fade) h-(--cc-thread-fade) shrink-0 bg-linear-to-b from-app to-transparent", thread)
        self.assertIn("--cc-thread-fade: var(--cc-space-24);", self.css)
        self.assertIn("--cc-thread-top: var(--cc-space-24);", self.css)
        phone = self.css.split(':root[data-cc-variant="phone"] {', 1)[1].split("}", 1)[0]
        self.assertIn("--cc-thread-fade: 0px;", phone)
        self.assertIn("--cc-thread-top: var(--cc-space-16);", phone)
        self.assertIn("margin-top: calc(0px - var(--cc-thread-fade)); padding-top: var(--cc-thread-fade); pointer-events: none;", self.css)
        self.assertIn(".cc-user-row > :where(*) { grid-column-start: 2; pointer-events: auto; }", self.css)
        # 滚动条不常显（用户 11-06，同 Claude）：全局细条、滑块平时透明（位置照留、出现时不跳），鼠标在这块滚动区上才出现
        self.assertIn("    scrollbar-width: thin;\n    scrollbar-color: transparent transparent;\n  }\n"
                      "  *:hover { scrollbar-color: var(--cc-fill-muted) transparent; }", self.css)
        self.assertEqual(self.css.count("scrollbar-color:"), 2)
        self.assertNotIn("--thread-max-width", thread)
        self.assertIn("--cc-thread-gutter: var(--cc-space-16);", self.css)
        self.assertIn("--cc-thread-w: 48rem;", self.css)

    def test_background_copies_follow_the_page_color(self):
        html = (ROOT / "apps/pearnly_core/pearnly_core/www/assistant.html").read_text(encoding="utf-8")
        self.assertIn('<meta name="theme-color" content="#fcfcfb" media="(prefers-color-scheme: light)" />', html)
        self.assertIn('<meta name="theme-color" content="#151515" media="(prefers-color-scheme: dark)" />', html)
        self.assertIn("html, body { margin: 0; height: 100%; background: #fcfcfb; }", html)
        self.assertIn("@media (prefers-color-scheme: dark) { html, body { background: #151515; } }", html)
        api = (ROOT / "apps/pearnly_core/pearnly_core/assistant/api.py").read_text(encoding="utf-8")
        self.assertIn("background:#fcfcfb;", api)
        self.assertIn("body{background:#151515;", api)
        splash = (ROOT / "scripts/build-ios-splash.py").read_text(encoding="utf-8")
        self.assertIn('THEMES = {"light": (252, 252, 251), "dark": (21, 21, 21)}', splash)
        tomo = (ROOT / "companion/src/companion/gui_tomo.py").read_text(encoding="utf-8")
        self.assertIn('APP_BG = {"light": "#fcfcfb", "dark": "#151515"}', tomo)
        self.assertIn('APP_INK = {"light": "#0b0b0b", "dark": "#f0efec"}', tomo)  # 同 --code-ink-1 浅 / 深
        vite = (ROOT / "frontend/assistant/vite.config.ts").read_text(encoding="utf-8")
        self.assertIn('background_color: "#fcfcfb",', vite)
        # 深色（测试窗口第 2 轮：手机深色下安卓系统导航条仍是白的）：页面报两种深浅；离线页同样；manifest 给深色的一份；
        # 设置里固定了浅 / 深色时运行时改 color-scheme，theme-color 跟着当前底色
        self.assertIn('<meta name="color-scheme" content="light dark" />', html)
        self.assertLess(html.index('name="color-scheme"'), html.index("<style>"))
        for meta in ('<meta name="color-scheme" content="light dark">',
                     '<meta name="theme-color" content="#fcfcfb" media="(prefers-color-scheme: light)">',
                     '<meta name="theme-color" content="#151515" media="(prefers-color-scheme: dark)">'):
            self.assertIn(meta, api)
        self.assertIn('user_preferences: { color_scheme_dark: { background_color: "#151515", theme_color: "#151515" } },', vite)
        main = (SRC / "main.tsx").read_text(encoding="utf-8")
        apply = main.split("const applyScheme = () => {", 1)[1].split("\n};", 1)[0]
        self.assertIn("colorScheme(theme);\n  themeColor(true);", apply)
        self.assertIn("const value = colorSchemeOf(theme);", main)
        self.assertIn('window.addEventListener("cc-theme", applyScheme);', main)
        appearance = (SRC / "lib/appearance.ts").read_text(encoding="utf-8")
        self.assertIn('return theme === "system" ? "light dark" : theme;', appearance)
        for text in (html, api, splash, tomo, vite):
            for old in ("#fbfbfb", "#f9f9f7", "#262624", "(249, 249, 247)", "(38, 38, 36)"):
                self.assertNotIn(old, text)
        self.assertEqual(PAGE_BG, {"light": CODE_COLORS["surface-1"][0], "dark": CODE_COLORS["surface-1"][1]})

    def test_tailwind_utilities_resolve_to_ccs(self):
        theme = self.css.split("@theme inline {", 1)[1].split("\n}", 1)[0]
        for line in ("--default-border-width: var(--cc-hairline);", "--shadow-sm: var(--cc-shadow-sm);",
                     "--radius-md: var(--cc-radius-md);", "--text-lg: var(--ccs-text-lg-size);",
                     "--text-lg--line-height: var(--ccs-text-lg-line-height);", "--color-warning: var(--cc-warning);"):
            self.assertIn(line, theme)
        # B8：text-xs / sm / base 在 V1 迁完后退出组件、4xl 与 3xl 同值，都从 @theme 删掉（闸门 R6 只放行这里接过的名字，删了才拦得住）
        for size in ("xs", "sm", "base", "4xl"):
            self.assertNotIn(f"--text-{size}:", theme)
            for path in sorted(SRC.rglob("*.ts*")):
                self.assertNotRegex(path.read_text(encoding="utf-8"), rf"(?<![\w-])text-{size}(?![\w-])", path)

    def test_shadcn_aliases_left_are_all_in_use(self):
        # B8 删掉了组件改名后没人用的 shadcn 别名（card、popover、primary、secondary、input、accent-foreground、sidebar-primary …）。
        # 留下的每一个：@theme 的 --color-<名> 有组件或 globals.css 的 @apply 在用，:root / .dark 里的 --<名> 有 @theme 接
        theme = theme_block(self.css)
        aliases = dict(re.findall(r"^  --color-([\w-]+): var\(--(?!cc-)([\w-]+)\);$", theme, re.M))
        self.assertTrue(aliases)
        components = "\n".join(p.read_text(encoding="utf-8") for p in sorted(SRC.rglob("*.ts*")))
        applied = " ".join(re.findall(r"@apply ([^;]+);", self.css))
        for name in aliases:
            pattern = rf"(?<![\w-])(?:[\w-]+-)?{re.escape(name)}(?:/\d+)?(?![\w-])"
            utility = rf"(?:^|[\s\"'`:])(?:bg|text|border|ring|outline|fill|stroke|divide|placeholder|marker:text)-{re.escape(name)}(?:/\d+)?(?![\w-])"
            self.assertTrue(re.search(utility, components) or re.search(pattern, applied), f"--color-{name} 没人用：删掉")
        block = self.css.split(":root, .dark {", 1)[1].split("\n}", 1)[0]
        for name in re.findall(r"^  --([\w-]+):", block, re.M):
            self.assertIn(name, aliases.values(), f"--{name} 没有 @theme 接，没人用：删掉")
        for gone in ("card", "popover", "primary", "secondary", "input", "accent-foreground", "sidebar-primary", "sidebar-accent",
                     "sidebar-border", "sidebar-ring"):
            self.assertNotIn(gone, aliases)

    def test_dependencies_left_by_the_migration_are_gone(self):
        # B8：tw-animate-css（遮罩、弹层、提示框进出场已换 .cc-overlay / .cc-pop）、tw-shimmer（从没用过）、
        # 减少动效的例外不再认 Tailwind 的 animate-spin（转圈都是 .cc-spinner）。class-variance-authority 11-10 随标准组件库回来
        # （shadcn 的变体写法，版本锁死，见 docs/development/cc-ui-kit.md）
        package = json.loads((ROOT / "frontend/assistant/package.json").read_text(encoding="utf-8"))
        lock = json.loads((ROOT / "frontend/assistant/package-lock.json").read_text(encoding="utf-8"))
        self.assertEqual(package["dependencies"]["class-variance-authority"], "0.7.1")
        for dep in ("tw-animate-css", "tw-shimmer"):
            self.assertNotIn(dep, package["dependencies"])
            self.assertNotIn(dep, lock["packages"][""]["dependencies"])
            self.assertNotIn(f"node_modules/{dep}", lock["packages"])
            self.assertNotIn(dep, self.css)
        self.assertIn(':root[data-cc-motion="reduce"] *:not(.cc-spinner, .cc-spin i),', self.css)
        self.assertNotIn("animate-spin", re.sub(r"/\*.*?\*/", "", self.css, flags=re.S))
        for path in sorted(SRC.rglob("*.ts*")):
            self.assertNotRegex(path.read_text(encoding="utf-8"), r"(?<![\w-])animate-spin(?![\w-])", path)


def theme_block(css):
    return css.split("@theme inline {", 1)[1].split("\n}", 1)[0]


class StandardLayerTests(unittest.TestCase):
    """标准层（标准化记录第 2 节，B1）：刻度层、@theme 接的字阶与字重、cn() 认识这些名字。"""

    def setUp(self):
        self.css = (SRC / "globals.css").read_text(encoding="utf-8")

    def test_type_scale_and_weights_are_wired_into_the_theme(self):
        theme = theme_block(self.css)
        for name, (size, lh) in {
            "caption": ("--cc-text-caption", "--cc-text-caption-lh"), "footnote": ("--cc-text-footnote", "--cc-text-footnote-lh"),
            "group": ("--cc-group-font", "--cc-group-lh"), "panel": ("--cc-panel-font", "--cc-panel-lh"),
            "body": ("--cc-row-font", "--cc-row-lh"), "subhead": ("--cc-text-subhead", "--cc-text-subhead-lh"),
            "prose": ("--cc-text-prose", "--cc-text-prose-lh"), "title": ("--cc-text-title", "--cc-text-title-lh"),
            "page": ("--cc-text-page", "--cc-text-page-lh"),
        }.items():
            self.assertIn(f"  --text-{name}: var({size});\n  --text-{name}--line-height: var({lh});", theme, name)
        self.assertIn("--text-page--font-weight: var(--cc-text-page-weight);", theme)
        cc = cc_block(self.css, ":root")
        # 全部引用 Claude 设计系统实测的字阶（设计文档 2.2）
        for name, target in {"--cc-text-subhead": "--code-text-heading", "--cc-text-prose": "--code-text-prose",
                             "--cc-text-title": "--code-text-title", "--cc-text-caption": "--code-text-caption",
                             "--cc-text-footnote": "--code-text-footnote"}.items():
            self.assertEqual(cc[name], f"var({target})", name)
        for name, weight in {"normal": "regular", "medium": "medium", "semibold": "semibold", "bold": "bold"}.items():
            self.assertIn(f"  --font-weight-{name}: var(--cc-weight-{weight});", theme)
            self.assertEqual(cc[f"--cc-weight-{weight}"], f"var(--ccs-font-weight-{name})")
        self.assertIn("--breakpoint-md: 768px;", theme)
        # V2：Tailwind 默认过渡接到设计系统的快档与主缓动
        self.assertIn("--default-transition-duration: var(--cc-dur-fast);", theme)
        self.assertIn("--default-transition-timing-function: var(--cc-ease);", theme)

    def test_cn_knows_the_theme_names(self):
        # 2.5：tailwind-merge 要登记 @theme 接过的字阶与字重名，与 globals.css 两边一致
        theme = theme_block(self.css)
        sizes = sorted(set(re.findall(r"^  --text-([a-z]+):", theme, re.M)) - {"xs", "sm", "base", "lg", "xl"} - {"2xl", "3xl", "4xl"})
        weights = sorted(re.findall(r"^  --font-weight-([a-z]+):", theme, re.M))
        utils = (SRC / "lib/utils.ts").read_text(encoding="utf-8")
        listed = lambda name: sorted(re.findall(r'"([a-z]+)"', utils.split(f"export const {name} = [", 1)[1].split("]", 1)[0]))
        self.assertEqual(listed("TEXT_SIZES"), sizes)
        self.assertEqual(listed("FONT_WEIGHTS"), weights)
        # @theme 接过的动画名（B2 起骨架用 animate-cc-pulse）
        animations = sorted(re.findall(r"^  --animate-([a-z-]+):", theme, re.M))
        self.assertEqual(sorted(re.findall(r'"([a-z-]+)"', utils.split("export const ANIMATIONS = [", 1)[1].split("]", 1)[0])), animations)

    @unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
    def test_cn_merges_type_scale_names_as_sizes_not_colors(self):
        run_ts(r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { cn } from "@/lib/utils";
// 字号与字色各留一个（原来 text-caption 被当成颜色，text-ink-3 就丢了）
assert.equal(cn("text-ink-3", "text-caption"), "text-ink-3 text-caption");
assert.equal(cn("text-caption", "text-ink-3"), "text-caption text-ink-3");
// 同是字号：后一个赢
assert.equal(cn("text-sm", "text-caption"), "text-caption");
assert.equal(cn("text-body", "text-page"), "text-page");
assert.equal(cn("text-prose text-ink", "text-(length:--cc-body-size)"), "text-ink text-(length:--cc-body-size)");
// 字重
assert.equal(cn("font-medium", "font-semibold"), "font-semibold");
assert.equal(cn("font-medium text-caption", "text-ink-2"), "font-medium text-caption text-ink-2");
// 动画名：后一个赢（调用方能用 animate-none 关掉骨架的呼吸）
assert.equal(cn("animate-cc-pulse h-(--cc-skeleton-h)", "animate-none"), "h-(--cc-skeleton-h) animate-none");
(globalThis as any).done();
""")

    def test_one_breakpoint_text_in_three_places(self):
        # 2.1「断点」：hooks/use-mobile.ts 的 MOBILE_QUERY、Tailwind 的 max-md / md 生成的查询、globals.css 的 @media 同一段文本
        mobile = (SRC / "hooks/use-mobile.ts").read_text(encoding="utf-8")
        self.assertIn("export const MOBILE_BREAKPOINT = 768;", mobile)
        self.assertIn("export const MOBILE_QUERY = `(width < ${MOBILE_BREAKPOINT}px)`;", mobile)
        query = "(width < 768px)"
        self.assertIn("--breakpoint-md: 768px;", theme_block(self.css))
        widths = re.findall(r"@media[^{]*?(\([^()]*\bwidth\b[^()]*\))", re.sub(r"/\*.*?\*/", "", self.css, flags=re.S))
        self.assertTrue(widths)
        self.assertEqual(set(widths) - {query, "(width >= 768px)"}, set(), widths)

    @unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
    def test_tailwind_generates_the_same_breakpoint_text(self):
        # 用前端依赖里的 Tailwind 现编 globals.css：max-md: / md: 生成的查询与 MOBILE_QUERY 一字不差（V37：原来是 (max-width: 767px)，
        # 767.5 宽时 max-md: 的类生效、变体却判成 web）
        script = r"""
const path = require("path");
const fs = require("fs");
const front = process.argv[2];
(async () => {
  const { compile } = await import(path.join(front, "node_modules/tailwindcss/dist/lib.mjs"));
  const css = fs.readFileSync(path.join(front, "src/globals.css"), "utf8");
  // 样式包按 package.json 的 style / exports["."].style / main 找入口（同构建时的解析），相对路径照常
  const resolve = (id, base) => {
    if (id.startsWith(".")) return path.resolve(base, id);
    const name = id.startsWith("@") ? id.split("/").slice(0, 2).join("/") : id.split("/")[0];
    const dir = path.join(front, "node_modules", name);
    const sub = id.slice(name.length + 1);
    if (sub) return path.join(dir, sub.endsWith(".css") ? sub : `${sub}.css`);
    const pkg = JSON.parse(fs.readFileSync(path.join(dir, "package.json"), "utf8"));
    const entry = pkg.style ?? pkg.exports?.["."]?.style ?? pkg.main;
    return path.join(dir, entry);
  };
  const loadStylesheet = async (id, base) => { const file = resolve(id, base); return { path: file, base: path.dirname(file), content: fs.readFileSync(file, "utf8") }; };
  const compiler = await compile(css, { base: path.join(front, "src"), loadStylesheet });
  process.stdout.write(compiler.build(["max-md:hidden", "md:flex"]));
})().catch((e) => { console.error(e); process.exit(1); });
"""
        with tempfile.TemporaryDirectory() as tmp:
            runner = pathlib.Path(tmp) / "tw.cjs"
            runner.write_text(script, encoding="utf-8")
            out = subprocess.run([NODE, str(runner), str(SRC.parent)], capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        built = out.stdout
        self.assertTrue("@media (width < 768px) {\n    .max-md\\:hidden" in built, "max-md: 没有生成 (width < 768px)")
        self.assertTrue("@media (width >= 768px) {\n    .md\\:flex" in built, "md: 没有生成 (width >= 768px)")
        # 生成的 CSS 里只有这一条宽度断点（没有 48rem 的写法，也没有 max-width: 767px 一类）
        widths = set(re.findall(r"@media[^{]*?(\([^()]*\bwidth\b[^()]*\))", built))
        self.assertEqual(widths, {"(width < 768px)", "(width >= 768px)"}, sorted(widths))

    def test_the_scale_layer_has_one_definition_per_value(self):
        # 2.4 第 1 / 6 条：刻度只有一份，刻度层这一块里不出现两个定义完全相同的变量
        block = self.css.split("/* ── 刻度层", 1)[1].split("\n}", 1)[0]
        defs = re.findall(r"^  (--cc-[\w-]+):\s*([^;]+);", block, re.M)
        self.assertGreater(len(defs), 60)
        seen = {}
        for name, value in defs:
            self.assertNotIn(value.strip(), seen, f"{name} 与 {seen.get(value.strip())} 定义相同")
            seen[value.strip()] = name
        names = [n for n, _ in defs]
        for prefix in ("--cc-space-", "--cc-control", "--cc-icon", "--cc-z-", "--cc-dur", "--cc-weight-", "--cc-radius-"):
            self.assertTrue(any(n.startswith(prefix) for n in names), prefix)
        # 间距刻度按像素命名，值就是名字（设计文档 2.3 的 --code-gap / pad）
        spacing = {n: v for n, v in defs if n.startswith("--cc-space-")}
        self.assertEqual(list(spacing), [f"--cc-space-{n}" for n in (2, 4, 6, 8, 12, 16, 24, 28, 40)])
        code = code_block(self.css, ":root")
        for name, value in spacing.items():
            target = re.fullmatch(r"var\((--code-[\w-]+)\)", value).group(1)
            self.assertEqual(code[target], name.rsplit("-", 1)[1] + "px", name)


# 2.4 第 6 条「每个 --cc-* 至少被引用一次」：B1 一次登记了后面各批组件迁移要用的用途变量，B2–B7 接上一个就从待接表（AWAITING）里删一个；
# B8 收口时表已清空并删掉（最后没人用的 --cc-control-nested 一并删了）。之后新登记的 --cc-* 当批就要有人用，没人引用就失败。


def cc_references():
    """globals.css 与组件里对 --cc-* 的引用：var(--cc-x)、-(--cc-x)、JS 里写的名字；模板拼接 `--cc-status-${k}` 按前缀算（2.4 第 4 条）。"""
    css = re.sub(r"/\*.*?\*/", "", (SRC / "globals.css").read_text(encoding="utf-8"), flags=re.S)
    names = {m.group(1) for m in re.finditer(r"(?<![\w-])(--cc-[\w-]+)(?!\s*:)", css)}
    prefixes = set()
    for path in SRC.rglob("*.ts*"):
        for m in re.finditer(r"(?<![\w-])(--cc-[\w-]*)(\$\{)?", path.read_text(encoding="utf-8")):
            (prefixes if m.group(2) or m.group(1).endswith("-") else names).add(m.group(1))
    defined = set(re.findall(r"(?<![\w-])(--cc-[\w-]+)\s*:", css))
    return defined, names, prefixes


class TokenUseTests(unittest.TestCase):
    def test_every_cc_token_is_used(self):
        defined, names, prefixes = cc_references()
        used = lambda name: name in names or any(name.startswith(p) for p in prefixes)
        unused = sorted(n for n in defined if not used(n))
        self.assertEqual(unused, [], "定义了却没人引用：删掉")


class TokenGateTests(unittest.TestCase):
    THEME = """@theme inline {
  --color-ink: var(--cc-ink);
  --color-danger: var(--cc-danger);
  --radius-md: var(--cc-radius-md);
  --radius-dialog: var(--cc-radius-dialog);
  --shadow-sm: var(--cc-shadow-sm);
}
"""

    def scan(self, source, name="components/x.tsx"):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "globals.css").write_text(self.THEME + ":root { --cc-ink: #141413; }\n", encoding="utf-8")
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source, encoding="utf-8")
            (root / "node_modules/lib").mkdir(parents=True)
            (root / "node_modules/lib/x.tsx").write_text('const c = "#ff0000";', encoding="utf-8")
            return [(rule, snippet) for _, _, rule, snippet in gate.scan(str(root))]

    def test_hard_coded_values_are_blocked(self):
        bad = {
            'const a = "#c0392b";': "color-hex",
            'const b = { color: "rgba(0,0,0,.5)" };': "color-function",
            '<i className="text-red-500 hover:bg-emerald-50" />': "color-palette",
            '<i className="bg-black/50" />': "color-palette",
            '<i className="[&_svg]:text-white" />': "color-palette",
            '<i className="rounded-[14px]" />': "radius",
            '<i className="rounded-2xl" />': "radius",
            '<i className="p-2 rounded" />': "radius",
            '<i className="shadow-[0_2px_8px_var(--x)]" />': "shadow",
            '<i className="shadow-2xl" />': "shadow",
            '<i className="card shadow" />': "shadow",
            '<i className="drop-shadow-md" />': "shadow",
            '<i style={{ borderRadius: 12 }} />': "style-borderRadius",
            '<i style={{ boxShadow: "0 1px 2px black" }} />': "style-boxShadow",
            '<i style={{ color: "white" }} />': "style-color",
        }
        for source, rule in bad.items():
            self.assertIn(rule, [r for r, _ in self.scan(source)], source)

    def test_variables_and_mapped_utilities_pass(self):
        good = "\n".join([
            '<i className="text-ink bg-danger/10 rounded-md rounded-dialog rounded-full rounded-t-md rounded-[var(--cc-radius-bubble)]" />',
            '<i className="shadow-sm shadow-none shadow-[var(--cc-shadow-pop)] shadow-(--cc-shadow-pop) shadow-ink/10" />',
            '<i className="transition-[color,box-shadow] text-(length:--cc-text-sm) from-transparent" />',
            '<i style={{ color: "var(--cc-success)", boxShadow: "var(--cc-shadow-sm)", fill: "currentColor" }} />',
            'const url = "https://example.com/#add"; // 注释里的 #c0392b、text-red-500、rounded-2xl 不算',
            "/* rgba(0,0,0,.1) shadow-2xl */",
        ])
        self.assertEqual(self.scan(good), [])

    def test_only_node_modules_and_build_output_are_excluded(self):
        self.assertEqual(gate.SKIP_DIRS, {"node_modules", "dist", "build", ".vite"})
        self.assertNotIn("IGNORE", dir(gate))
        self.assertEqual(self.scan('const c = "#abcdef";', name="lib/x.ts"), [("color-hex", "#abcdef")])

    def test_the_assistant_frontend_passes_and_ci_runs_the_gate(self):
        result = subprocess.run([sys.executable, str(GATE)], capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        workflow = (ROOT / ".github/workflows/development.yml").read_text(encoding="utf-8")
        self.assertIn("run: python3 scripts/check-frontend-tokens.py", workflow)
        self.assertIn("run: python3 tests/test_cc_ccs.py", workflow)


def token_value(defs, name):
    """globals.css 里一个变量一路 var() 引用下去的取值（只认整串是一个 var(--x) 的引用）。"""
    value = defs[name].strip()
    while (m := re.fullmatch(r"var\((--[\w-]+)\)", value)):
        value = defs[m.group(1)].strip()
    return value


class ComponentLibraryTests(unittest.TestCase):
    """标准化 B2（组件库，记录 4.2）：components/ui 只留在用的部件、写死值换成标准层变量；JS 用到的值用时从 globals.css 读，
    回退常量与 globals.css 同值；三份「CSS 值 → 数字」的解析合成 lib/css-var.ts。"""

    def setUp(self):
        self.css = (SRC / "globals.css").read_text(encoding="utf-8")
        self.defs = {**code_block(self.css, ":root"), **cc_block(self.css, ":root")}
        self.read = lambda rel: (SRC / rel).read_text(encoding="utf-8")

    def test_js_fallbacks_match_globals_css(self):
        # 2.6：菜单离边 / 离触发器 / 子菜单离父菜单、提示框延时只在 globals.css 定值，JS 用时读；回退常量与它同值
        menu = self.read("components/ui/menu.tsx")
        for const, name in (("MENU_EDGE", "--cc-menu-edge"), ("MENU_OFFSET", "--cc-menu-offset"),
                            ("MENU_SUB_OFFSET", "--cc-menu-sub-offset")):
            fallback = re.search(rf"^export const {const} = (\d+);$", menu, re.M).group(1)
            self.assertEqual(token_value(self.defs, name), f"{fallback}px", name)
            self.assertIn(f'fixedPx("{name}", {const})', menu)
        self.assertIn("collisionPadding = menuEdge(),", menu)
        self.assertIn("sideOffset={sideOffset ?? menuSubOffset()}", menu)
        self.assertNotRegex(menu, r"(?:sideOffset|collisionPadding)\s*=\s*[1-9]")
        tooltip = self.read("components/ui/tooltip.tsx")
        fallback = re.search(r"^export const TOOLTIP_DELAY = (\d+);$", tooltip, re.M).group(1)
        self.assertEqual(token_value(self.defs, "--cc-tooltip-delay"), f"{fallback}ms")
        self.assertIn('fixedMs("--cc-tooltip-delay", TOOLTIP_DELAY)', tooltip)
        self.assertIn("delayDuration={delayDuration ?? tooltipDelay()}", tooltip)
        # V7：提示框盖过菜单（原来 50，被菜单 60 盖住）
        self.assertEqual(tooltip.count("z-(--cc-z-tooltip)"), 2)
        self.assertNotRegex(tooltip, r"\bz-\d")
        self.assertEqual(token_value(self.defs, "--cc-z-tooltip"), "90")
        self.assertGreater(int(token_value(self.defs, "--cc-z-tooltip")), int(token_value(self.defs, "--cc-z-confirm")))
        # 提示框不用在外面包 Provider：每个 Tooltip 自带一层，main.tsx、侧栏原来那几层从来不起作用
        self.assertNotIn("TooltipProvider", self.read("main.tsx"))
        self.assertNotIn("TooltipProvider", self.read("components/ui/sidebar.tsx"))

    def test_sidebar_list_fallbacks_match_globals_css(self):
        # B6（2.6）：侧栏列表预取下一页的距离（IntersectionObserver 的 rootMargin）与拖动浮层层级只在 globals.css 定值，
        # 建观察器、拿起时读；回退常量与它同值
        rows = self.read("components/assistant-ui/thread-list.tsx")
        fallback = re.search(r"^export const OBSERVE_MARGIN = (\d+);$", rows, re.M).group(1)
        self.assertEqual(token_value(self.defs, "--cc-observe-margin"), f"{fallback}px")
        self.assertIn('fixedPx("--cc-observe-margin", OBSERVE_MARGIN)', rows)
        self.assertIn("{ rootMargin: `${observeMargin()}px` }", rows)
        self.assertNotIn('rootMargin: "', rows)
        drag = self.read("components/ui/drag.tsx")
        fallback = re.search(r"^export const OVERLAY_Z = (\d+);$", drag, re.M).group(1)
        self.assertEqual(token_value(self.defs, "--cc-z-drag"), fallback)
        self.assertIn('fixedPx("--cc-z-drag", OVERLAY_Z)', drag)
        # 拖动的读时长解析与其他地方同一份（lib/css-var.ts），不从 hover-scroll 的再导出拿
        self.assertIn('import { cssMs, fixedPx } from "@/lib/css-var";', drag)
        self.assertNotIn("@/lib/hover-scroll", drag)

    def test_the_component_library_is_the_registered_set(self):
        # 11-10 起 components/ui 是唯一标准组件库：文件清单 = components/NOTICE.md 的登记表（tests/test_cc_ui_kit.py 逐项核对上游与提交）
        ui = SRC / "components/ui"
        notice = self.read("components/NOTICE.md")
        listed = sorted(set(re.findall(r"^\| `([\w-]+\.tsx)` \|", notice, re.M)))
        self.assertEqual(sorted(p.name for p in ui.glob("*.tsx")), listed)
        exports = lambda rel: sorted(re.findall(r"^  (\w+),$", self.read(rel).split("\nexport {\n", 1)[1].split("};", 1)[0], re.M))
        self.assertEqual(exports("components/ui/sidebar.tsx"),
                         ["Sidebar", "SidebarContent", "SidebarFooter", "SidebarHeader", "SidebarInset", "SidebarProvider", "useSidebar"])
        self.assertEqual(exports("components/ui/dialog.tsx"), ["Dialog", "DialogClose", "DialogContent", "DialogDescription", "DialogFooter",
                                                               "DialogHeader", "DialogHeading", "DialogOverlay", "DialogPortal", "DialogSurface",
                                                               "DialogTitle", "DialogTrigger"])
        # V9：图片预览（唯一用组件库弹窗的地方）同整窗弹窗圆角 16（--cc-radius-dialog，外壳实测），原来 10
        dialog = self.read("components/ui/dialog.tsx")
        self.assertIn(" rounded-dialog border ", dialog)
        self.assertNotIn("rounded-lg", dialog)
        # V38：遮罩与弹层的进出场同其他弹层（.cc-overlay / .cc-pop），不用 tw-animate
        self.assertIn('"cc-overlay z-(--cc-z-sheet)"', dialog)
        self.assertIn('"cc-pop bg-background cc-modal fixed', dialog)
        self.assertNotRegex(dialog, r"animate-(?:in|out)\b|\b(?:fade|zoom)-(?:in|out)|duration-\d")
        # Button：B8 删掉、11-10 随标准组件库回来；它自己不带外观，只落到现有按钮类（换上之后看不出变化）
        button = self.read("components/ui/button.tsx")
        for cls in ('"cc-btn"', '"cc-btn-sm"', '"cc-card-btn"', '"cc-icon-btn"', '"cc-row-btn"', '"cc-link-btn"'):
            self.assertIn(cls, button)
        self.assertNotRegex(button, r"\b(?:h|px|py|gap|text|bg|rounded)-[\w(]")
        # 侧栏没有随机宽度的骨架（比对工具要稳定），也没有手机分支（手机是 mobile-shell 的抽屉）
        sidebar = self.read("components/ui/sidebar.tsx")
        self.assertNotIn("Math.random", sidebar)
        self.assertNotIn("<Sheet", sidebar)

    def test_sidebar_width_is_one_token(self):
        # 2.4 第 3 条：--sidebar-width 别名改成 --cc-sidebar-w，分隔条写的也是它（本机记住的宽度仍按 cc.sidebar.width 存）
        for path in sorted(SRC.rglob("*.ts*")):
            self.assertNotIn("--sidebar-width", path.read_text(encoding="utf-8"), path)
        split = self.read("components/split-handle.tsx")
        self.assertIn('  key: "cc.sidebar.width",\n  cssVar: "--cc-sidebar-w",', split)
        sidebar = self.read("components/ui/sidebar.tsx")
        self.assertEqual(sidebar.count("w-(--cc-sidebar-w)"), 2)   # 占位与侧栏本体
        self.assertIn("group-data-[collapsible=offcanvas]:-start-(--cc-sidebar-w)", sidebar)
        self.assertEqual(sidebar.count("px-(--cc-sidebar-pad)"), 2)   # 侧栏头、脚的左右
        # V11：收起、展开 200ms 主缓动（原来 Tailwind 的匀速 linear）
        self.assertEqual(sidebar.count("duration-(--cc-dur) ease-cc"), 2)
        self.assertNotIn("ease-linear", sidebar)
        # V5：骨架的明暗呼吸同运行中的脉冲点（--cc-pulse 1.2s、透明度 0.35↔1），不再是 Tailwind 的 pulse（2s、1↔0.5）
        self.assertIn('cn("bg-accent animate-cc-pulse", block ? "size-full" : "rounded-md h-(--cc-skeleton-h)", className)', self.read("components/ui/skeleton.tsx"))
        self.assertIn("--animate-cc-pulse: cc-pulse var(--cc-pulse) var(--cc-ease-pulse) infinite;", self.css)

    @unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
    def test_css_values_are_read_when_used(self):
        run_ts(r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { cssMs, cssPx, cssVar, fixedMs, fixedPx } from "@/lib/css-var";
import * as hoverScroll from "@/lib/hover-scroll";
import * as companyPanel from "@/lib/company-panel";
const g = globalThis as any;
// 三份解析合成一份：只从 lib/css-var.ts 导出，原来的两处再导出 B8 删掉了
assert.equal("cssMs" in hoverScroll, false);
assert.equal("cssPx" in companyPanel, false);
assert.equal(cssMs("150ms", 0), 150);
assert.equal(cssMs(" 0.3s", 0), 300);
assert.equal(cssMs("", 7), 7);
assert.equal(cssPx("280px"), 280);
assert.equal(cssPx(" 24rem", 16), 384);
assert.equal(cssPx("var(--x)"), 0);
assert.equal(cssPx("x", 16, 5), 5);
g.innerWidth = 1000;
assert.equal(cssPx("80vw"), 800);
// 不在浏览器里（没有 getComputedStyle）：读到空串，用回退值
assert.equal(cssVar("--cc-menu-edge"), "");
assert.equal(fixedPx("--cc-menu-edge", 8), 8);
// 样式表还没生效（读到空）：用回退值、不记住；生效后读到就记住，之后不再读样式
const vars: Record<string, string> = {};
let reads = 0;
g.getComputedStyle = () => ({ getPropertyValue: (name: string) => { reads++; return vars[name] ?? ""; } });
assert.equal(fixedPx("--cc-menu-edge", 8), 8);
vars["--cc-menu-edge"] = "12px";
assert.equal(fixedPx("--cc-menu-edge", 8), 12);
vars["--cc-menu-edge"] = "20px";
const before = reads;
assert.equal(fixedPx("--cc-menu-edge", 8), 12);
assert.equal(reads, before);
vars["font-size"] = "20px";
vars["--cc-x"] = "1rem";
assert.equal(fixedPx("--cc-x", 0), 20);
vars["--cc-tooltip-delay"] = "0ms";
assert.equal(fixedMs("--cc-tooltip-delay", 300), 0);
vars["--cc-tooltip-delay"] = "300ms";
assert.equal(fixedMs("--cc-tooltip-delay", 300), 0);
g.done();
""", stubs={"socket.io-client": "export const io = () => ({ on() {}, off() {}, emit() {}, connect() {}, disconnect() {} });",
            "@/lib/profile": 'export const APP_NAME = "CC"; export const useProfile = () => undefined; export const loadProfile = async () => ({});'})

    @unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
    def test_tooltip_delay_comes_from_globals_css(self):
        # 组件库换成记下 props 的空壳：提示框交给组件库的延时是 globals.css 的 --cc-tooltip-delay（用时读）；写明的照样用
        fake = r"""
import { createElement } from "react";
const g = globalThis as any;
g.seen = [] as Array<{ part: string; props: any }>;
const part = (name: string) => (props: any) => {
  g.seen.push({ part: name, props });
  return createElement("div", null, props.children);
};
export const Tooltip: any = Object.fromEntries(["Provider", "Root", "Trigger", "Portal", "Content", "Arrow"].map((n) => [n, part(n)]));
"""
        run_ts(r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { createElement as h } from "react";
import { renderToStaticMarkup } from "react-dom/server.browser";
import { Tooltip, TooltipProvider } from "@/components/ui/tooltip";
const g = globalThis as any;
g.getComputedStyle = () => ({ getPropertyValue: (name: string) => (name === "--cc-tooltip-delay" ? "250ms" : "") });
renderToStaticMarkup(h(Tooltip, null, "x"));
assert.equal(g.seen.find((s: any) => s.part === "Provider").props.delayDuration, 250);
g.seen.length = 0;
renderToStaticMarkup(h(TooltipProvider, { delayDuration: 0 }, "x"));
assert.equal(g.seen.find((s: any) => s.part === "Provider").props.delayDuration, 0);
g.done();
""", stubs={"radix-ui": fake})


class CardRuleTests(unittest.TestCase):
    def test_cards_in_the_conversation_follow_the_card_rules(self):
        steps = (SRC / "components/tool-uis/steps.tsx").read_text(encoding="utf-8")
        # 卡内不套滚动：步骤详情自动撑高，长了收起
        self.assertNotRegex(steps, r"max-h-|overflow-(?:y-)?auto|overflow-scroll")
        self.assertIn("{input && <Clipped text={input} />}", steps)
        # 能点的：内容展开「… N 行」、步骤行、步骤组摘要（允许卡的问话照 Claude 不是按钮，第 10 轮起不再算点按区）
        self.assertEqual(steps.count("cc-tap"), 3)
        thread = (SRC / "components/assistant-ui/thread.tsx").read_text(encoding="utf-8")
        pending = thread.split("const PendingSendBubble: FC = () => {", 1)[1].split("\n};", 1)[0]
        self.assertNotIn("animate-spin", pending)
        # 发送中的附件：同发出后的卡片，缩略图位置是骨架（V31，attachment.tsx 的 PendingAttachments）
        self.assertIn("<PendingAttachments names={pending.files} ids={pending.ids} />", pending)
        attachment = (SRC / "components/assistant-ui/attachment.tsx").read_text(encoding="utf-8")
        self.assertIn('{loading ? <Skeleton block /> : <AttachmentThumbnail', attachment)
        files = thread.split("const MessageFiles: FC = () => {", 1)[1].split("\n};", 1)[0]
        self.assertIn('className="cc-icon-btn cc-tap"', files)
        # 提醒卡的「打开通知」在卡片里、底部靠右，用卡片按钮（同允许卡，用户 10-17）；没打开的原因在按钮上方一行
        notice = thread.split("const NoticeMessage: FC = () => {", 1)[1].split("\n};", 1)[0]
        self.assertNotIn("cc-btn ", notice)
        card = notice[notice.index('role="note"'):]
        foot = card[card.index('<div className="cc-ask-foot">'):]
        self.assertLess(foot.index("push.failure"), foot.index('<div className="cc-card-actions">'))
        self.assertIn('<button type="button" className="cc-card-btn" onClick={() => void push.enable()}>', foot)
        self.assertLess(card.index("{noticeTime(createdAt)}"), card.index('<div className="cc-ask-foot">'))
        css = (SRC / "globals.css").read_text(encoding="utf-8")
        # 触屏（手机变体，或粗指针且不是桌面窗口：data-cc-touch，标准化记录 V3）；CC 桌面版在触屏上不改电脑值
        self.assertIn(":root[data-cc-touch] .cc-tap { min-height: var(--cc-tap); min-width: var(--cc-tap); }", css)
        self.assertNotIn("@media (pointer: coarse) { .cc-tap", css)
        # 月份、分店胶囊外观 28 不变，触屏点按区上下补到 44（V3）
        self.assertIn(':root[data-cc-touch] .cc-chip-btn::after { content: ""; position: absolute; inset: calc((var(--cc-control-sm) - var(--cc-tap)) / 2) 0; }', css)
        self.assertIn("--cc-tap: 2.75rem;", css)

    def test_steps_follow_claude_code(self):
        # 设计文档 3.11：连续工具调用收成一行摘要（进行中仍是「正在运行」，做完按类计数、带失败数）；点开是细框卡片，
        # 一步一行、只写一句说明（没有图标），失败的行尾红字（沿用「失败」词条）；再点开才看命令与输出
        steps = (SRC / "components/tool-uis/steps.tsx").read_text(encoding="utf-8")
        group = steps[steps.index("export const StepsGroup"):]
        self.assertIn("const title = groupLive(group.status)\n    ? steps.running\n"
                      "    : summaryText(summarize(tools.map(toStepPart), labels.done), steps.summary, labels.done, { asks: labels.ask, failed: steps.failed });", group)
        # 第 8 轮：点了「拒绝」的一步没做，摘要与行都写卡片上的问话（去掉问号）加「已拒绝」，不写做完的说法
        self.assertIn("return { toolName: tool.toolName, failed: stepFailed(tool), denied: stepDenied(tool), undone: stepUndone(tool) };", steps)
        self.assertIn('<button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="cc-steps-summary cc-tap">',
                      group)
        # 一张卡片、一步一行：组给卡片，组里的每一步不再各包一层（测试窗口 S2：外卡套内卡）
        self.assertIn('<div className="cc-steps-card">\n          <InStepsGroup.Provider value={true}>{children}</InStepsGroup.Provider>', group)
        self.assertIn('if (inGroup) return <>{children}</>;', steps)
        self.assertIn('return <div className="cc-steps-card">{children}</div>;', steps)
        # 允许 / 拒绝卡不进组（等回答的要看得见，点完的照 Claude 留在原处），也放进同样带环的卡片
        thread = (SRC / "components/assistant-ui/thread.tsx").read_text(encoding="utf-8")
        # 代录卡片与通用提问卡片 ask_user（CARD_TOOLS）同样不进组
        self.assertIn('part.type === "tool-call" && (CARD_TOOLS.has(part.toolName) || approvalCard(part as unknown as CardPart, labels)) ? [] : groupByBase(part, context)', thread)
        self.assertIn('<LoneStep part={part as unknown as CardPart}>\n                        <ToolFallbackComponent {...part} />', thread)
        self.assertNotIn('<div className="cc-steps-card">', thread)
        self.assertNotIn("steps.steps(", steps)
        row = steps[steps.index("const PlainStep"):steps.index("/** 卡片上的问话")]
        self.assertIn("const errored = stepFailed({ result, isError, status });", row)
        self.assertIn('{errored && <span className="cc-step-failed">{steps.failed}</span>}', row)
        self.assertIn('className="cc-step-row cc-tap"', row)
        # 同 Claude Code 实测：行字淡色、一行省略；能展开的行尾 12px 箭头（展开转 90°），失败的「失败」在箭头前；没详情的行没有箭头
        self.assertIn('<Marquee className="min-w-0 flex-1 truncate">', row)   # 放不下时悬停滚动（components/ui/marquee.tsx）
        self.assertIn('{errored && <span className="cc-step-failed">{steps.failed}</span>}\n'
                      '        {expandable && <ChevronRightIcon aria-hidden />}\n      </button>', row)
        # 允许 / 拒绝卡（拒绝了、允许了却没存上的也是）不在这里：卡片写问话、点完一行所选那一项（用户 10-17），步骤行不再写「已拒绝」
        self.assertIn("return card ? <AskStep {...props} card={card} labels={labels} /> : <PlainStep {...props} labels={labels} />;", steps)
        self.assertNotIn("cc-step-denied", steps)
        # 出卡片前就核出要拒绝的那一步（没做成）写问话，其余写步骤名（第 10 轮审查，undoneText）
        self.assertIn("{undone ?? step.verb}\n          {step.target", row)
        # 本站工具的行后面带「 · 对象」（单号、账套文件夹名…，lib/step-subject.ts），同一个工具连调几次也分得清；
        # 只在展开的行里用，摘要行（按类计数）与工作状态行不用
        self.assertIn("const subject = step.own ? stepSubject(args as Args, output?.text, known) : \"\";", row)
        self.assertIn('{subject && <span className="cc-step-target">{` · ${subject}`}</span>}', row)
        self.assertEqual(steps.count("stepSubject("), 1)
        # 记录名字从整段对话的结果里认（推送那一步的结果里没有单号，测试窗口第 2 轮），不只这条回复
        self.assertIn("useAuiState((s) => knownRecords(s.thread.messages as readonly MessageLike[]))", steps)
        # 各步共用一份：同一个消息数组只算一次，结果都没变（流式只来文字）交回同一个 Map，不随每个字重画
        self.assertIn("knownByMessages.set(messages, lastKnown.known);", steps)
        self.assertIn("results.every((result, i) => result === lastKnown.results[i])", steps)
        self.assertNotIn("s.message.parts);\n  return useMemo", steps)
        # 点开的本站工具参数与结果只显示给人看的（lib/step-detail.ts）；内置工具照原样
        self.assertIn("input: detailArgs(args), showOutput: true, own: true", steps)
        self.assertIn("(outputText ? (step.own ? detailOutput(outputText) : outputText) : \"\")", steps)
        self.assertNotIn("JSON.stringify(args", steps)
        self.assertNotIn("subject", group)
        self.assertNotRegex(steps, r"\bicon\b|Icon className")
        self.assertIn('import { ChevronRightIcon } from "lucide-react";', steps)
        css = (SRC / "globals.css").read_text(encoding="utf-8")
        rule = lambda selector: css.split("\n  " + selector + " {", 1)[1].split("}", 1)[0]
        summary = rule(".cc-steps-summary")
        for part in ("min-height: var(--cc-step-h);", "padding: var(--cc-step-py) var(--cc-step-px);",
                     "border-radius: var(--cc-radius-step); color: var(--cc-ink-3);", "font-size: var(--cc-row-font);"):
            self.assertIn(part, summary)
        self.assertIn('  .cc-steps-summary:hover, .cc-steps-summary[aria-expanded="true"] { color: var(--cc-ink-2); }', css)
        self.assertIn("border: var(--cc-ring-w) solid var(--cc-line); border-radius: var(--cc-radius-step-card);", rule(".cc-steps-card"))
        self.assertIn("  .cc-steps-card > :where(:not(:first-child)) { border-top: var(--cc-ring-w) solid var(--cc-line); }", css)
        self.assertIn("padding: var(--cc-step-row-py) var(--cc-step-row-px);", rule(".cc-step-row"))
        self.assertIn("color: var(--cc-ink-3); font-size: var(--cc-row-font); line-height: var(--cc-row-lh);", rule(".cc-step-row"))
        self.assertIn("width: var(--cc-step-chevron); height: var(--cc-step-chevron); flex-shrink: 0;", rule(".cc-step-row > svg"))
        self.assertIn('  .cc-step-row[aria-expanded="true"] > svg { transform: rotate(90deg); }', css)
        self.assertIn("  .cc-step-failed { flex-shrink: 0; color: var(--cc-danger); }", css)
        self.assertNotIn(".cc-step-denied", css)
        self.assertIn("font-family: var(--cc-font-mono);", rule(".cc-step-detail"))

    @unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
    def test_step_summary_counts_by_kind_with_failures(self):
        script = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { stepFailed, stepKind, summarize, summaryText } from "@/lib/step-summary";
import { steps } from "@/i18n";
const done = { pearnly_save_draft: "__SAVED__" };
// 分类：模型在工作区里的步骤（命令、读写改文件、找文件）合成一类「处理文件」（11-10 线上压测：状态行原样露出命令、路径、
// 文件名），网页搜索、打开网页各一类，本站工具（有做完的说法）各一类，其余「工具」
for (const name of ["bash", "read", "write", "edit", "glob", "grep"]) assert.equal(stepKind(name, done), "work");
assert.equal(stepKind("web_search", done), "search");
assert.equal(stepKind("web_fetch", done), "fetch");
assert.equal(stepKind("pearnly_save_draft", done), "own:pearnly_save_draft");
assert.equal(stepKind("mcp__x__y", done), "tool");
// 工具名撞上原型上的键（constructor、toString）也只算「工具」，摘要照常出字
for (const name of ["constructor", "toString", "__proto__"]) assert.equal(stepKind(name, done), "tool");
assert.equal(summaryText(summarize([{ toolName: "constructor", failed: false }], done), steps.summary, done), steps.summary.tool(1));
// 失败：结果标了出错、步骤标了出错、没做完就停了
assert.equal(stepFailed({ result: { text: "boom", isError: true } }), true);
assert.equal(stepFailed({ result: { text: "ok", isError: false } }), false);
assert.equal(stepFailed({ result: "plain" }), false);
assert.equal(stepFailed({ isError: true }), true);
assert.equal(stepFailed({ status: { type: "incomplete" } }), true);
assert.equal(stepFailed({ status: { type: "complete" } }), false);
// 合并、按首次出现的顺序，失败数跟在那一类后面
const parts = [
  { toolName: "bash", failed: false }, { toolName: "read", failed: false }, { toolName: "bash", failed: true },
  { toolName: "pearnly_save_draft", failed: false }, { toolName: "pearnly_save_draft", failed: false },
  { toolName: "mcp__x__y", failed: true }, { toolName: "grep", failed: false }, { toolName: "web_search", failed: false },
  { toolName: "web_fetch", failed: true }, { toolName: "edit", failed: false }, { toolName: "write", failed: false },
];
const entries = summarize(parts, done);
assert.deepEqual(entries.map((e) => [e.kind, e.count, e.failed]), [
  ["work", 6, 1], ["own:pearnly_save_draft", 2, 0], ["tool", 1, 1], ["search", 1, 0], ["fetch", 1, 1],
]);
assert.equal(summaryText(entries, steps.summary, done), __WANT__);
assert.equal(summaryText(summarize([{ toolName: "pearnly_save_draft", failed: true }], done), steps.summary, done), __ONE__);
(globalThis as any).done();
"""
        cases = {
            "en": ("Worked with files ×6 (1 failed), __SAVED__ ×2, Used 1 tool (1 failed), Searched once, "
                   "Fetched 1 page (1 failed)", "__SAVED__ (1 failed)"),
            # 中文连接符照 Claude Code 实测（「已获取 6 个页面（6 个失败）, 已浏览 网页」）
            "zh": ("已处理文件 ×6（1 个失败）, __SAVED__ ×2, 已使用 1 个工具（1 个失败）, 已搜索 1 次, "
                   "已获取 1 个页面（1 个失败）", "__SAVED__（1 个失败）"),
            "th": ("จัดการไฟล์แล้ว ×6 (ไม่สำเร็จ 1), __SAVED__ ×2, ใช้เครื่องมือ 1 รายการ (ไม่สำเร็จ 1), ค้นหา 1 ครั้ง, "
                   "เปิด 1 หน้า (ไม่สำเร็จ 1)", "__SAVED__ (ไม่สำเร็จ 1)"),
        }
        for lang, (want, one) in cases.items():
            run_ts(script.replace("__WANT__", repr(want)).replace("__ONE__", repr(one)), lang=lang)

    @unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
    def test_workspace_steps_never_show_commands_paths_or_file_names(self):
        # 11-10 线上压测：状态行原样露出「กำลังรันคำสั่ง cd /tmp && mkdir -p ocr && pdftoppm …」「ls -la /mnt/session/uploads/…」
        # 「กำลังอ่าน hi-10.png」。模型在工作区里的步骤只写一句「处理文件」：状态行、卡片问法都不带命令、路径、文件名
        script = r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { askText, runningStepLabel } from "@/components/tool-uis/steps";
import { steps } from "@/i18n";
const labels: any = { done: {}, running: {}, ask: {}, askWhen: {} };
const calls: Array<[string, Record<string, unknown>]> = [
  ["bash", { command: "cd /tmp && mkdir -p ocr && pdftoppm -r 150 /mnt/session/uploads/inv.pdf ocr/p" }],
  ["bash", { command: "ls -la /mnt/session/uploads/" }],
  ["read", { file_path: "/mnt/session/uploads/hi-10.png" }],
  ["write", { file_path: "/tmp/out.json", content: "{}" }],
  ["edit", { file_path: "/tmp/a.py", new_string: "x" }],
  ["glob", { pattern: "**/*.pdf" }],
  ["grep", { pattern: "TAX ID" }],
];
for (const [name, args] of calls) {
  assert.equal(runningStepLabel(name, args, labels), steps.work[0], name);
  assert.equal(askText(name, args, undefined, labels), steps.work[2], name);
}
for (const label of calls.map(([name, args]) => runningStepLabel(name, args, labels)))
  for (const bit of ["/tmp", "/mnt", "pdftoppm", "ls -la", "hi-10.png", "**/*.pdf", "TAX ID"]) assert.ok(!label.includes(bit), label);
(globalThis as any).done();
"""
        for lang in ("en", "zh", "th", "ja"):
            run_ts(script, lang=lang)

    @unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
    def test_a_denied_step_reads_as_not_done(self):
        # 第 8 轮：规则卡点了「拒绝」，步骤仍写「记下了公司选择」（3 次）。拒绝的一步写卡片上的问话（去掉问号）加「已拒绝」；
        # 重开对话时没有本页的点击记录，按结果里的 status: denied 认（pearnly_core toolrun.decide）。结果说没存上的算失败
        run_ts(r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { askStem, stepDenied, stepFailed, stepUndone, summarize, summaryText } from "@/lib/step-summary";
import { steps, t } from "@/i18n";
const done = { cowork_company_choice_save: "记下了公司选择" };
const asks = { cowork_company_choice_save: "保存为公司选择？" };
const denial = { word: "已拒绝", asks, failed: steps.failed };
assert.equal(askStem("保存为公司选择？"), "保存为公司选择");
assert.equal(askStem("Save this choice for the company? "), "Save this choice for the company");
// 本页点了拒绝；重开后按结果认；允许了、还在等的不算
assert.equal(stepDenied({ approval: { approved: false } }), true);
assert.equal(stepDenied({ result: { text: JSON.stringify({ status: "denied", message: "The user did not allow this change." }), isError: false } }), true);
assert.equal(stepDenied({ approval: { approved: true }, result: { text: "{\"status\": \"saved\"}", isError: false } }), false);
assert.equal(stepDenied({ approval: {} }), false);
assert.equal(stepDenied({ result: { text: "plain", isError: false } }), false);
// 第 8 轮以前的旧对话：拒绝交回的是那句原文（服务端不翻译），重开时同样认出
assert.equal(stepDenied({ result: { text: "The user did not allow this change. Do not try it again unless the user asks.", isError: false } }), true);
// 摘要：拒绝的写问话 + 已拒绝，存上的照旧写做完的说法；几次时 ×n
const parts = [{ toolName: "cowork_company_choice_save", failed: false, denied: true }];
assert.equal(summaryText(summarize(parts, done), steps.summary, done, denial), "保存为公司选择 · 已拒绝");
assert.equal(summaryText(summarize([...parts, ...parts], done), steps.summary, done, denial), "保存为公司选择 ×2 · 已拒绝");
assert.equal(summaryText(summarize([{ toolName: "cowork_company_choice_save", failed: false }], done), steps.summary, done, denial), "记下了公司选择");
// 没给问话（不是要允许的工具）：用做完的说法
assert.equal(summaryText(summarize([{ toolName: "x_tool", failed: false, denied: true }], { x_tool: "做了" }), steps.summary, { x_tool: "做了" }, denial), "做了 · 已拒绝");
// 结果写明没存上（对象对不上回 not_saved、公司认不出回 failed）：算失败；存上了不算
assert.equal(stepFailed({ result: { text: JSON.stringify({ status: "not_saved", reason: "x" }), isError: false } }), true);
assert.equal(stepFailed({ result: { text: JSON.stringify({ status: "failed", reason: "x" }), isError: false } }), true);
assert.equal(stepFailed({ result: { text: JSON.stringify({ status: "saved" }), isError: false } }), false);
assert.equal(stepFailed({ result: { text: "{not json", isError: false } }), false);
// 第 8 轮审查：结果写明没存上的（点了允许、二次核对没过）不写做完的说法：问话 + 失败；几次 ×n；没有问话的工具照做完的说法加失败数
const notSaved = { text: JSON.stringify({ status: "not_saved", reason: "x" }), isError: false };
assert.equal(stepUndone({ result: notSaved }), true);
assert.equal(stepUndone({ result: { text: JSON.stringify({ status: "saved" }), isError: false } }), false);
const undone = { toolName: "cowork_company_choice_save", failed: true, undone: true };
assert.equal(summaryText(summarize([undone], done), steps.summary, done, denial), "保存为公司选择 · 失败");
assert.equal(summaryText(summarize([undone, undone], done), steps.summary, done, denial), "保存为公司选择 ×2 · 失败");
assert.equal(summaryText(summarize([{ toolName: "x_tool", failed: true, undone: true }], { x_tool: "做了" }), steps.summary, { x_tool: "做了" }, denial), "做了（1 个失败）");
assert.equal(summaryText(summarize([undone, ...parts], done), steps.summary, done, denial), "保存为公司选择 · 失败, 保存为公司选择 · 已拒绝");
// 问话去掉疑问的写法：中文「要…吗」，泰文句末 ไหม / หรือไม่，日文句末「か」（第 8 轮审查：只去问号时读着仍在问）
assert.equal(askStem("要删除这些定时任务吗？"), "删除这些定时任务");
assert.equal(askStem("确定要删除以下定时任务吗？"), "删除以下定时任务");
assert.equal(askStem("บันทึกตัวเลือกนี้ให้บริษัทไหม"), "บันทึกตัวเลือกนี้ให้บริษัท");
assert.equal(askStem("ลบงานตามกำหนดเวลาเหล่านี้หรือไม่"), "ลบงานตามกำหนดเวลาเหล่านี้");
assert.equal(askStem("この選択を会社に保存しますか？"), "この選択を会社に保存します");
// 各工具声明的问话（四种语言，服务端词条表）去掉后都不再是问句
const declared = __ASKS__ as string[];
assert.ok(declared.length >= 40, String(declared.length));
for (const ask of declared) {
  const stem = askStem(ask);
  assert.ok(stem.length > 0, ask);
  assert.doesNotMatch(stem, /[?？吗]$|ไหม$|หรือไม่$|か$/u, ask);
}
(globalThis as any).done();
""".replace("__ASKS__", json.dumps(declared_asks(), ensure_ascii=False)), lang="zh")

    @unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
    def test_step_subject_names_the_record_not_its_internal_name(self):
        # 结果样子照 apps/pearnly_cowork/pearnly_cowork/assistant/tools.py（list_documents、push_choices、document_detail、
        # recognize_attachments、folder_tasks、vat_draft、companion_status）
        run_ts(r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { SUBJECT_MAX, looksInternal, recordLabels, stepSubject } from "@/lib/step-subject";
const j = (value: unknown) => JSON.stringify(value);
const listed = j({ documents: [
  { name: "8f2a1c9d3e", invoice_no: "IV6810-00012", seller_name: "Makro", push_account_set: "C:\\ExpressI\\T9NIEXCP",
    items: [{ name: "Rice 5kg", qty: 1 }] },
  { name: "1b2c3d4e5f", invoice_no: "", seller_name: "Lotus", filename: "scan.pdf" },
], count: 2, total: 2 });
const known = new Map(recordLabels(JSON.parse(listed)));
assert.deepEqual([...known], [["8f2a1c9d3e", "IV6810-00012"], ["1b2c3d4e5f", "Lotus"]]);  // 商品行的 name 不算记录
// 推送前要选的项 ×3：各写各的单号；同一回复里没认出的落到账套文件夹名
const choices = (doc: string) => j({ document: doc, connection: "cnx-office", account_label: "Siam Trading Co., Ltd.",
  account_set: "C:\\ExpressI\\T9NIEXCP\\", needed: ["account"], options: {} });
assert.equal(stepSubject({ document: "8f2a1c9d3e" }, choices("8f2a1c9d3e"), known), "IV6810-00012");
assert.equal(stepSubject({ document: "1b2c3d4e5f" }, choices("1b2c3d4e5f"), known), "Lotus");
assert.equal(stepSubject({ document: "9a8b7c6d5e" }, choices("9a8b7c6d5e"), known), "T9NIEXCP");
// 详情：自己的结果里就有单号（识别字段叫 invoice_number）
assert.equal(stepSubject({ document: "4d5e6f7a8b" }, j({ document: "4d5e6f7a8b", invoice_number: "ABB6909-00007",
  seller_name: "Big C" })), "ABB6909-00007");
// 识别附件：附件 → 识别出的票，第一张的单号 +其余张数；还在跑（没结果）时用参数里的账套
const recognized = j({ results: [
  { file: "a1b2c3d4e5", batch: "b1c2d3e4f5", state: "saved", documents: [{ name: "c1d2e3f4a5", invoice_no: "INV-001" }] },
  { file: "a9b8c7d6e5", batch: "b9c8d7e6f5", state: "saved", documents: [{ name: "c9d8e7f6a5", invoice_no: "INV-002" }] },
  { file: "aa11bb22cc", batch: "bb11cc22dd", state: "failed", reason: "failed" },
] });
const recognize = { files: ["a1b2c3d4e5", "a9b8c7d6e5", "aa11bb22cc"], account_set_key: "S:\\Express\\T9NIEXCP" };
assert.equal(stepSubject(recognize, recognized), "INV-001 +2");
assert.equal(stepSubject(recognize, undefined), "T9NIEXCP");
// 定时任务：前面列任务的结果认出标题
const tasks = new Map(recordLabels({ tasks: [{ name: "3b9c1d2e4f", title: "Monthly purchases T9", enabled: 1 }] }));
assert.equal(stepSubject({ task: "3b9c1d2e4f" }, j({ status: "queued" }), tasks), "Monthly purchases T9");
// 人给的字：月份、搜索词；没点账套时用结果里的公司范围
assert.equal(stepSubject({ period: "2026-09", account_set_key: "C:\\ExpressI\\T9NIEXCP" }, "{}"), "2026-09");
assert.equal(stepSubject({ search: "  Makro  " }, listed), "Makro");
assert.equal(stepSubject({}, j({ documents: [], count: 0, scope: { company: "Siam Trading", company_id: "a1b2c3d4e5" } })),
  "Siam Trading");
// 认不出就不写：连接状态、只有内部名字、结果不是 JSON
assert.equal(stepSubject({}, j({ connections: [{ connection: "cnx-office", label: "Office PC", online: true }] })), "");
assert.equal(stepSubject({ document: "8f2a1c9d3e" }, j({ document: "8f2a1c9d3e", status: "not_found" })), "");
assert.equal(stepSubject({ document: "CWH-2026-00001" }, j({ name: "CWH-2026-00001", title: "CWEC-0003" })), "");
assert.equal(stepSubject({ documents: ["8f2a1c9d3e"] }, "not json"), "");
assert.equal(stepSubject(undefined, undefined), "");
assert.equal(looksInternal("IV6810-00012"), false);
assert.equal(looksInternal("2026-09"), false);
assert.equal(looksInternal("0012345678"), false);
assert.equal(looksInternal("8f2a1c9d3e"), true);
// 长的截到 SUBJECT_MAX 个字，「+其余」留着
const long = "Siam Makro Public Company Limited (Head Office) Branch 00012";
const longKnown = new Map([["8f2a1c9d3e", long], ["1b2c3d4e5f", "x"]]);
const one = stepSubject({ document: "8f2a1c9d3e" }, undefined, longKnown);
assert.equal([...one].length, SUBJECT_MAX);
assert.ok(one.endsWith("…") && long.startsWith(one.slice(0, -1)));
const many = stepSubject({ documents: ["8f2a1c9d3e", "1b2c3d4e5f"] }, undefined, longKnown);
assert.equal([...many].length, SUBJECT_MAX);
assert.ok(many.endsWith("… +1"));
(globalThis as any).done();
""")

    @unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
    def test_push_step_names_the_invoice_and_folders_keep_their_case(self):
        # 测试窗口第 2 轮：推送那一行写成「推送了单据 · t9niexcp」——推送的结果里没有单号（单号在前几条回复列过 / 识别过的
        # 结果里），参数里的账套键是归一过的小写。要写单号；只能写账套时照原写法（T9NIEXCP），不显示小写键。
        run_ts(r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { folderSpellings, knownEntries, stepSubject } from "@/lib/step-subject";
const j = (value: unknown) => JSON.stringify(value);
// 前一条回复的列表（整段对话合起来的 known）
const listed = { documents: [{ name: "CWH-2026-00031", invoice_no: "IV6810-00012", seller_name: "Makro",
  push_account_set: "C:\\ExpressI\\T9NIEXCP" }, { name: "CWH-2026-00032", invoice_no: "IV6810-00013" }] };
const known = new Map(knownEntries(listed));
assert.deepEqual(folderSpellings(listed), [["folder:t9niexcp", "T9NIEXCP"]]);
const pushed = j({ results: [{ document: "CWH-2026-00031", status: "entered", docnum: "HP691015-001",
  written: { payment: "cash", payment_from: "remembered", debit_account: "53-05-02-00" } }] });
const args = { documents: ["CWH-2026-00031"], account_set_key: "c:\\expressi\\t9niexcp" };
assert.equal(stepSubject(args, pushed, known), "IV6810-00012");
assert.equal(stepSubject({ ...args, documents: ["CWH-2026-00031", "CWH-2026-00032"] }, pushed, known), "IV6810-00012 +1");
// 单号认不出时落到账套：小写键按见过的原写法还原；没见过的全小写按 Express 的写法大写；本来带大写的照原样
assert.equal(stepSubject({ ...args, documents: ["CWH-2026-00099"] }, pushed, known), "T9NIEXCP");
assert.equal(stepSubject({ ...args, documents: ["CWH-2026-00099"] }, pushed), "T9NIEXCP");
assert.equal(stepSubject({ account_set_key: "s:\\2569\\exp69\\69sincer" }, "{}"), "69SINCER");
assert.equal(stepSubject({ account_set_key: "S:\\Data\\Demo02" }, "{}"), "Demo02");
const seen = new Map(knownEntries({ account_sets: [{ path: "S:\\Data\\Demo02" }] }));
assert.equal(stepSubject({ account_set_key: "s:\\data\\demo02" }, "{}", seen), "Demo02");
// 结果里有原写法的账套（push_choices 的 account_set）先用它
assert.equal(stepSubject({ account_set_key: "c:\\expressi\\t9niexcp" },
  j({ account_set: "C:\\ExpressI\\T9NIEXCP", needed: [] })), "T9NIEXCP");
(globalThis as any).done();
""")

    @unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
    def test_step_details_show_only_what_people_read(self):
        # 测试窗口第 2 轮：点开的步骤里是原样 JSON，满是连接 CWEC-…、file_…、记录名 CWH-…、c:\pearnlyexpress\… 本地路径。
        # 只留给人看的（单号、名称、金额、日期、状态、说明）；人给的字（搜索词、月份）照留；不是 JSON 的原样
        run_ts(r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { detailArgs, detailOutput, internalValue, sanitizeDetail } from "@/lib/step-detail";
for (const value of ["CWEC-0003", "CWH-2026-00031", "file_011CNha8iCJcU1wXNR6q4V8w", "sesn_01ABCDEFGH",
  "c:\\pearnlyexpress\\70exp\\t9niexcp", "C:/ExpressI/T9NIEXCP", "\\\\accserver\\s\\2569", "/Users/skin/x.pdf",
  "8f2a1c9d3e", "3f2a1c9d-4b5e-4c6d-8e7f-0a1b2c3d4e5f", "3F2A1C9D-4B5E-4C6D-8E7F-0A1B2C3D4E5F",
  "9b74c9897bac770ffc029102a200c5de2f1f6d5c7e3a1b0c9d8e7f6a5b4c3d2e"]) assert.equal(internalValue(value), true, value);
for (const value of ["IV6810-00012", "2026-09", "Makro", "1070.00", "entered", "HP691015-001", "สาขา 00012", "0105562012340",
  "2026-09/inv-01.pdf", "Rice 5kg", "", "agent_failed", "file_unreadable", "session_expiry", "user_permissions"])
  assert.equal(internalValue(value), false, value);
// 原因码跟在结果里照留
assert.deepEqual(sanitizeDetail({ status: "failed", reason: "agent_failed", count: "3f2a1c9d-4b5e-4c6d-8e7f-0a1b2c3d4e5f" }),
  { status: "failed", reason: "agent_failed" });
// 推送的参数：连接、账套键、记录名都不显示 → 没有给人看的就不显示参数
assert.equal(detailArgs({ documents: ["CWH-2026-00031"], connection: "cnx-office",
  account_set_key: "c:\\expressi\\t9niexcp" }), undefined);
assert.equal(detailArgs(undefined), undefined);
assert.equal(detailArgs({}), undefined);
// 人给的字照留
assert.deepEqual(JSON.parse(detailArgs({ search: "Makro", period: "2026-09", connection: "CWEC-0003",
  posting_kind: "service" })!), { search: "Makro", period: "2026-09", posting_kind: "service" });
// 结果：内部的键与值拿掉，单号、金额、状态、说明留着；拿空了的列表 / 对象不显示，原来就空的照留
const out = detailOutput(JSON.stringify({ results: [{ document: "CWH-2026-00031", status: "entered", docnum: "HP691015-001",
  invoice_no: "IV6810-00012", total: 1070, written: { payment: "cash", debit_account: "53-05-02-00" },
  file: "file_011CNha8iCJcU1wXNR6q4V8w", push_connection: "CWEC-0003", record: "PR-1", batches: ["b1c2d3e4f5"] }],
  account_set: "C:\\ExpressI\\T9NIEXCP", account_label: "T.9 นิภา", note: "queued: sent", files: [],
  folder: "c:\\pearnlyexpress\\70exp", session_id: "sesn_01ABCDEFGH", ok: true, count: 0 }));
assert.deepEqual(JSON.parse(out), { results: [{ status: "entered", docnum: "HP691015-001", invoice_no: "IV6810-00012",
  total: 1070, written: { payment: "cash", debit_account: "53-05-02-00" } }], account_label: "T.9 นิภา",
  note: "queued: sent", files: [], ok: true, count: 0 });
assert.ok(out.includes("\n  "));  // 缩进显示
// 文件夹里的文件：文件名、相对路径留着，本地绝对路径拿掉
assert.deepEqual(sanitizeDetail({ files: [{ path: "2026-09/inv-01.pdf", name: "inv-01.pdf" },
  { path: "C:\\Scans\\a.pdf", name: "a.pdf" }] }),
  { files: [{ path: "2026-09/inv-01.pdf", name: "inv-01.pdf" }, { name: "a.pdf" }] });
// 只剩内部名字的：显示空；不是 JSON / 不是对象的原样
assert.equal(detailOutput(JSON.stringify({ document: "CWH-1", connection: "x" })), "");
assert.equal(detailOutput("Express is offline on CWEC-0003"), "Express is offline on CWEC-0003");
assert.equal(detailOutput("42"), "42");
// 点了「拒绝」：给用户看 message（术语表，按用户语言）；只给模型读的英文 instruction 不显示
assert.deepEqual(JSON.parse(detailOutput(JSON.stringify({ status: "denied", message: "已拒绝此更改",
  instruction: "Do not try it again unless the user asks." }))), { status: "denied", message: "已拒绝此更改" });
(globalThis as any).done();
""")

    @unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
    def test_long_step_details_fold_instead_of_scrolling(self):
        run_ts(r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { CLIP_CHARS, CLIP_LINES, clipText } from "@/components/tool-uis/steps";
const g = globalThis as any;
const lines = (n: number) => Array.from({ length: n }, (_, i) => `line ${i + 1}`).join("\n");
// 短的整段显示
assert.deepEqual(clipText(lines(CLIP_LINES)), { text: lines(CLIP_LINES), hidden: 0 });
// 多了先显示前 CLIP_LINES 行，其余算成「… N 行」；展开后整段
assert.deepEqual(clipText(lines(CLIP_LINES + 5)), { text: lines(CLIP_LINES), hidden: 5 });
assert.deepEqual(clipText(lines(40), true), { text: lines(40), hidden: 0 });
// 一整行很长（压成一行的 JSON）：截到 CLIP_CHARS，被截的那一行算 1 行
const long = "x".repeat(CLIP_CHARS * 3);
assert.deepEqual(clipText(long), { text: "x".repeat(CLIP_CHARS), hidden: 1 });
assert.deepEqual(clipText(`a\n${long}\nb`), { text: `a\n${"x".repeat(CLIP_CHARS - 2)}`, hidden: 2 });
g.done();
""")


class DialogsAndListsTests(unittest.TestCase):
    """标准化 B4（弹窗与列表页，记录 4.2）：设置、定时任务、添加公司、删除确认、公司列表、公司页、待处理只用标准层的变量与共用类。"""

    def setUp(self):
        self.css = (SRC / "globals.css").read_text(encoding="utf-8")
        self.defs = {**code_block(self.css, ":root"), **cc_block(self.css, ":root")}
        self.read = lambda rel: (SRC / rel).read_text(encoding="utf-8")

    def test_the_company_list_and_company_page_are_gone(self):
        # 用户 11-07：侧栏「公司」、公司列表页、公司页删了（列表预取只剩对话列表一处，见上面 thread-list 的 OBSERVE_MARGIN）
        for rel in ("components/companies.tsx", "components/company-page.tsx"):
            self.assertFalse((SRC / rel).exists(), rel)

    def test_menus_take_the_shared_offset(self):
        # V8（B4）：本批的菜单原来都是 4，改成 menu.tsx 导出的 menuOffset()（主菜单 4），不再写数
        # 11-07：公司页的「···」搬到会话栏公司卡（session-panel.tsx）
        for rel in ("components/settings.tsx", "components/scheduled-tasks.tsx", "components/session-panel.tsx"):
            source = self.read(rel)
            self.assertIn("sideOffset={menuOffset()}", source, rel)
            self.assertNotRegex(source, r"sideOffset=\{\d", rel)

    B4 = ("components/settings.tsx", "components/scheduled-tasks.tsx", "components/company-picker.tsx", "components/delete-chats.tsx",
          "components/company-menu.tsx", "components/pending.tsx")

    def test_text_uses_the_measured_steps(self):
        # V1（B4）：text-sm / text-xs 换成实测字阶 text-body 14/20、text-caption 12/17；提示条、无结果行用共用类
        for rel in self.B4:
            self.assertNotRegex(self.read(rel), r"\btext-(?:xs|sm|base)\b", rel)
        tasks = self.read("components/scheduled-tasks.tsx")
        # 提示条搬到 components/toast.tsx，定时任务页与远程控制共用这一份
        self.assertIn('<div className="cc-toast" role="status">{message}</div>', self.read("components/toast.tsx"))
        self.assertIn('import { useToast } from "@/components/toast";', tasks)
        self.assertIn("{toast.node}", tasks)
        self.assertNotIn("cc-toast", tasks)
        self.assertEqual(tasks.count('className="cc-empty-line"'), 3)

    def test_loading_cards_breathe_like_the_skeleton(self):
        # V5（B4 部分，B2 验收时测试窗口发现）：定时任务列表（公司列表 11-07 删了）的加载卡片同 Skeleton 的节奏（animate-cc-pulse），不用 Tailwind 的 pulse
        self.assertIn('className="cc-card h-(--cc-task-skeleton-h) animate-cc-pulse"', self.read("components/scheduled-tasks.tsx"))
        for rel in self.B4:
            self.assertNotIn("animate-pulse", self.read(rel), rel)

    def test_disabled_controls_share_one_opacity(self):
        # V6（B4）：不可用的开关、定时任务表单里选不了的目标卡同一档 --cc-disabled-opacity（0.4），不写 0.5、不写内联透明度
        for rel in self.B4:
            source = self.read(rel)
            self.assertNotRegex(source, r"opacity-\d|opacity:\s*0", rel)
        self.assertIn('!picked && (rule || !ok) && "opacity-(--cc-disabled-opacity)"', self.read("components/scheduled-tasks.tsx"))

    def test_settings_buttons_are_cc_buttons(self):
        # V10（B4）：设置页的 shadcn Button 换成 .cc-btn（日志那颗只有图标，换成 .cc-icon-btn）；手机 44 由 H27 的选择器保住
        settings = self.read("components/settings.tsx")
        self.assertNotIn("<Button", settings)
        self.assertNotIn("@/components/ui/button", settings)
        self.assertEqual(settings.count('className="cc-btn"'), 11)
        self.assertIn(':root[data-cc-touch] .cc-modal .cc-btn { min-height: var(--cc-tap); }', self.css)
        self.assertIn(':root[data-cc-touch] .cc-modal .cc-icon-btn { min-width: var(--cc-tap); }', self.css)
        self.assertNotIn('data-slot="button"', self.css)   # 组件库 Button 已删（B8），选择器只认 cc-* 类

    def test_text_buttons_stay_on_one_line_like_claude(self):
        # 10-19（B4 观察）：.cc-btn 没设不换行，泰文长字的按钮会折成两行。同 Claude 的按钮（inline-flex、shrink-0、
        # whitespace-nowrap）：文字按钮、卡片按钮、列表小按钮都一行、不被挤窄，放不下时由布局让位
        for cls in (".cc-btn", ".cc-card-btn", ".cc-btn-sm"):
            rule = self.css.split(f"  {cls} {{", 1)[1].split("}", 1)[0]
            self.assertIn("white-space: nowrap;", rule, cls)
            self.assertIn("flex-shrink: 0;", rule, cls)
        # 设置一行：标签与按钮组整组换行、值列截断，不靠按钮折字
        settings = self.read("components/settings.tsx")
        self.assertIn('<div className="cc-settings-row" data-field="">', settings)
        field = self.css.split("  .cc-settings-row[data-field] {", 1)[1].split("}", 1)[0]
        self.assertIn("flex-wrap: wrap;", field)
        self.assertIn("justify-content: space-between;", field)
        # 连接页每类一行（12-16）：名称那一列（min-w-0 flex-1）让位、截断，右边「重新查找」「添加文件夹」不折字
        self.assertIn('className="cc-tap flex min-w-0 flex-1 items-center gap-(--cc-space-12) text-start"', settings)

    def test_settings_rows_share_one_row_standard(self):
        # 10-20（round-e2 观察「设置『电脑』列表每台一节，节间空 32」）：设置内容区的行（名称 + 值、公司一行、电脑、以前授权的文件夹、
        # 换站点）都是 .cc-settings-row：上下 16、元素间 12、下边细线、最后一个不画线；电脑一台一行，不再每台包一节、节间加 32
        settings = self.read("components/settings.tsx")
        rule = self.css.split("  .cc-settings-row {", 1)[1].split("}", 1)[0]
        self.assertIn("padding-block: var(--cc-space-16);", rule)
        self.assertIn("gap: var(--cc-space-12);", rule)
        self.assertIn("border-bottom: var(--cc-hairline) solid var(--cc-line);", rule)
        self.assertIn(".cc-settings-row:last-child { border-bottom: 0; }", self.css)
        self.assertNotRegex(settings, r"border-b py-\(--cc-space-")   # 行不再各写一份上下内边距和下边线
        self.assertNotIn("<section", settings)
        computer = settings.split("export function ComputerRow(", 1)[1].split("\n}\n", 1)[0]
        self.assertIn('<div data-marquee-host="" className="cc-settings-row">', computer)
        self.assertNotIn("--cc-settings-section-pt", computer)

    def test_error_boxes_are_cc_alert(self):
        # V12（B4）：列表页、公司页的出错框统一 .cc-alert（危险浅底、危险线、内边距 12、圆角 8），不再各写一份
        for rel, n in (("components/pending.tsx", 1), ("components/scheduled-tasks.tsx", 1)):
            source = self.read(rel)
            self.assertEqual(len(re.findall(r'className="cc-alert[ "]', source)), n, rel)
            self.assertNotIn("bg-danger-soft", source, rel)

    def test_confirm_dialogs_share_one_shell(self):
        # V14（B4）：定时任务、添加公司、删除确认三份手抄的外壳统一 .cc-dialog：圆角 16（不再带 cc-card 的 8）、标题实测 title 档 22/28
        # （衬线照旧）、脚部上下 12 带上边线；层级普通弹窗 --cc-z-sheet、删除确认 --cc-z-confirm（要盖过设置里的菜单）
        for rel, size, layer in (("components/scheduled-tasks.tsx", '{wide ? "lg" : "sm"}', "--cc-z-sheet"),
                                 ("components/company-picker.tsx", '"md"', "--cc-z-sheet"),
                                 ("components/delete-chats.tsx", '"sm"', "--cc-z-confirm")):
            source = self.read(rel)
            self.assertIn(f"data-size={size}", source, rel)
            self.assertIn(f'className="cc-dialog cc-enter cc-modal fixed left-1/2 z-({layer}) flex', source, rel)
            self.assertIn('<div className="cc-dialog-head">', source, rel)
            self.assertIn('className="cc-dialog-title"', source, rel)
            self.assertNotIn("cc-card cc-enter", source, rel)
            self.assertNotIn("cc-greeting", source, rel)
        self.assertIn('<div className="cc-dialog-foot">', self.read("components/delete-chats.tsx"))
        self.assertEqual(token_value(self.defs, "--cc-radius-dialog"), "16px")
        # 设置弹窗（两栏整窗）也只用 .cc-dialog（10-19，B4 / B8 留下的一处）：外观不在组件里另写，尺寸是 data-size="settings"，
        # 宽高份额读用途层 --cc-settings-*，不另起一套
        settings = self.read("components/settings.tsx")
        self.assertIn('data-size="settings"', settings)
        self.assertIn('className="cc-dialog cc-modal fixed left-1/2 z-(--cc-z-modal-top) flex', settings)
        shell = settings.split('data-size="settings"', 1)[1].split("\n", 2)[1]
        for old in ("rounded-dialog", "shadow-pop", "bg-surface", "outline-none", "--cc-settings-w", "--cc-settings-h", "--cc-settings-share"):
            self.assertNotIn(old, shell)
        self.assertNotIn("--cc-settings-share", settings)
        size = self.css.split('  .cc-dialog[data-size="settings"] {', 1)[1].split("}", 1)[0]
        self.assertIn("width: min(var(--cc-settings-w), var(--cc-settings-w-max));", size)
        self.assertIn("outline: none;", self.css.split("  .cc-dialog {", 1)[1].split("}", 1)[0])

    def test_overlays_fade_with_cc_overlay(self):
        # V15（B4）：弹窗遮罩用 .cc-overlay（120ms 主缓动），不用 tw-animate 的 animate-in / fade-in（150ms）；层级与弹窗同档
        for rel, layer in (("components/settings.tsx", "--cc-z-modal"),
                           ("components/delete-chats.tsx", "--cc-z-confirm"), ("components/scheduled-tasks.tsx", "--cc-z-sheet")):
            source = self.read(rel)
            self.assertIn(f'<DialogPrimitive.Overlay className="cc-overlay z-({layer})" />', source, rel)
            self.assertNotRegex(source, r"animate-in|fade-in", rel)
        # 公司选择窗、MR.ERP 连接改用标准组件的遮罩（欠账 B37）：ui/dialog 的 DialogOverlay 就是 .cc-overlay，默认层级 --cc-z-sheet
        self.assertIn('"cc-overlay z-(--cc-z-sheet)"', self.read("components/ui/dialog.tsx"))
        self.assertIn("<DialogOverlay />", self.read("components/company-picker.tsx"))
        self.assertIn('<DialogOverlay className="z-(--cc-z-confirm)" />', self.read("components/mrerp-connect.tsx"))
        for rel in ("components/company-picker.tsx", "components/mrerp-connect.tsx"):
            self.assertNotIn('from "radix-ui"', self.read(rel), rel)

    def test_settings_nav_is_the_sidebar_nav(self):
        # V17（B4）：设置左栏同侧栏导航行与组标题：图标 20 放在 28 的前导槽、间距 6、行间 2、选中色同侧栏、组标题 13/16
        settings = self.read("components/settings.tsx")
        self.assertIn('data-active={active || undefined} className="cc-nav-item w-auto shrink-0 whitespace-nowrap"', settings)
        self.assertIn('<span className="cc-nav-icon">{icon}</span>', settings)
        self.assertEqual(settings.count('className="cc-section-label hidden md:block"'), 2)
        self.assertIn('<nav className="flex shrink-0 gap-(--cc-space-2) overflow-x-auto', settings)
        self.assertNotIn("bg-(--cc-bg-selected)", settings)

    def test_settings_switch_is_cc_switch(self):
        # V19（B4）：设置开关（定时任务表单的提醒也用它）改用 .cc-switch：尺寸 40×24 不变，动效 --cc-dur 加回弹
        settings = self.read("components/settings.tsx")
        switch = settings.split("export function Switch(", 1)[1].split("\n}\n", 1)[0]
        self.assertIn('role="switch"', switch)
        self.assertIn('className="cc-switch"', switch)
        self.assertNotIn("<span", switch)
        rule = self.css.split("  .cc-switch::after {", 1)[1].split("}", 1)[0]
        self.assertIn("transition: transform var(--cc-dur) var(--cc-ease-spring);", rule)

    def test_card_button_icons_take_the_class_size(self):
        # V20（B4）：待处理卡片按钮里的图标（转圈）不再写 size 压掉 .cc-card-btn svg：电脑 16、手机 22
        pending = self.read("components/pending.tsx")
        # 第 3 期的推送行（ProposalRow）那一处；当场选、待选账套、MR.ERP 要选的 11-05 起是一张提问卡（按钮在卡里，忙时不能点）
        self.assertEqual(pending.count('{busy && <LoaderIcon className="cc-spinner" />}'), 1)
        self.assertNotRegex(pending, r"cc-card-btn[^>]*>\s*<\w+Icon className=\"[^\"]*size-")
        self.assertEqual(token_value(self.defs, "--cc-card-btn-icon-phone"), "22px")

    def test_card_buttons_carry_no_icon(self):
        # V21（B4）：ccs.md「卡片按钮不带图标」（用户 10-17，点名待处理「交给 CC」）：去掉 Sparkles；转圈只在忙时出现
        pending = self.read("components/pending.tsx")
        self.assertNotIn("Sparkles", pending)
        self.assertEqual(pending.count("{co.handToCC}"), 2)  # 列表底部一处；提问卡判定失败时就地一处（11-05）

    def test_settings_row_buttons_are_cc_row_btn(self):
        # V22（B4）：设置「此电脑 · 连接」与「连接」里手写的 28 图标钮（公司一行与电脑一行的「···」、以前授权的文件夹的 ×）换成 .cc-row-btn 24，
        # 触屏点按区 44（cc-tap）；10-24 加「Express 位置」每行的 ×；11-07 同时连 Cowork 与 ERP 时位置行的「···」（PlaceMenu）
        settings = self.read("components/settings.tsx")
        self.assertEqual(settings.count('className="cc-row-btn cc-tap"'), 6)
        self.assertNotIn("size-7", settings)

    def test_one_breakpoint_for_the_task_form(self):
        # V36（B4）：定时任务表单的两列（目标卡片、账套与进项销项、默认处理；10-20 起加从公司建时的公司与目标 ERP）跟变体同一条断点 768，
        # 640–767 段按手机排
        tasks = self.read("components/scheduled-tasks.tsx")
        self.assertEqual(tasks.count("md:grid-cols-2"), 4)
        for rel in self.B4:
            self.assertNotRegex(self.read(rel), r"\b(?:sm|lg|xl|2xl):", rel)


if __name__ == "__main__":
    unittest.main()
