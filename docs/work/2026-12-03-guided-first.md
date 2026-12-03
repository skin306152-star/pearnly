# 3c 引导式为主（12-03）

- 评估（已审定）：共享笔记 `引导式为主三条-评估.md`（含 14.1–14.3）；#2 根因：共享笔记 `#2-无公司对话误扣费-根因.md`。
- 「票去向用本对话账套」已在 A+B（`pearnly/cc-guided-step-order`）修，本任务不重复。
- 主会话 12-03 定：第一批（下表）先单独合，主体（输入框交票一律进引导卡、没点业务按票面改投）随后。

## 第一批 `pearnly/guided-first-batch1`（基于 A+B 8874c5221，A+B 合入后变基到 main）

| # | 内容 | 位置 |
| --- | --- | --- |
| 14.1① | 对话没有公司时引导卡交文件一律拒收（码 `company_needed`，卡上交文件那一题先显示「未选公司」），不交识别、不扣费；打字路径回模型 `company_needed`；ERP 对话收单 `receive_chat` 不再按站点当前公司兜底 | `guide/documents.py`、`guide/run.py`、`guide/composer.py`、ERP `integrations/intake.py` |
| 14.1② | 识别行失败带原因句（共用原因表），不再只有「失败」；ERP 识别不成时带收单记录上的那句（如「该文件不是采购或销售单据」，窗口 5 拼车空白页 PDF 撞到原因码翻不出字） | `guide/documents.py` `_with_reason`、ERP `express/operator.py` `uploads`、`express/guide_documents.py` |
| 14.1③ | 新对话选的公司存本标签页（sessionStorage），从单据页返回整页重载后恢复 | 前端 `lib/managed-agents/projects.ts` |
| 14.2 | 大列表题（服务端搜索的物料、科目）把推荐项放进选项排第一、标推荐（同 LINE 出题；引导卡不默认勾选，要用户点——12-03 测试机实测付款题同样） | `guide/documents.py` `_show_recommended` |
| 14.3 | Cowork 复核卡方向与列表 / 写账同一判据（`tools.judged_direction`），判不出按本次业务；销售票「对方」= 买方，改格写回买方；税号一批内缓存 | Cowork `assistant/guide_documents.py` |

新增文案（官方简短，四语）：`guide.refused.company_needed`「未选公司」；ERP「请先选择公司」（`Choose a company first`）。

### 第一批没做

- 卡上直接出公司选择题（14.1① 后半）：要产品给公司列表与搜索、页面开「挂公司」口子（现在只给 CC 工具），放主体之后再定。现在：卡上显示「未选公司」并拒收；打字路径模型按已有说明问公司并挂对话；前端已保住公司，这种对话应很少出现。

## 主体 `pearnly/guided-first`（在第一批之上）

- 代录对话输入框交票同样进引导卡；发出时已交引导的那几份只记交出、不另排识别。
- 没点业务直接交票：先开采购卡、交识别不定方向；识别完页面见到 `reroute` 自动 POST `guide_reroute`，全是销售 → 原卡改销售，混批 → 采购留原卡、销售在原卡确定 / 取消后接着开；有卡在办回 busy、不作废。
- 读不出方向在卡上问（主会话 12-03 定）：判不出方向的票留在开着的那张卡；Cowork 写账判定对判不出方向的票本来就在卡上出「进项 / 费用 / 销项」一题（`precheck_source` DIRECTION），ERP 收单总有方向（先按采购读、卖方是本公司改读销售），不另写代码。
- 模型说明：没点业务时告诉模型「卡片按票面分采购 / 销售，不问业务、不自己识别」（`contracts.GUIDE_ROUTED_FILES_NOTE`）。

## 检查与实测

### 第一批（c0f79c3af，本地，未推）

- `gate.sh`：303 项全过（12-03 16:0x 复跑）。
- `cand-local.sh offline`（镜像 frappe@sha256:eeaa9170…，同 A+B）：118 组，LANE EXIT 0。
- `check-copy`：本批新增 2 条（`guide.refused.company_needed`「未选公司」、ERP「请先选择公司」），改动 0、拦截 0；另 5 条是 A+B 的原因词条。
- code-review medium：4 条。修 1（挂上公司后取卡仍显示「未选公司」→ 取卡按对话此刻的上下文补，只在回包里补）；1 条核实不改（担心搜索题推荐项被默认勾上；测试机实测引导卡只标推荐、不勾选）；2 条小项留着（恢复的草稿公司不分用户，同一标签页换账号时带旧公司；`direction_of` 单张调用时各建一次税号缓存）。
- 真机：未做，等 A+B 合入、主会话排测试机后按影响清单补（无公司对话交票不识别、识别失败行原因句、LINE 内置浏览器从单据页返回保住公司、大列表题推荐项、Cowork 销售票复核卡对方）。

### 主体

（交付时补）
