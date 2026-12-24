---
name: verify
description: 验证 CC 桌面版（Windows 端，companion/ 下的代码）：本机单测、打分支测试包、在测试机上以普通权限安装并连到被测的栈、取日志、核对心跳与写入落点、收尾还原。改了 companion/ 下任何代码之后用。
---

# 验证：CC 桌面版

> 状态：2026-12-24 实跑过的只有第 1 节（本机单测）和两条只读查询（`cc_power.py state`、`maclab_pc.py status`）。打包、装包、接栈、切域名、收尾（第 2–9 节）没跑：这些要换测试机上的 CC，留给第一个真要验 CC 桌面版的任务，跑的时候把不对的地方改掉。

先读 [总入口](../../../../.claude/skills/verify/SKILL.md)。与服务端的约定由 `tests/test_companion_contract.py` 守住；发版门槛在 ADR-029。占位符的真实值在本机对照表。

## 1. 本机单测

在 Windows（Python 3.11）上：

```bash
cd companion
python -m pip install --no-deps -r packaging/requirements-build.txt
QT_QPA_PLATFORM=offscreen python -m pytest -q -p no:cacheprovider tests
```

在 macOS 上，清单里有几个只在 Windows 上装得了的包，整条安装会失败。放进一个临时虚拟环境，滤掉它们再装：

```bash
cd companion
python3 -m venv <临时目录>/ccvenv
grep -v -i -E "^(winrt|windows-toasts|comtypes|#|$)" packaging/requirements-build.txt > <临时目录>/req-mac.txt
<临时目录>/ccvenv/bin/python -m pip install --no-deps -r <临时目录>/req-mac.txt
QT_QPA_PLATFORM=offscreen <临时目录>/ccvenv/bin/python -m pytest -q -p no:cacheprovider tests
```

不要装进系统的 Python。Windows 专属的测试在 macOS 上会自动跳过；全量以 GitHub 上在 Windows 跑的 `Companion checks` 为准。

改到载荷或与服务端的约定：回到仓库根跑 `python3 tests/test_companion_contract.py`。载荷变了要升载荷版本，旧版诚实拒收。

## 2. 打分支测试包

```bash
gh workflow run companion-build.yml --ref <任务分支>
gh run download <运行编号>            # 取安装包
```

不发布、不改线上的最新版本登记，产物只留一天。

## 3. 上测试机之前

1. **先问主会话**：重启测试机上的 CC、起停测试栈、切测试域名，都要先问并等答复。
2. **拿锁并登记**：
   ```bash
   python3 scripts/acceptance/locks.py acquire <testpc1|testpc2> --holder <窗口名> --purpose "做什么" --minutes 60 --restore "CC 换回原版本；配置还原"
   ```
   在本机占用登记表里写一行，记下接手时的 CC 版本与程序哈希、配置哈希。
3. **看有没有真人在用**：不能只看键鼠空闲。先排除自己的自动化、代录任务、远程会话；真人明确在用时不碰。
4. **账套服务器版的 Express 开着时**：先登记并通知正在用的窗口，等它停在安全画面再动。
5. 两台测试机各有固定的桌面账户；测试机上的个人文件与个人账号登录态不碰，也不截进图里。

## 4. 安装

**必须以普通权限、在桌面用户的会话里装和运行。** 用管理员权限装，CC 会读不到映射盘，可写账套数量骤减，真机验证卡住。

- 远程账号直接跑安装包会装到错的用户目录，并在后台会话里起一份 CC。要借桌面用户的一次性计划任务来装。
- 计划任务：运行级别用普通权限，允许电池供电时启动，用完删任务并回读。
- 装完核三件事：版本号、CC 进程是普通权限、配置哈希没变。
- 白天给接着云端 Express 的那台装包或重启 CC 之前，先在 CC 设置里断开云端连接。
- 经远程终端起带界面的程序，用资源管理器来启动。

现成通道：`scripts/acceptance/targets.py`（以桌面用户执行）、`scripts/acceptance/win/cc_power.py`（`state` / `stop` / `start`）。

## 5. 连到被测的栈

**接本机 Mac 实验栈**（只用测试机 2）：

