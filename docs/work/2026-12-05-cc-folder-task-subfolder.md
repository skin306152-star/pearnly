# CC 引导卡新建定时任务能选子文件夹（12-05 真机拼车第 9 任）

- 分支：`pearnly/cc-folder-task-subfolder`，基线 origin/main `e010a378c`；工作树 `.claude/worktrees/folder-sub`。只在本分支提交，未推送、未合并。
- 现象（12-05 真机，testcowork CC）：引导卡新建「งานตามกำหนดเวลา」，选完 Express 位置的根目录后不出文件夹题，卡上只有
  根目录 / 付款 / 税 / 部门 / 物料 / 时间六题，复核「โฟลเดอร์」=「(ตัวโฟลเดอร์หลัก)」。电脑报上来该根目录下 19 个子文件夹，原生 Desk 表单下拉能选（如 `_R9FT`）。

## 定因

文件夹一步声明为可不答（`"required": False`）且挂在根目录之后（`after: ["root"]`）。共用引擎 `pearnly_core.assistant.guide.steps.state`
只看「必答的步骤都有值」就判问完：根目录与运行时间等最后几道必答题在同一张卡上答完后，文件夹这时才「可以问」，但已没有必答题在等，
`run._settle` 直接进复核，文件夹一次都没出过，存成根目录本身。选项本身没错：引导的 `folder_options` 与原生表单 `intake-folders.js`
`paint_folders` 取的是同一份 `folder_intake.rules.options`（读者 → 根目录 → `folders`）。

用纯函数引擎模拟复现（新建、purchase:stock）：卡序 `action → task → book/remind → reader/target/run_day/title →
root/payment/vat/department/item/run_time → 问完`，与真机六题一致；修后多出一张 `folder` 卡再问完。

## 修法（只改 Cowork 产品函数与声明，不动共用引擎）

`apps/pearnly_cowork/pearnly_cowork/assistant/guided/folder_task.py`：

- 文件夹一步改为必答（去掉 `required: False`），同原生表单那个 `reqd: 1` 的下拉：选项第一项「根目录本身」（码 `.`，名用已有词条
  `cowork.folder.rootItself`），后面是该根目录下电脑报上来的各文件夹；仍来自同一个 `rules.options`（`_folders`），带搜索，
  在服务端按 `txt / start / page_length` 搜索分页（`_page`，与本引导其余选项同一写法；数据是电脑上报的有上限的一份，不是库表查询）。
- 码 `.`：任务服务 `contracts.folder` 拒收 `.`，不会与真实文件夹重名；存任务时换回空串（`_folder`），复核行显示「根目录本身」或所选文件夹。
- 推荐（`always` 步骤只作推荐，点了才算）：新建时根目录下没有文件夹才推荐「根目录本身」（同原生下拉只有一项时选上）；有文件夹不推荐；
  修改时根目录没换则推荐任务原来的文件夹（原来是根目录本身的推荐 `.`），换了根目录不推荐。
- 写进任务同一个字段：`save_folder_task` 入参 `folder`（CC 工具同一个函数，不另写）。

## 同类核对

- ERP：`pearnly_erp_portal` 的 `pearnly_guides`（hooks.py 13 份声明）里没有定时任务 / 文件夹录入引导；ERP 没有文件夹定时任务功能
  （`masters/cc_service.py`：ERP 没有文件夹、定时任务分区）。结论：ERP 无同类，不需改。
- 同一引擎行为波及的其它引导（只登记、本分支不改，交主会话定）：用纯函数引擎按声明粗扫「可不答、依赖的那一步在最后一张卡上才答完、
  因而从没出过卡就问完」的步骤（各分支只取 when 里出现的值，近似）：
  - Cowork / ERP 看板 `work` 的「修改」「清单」：已由 `work_guide.draft` 在什么都没填时退回 `rename` / `checked` 那一步兜住，不算漏问。
  - ERP `stock_card` 选「按仓库」时的 `warehouse_from / warehouse_to`、ERP `inventory` 选「按仓位」时的 `product`：可不答的筛选，
    这几步不会出卡（等于不筛）。是否要问按产品口径定，未核真机。
  - 根治办法是引擎层「可不答的步骤至少出一次卡」，属共用件改动（连带全部引导），不在本任务范围。

## 测试

`tests/test_cowork_folder_task_guide.py`（离线，真引擎）：
- 新增 `test_folder_is_asked_after_the_root_even_when_the_rest_is_answered`：照真机答法（根目录与运行时间同卡答完）不进复核、出文件夹题且必答；
  选项 =「根目录本身」+ 子文件夹，来自同一个 `rules.options`（核替身收到的连接 / 账套）；不在选项里的拒收；选子文件夹后复核行与存入字段都是它。
- 新增 `test_folder_search_pages_on_the_server`：搜索与分页在服务端。
- `test_folder_can_be_the_root_itself`（原「可不选」改为明选 `.`）：复核显示根目录本身、存空串。
- 新增 `test_a_root_without_folders_still_asks_and_suggests_the_root_itself`：根目录下没有文件夹仍出题，只推荐「根目录本身」，不当答案。
- MR.ERP 一例补答文件夹。旧代码上跑新测试 6 条失败（复现），新代码 17 条全过。

检查：`check-architecture` PASS（0 violations）；`check-copy --report` 无新增 / 改动文案；`check-product-map` 没有改到地图里的入口；
`check-impact` 没有改到登记的共用件或其入口；`flows/coverage` 通过；`check-cc-guides` 33 份声明 ok；`check-unbounded-queries` 通过（未超基线）；
`check-loop-queries` 883 处（基线 930）。另跑 `test_cc_coverage`、`test_cc_guide_steps`、`test_cc_guide_run`、`test_cc_guide_registry`、
`test_cowork_folder_tasks_mrerp`、`test_cowork_assistant_tools` 均 OK。Frappe 单测未跑（改动不涉及 DocType / 库）。

## 文案报告

无新增、无改动；文件夹选项「根目录本身」用已有词条 `cowork.folder.rootItself`，题目用已有 `guide.step.folder_task.folder`。

## 影响入口

只有 CC 对话引导「定时任务」的新建 / 修改两条路（Cowork）；原生 Desk 定时任务页、CC 工具 `save_folder_task`、任务服务不变。

## 待真机格（未做）

testcowork 上的 CC（桌面版或网页），Express 位置的公司对话：
1. 菜单「定时任务」→ 新建 → 选电脑、去向、运行日、名称 → 选有子文件夹的根目录并答完同卡其余题 → 应出单独一张「文件夹」卡，
   第一项「(ตัวโฟลเดอร์หลัก)」，其后是子文件夹（如 `_R9FT`），可搜索；无推荐项。
2. 选 `_R9FT` → 复核「โฟลเดอร์」= `_R9FT` → 确定 → 原生 Desk 定时任务页打开该任务，文件夹下拉为「根目录\_R9FT」。
3. 选没有子文件夹的根目录：文件夹卡只有「根目录本身」一项并标推荐，点了才进复核，存为根目录本身。
4. 修改已有任务：文件夹卡推荐任务原来的文件夹；换根目录后不推荐。

## 已知未改

- 修改任务时原来的子文件夹电脑这会儿没报上来：原生下拉仍摆着原值，引导卡选项里没有（推荐值不在选项里，需另选）。main 上既有，未改。
- 合入前的 `code-review`（medium）未跑；本分支未推送、未合入。
