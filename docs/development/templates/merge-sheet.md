# 合入小表：填写分支与主题

> 申请合入集成分支或 main 时交主会话。只写结果和证据，不写过程。

- 分支 / 头 SHA / 基线（origin/main SHA）：
- 改了什么（一行一项，按产品）：
- 本机闸门（development.yml 同名项）/ GitHub Development checks：
- 候选检查（三车道：offline、DMS flow、DMS snapshot）：
- 流程用例（受影响的 / 全套，绑定哪个 SHA）：
- code-review（medium）结论：
- 真机 / 产品地图上线必验行：通过 / 不通过 / 没测到（原因）

## 发版预检

`python3 scripts/release-preflight.py --ref <头> --products <server,companion 中改到的>` 结果原样贴下面，并逐条处理：

| 关卡 | 状态 | 处理 |
| --- | --- | --- |
| （未满足的每一项） | 未满足 | 已补（证据）/ 合入即欠账、发版前补（耗时、要的机器、谁来补） |
| （只能发版时才知道的每一项） | 只能发版时才知道 | 抄进部署清单 |

- 发版矩阵 N/127 格过期（改到 `companion/src` 时必填，照抄分支检查摘要那一行）；随批发 CC 的，矩阵在 companion 冻结后、申请合入前开跑，写开跑时刻与预计完成。
- 新服务端 + 线上旧版 CC（`python3 scripts/check-cc-version-skew.py` 列出的每个载荷版本 / 键）：处置 = 先发 CC / 服务端按对端版本降级 / 接受并告知；定了登记进 `scripts/release-live-cc.json` 的 `accepted`。
- 结论：可合 / 合入即欠账（列出欠账项）/ 不可合（原因）
