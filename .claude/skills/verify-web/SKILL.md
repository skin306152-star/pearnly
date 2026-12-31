---
name: verify-web
description: 在本机实验栈上验证网页改动：起回归实验栈并挂被测源码、用无头浏览器登录测试账号点真入口、跑受影响的流程用例与冒烟、相机与扫码用假摄像头逐入口验。改了页面、接口、共用件、CC 对话页之后用。
---

# 验证：网页与流程（本机）

> 状态：第 1–5 节 2026-12-24 照着实跑通过（另起一套栈、冒烟自检、页面与扫码入口各一个、单条流程用例、换提交后重建并核哈希、收尾）。第 6、7 节要用测试机和部署，没跑。

先读 [总入口](../verify/SKILL.md) 的「什么算通过」和「动手前」。命令的权威来源是 [流程用例说明](../../../tests/flows/README.md) 与 [冒烟说明](../../../scripts/smoke/README.md)，这里是动手顺序和容易错的地方。

本机有两种实验栈，先分清：

| | 回归实验栈 | Mac 实验栈 |
| --- | --- | --- |
| 定义 | `infrastructure/compose/regression-lab.yml` | `scripts/maclab.sh` |
| 用途 | 流程用例、冒烟、网页点验 | 给测试机上的 CC 桌面版连，验写账链路 |
| 特点 | 没有登录服务，假智能体，没有页面实时推送 | 生产的栈定义加本机覆盖 |

这份讲回归实验栈。Mac 实验栈见 [companion 的 verify](../../../companion/.claude/skills/verify/SKILL.md)。

## 1. 起栈

工作树必须在家目录下，Docker 挂不了临时目录。

**自己另起一套**（默认做法，不和别人抢）：

```bash
~/pearnly-devtools/heavy-ok.sh            # 先排队，OK 才往下
cd <任务工作树>
(cd frontend && npm ci && npm run build) && (cd frontend/assistant && npm ci && npm run build)
export PEARNLY_FLOWS_LAB=<自己的栈名> REGRESSION_LAB_PORT=<端口1> REGRESSION_LAB_PORT_COWORK=<端口2> REGRESSION_LAB_PORT_DMS=<端口3>
PEARNLY_REGRESSION_SRC=$PWD docker compose -p $PEARNLY_FLOWS_LAB -f infrastructure/compose/regression-lab.yml up -d --wait
docker compose -p $PEARNLY_FLOWS_LAB -f infrastructure/compose/regression-lab.yml exec -T bench env/bin/python /workspace/scripts/regression/lab_init.py
```

- 等 `lab_init.py` 打完最后一个 `READY <站点>` 再做别的：三个产品各三个站点，共 9 行。空闲的机器上从构建前端到全部就绪约 5 分钟。
- 在 zsh 里别把一整条 compose 命令存进变量再执行，它不拆词，会报找不到文件；每次写全，或在 bash 里做。
- 两个前端产物缺了或比源码旧，流程运行器会拦下并打印构建命令。
- 共用的那一套（默认栈名）全机只有一套：要用它，起停之前先问主会话，用完停之前再问一次有没有人接着用。

**换了提交或改了 Python 代码之后**，栈不会自己吃到新代码：

```bash
docker compose -p $PEARNLY_FLOWS_LAB -f infrastructure/compose/regression-lab.yml up -d --force-recreate bench agents
```

然后核对栈里真是这次的代码：拿本次改到的一个文件，比容器里的 `sha1sum` 与 `git show <提交>:<路径> | sha1sum`。测到旧代码是出现过多次的假通过来源。

**收尾**：

```bash
docker compose -p $PEARNLY_FLOWS_LAB -f infrastructure/compose/regression-lab.yml stop    # 卷保留
docker ps -a                                                                              # 看有没有自己留下的容器
bash scripts/docker-vm-release.sh                                                         # 让虚拟机放掉不用的文件（不停容器）
```

`stop` 之后 bench、agents 两个容器显示 `Exited (137)` 是正常的。这套栈不再用了就 `down -v` 连卷一起删，再看一遍容器和卷都没有自己的。

谁起的栈谁停。中途被停过的栈，下一轮之前 `down -v` 重建，否则残留数据会造成成片假红。

## 2. 无头浏览器点真入口

