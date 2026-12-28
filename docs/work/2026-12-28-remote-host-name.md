# 被控组件改用自己的名字（D-202，组件 1.0.15）

基线 1df0de26df。用户定：客户电脑上看得到的地方不出现上游项目的名字。只改名字，安全逻辑不动。

| 看得到的地方 | 1.0.14 | 1.0.15 |
| --- | --- | --- |
| 主程序文件名、任务管理器「详细信息」 | OpenUU.exe | CC-Remote-Control.exe |
| 文件说明（任务管理器「进程」、系统弹框取它） | OpenUU | CC Remote Control |
| 产品名、公司 | CC Remote Control、Pearnly | 不变 |
| 核心库、抓屏库 | openuu_core.dll、openuu_win_media.dll | cc_remote_core.dll、cc_remote_media.dll |
| 日志文件 | openuu.log | remote-control.log |
| 防火墙规则指的程序 | OpenUU.exe | CC-Remote-Control.exe（规则名不变：CC Remote Control） |
| 局域网里报的名字 | _openuu、openuu-… | _cc-remote、cc-remote-… |
| 安装程序与它的系统弹框、「程序和功能」、服务名与显示名、配置目录、管道 | 已是自己的名字 | 不变 |
| 许可证文件 | LICENSE-OpenUU.txt | THIRD-PARTY-LICENSE.txt |

**许可**：上游 MIT，只要求保留版权与许可声明。原文一字不改放在 THIRD-PARTY-LICENSE.txt，写明用的是哪个项目哪一版，随组件和 CC 安装包一起带。

**一起改的**：桌面端认装没装（`service_pipe.py`、`component.py`）、解码库文件名（`viewer.py`，内容不变）、手机页的锁定 / 重启 / 关机命令（`remote-link.ts`）。
手机页与组件版本不配套时这四个命令找不到程序、报失败，画面、点按、传文件照常；CC 新旧都能用。两样都没发布过，只有测试机会碰上。

**从 1.0.14 升级**：先停服务，等新旧两个名字的程序和核心库都放开（独占写试开，最多 20 秒，等不到就把服务开回来、不装），再删旧文件、旧日志。
服务名没变，同一个服务改指新程序，不会有两个。

**留着的**：和手机页对接的协议标识、连接证书里的名字、不会执行到的界面与更新代码里仍有原名，平时看不到；改协议标识要连手机页的编译产物一起换。
`cache\openuu-inbox`（只有系统和管理员进得去）没有功能用到，上游两处代码靠这个名字防回环，没改。

**核对**：1.0.14 与 1.0.15 套完改动的源码逐行比过，只有名字；独立安全审查两轮放行。用例在 `test_remote_view.py`（各处名字一致、许可声明在）。真机没测。
