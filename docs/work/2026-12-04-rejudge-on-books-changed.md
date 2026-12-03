# 账套名单一变，停在「没有账套」的单当场重判（窗口 11，12-04）

- 来源：主会话 12-04 派的定因。testerp CC「要处理」里 PE2569-000036–039、SI2569-000021–024 原因写「2026-12-05 不在已连接账套的期间内：
  9.… TEST2 2026-01-01–2027-12-31、9.… 2026-01-01–2027-12-31」，日期明明在期间内。主会话定：做「名单变化时当场重判」，文案那句不改。
  基线 origin/main 3597a63d2。

## 定因（testerp 只读，12-04 02:0x，web 容器里只 SELECT；占用表已登记开始 / 结束）

- 9 张单都停在 held / `express.account_set_missing`，单上没记对话账套（`ledger_book` / `ledger_book_from` 空）：不是 12-02 单上记账套兜底那条路。
- 单是 12-03 22:46–22:55 准备的；这家公司（税号 1234567890123 / 00000）的两本账套 23:52:37 才进 `Pearnly CC Book`（电脑那时重报名单）。
  准备那一刻一本已连接的账套都没有，判「没有账套」是对的。
- 此刻按日期挑（`target.pick`）：12-05 落在本年段，挑得出两本、已选过的 be4d…，无原因。日期是 ISO 按日比，没有时区 / 佛历 / 年度边界问题。
- 「没有账套」本是每分钟巡检自己会重判的原因（`contracts.POLL_REASONS`），但 testerp 测试栈 `pause_scheduler` 开着，巡检不跑，单一直停着；
  待处理那句（`pending._no_book_label` → `target.no_book_text`）按此刻的名单列期间，于是读起来自相矛盾。生产上调度在跑，账套报上来后 1 分钟内会好，
  这 1 分钟里 CC / 网页 / LINE 待处理同样会出现这句。

## 改

- `express/push.py`：每分钟那一轮逐张再看的那段抽成 `_retry(doctype, filters, hands_on)`（行为不变）；新加 `rejudge_no_book()`：只取停在
  「没有账套」的单，同一段逐张再准备（交给代录的不动、MR.ERP 的不看、每类最多 `POLL_MAX` 张、一张撞等锁 / 冲突只回滚这一张）。
- `express/companies.announce`（名单有变化的钩子 `books_changed` 排的那件后台任务）：原有的事（重算要人勾的公司、推事件、排同步）提交之后，调
  `push.rejudge_no_book()`。
- Cowork 没有同类等待：账套在上传前选定，缺账套是停下要人选（`card_save`「Choose the year and account set first」），不自己重试，也没接名单变化钩子；不改。
- 文案不改（主会话定第 2 项不做）。

## 验证

- `tests/test_erp_express_direct.py`：名单变化重判只推「没有账套」的单、要人选的不碰、交给代录的不碰、一张撞等锁不连累别的。
- `tests/test_erp_cc_companies.py`：announce 每次都调重判。
- 真机交窗口 5 接手 2：testerp 这 9 张，让测试机 CC 重新报一次账套名单（重启 CC / 改一次位置勾选）→ 9 张自动写进测试账套（只写测试账套），
  CC 待处理里消失。