```bash
scripts/maclab.sh up <erp|cowork>                 # 从家目录下的工作树起；起前先 heavy-ok
MACLAB_SRC=<被测工作树> scripts/maclab.sh live <erp|cowork>
python3 scripts/acceptance/maclab_pc.py status  --host testpc2                       # 只读：现有连接档案、配置哈希、CC 是否在跑；接手时先记下
python3 scripts/acceptance/maclab_pc.py prepare --host testpc2 --address <本机此刻的局域网地址>
python3 scripts/acceptance/maclab_pc.py attach  --host testpc2 --app <erp|cowork>
# 验证……
python3 scripts/acceptance/maclab_pc.py release --host testpc2 --expect <接手时的配置哈希前 8 位>
scripts/maclab.sh down <erp|cowork>
```

- `live` 会打印挂的是哪个提交，拿它核对。
- `--address` 每次先查（`ipconfig getifaddr en0`），开发机的局域网地址会变，脚本里的默认值可能是旧的；写错了测试机的 hosts 会指到别的机器。
- `status` 的输出里有连接档案和账套路径，不贴进任务记录。
- 另起的栈在 `down`、`reset`、`live` 时必须带齐起栈时的全部变量，否则会删到默认栈的状态目录。
- 这套栈的页面实时推送不通，验「推送到页面」别用它。

**接测试租户**（域名切到测试机）：

```bash
bash scripts/testenv.sh lab-start <产品>
python3 scripts/acceptance/cc_switch.py apply --host <测试机> --channel core --domain <测试租户域名>
# 验证……
python3 scripts/acceptance/cc_switch.py restore --host <测试机> --domain <测试租户域名>
bash scripts/testenv.sh lab-stop <产品>
python3 scripts/acceptance/cc_switch.py settle --host <测试机> --domain <测试租户域名>
```

- 切域名前后测试机都要刷新 DNS 并以普通权限重启 CC，再核 CC 的连接到的是哪一边。
- 切域名期间 CC 连续鉴权失败会把自己标成停用并改写配置，切回也不自愈。按上面的顺序用脚本把关，不手工切。
- 起测试副本先暂停调度（见 [SECURITY.md](../../../../docs/SECURITY.md) 第 4 节）。

## 6. 取日志与判断

- 日志与配置都在桌面用户的应用数据目录下的产品目录里：`logs\companion.log`，同目录有窗口日志。
- 「CC 起来了」看日志里启动之后的心跳行。
- 栈有没有收到心跳，看前端容器最近的日志里有没有心跳接口的请求。
- 远程终端会改写编码，泰文或二进制结果先落文件再拷回来读。

## 7. 验写入

走 [verify-ledger-write](../../../../.claude/skills/verify-ledger-write/SKILL.md)：写前快照、写后按单号读回、整本对比、三道落点核对。验收时 CC 只读验收专用的数据根，用 `scripts/acceptance/win/make_root.py` 建、`cc_root.py` 改，不手改配置文件。

直写只用记录式写入。新单据类型要有回归：新旧逐字节一致、索引与重建一致、能撤回。

## 8. 轻量

发版前在两台测试机按同一口径采样：空闲时 CPU 接近 0，不常驻网页内核，关窗后释放。达不到要改结构。

## 9. 收尾

1. CC 换回接手时的版本，普通权限，配置哈希与接手时一致。
2. 测试域名都切回线上并从外部读回；测试机刷新 DNS；CC 心跳正常、没有鉴权失败。
3. 自己建的目录、计划任务删掉并回读；不是自己建的不动。
4. 临时改过的系统设置改回并回读。
5. 释放占用，登记表写「已释放」和保留项。

## 10. 远程操作的坑

- 多层引号经远程终端会坏。脚本先拷到测试机，再在那边执行文件。
- 远程起的后台进程随会话结束被杀。长任务用本机后台挂着前台连接跑。
- 结果别接截断输出的管道，会被提前结束。
- 脚本带中文要存成带 BOM 的编码。
- 测试机地址会变，连不上先换另一种连法，不循环探测。
- 多个窗口别在测试机的临时目录里用同名文件，各用自己的前缀。
- 远程删除不进回收站。
