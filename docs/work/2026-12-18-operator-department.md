# 代录填部门格（2026-12-18）

部门按批预选（12-15，第一车已进主线）的代录入口当时没做（`2026-12-15-cowork-dept-preselect-评估.md` 第 288 行：实录没录成，配方留空位），
用户在 CC 卡上给代录选的部门被忽略。本批补上，随 CC 桌面版 1.12.28。原生实录：真机 A 12-18，共享笔记 `代录部门格实录-1218/`。

## 实录结论（70EXP\TEST，Express 1.0.1.94）

- RR、IV「新建」后光标直接停在表头第一格「แผนก」；HP / HS 表头顺序相同（配方 labels 第一项），**推断**相同，没单独走。
- 存在的部门码 + 回车：不弹框，走到单号格；选对方后部门不被改。不存在的码 + 回车：弹「ค้นหา」部门查找框（配方现成 picker 同类）。
- 留空 + 回车：允许，保存后为空。单据簿设了默认部门时新建即预填默认；清空 + 回车后保存为空，Express 不回填（RR0000054 三表空）。
- 读回：APTRN / ARTRN、ISVAT、STCRD 的 DEPCOD 与所填一致（RR0000053 = 01、IV0000054 = 02）。

## 做法

| 载荷 | 代录 | 直写（核对） |
|---|---|---|
| `depcod`（选了部门） | 全选后键入码（清掉预填），读回单头与明细 DEPCOD | 写这个码 |
| `depcod_none`（选了「不记部门」，载荷 24） | 全选 + Delete 清空，读回为空 | 写空 |
| 都没带（没选 / 账套无部门） | 不碰，Express 单据簿默认生效 | 本机配置默认部门 > 单据簿默认 |

- 配方 `express-1.0.1.94.json` 四种单 `header.values` 加 `"แผนก": "department"`（`recipe.VALUE_KEYS` 同步）。
- `draft.from_payload` 读 `depcod` / `depcod_none`；`engine.walk_header` 按上表填 / 清 / 不碰；`book.compare` 选了部门或「不记部门」时比单头与明细 DEPCOD。
- 泰文码：同其它格（`type` → 非 ASCII 走粘贴，`win32_desk.type_any`），实录的 SendKeys 打不出泰文不影响引擎。
- 码不在部门主档：查找框按「ยกเลิก」关、停下，新原因码 `department_missing`（服务端 `express_operator.contracts.REASONS`、CC 桌面版契约、
  `stop_exits`（问：重选这一批的部门）、`choice_points.REASON_ALIASES`、四语说法「Express 中没有此部门」同批登记）。

## 与直写的一处不一致（主会话 12-18 定：直写不再认本机默认部门）

原来「没选」时直写先取**本机配置的默认部门**（`worker._local_department(cfg.default_depcod)`），没有才取单据簿默认；代录只能是 Express 单据簿默认。
这个本机配置项是 1.1.77 搬仓前留下的，没有界面能设、服务端不收。改为直写只认载荷：没选 = 交给单据簿默认，与代录一致（`_local_department` 删掉，
配置字段留着不读）。**行为变化**：极少数手工改过本机配置的电脑，没选部门的单不再带那台电脑的默认部门。测试
`companion/tests/test_write_dispatch.py::test_a_local_default_department_is_not_used_when_the_batch_chose_none`。

## 测试

`companion/tests/test_operator_department.py`：选了部门（四种单，盖掉单据簿默认）、「不记部门」（四种单，清掉默认读回空）、没选（四种单，默认保留）、
泰文码（RR / IV）、码不在主档停下不选（RR / IV）、读回核对、载荷键 → 草稿。假 Express（`_fake_express.py`）按实录补了部门格：单据簿默认预填、
查找框、Delete 清空、三表写 DEPCOD。
