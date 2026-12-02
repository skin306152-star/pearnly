# CC 手机键盘挡输入框（12-02）

用户 12-02 下午 iPhone Safari（地址栏在上、第三方输入法）打开 testerp 的 CC 对话页 `/assistant` 新对话首页，点输入框后键盘把输入框整个挡住。
分支 `pearnly/cc-keyboard-input`，基线 587b7b06b。

## 原因（证实）
- iOS 27 模拟器 iPhone 17 Safari、本机实验栈：键盘弹出后可见区 383。CC 自己的键盘处理（`frontend/assistant/src/lib/viewport.ts`，10-15）正常：
  手机外壳 `.cc-mshell` 按 `--cc-viewport-h / --cc-vvtop` 缩到 0–383 贴可见区。
- 挡住的是对话区里的排法：输入框底栏（`ThreadPrimitive.ViewportFooter`：快捷项 + 输入框）只在已有对话时 `sticky bottom-0`（thread.tsx
  `!isEmpty && …`），新对话首页跟着问候一起排；问候 + 公司条 + 快捷项 + 输入框共 478，比 383 高，对话区停在顶上，输入框落在 372–468。
  用户的第三方输入法更高、上方还有 Safari 自动填充条，可见区更矮，整块看不见。
- 无头 Chrome 把视口改矮（安卓 `resizes-content` 整页变矮的同一效果）：旧代码 330 高时输入框 309–405，同样挡住。
- 回归点（推断，依 git 历史）：首页底栏不贴底从 10-12（cced80092）就这样；当时首页只有问候和输入框放得下，之后加了公司条（10-17 fbffdf7a7）与快捷项菜单，首页变高。
- 用户说的「网页端改过」是 Desk 的共用键盘模块 `pearnly_core/public/desk/keyboard.js`（11-01）；CC 对话页不挂它（模块注释写明），靠自己的 viewport.ts。

## 修法
1. 手机上新对话首页的底栏也贴底（`max-md:sticky max-md:bottom-0 max-md:mt-auto`）；电脑新对话照旧与问候一起居中。
2. 可见区很矮（主会话要求：第三方高键盘 + 自动填充条，可见区 250–300）：底栏放不下时输入框优先——键盘弹出且可见区比
   `--cc-keyboard-short-h`（globals.css，300）矮时 viewport.ts 标 `data-cc-keyboard-short`，收起快捷项；键盘收起即回来。实测首页带快捷项要约 267。
3. 新对话首页不出「回到最新」（底栏贴底后问候能滚到底栏下面，那颗钮在首页没有意义）。

## 验证
- 流程 `cc.keyboard`（新，手机格）：可见区 330 与 250 两档，首页与已有对话里输入框整块在可见区、点得到、聚焦着；330 时快捷项在、250 时收起、收起键盘后回来。
  新代码过；旧代码首页 330、250 两档都不过。
- 模拟器三种宿主（Safari、仿 LINE inset、键盘时缩矮网页）：首页聚焦后输入框 277–373 / 245–341 / 245–341 都在可见区（383 / 351 / 351）里；收起后回到原样（649–698 / 665–714）。
- 横屏（844×390）、平板（820）、电脑（1280）：新旧截图对比，输入框位置相同、画面一致（横屏、平板逐像素差在形象动画），证据 `~/pearnly-devtools/handoff-1202/CC键盘挡输入框/widths/`。
- 真机：排在今晚集成验证（`PEARNLY_TESTENV_LOCAL_SPA=1`），iPhone Safari / LINE 与三星 Chrome / LINE 各点首页与对话里的输入框。
