# 等待分「会自己好」与「要人处理」+ 出卡前主档在读补出题（3b + E11-B 通用）

- 分支：`pearnly/guide-wait-reasons`（窗口 4）。基线 `fe04355ee`（3c 主体 `origin/pearnly/guided-first` 推送头）。与 cc3 `guide-reject-not-entered` 交叠在 `integrations/intake.py`、Cowork `assistant/tools.py`、`guide/documents.py`、`guide-review.tsx`，都是函数级，谁先合另一方变基。
- 口径：共享笔记《B下半截-等待分会自己好与要人处理-评估.md》§2、§14、§15，主会话 12-03 已审定；施工清单见共享笔记《窗口4-guide-wait-reasons-施工清单.md》，主会话已认可。
- 主线总表：3b 行，以及「下一轮再评估」里「ERP LINE 出卡前判定是等电脑 / 读主档时整张跳过出题」那一条。

## 改了什么

| 段 | 内容 | 提交 |
|---|---|---|
| 1 共用契约 | 等待事实加 `wait` 状态码，新增 `waits_by_itself`：空串、`reading`、`refund_waiting` 算会自己好；其余算要人处理，不认识的码也按要人处理 | 4c5f85c2a |
| 2 ERP 拆码 | 主档没读到时，按「此刻在等什么」分开给原因码（`book_match.masters_hold`，判法同公司页 `masters._request`）：有电脑在读或马上会读 → `express.masters_reading`；够得到的电脑都关着 / 没登录 → `express.masters_offline`；都太旧 → `express.masters_update_needed`；最近一次读失败 → `express.masters_failed`；没有一台够得到 → `express.no_writer`。分组：`SELF_HEALING` = 在读、退货原单；`NEEDS_PERSON_WAIT` = 没有能写的电脑和上面三种。`needs_person` 改为只排除 `SELF_HEALING`，要人处理的进 ERP「待处理」。判定的等待事实带 `wait`（`precheck.waited`）。另修：MR.ERP 主档整读中（`collection.mrerp_reading`）在判定里原来落成「写不了」，改为「等待」 | 14a920929 |
| 3 ERP 显示 | LINE 保存后停在要人处理的等待上：当场回「录入中 · 原因」+【查看结果】，`pending.line_changed` 当场叫醒，不再干等 55 秒；状态词仍是「录入中」，每分钟照样自己再试。单据列表悬停说原因。Express 弹窗原因栏用同一张词表，JS 不用另改。LINE 出卡前遇到要人处理的等待，先说那句原因，卡上「保存」照留 | 14a920929、f8c07044d |
| 4 出卡前补出题 | 共用出题器问完时，这一批里有「在读主档」（`wait=reading`）的单，交回的 `finished` 带 `waiting`。ERP（`line_questions`）与 Cowork（`line/ask`）收到后先不出卡，回一句「正在读取」：ERP 写「对方 · 单号 / 正在读取 Express 账套」，Cowork 用判定给的那句原因。然后挂在主档 / 科目表读完上（`line_receipt.watch`：识别完那一刻没有回复令牌，产品自己推送）；读完放回排队最前，接着问剩下的题再出卡。每张只等一次；没被叫醒的，这个人下次在 LINE 里有动作时（90 秒后）放出来照出卡 | f8c07044d、891b3b333 |
| 5 Cowork / CC | Cowork 判定的等待事实带科目表状态。CC 复核卡只给会自己好的组转圈（`wait: false` 的组只列原因，页面不再重取）。CC 待处理提问卡先列等待原因句再给「推送」。电脑离线改为要人处理：CC 推送（`tools._push_one`）与 LINE 保存（`card_save`）都把原因记到票上，网页待处理显示这句，不再显示「未推送」 | 891b3b333 |
| 6 待处理「等久了」 | 条件项，未做：要等「等占用超时」那条分支先合入（提供 `waiting_since`），并且实验 X 的结论是不放开。截至本记录，main 上没有 `waiting_since`，实验 X 也还没出结论 | — |

文案：全部用已有词条，没有新增，也没有改动。读失败用「同步失败」（`company.syncExpress.failed`，§15 #5）；要更新用「CC Desktop needs an update」；离线用 `express.reason.offline`；没有能写的电脑用 `express.reason.noWriter`。

## 第一轮真机后补的（12-04，真机 0563798c1 离线几格不通过）