- 浏览器用环境变量 `SMOKE_CHROME` 指的无头版，不借日常用的浏览器。
- 登记过的入口最省事的点法：`python3 scripts/smoke/run.py --target local --entry <入口编号> --out <结果.md>`，它自己建会话、开无头浏览器、跑探针、删会话。入口编号在共用件登记表里。
- 要自己写探针时，登录不输密码：在站点容器里给测试账号建会话拿 `sid`，用法在 `scripts/smoke/session.py` 文件头（建会话、切当前公司、收尾删会话并还原公司）。脚本要拷进 bench 容器，在 `sites` 目录下用 `../env/bin/python` 跑，换别的目录会找不到站点。`sid` 等于登录态，存文件用，不打印、不写进记录。
- 驱动：`node scripts/smoke/drive.mjs '<JSON>'`，字段 `url`、`cookie_domain`、`sid`、`ua`、`probe`、`args`、`wait_ms`。页面未捕获异常和 `console.error` 一律算不通过。
- 界面类验收必须在界面上真点；接口只能补证服务端行为。
- 点完读回：按主键从站点读出单据、状态、金额，和页面上看到的比。

容易错的地方：

- 屏幕外的消息读不到文字，先滚到它。
- 确认框点得太快关不掉，找到按钮后稍等再点。
- 这套栈没有页面实时推送，「推送到页面」「逐字预览」这类改动在这里验不了，照实记「没测到」并转到测试机验。

## 3. 流程用例

```bash
python3 scripts/flows/run.py --changed --base origin/main          # 只跑受这次改动影响的
python3 scripts/flows/run.py --flow <id> --dataset new --viewport desktop   # 调试某一条
```

- 分支推上去后 GitHub 会自动跑受影响的并回写结果。走攒批的小改动分支自己不推，由集成分支推上去时一起跑；分支窗口在本机跑自己受影响的那几条。
- 每格要过四样：页面上看到的、库里落的、页面没报错、站点 Error Log 没新增。
- 重跑才过不算通过。断言失败就是失败；只有环境类错误才重跑一次。
- 判红之前先排除环境：容器是否被内存上限杀掉（`docker inspect` 看 `OOMKilled`）、栈里是不是旧代码、是否在泰国时间 00:00–07:00 跨月。
- 全套只在发布提交上跑一次，由主会话安排，分支上不跑全套。
- 要截图：设 `PEARNLY_FLOWS_SHOTS=<目录>`。
- 结果末尾的「收尾时产品拒删、跳过 on_trash 才删掉」是运行器清自己造的数据时的说明，不是失败；通过与否看 `runs passed` 那一行和退出码。
- 这次改动没碰到任何登记的入口时，`--changed` 会报 `0 flows`、退出码 0，属正常。
- 新加一条流程：要在两套数据、两种宽度上都过，并且在新起的栈上单跑也过。

## 4. 相机与扫码

改到相机、扫码、读码器，**每个调用入口都要验**，不抽样：

```bash
python3 scripts/smoke/selftest.py                 # 不需要站点，先过这个
python3 scripts/smoke/make_barcode_video.py       # 生成测试码视频
```

浏览器参数：`--use-fake-device-for-media-stream --use-fake-ui-for-media-stream --use-file-for-fake-video-capture=<条码视频>`。每个入口核两件事：画面出来过（视频元素有尺寸、可见、在播），读出了测试码。

内置浏览器面板和浏览器扩展都不能拿来验相机。无头验过之后，扫码类改动上线前后还要在真机上扫一遍，见 [verify-line](../verify-line/SKILL.md) 第 4 节。

## 5. 共用件、产品地图、冒烟

```bash
python3 scripts/check-impact.py --markdown        # 改到登记的共用件：出影响清单，贴进任务记录
python3 scripts/check-product-map.py              # 改到用户能碰到的入口：同一提交更新产品地图
PEARNLY_FLOWS_LAB=<栈名> REGRESSION_LAB_PORT=<端口> python3 scripts/smoke/run.py --target local --diff
```

- 影响清单里每个入口记「通过 / 不通过 / 没测到（原因）」。
- 冒烟不带 `--target local` 会去连测试机，那要先问主会话。
- 冒烟标「人工」的入口（付费识别、真 LINE、桌面版原生界面）交给对应的专项技能。

## 6. 改了加载方式

打包、合并、改加载顺序、改页面引入方式：实时源码测不出打包后的样子。要用构建出的镜像逐产品点关键页（收银台、采购与销售录入、Cowork 录入与对账、DMS 主页），看控制台无报错。这一步在测试机上做，先问主会话。

## 7. 交给负责人之前

自己先从外部读回确认是新版本：取页面里的脚本指纹和本地构建比，关键文案搜一遍。部署前，本批改到的每个入口在「新开户空数据」和「老数据」两套上各走一遍业务流程并断言结果。
