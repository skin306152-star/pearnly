# CC 子菜单：鼠标一步跳进开在左边的子菜单就关掉（12-15，第二车真机「取日志 ›」）

来源：12-14 晚第二车真机（拼车 4115eca08，testerp）记 `erp.cc.action.computer-logs`「不通过：鼠标点不到」——
设置 → 连接 → 电脑行「···」→「取日志 ›」，子菜单开在主菜单左下方，鼠标点「最近 6 / 24 小时」只关掉子菜单、不发请求；键盘 → + Enter 可以。
当时疑为 12-14 问题 E（子菜单落在设置遮罩下）回归。基线：origin/main `c1aa854dd`。

## 定范围（本机实验栈 + 无头 Chrome 真鼠标事件）

| 版本 | 1280 宽（子菜单开在右边） | 1024 / 900 宽（子菜单开在左边） |
|---|---|---|
| origin/main `c1aa854dd` | 点得到、发请求 | **点不到**：子菜单关、不发请求、设置弹窗还开着 |
| cc-site-switch `8ea658c5f`（含第二车 4115eca08 的全部 CC 前端菜单代码：两者与 main 之间 `menu.tsx`、`computer-logs.tsx` 无差异） | 点得到 | **点不到**（同上） |
| 本分支 | 点得到 | 点得到 |

三处层级都正常：子菜单 80 = 父菜单 80 > 设置遮罩 70，点的那一点最上层就是菜单项——E 的修法有效，**不是 E 回归，也不是 cc-site-switch 引起**，是 main 上另一个既有问题，只在子菜单开在左边时出现。

## 根因

组件库（@radix-ui/react-menu 2.1.22）判断「指针是不是在往子菜单走」靠父菜单记下的「指针最后往哪边移」（初值「右」，只在父菜单里移动时更新）。
指针一步跳进开在左边的子菜单（远程桌面、快速甩动、自动点击都会只给一个落点）时方向还是「右」，离开「取日志」那一下就被判成离开：
父菜单把焦点拉回自己 → 子菜单收到「焦点到了外面」→ 关掉，紧接着的按下落在空处。子菜单开在右边时方向恰好对上，所以宽窗口没事；
键盘不走指针，所以键盘可以。真机那台窗口较窄，子菜单开在左下方，正中这一条。

## 改动

- `frontend/assistant/src/components/ui/menu.tsx` 的 `SubContent`（所有宽屏子菜单都经它）：挂在 window 捕获阶段记最后的鼠标位置；
  子菜单收到「焦点到了外面」时，只在焦点是被拉回父菜单本身（role=menu）且指针已经落在子菜单框里时不关（`pointIn`）；指针在别处、焦点去了别处照旧关。窄屏子菜单是同一块菜单里换页，不走这条。
- 流程测试 `erp.cc.computer-logs`、`cowork.cc.computer-logs`（`scripts/flows/cc_computer_logs.py`）：设置 → 连接 → 电脑行「···」，
  **真鼠标**点「取日志」再点「最近 6 小时」，断言发出 `{device, hours: 6}`、设置弹窗没关、子菜单在最上层；电脑宽度跑 1280 / 1024 / 900 三档。
  电脑列表接口在页面里换成一台在线电脑（实验室没有真 CC），取日志请求照常发到服务端，只判请求本身。
- `scripts/regression/ui_steps.mjs`：步骤新增 `mouse`（CDP `Input.dispatchMouseEvent` 真鼠标：浏览器自己做命中测试，页面脚本 dispatchEvent 测不出遮罩、
  焦点这类问题）与 `desktop_width`（电脑宽度的格换窗口宽度）。

## 同类核对

| 同类 | 情况 | 处理 |
|---|---|---|
| 设置弹窗电脑行「取日志 ›」（ERP、Cowork 同一组件 `computer-logs.tsx`） | 左开时点不到 | 本次修（包装统一），两产品各一条流程 |
| 头像菜单「语言 ›」「了解更多 ›」（`assistant.tsx`） | 同一 `SubMenu` 包装；侧栏在左，通常开在右边，窄窗口 / 侧栏贴右时同样会左开 | 本次一起受益，不另改 |
| 侧栏组菜单「分组 / 排序 / 显示 ›」（`sidebar-group.tsx`）、对话「…」的月份 / 分店 ›（`projects.tsx`） | 同一包装 | 本次一起受益，不另改 |
| 手机宽度（窄屏换页） | 不走组件库子菜单；流程手机格通过 | 不涉及 |
| shadcn 的 Sub / SubTrigger / SubContent 直用 | `dropdown-menu.tsx` 不导出，`test_cc_mobile_overlays.py` 拦 | 不存在 |
| 产品 Web（原生 Frappe Desk）下拉 | 原生组件，非同一组件 | 不涉及 |
| CC 桌面版（同一网页内核加载同一页面） | 同一前端 | 随本次修复 |