- 原因：真机里主档早已读过、只是能写的电脑关着。单据照常排进写账队列，「为什么没写」原来只在每分钟巡检时记；测试环境调度停着，于是原因一直空。LINE 保存回执只认「钉在某台电脑上」；出卡前判定也不看电脑在不在线。服务端判离线的依据（180 秒没心跳）本身没问题。
- 修法：
  - ERP 交进写账队列那一刻就记下此刻为什么没人写（`push.idle_note`：未连接 / 离线 / 没有能写的电脑），每分钟巡检与出卡前同用。
  - 排队中停在这几种原因上，和停在要人处理的等待上一样，LINE 当场回「录入中 · 原因」（`contracts.waiting_on_person` 认 `QUEUED_PERSON_WAITS`）。
  - 出卡前接 Express 的公司，能写这本账套的电脑都关着时先说「电脑离线」（`intake.writer_reason`）。
  - 单据列表悬停同样说原因。
  - Cowork LINE 保存后在等电脑写、能写的电脑都关着：当场回「录入中 · 电脑离线」（`card_save._idle_reason`，已有词条 `intake.agent.state.offline`）。
- 金标 `LINK_RULES_GOLDEN` 的 `no_book|poll` 一格随之改为排队中、未连接电脑。那一格的测试替身不走真实入队，原来停在旧的「没有账套」，属于有意的变化。
- 没做：排队中的离线单进 ERP「待处理」（「待处理」只收停下的单，这一步要改入口范围，另排）；Cowork 网页列表悬停仍只说「录入中」。

## 有意的行为变化

- `test_line_intake` 里原来断言「没有能写的电脑」时 `resume()` 回 None、接着等。现在改为当场回「录入中 · 没有能写此账套的电脑」（§15.1）。
- ERP 停在没有能写的电脑、电脑离线、要更新、读失败上的单，现在进 ERP「待处理」，CC 待处理里的 ERP 行同样进（§15 #4）。状态词仍是「录入中」（§15.5 #2）。
- Cowork 电脑离线不再算「等 CC」，改为要人处理（§15 #6）。
- ERP 保存时不拦提交（§15 #7）。两个产品为什么不同：ERP 单据本身就是正式记录，保存即入 ERP 账，写进 Express 是之后的同步；Cowork 的票在推进 Express 之前不是任何账上的记录，没写成就等于没录，所以保存时要先说清能不能写。

## 限制

- 出卡前补出题的兜底：读完的叫醒由机器通道请求完成（成功或失败）触发。如果请求一直没人领（电脑在读之前离线），就不会被叫醒；要等这个人下次在 LINE 里有动作（传票、答题）才放出来照出卡。在这之前，那张票在网页收单列表里照常可以处理。
- CC 对话里推送结论：ERP 只有会自己好的（在读、退货原单）回「等电脑」（waiting_for_cc），要人处理的回 failed 带原因句（同 Cowork）；停下出口表里读失败改为要人去核账套设置（主会话 12-03 晚要求）。

## 检查

- 本机离线测试：`test_write_precheck`、`test_write_precheck_line_ask`、`test_erp_write_precheck`、`test_erp_express_direct`、`test_cc_conversation_ledger_erp`、`test_erp_cc_companies`、`test_line_receipt`、`test_stop_exits`、`test_cowork_assistant_tools`、`test_cowork_write_precheck`、`test_express_operator_code_cc`、`test_cc_guide_documents`、`test_cc_guide_run_ui` 全部通过。
- 生产镜像里单跑：`pearnly_erp_portal.integrations.test_line_intake`、`express.test_operator_intake`、`express.test_book_match` 共 258 条通过；`test_cowork_line_ask` 20 条、`test_cowork_line_intake` 73 条通过。
- 前端 `tsc --noEmit` 通过。
- 共用件影响清单（`check-impact.py`）：`write-precheck` 与 `line-receipt` 等件的入口见清单；`line-receipt` 已补登两个调用方（ERP、Cowork 出卡前提问）。

## 真机（交窗口 5 拼车：三星 + testerp / testcowork + 测试机1 C 盘账套）

1. `erp.line.postback.precheck`
   - 关掉能写的 CC，发一张有新物料的票 → 出卡前先来一句「电脑离线」（或「没有能写此账套的电脑」），卡上仍有「บันทึก」。
   - 开着 CC、主档首次在读时发 `v4-abb-1` → 先说「对方 · 单号 / 正在读取 Express 账套」；读完补出「抵不抵」等题，答完再出卡。这一格同时复测 E11-B。
