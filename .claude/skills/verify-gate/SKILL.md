---
name: verify-gate
description: 申请合入之前在本机跑全闸门、候选检查、公开扫描与发版预检，并正确读结果后再单独推送。任务分支准备推送、准备申请合入主线时用。
---

# 验证：合入前闸门

> 状态：第 1、4 节 2026-12-24 照着实跑通过（本地全闸门 345 步全过、公开扫描逐个提交拦截 0）。第 2 节候选检查没在本机跑。小改动走攒批：分支窗口只跑相关检查，全闸门由集成窗口在集成头上跑，见 [流程](../../../docs/development/workflow.md#5-审查与合并准备)。

顺序和规矩在 [AGENTS.md](../../../AGENTS.md)「主线集成」。这里是本机怎么跑、怎么读结果。带 `~/pearnly-devtools/` 的工具只在负责人的开发机上有。

## 0. 次数上限

- 施工中只跑与改动直接相关的检查，改完一处跑一次。
- 申请合入前：本地全闸门与该改动要求的整套检查各跑一次。走攒批的小改动，分支窗口不跑全闸门、不推送，这一次由集成窗口在集成头上跑；下面第 1、4、5 节那时由集成窗口照做。
- 通过后没有新修改、失败或新证据就不重跑；变基后只重跑闸门和受新增改动影响的部分。

## 1. 本地全闸门

```bash
~/pearnly-devtools/heavy-ok.sh                      # 先排队，OK 才起
cd <任务工作树>
FLOWS_BASE=origin/main SKIP_NPM_CI=1 python3 ~/pearnly-devtools/gate_guard.py . <日志文件>
```

- 闸门脚本逐条跑 `.github/workflows/development.yml` 里的步骤，但不带工作流里的环境变量，所以 `FLOWS_BASE` 要自己给，否则只比最后一个提交。
- 看守会结束超时的单个测试，本机空闲内存太低时结束整个闸门，并各记一行 `GUARD`。
- 推之前再补两条分支级检查：
  ```bash
  FLOWS_BASE=origin/main python3 scripts/flows/coverage.py
  python3 tests/test_check_impact.py
  ```

**读结果**：

```bash
grep -E "^GATE EXIT|^FAIL|GUARD" <日志文件>
```

日志里每一步一行 `ok: <命令>` 或 `FAIL(<退出码>): <命令>`，最后一行 `GATE EXIT <码>`。`GATE EXIT 0` 并且没有 `FAIL`、`GUARD` 行才算过。后台任务通知里的退出码只是外层命令的，不能当结果。高负载下个别测试会超时，单跑能过的先单跑确认，再说是不是环境问题。

## 2. 候选检查

改到共用层（`apps/pearnly_core`），或改动可能影响生产镜像里的行为时：

```bash
CANDIDATE_APPS=1 bash scripts/ci-candidate-checks.sh offline      # 或 parallel 跑三条车道
```

本机包装（把被测提交解到单独目录再跑）：`WT=<工作树> IMAGE=<线上镜像> bash ~/pearnly-devtools/cand-local.sh offline`，看结尾的 `LANE EXIT 0` 与 `groups` 组数。推分支后 GitHub 也会自动跑一遍。

拼容器挂载参数要在 bash 里做；在 zsh 里拼出现过挂载没生效、测到镜像里旧代码的情况。

## 3. 按改动加跑

| 改到 | 加跑 |
| --- | --- |
| 界面文案 | `python3 scripts/check-copy.py`；交付时附 `--report` 清单 |
| 登记的共用件 | `python3 scripts/check-impact.py --markdown`，清单里每个入口实测 |
| 用户能碰到的入口 | `python3 scripts/check-product-map.py` |
| 会上线的产品代码 | 代码审查（medium 档），本分支引入的真问题修掉并重跑受影响检查 |

## 4. 公开扫描与发版预检

```bash
python3 scripts/public-scan.py --base origin/main --ref HEAD
python3 scripts/release-preflight.py --ref <头> --products <改到的产品>
```

- 公开扫描的最后一行要是 `blocked=0`。逐个提交都要过：拦截不为 0 的内容在引入它的那个提交里就换成占位值，不靠后面的提交盖掉。
- 发版预检的结果贴进合入小表。

## 5. 推送

**单独一条命令**，不串在检查后面：

```bash
git push -u origin <任务分支>
```

- 推完不轮询。等十几分钟查一次 `gh run list --branch <任务分支>`；不用持续盯着的命令。
- 分支上的检查失败由本窗口处理。
- 合入主线、部署先问主会话；永不强推主线。

## 6. 踩过的坑

- 把闸门和推送写在同一条命令里，闸门没过也推上去了。
- 把外层退出码当成闸门通过。
- 本地闸门没给 `FLOWS_BASE`，分支级的覆盖检查到 CI 才红。
- 新加的测试文件没在同一提交接进工作流，被覆盖检查拦。
- 改了工作流文件没先校验格式。
