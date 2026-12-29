# 远程控制的被控组件

CC 桌面版「远程控制」在电脑上装的那个系统服务（[ADR-030](../../docs/adr/0030-cc-remote-control.md)）。用 OpenUU（<https://github.com/onekb/OpenUU>，MIT，许可证见 [THIRD-PARTY-LICENSE.txt](THIRD-PARTY-LICENSE.txt)）的 **v0.13.0**（`fa94bb86709c`）加我们的改动自己编译，不用上游现成的安装包，也不连上游作者的任何服务器。

| 文件 | 做什么 |
| --- | --- |
| `apply.py` | 把我们的改动套到上游源码上；每处按原文找、只许对上一次，对不上就停 |
| `build.sh` | 在 Docker 里交叉编译核心库、主程序，合成一个程序文件夹 |
| `installer.iss` | 安装包：装服务、只放开给安装它的那个 Windows 用户；卸载清干净 |
| `clipboard_marks.cs`、`clipboard_marks.cpp` | 剪贴板上的内容标没标「不要记录」（密码），标了的不外发：前者在组件里问，后者是以登录用户身份去看的小程序 |
| `viewer_nv12.cpp` | 不进组件：CC 自带的解码库在上游那份之外多一个取 NV12 画面的函数 |
| `key_chord.cs` | 对面发来的一个键在这台电脑上按哪几下：Windows 键就按 Windows 键 |
| `screen_size.cs` | 连着时这台电脑换了分辨率或缩放没有 |
| `power.cs` | 锁定、睡眠、重启、关机；手机点的重启开机后接回来 |
| `VERSION` | 我们自己的版本号。改了组件就加一，CC 据此给「更新」 |

## 编一版

```
git clone --branch v0.13.0 https://github.com/onekb/OpenUU <源码>
python3 companion/remote-host/apply.py <源码>
companion/remote-host/build.sh <源码> <放哪>
```

出来的 `CC-Remote-Control-<版本>.exe` 与 `remote.json`（版本、地址、SHA256、大小）一起放到 `/downloads/companion/`，CC 从那里取。

## 改了哪些

- 服务、管道、数据目录用自己的名字，和用户自己装的 OpenUU 互不相干；用户看得到的文件名、属性、日志、局域网里的名字都是 CC Remote Control，只有随包的许可证文件里写明来自 OpenUU（MIT 要求保留版权与许可声明）；没有窗口、托盘、自动更新；
- 平时停着，CC 要开才开；电脑的声音、通知不发到手机；
- 管道只放开给系统、管理员和安装它的那个用户，这个用户只能发 5 条命令，拒绝从网络来的；每条命令都核是谁发的，名字被别的程序先占了就不听；
- 配置（连接密码、许可的用户）放在 `Program Files\CC Remote Control Data`，只有系统和管理员读得到，权限设不成就不装；
- 复制时标了「不要记录」的（密码软件、浏览器）不外发。组件以系统账号运行，Windows 不让它看到程序自己起名的格式，也不报错，所以以登录用户身份另起 `clipboard_marks.exe` 去看（主程序要管理员权限，这样起不来）；看不出、没答上来的都不发；
- 半分钟没人来问就自己停：CC 退出、崩溃后不留一个电脑上看不见的远程控制；
- 手机停了画面时连接照样算有人，久没人碰时帧率能降到 1；
- 组合键里的 Windows 键照 Windows 键按（D-229）：上游把协议里那一位当苹果的 ⌘、换成 Ctrl；苹果电脑上的 ⌘ 由我们的网页自己换；按到一半断线就把还按着的键松开；
- 连着时换了分辨率或缩放，画面与鼠标位置都跟着换（D-255）：上游只在连上时量一次，换过以后画面拉伸、点到别处；
- 去掉上游作者的寻址、中转与公共兜底，中转只用站点给的；
- 卸载时把安装前的 Ctrl+Alt+Del 策略还原。

升级上游：换标记，逐条重看 `apply.py`，再跑 [测试](../tests/test_remote_control.py) 与 Windows 实机清单。