2. `erp.line.postback.erp_save`：CC 关着时点保存 → 三个点很快结束，回「กำลังบันทึก · 原因」；开机约 1 分钟后点【查看结果】→ 显示成功和 Express 单号。
3. `erp.line.postback.erp_item`：有新物料的票，物料 / 仓库题照旧问完（`line_items.refresh` 改了等待码，问法不变）。
4. `erp.line.postback.erp_cancel`：被闸门顺带命中，照原清单过一遍。
5. `cowork.line.postback.precheck`
   - 科目表首次在读时发一张票 → 先说「正在读取科目表」那句，读完补问再出卡。
   - 电脑离线时 → 直接出卡，保存回原因，网页待处理显示那句。
6. CC 桌面版一格：电脑离线时，复核卡只列原因、不转圈；ERP 网页「待处理」里出现这张离线单。

## 真机记录

第二轮（12-04，窗口5 接手 2，被测 8c63bf237，ERP 车 7251415bf / Cowork 车 50497fe2b，CC 01:48 停）：
- 1a、2、5b 通过（下面两行）。
- 6 不通过：网页 /assistant 采购复核卡写入后只转圈显示「录入中」，不说电脑离线（服务端已是 cc_desktop_offline）。已修（本节之后的提交）：ERP 的 CC 推送结论在排队中、要人处理时带原因句并标 `person`；复核卡结果行显示原因、不转圈，页面不为它重取；Cowork 结果行同样处理。第三轮复测通过（见下）。
- 1b、5a 没测到：没有从没读过主档的账套，有单测覆盖。

真机记录 | erp.line.intake.submit | 2026-12-04 | 8c63bf237 | 三星 ERP-TEST + 测试机1（CC 停 4–6 分钟） | 通过 | 拼车 7251415bf；电脑离线时出卡前先回「电脑离线」；保存后 8 秒内回「录入中 / 电脑离线」+查看结果；列表悬停同一句；开机后 written
真机记录 | cowork.line.postback.precheck | 2026-12-04 | 8c63bf237 | 三星 Cowork-test + 测试机1（CC 停 8 分钟） | 通过 | 拼车 50497fe2b；电脑离线时保存当场回「录入中 / 电脑离线」+查看结果，开机后 push success
真机记录 | erp.line.postback.precheck | 2026-12-04 | 8c63bf237 | 三星 ERP-TEST + 测试机1（CC 停 4–6 分钟） | 通过 | 拼车 7251415bf；接 Express 的测试公司、能写的电脑都关着时发票 → 出卡前先回「电脑离线」，卡上仍有「บันทึก」
真机记录 | erp.line.postback.erp_save | 2026-12-04 | 8c63bf237 | 三星 ERP-TEST + 测试机1 | 通过 | 拼车 7251415bf；电脑关着时点「บันทึก」→ 8 秒内回「กำลังบันทึก / 电脑离线」+【ดูผลลัพธ์】（不再等约 50 秒）；PUR 排队中、原因 cc_desktop_offline；开机后 written
真机记录 | erp.line.postback.erp_item | 2026-12-04 | 0563798c1 | 三星 ERP-TEST | 通过 | 第一轮（ERP 车 9b83dac55）：有新物料的票，物料 / 仓库题照常问完（本分支之后没改物料提问）

第三轮（12-04，窗口5 接手 3，被测 ac55a6925，本分支单独挂 testerp；测试机1 CC 1.12.27 D 测试包，三星 LINE ERP-TEST，中文）：
真机记录 | cc.assistant | 2026-12-04 | ac55a6925 | testerp 网页 /assistant（带本地前端构建）+ 测试机1 CC 10:09:51 停 | 通过 | 复核卡电脑离线：Pearnly / 69EXP\TEST 采购，交 W4OFF-1204-01，两道物料题选新建，复核卡点写入（离线 4 分多钟）→ 卡变成「W4OFF-1204-01 · 电脑离线 · 录入中」，没有转圈；刷新页面后不变；10:14:59 重启 CC 后写入正常
真机记录 | erp.line.postback.erp_cancel | 2026-12-04 | ac55a6925 | 三星 LINE ERP-TEST | 通过 | 采购录入 → 上传识别 → Pearnly → 按票面识别 → 已付款 · 现金 → W4CAN-1204-01 → 全部只记账 → 出卡 → 点取消回「已取消」→ 再点保存仍只回「已取消」；服务端没有 W4CAN 的 Purchase Document
