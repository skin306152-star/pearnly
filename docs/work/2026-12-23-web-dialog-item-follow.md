# 网页弹窗：选了物料，后面的题在同一个弹窗里接着出（W8）

用户 12-22 定：网页跟 CC 引导卡一样当场补题；LINE 一题一题问，并存不改。底：`c3fec29a5`（网页批二集成头）。

## 怎么做
- 共用排法 `pearnly_core/public/desk/choice-dialog.js` 的 `follow`：物料一选，就把弹窗里的物料暂答交服务端按写账规则再判一遍。新题用官方 `add_fields` 接在后面，不用再问的收起来，别的题上已填的不动。回来晚了的旧结果作废；取不到时弹窗不动，照旧存完再问。
- 点「保存」先等这一遍判完，题变了弹窗留着接着答。不点「保存」什么都不记。
- Cowork：`push.application.api.choices` 加 `picked`，把暂答当作这份账套记过的再判（`push.choices.assuming`，与 CC 引导卡 A2 那一笔是同一段）。
- ERP：`express.api.document_express`、`preflight` 加 `picked`，用写账前置判定现成的 `given` 收齐；`answer` 收到补出来的题时照同一份判定核对、一起记。
- 长选项：补出来的题照样带令牌；令牌过期重取时带着此刻的暂答，补出来的题也找得回。
- 仓库题多仓不预选、不推荐，单仓不问，口径不变。

## 同类核对
| 入口 | 结论 |
| --- | --- |
| Cowork 提交弹窗 | 本次：仓库题、科目题 |
| ERP 单据页弹窗、提交前弹窗 | 本次。ERP 单据每行已经定了走库存还是只记账、单上有仓，物料答案只会带出「新建」要定的存货科目组 |
| CC 引导卡（Cowork、ERP） | 已一致（A2） |
| LINE | 有意不同：一题一题问（用户 12-22） |

## 检查
- 单测：`tests/test-choice-dialog.cjs`、`tests/test-push-choice-suggest.cjs`、`tests/test_cowork_choices_picked.py`、`tests/test_erp_write_precheck.py`。
- 流程：新增 `cowork.intake.submit-item-follow`、`erp.express.item-follow`；受影响的 `cowork.intake.submit-expense-after-item`、`submit-account-after-items`、`submit-follow-up` 和两条弹窗搜索。
- 没测到：手机真机；没写真账套。