## 验证

| 项 | 证据 | 结果 |
|---|---|---|
| 基线复现（main `c1aa854dd` 前端） | 实验栈 `pearnly-ss15-lab`，`run.py --flow erp.cc.computer-logs --viewport desktop` | 1280 过；1024、900 两档「最近 6 小时」不发请求（`~/pearnly-devtools/site-switch-1215/main-base.json`） |
| 修复后 | 同一实验栈挂本分支，`--flow erp.cc.computer-logs --flow cowork.cc.computer-logs` | 4 格全过（`fix-1.json`） |
| 修复后（审查修复后重跑） | `run.py --changed --base origin/main`（cc.settings、erp / cowork.cc.computer-logs） | 8/8 格全过（`changed-2.json`） |
| 全闸门 | `gate.sh`（190f9238c） | 323 步全过（`gate-190f9238c.log`） |
| 真机 | 产品地图 `erp.cc.action.computer-logs`、`cowork.cc.action.computer-logs` | 见下「真机记录」 |

文案：无新增、无改动。

## 代码审查（medium，190f9238c）

4 条小问题，全部当场改：焦点拦截收窄到「拉回父菜单本身」；`desktop_width` 在整页截图还原时不丢；手机格不再重复跑两轮窄宽度；
补单元测试 `test_assistant_ui.Round10BTests.test_a_submenu_stays_open_when_the_mouse_jumps_straight_into_it`（`pointIn` 边界 + 拦截条件）。

## 真机记录（12-15，测试机 1）

环境：testerp 切测试机（`lab-start erp`，镜像生产 `b27e0159…`＝release-20261212-1649，实时源码＝本工作树 af2de7ebc，
`PEARNLY_TESTENV_LOCAL_SPA=1`）；外部经 Cloudflare 读回入口 `index.P7xe3D13.js` / `index.CNLFQaKk.css`，与本机构建一致。
CC 桌面版 1.12.27 正式版，skin3 普通权限重启后 443 全走 Cloudflare。操作用测试机桌面的真鼠标（SetCursorPos + mouse_event，
光标一步跳到目标点，即本次修的「一步跳进子菜单」），每步截图。

真机记录 | erp.cc.action.computer-logs | 2026-12-15 | af2de7ebc | 测试机1（CC 桌面版 1.12.27 窗口，testerp 测试机，本分支前端） | 通过 | 窗口 1250 宽：设置 → 连接 → 测试机 1 那台电脑「···」→ 点「取日志」，子菜单开在左边 → 鼠标一步跳到「最近 6 小时」点下：行内「正在取日志…」→「下载日志」，下载 zip 8323 字节；最大化后子菜单开在右边，点「最近 24 小时」同样完成，zip 47581 字节；服务端 Pearnly CC Request 两条 companion_logs（hours 6 / 24）均 done
真机记录 | cowork.cc.action.computer-logs | 2026-12-15 | af2de7ebc | 测试机1（CC 桌面版 1.12.27，testcowork 已切测试机且外部读回为本分支前端） | 没测到：CC 窗口切到 testcowork 要在生产身份服务 auth.pearnly.com 重新登录，代理不代输密码；测试机 1 的 Edge / Chrome 也没有现成 testcowork 登录态 | 与 ERP 同一组件（menu.tsx / computer-logs.tsx），ERP 行真机已过；三档宽度真鼠标流程 erp / cowork.cc.computer-logs 都过（changed-2.json）。上线前必须补：并入 CC 1.12.28 发版检查（那时本来要在两个 Cowork 站点 testcowork ↔ ccdemo 实测），在测试机上用 Cowork 账号窄窗口真鼠标点「取日志 › 最近 6 小时」并读回请求与 zip
