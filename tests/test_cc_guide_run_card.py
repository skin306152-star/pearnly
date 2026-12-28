"""按表单的引导卡接进对话页（引导式 P0 接线）：菜单上按表单的业务开一次引导运行，对话里按运行画卡。

断言的是应有状态（源码与纯逻辑）：
- 菜单：服务端 ``forms`` 里的业务且已有会话 → ``startGuide``（不走第 1 期的「选业务 + CC 说一句」）；其余照第 1 期；
- 对话末尾：事件里的与本页刚开的运行合在一起，同一次取版本大的，按开始先后排；
- 卡：按服务端的 ``view`` 画——问的时候只交点选 / 填的值（金额行按 ``rowsToSend``），复核里「写入」用已上线的词、确定带版本，
  结果一行；值不经页面拼接；标准组件（Button、RadioGroup、Input、Item、guide-inputs）。

    python3 tests/test_cc_guide_run_card.py
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend/assistant/src"


def read(rel):
    return (SRC / rel).read_text(encoding="utf-8")


class GuideRunCardTests(unittest.TestCase):
    def test_the_menu_opens_a_form_guide_only_for_form_businesses_in_a_conversation(self):
        thread = read("components/assistant-ui/thread.tsx")
        body = thread[thread.index("function pickBusiness"):]
        body = body[:body.index("\n}\n")]
        self.assertIn("if (!forms.includes(business)) {\n    chooseBusiness(sessionId, business);", body)
        # 新建页（还没有会话）点按表单的业务：先建会话（同发第一句，带下巴选的公司 / 月份 / 账套），再开引导（实验栈 11-17：以前只记业务、卡不出）
        self.assertIn("const id = sessionId ?? (await ensureSessionOf(item, getSessionController)", body)
        self.assertIn("startGuide(id, business)", body)
        self.assertIn("noteStartedRun(id", body)
        self.assertIn("pickBusiness(sessionId, business, offered?.forms ?? [], aui.threadListItem())", thread)
        # 点菜单开的卡也是对话内容：不出欢迎语；卡还开着时菜单不出（不再开第二张）；卡取到的新一版跟进本页记的状态
        self.assertIn("const isEmpty = useAuiState(isNewChatView) && !pending && !guides && !prompted;", thread)
        self.assertIn('export const OPEN_RUN: ReadonlySet<string> = new Set(["asking", "reviewing"]);', read("lib/guide-run.ts"))
        self.assertIn("OPEN_RUN.has(run.status)", thread)
        self.assertIn("noteRunView(sessionId, view)", read("components/tool-uis/guide-run-card.tsx"))
        self.assertIn('forms: out?.forms ?? []', read("lib/business.ts"))

    def test_the_conversation_draws_each_run_once_with_the_newest_version_open_ones_last(self):
        thread = read("components/assistant-ui/thread.tsx")
        # 12-19：这段对话的引导卡挪到共用的 lib/guide-runs.ts（尾框与旧代录开始卡同一个判法）
        runs = read("lib/guide-runs.ts")
        body = runs[runs.index("export function useGuideRunList(): GuideRun[]"):]
        body = body[:body.index("\n}\n")]
        self.assertIn("if (!was || was.version <= run.version) byRun.set(run.run, { ...run, actedAt });", body)
        # 12-03：开着的排最后（要人操作的卡在最下面），已结束的按用户最后一次动它的时刻，没有回落开始时刻
        self.assertIn("open(a) - open(b) || at(a) - at(b) || ms(a.startedAt) - ms(b.startedAt)", body)
        self.assertIn("const at = (run: GuideRun) => ms(run.actedAt || run.startedAt);", body)
        self.assertIn("<BusinessPrompt />\n            <GuideRuns />", thread)
        # 12-17：排在最后的那一次结果整张显示，之前的结果收成一行（可展开看每张单）
        self.assertIn("<GuideRunCard key={run.run} run={run} sessionId={snapshot.sessionId} latest={run.run === last} />", thread)
        self.assertIn('const last = before ? "" : runs[runs.length - 1]?.run ?? "";', thread)
        review = read("components/tool-uis/guide-review.tsx")
        self.assertIn('<CardLine slot="cc-guide-run" phase="answered" attrs={runAttrs(view)} title={title} answer={resultSummary(result)}', review)
        reducer = read("lib/managed-agents/reducer.ts")
        self.assertIn('case "pearnly.guide": {', reducer)
        self.assertIn("if (was && was.version >= event.version) return state;", reducer)
        # 开始先后按服务端给的建起来时刻（不随每一步变）；旧事件没有才回落到第一次收到的那条（11-26 待处理 → 销售引导顺序颠倒）
        self.assertIn("startedAt: event.started_at || was?.startedAt || event.processed_at", reducer)
        self.assertIn("started_at?: string;", read("lib/managed-agents/events.ts"))
        # 用户最后一次动它的时刻（12-03）：事件带、卡片取到的新一版也带（本页记的跟上），旧事件没有就留着先前的
        self.assertIn("acted_at?: string;", read("lib/managed-agents/events.ts"))
        self.assertIn("actedAt: event.acted_at || was?.actedAt", reducer)
        self.assertIn("actedAt: view.acted_at || r.actedAt", read("lib/business.ts"))

    def test_the_card_sends_only_chosen_values_and_confirms_with_the_shown_version(self):
        card = read("components/tool-uis/guide-run-card.tsx")
        lib = read("lib/guide-run.ts")
        # 金额行按 rowsToSend 交（lib/guide-run.ts 的 toSend，A2 线 11-16 把一题的值的规则收进纯函数）
        self.assertIn('if (question.input === "amounts" || question.input === "split") return rowsToSend((value ?? []) as AmountRow[]);', lib)  # 没填过的分摊交空（应分 0 时）
        self.assertIn("answerGuide(now.run, given, now.version, view.ledger)", card)  # 发的那一刻卡上的版本（lib/guide-act.ts，12-04）
        self.assertIn("confirmGuide(now.run, now.version, seen === undefined ? undefined : docSeen(now) ?? seen)", read("components/tool-uis/guide-review.tsx"))  # 单据复核另带复核指纹（documents 源）
        review = read("components/tool-uis/guide-review.tsx")
        self.assertIn('label: label ?? (allow ? t("allow") : t("recordNow"))', review)  # 复核卡沿用已上线的词
        # 没有复核的表单答完了（11-23）：出确定卡，同一组按钮交 guide_confirm，不写账的叫「确定」
        self.assertIn('buttons={decideButtons(props, card.ready, undefined, t("confirm"))}', review)
        self.assertIn('if (!documents && view.status === "asking" && view.card?.ready && !view.card.questions.length) '
                      'return <GuideReady {...props} />;', card)
        for kit in ('from "@/components/ui/button"', 'from "@/components/ui/questionnaire"', 'from "./guide-inputs"'):
            self.assertIn(kit, card)
        self.assertNotIn("<button", card)  # 不手写通用控件

    def test_the_page_calls_go_to_the_guide_endpoints(self):
        lib = read("lib/guide-run.ts")
        for name in ("guide_start", "guide_view", "guide_answer", "guide_confirm", "guide_cancel", "guide_search"):
            self.assertIn(f'"{name}"', lib)
        api = (ROOT / "apps/pearnly_core/pearnly_core/assistant/api.py").read_text(encoding="utf-8")
        for name in ("guide_start", "guide_answer", "guide_confirm", "guide_cancel"):
            self.assertIn(f'@frappe.whitelist(methods=["POST"])\ndef {name}(', api)
        self.assertIn('"labels": labels, "icons": {guide["id"]: guide["icon"] for guide in declared}', api)
        for name in ("guide_view", "guide_search"):
            self.assertIn(f'@frappe.whitelist(methods=["GET"])\ndef {name}(', api)
        # 12-05：开单据引导可带已有单据（对话末尾框里停在未选账套的单），同待处理引导交单从判定卡接着走；本人能写由 check_handed 核
        start = api.split("def guide_start(", 1)[1].split("\n@frappe.whitelist", 1)[0]
        self.assertIn("docs = documents.handed_ids(doc_ids)", start)
        self.assertIn("run.start(str(session_id or \"\"), str(business or \"\"), doc_ids=docs, at=documents.ASKING)", start)


    def test_only_the_cards_reject_marks_tickets_and_the_ended_card_offers_withdraw(self):
        # 12-03 主会话：复核卡上点「拒绝」= 这几张这次不入账；业务胶囊上取消选择业务不算；结束的卡上「已拒绝 N」带「撤回」
        lib = read("lib/guide-run.ts")
        self.assertIn('post<GuideView>("guide_cancel", { run_name: run, ...(reject ? { reject: 1 } : {}) })', lib)
        self.assertIn('post<GuideView>("guide_restore", { run_name: run, version })', lib)
        self.assertIn("cancelGuide(now.run, true)", read("components/tool-uis/guide-review.tsx"))
        self.assertIn("cancelGuide(open.run)", read("components/assistant-ui/thread.tsx"))
        card = read("components/tool-uis/guide-run-card.tsx")
        self.assertIn("act((now) => restoreGuide(now.run, now.version))", card)
        self.assertIn("guide.rejected(held.length)", card)
        api = (ROOT / "apps/pearnly_core/pearnly_core/assistant/api.py").read_text(encoding="utf-8")
        self.assertIn('@frappe.whitelist(methods=["POST"])\ndef guide_restore(run_name, version):', api)


    def test_a_message_whose_files_went_to_a_guide_card_shows_no_reply_coming(self):
        # 12-04 B2：输入框交票进了引导卡，服务端不交给模型、回 handed_to_guide；页面收起乐观的「在回复」（没有模型的一轮），
        # 用户气泡由服务端推来的同形 user.message（local- 编号）接替
        api = read("lib/managed-agents/api.ts")
        self.assertIn('return (await post<SendReply>("send", { session_id: id, text })) ?? null;', api)
        controller = read("lib/managed-agents/session-controller.ts")
        self.assertIn("if (reply?.handed_to_guide) this.mergeProjection({ ...this.state, isRunning: false });", controller)
        events = read("lib/managed-agents/events.ts")
        self.assertIn('id.startsWith("local-")', events)


class PageEndpointTests(unittest.TestCase):
    """页面（A2 的 lib/guide-run.ts）调的每个引导接口在服务端都有，方法对、参数名对、交给引擎同名的函数（约定见共享笔记
    「引导卡页面接口-约定-11-19.md」）：改一步 guide_reopen、就地改一格 guide_edit、结果里的追问 guide_follow、确定带复核指纹 seen。"""

    API = (ROOT / "apps/pearnly_core/pearnly_core/assistant/api.py").read_text(encoding="utf-8")

    def body(self, name):
        start = self.API.index(f"\ndef {name}(")
        end = self.API.find("\n@frappe.whitelist", start)
        return self.API[start:end if end > 0 else None]

    def test_the_card_says_how_many_documents_come_on_the_next_card(self):
        # 12-22 H1：一张卡办 200 张，其余接着开；题卡（没有别的事实行也要出卡头）、复核卡同一处显示「还有 N 张」
        self.assertIn('data-slot="cc-guide-later"', read("components/tool-uis/guide-operator.tsx"))
        self.assertIn("!facts.length && !view.later) return null", read("components/tool-uis/guide-operator.tsx"))
        self.assertIn("!!view.card?.facts || !!view.later", read("components/tool-uis/guide-run-card.tsx"))

    def test_card_gets_commit_what_their_option_reads_wrote(self):
        """11-30 train-1130 副本：取卡的 GET 里题目选项请电脑读一次、把读好的落库并取走请求行（收款未收发票），Frappe 的 GET
        结束时默认整笔回滚——页面拿到新数据、库里回滚，请求行一直「读好了」，带 wait 的卡片重取不停（转圈 60 秒）。取卡、搜索选项
        这几个 GET 成功时照 POST 提交（`frappe.local.flags.commit`，`frappe.app.sync_database` 认它）；写仍只收 POST。"""
        for name in ("guide_card", "guide_view", "guide_search"):
            body = self.body(name)
            self.assertIn("    _keep_reads()\n", body, name)
        helper = self.body("_keep_reads")
        self.assertIn("frappe.local.flags.commit = True", helper)
        import types

        fake = types.SimpleNamespace(local=types.SimpleNamespace(flags=types.SimpleNamespace(commit=False)))
        namespace = {"frappe": fake}
        exec(compile(helper, "api.py", "exec"), namespace)
        namespace["_keep_reads"]()
        self.assertTrue(fake.local.flags.commit)

    def test_the_search_of_a_card_in_a_conversation_runs_in_that_conversation(self):
        """D-201 第二轮独立审查：工具卡的搜索原来不带对话，列的是票上原来那本的主档，选了会按另一本记。"""
        import contextlib
        import types
        from unittest import mock

        seen = []

        @contextlib.contextmanager
        def within(session):
            seen.append(("in", session))
            yield
            seen.append(("out", session))

        package = types.SimpleNamespace(guided=types.SimpleNamespace(within=within))
        precheck = types.SimpleNamespace(api=types.SimpleNamespace(search=lambda *args: seen.append(args) or {"options": []}))
        body = self.body("card_search")
        namespace = {"sessions": types.SimpleNamespace(owned=lambda session, allow_archived=False: types.SimpleNamespace(session_id=session))}
        exec(compile(body[body.index("def card_search"):], "api.py", "exec"), namespace)
        with mock.patch.dict(sys.modules, {"pearnly_core": types.ModuleType("pearnly_core"), "pearnly_core.assistant": package, "pearnly_core.write_precheck": precheck}):
            namespace["card_search"]("sesn_1", "CO1", "h1", "accounts", "x", 20, 5)
        self.assertEqual(seen, [("in", "sesn_1"), ("CO1", "h1", "accounts", "x", 20, 5), ("out", "sesn_1")])

    def test_every_page_call_has_its_endpoint(self):
        for name, method, args, call in (
                ("guide_reopen", "POST", "(run_name, step, version)", "run.reopen("),
                ("guide_edit", "POST", "(run_name, doc_id, field, value=\"\", version=0)", "run.edit("),
                ("guide_follow", "POST", "(run_name, answers, version=None)", "run.follow("),
                ("guide_confirm", "POST", "(run_name, version, seen=None)", "run.confirm("),
                # 车 2（12-18）：直写写入后要选回原卡、题卡上点了源题按暂答取此刻的卡（只读）
                ("guide_reask", "POST", "(run_name, version)", "run.reask("),
                ("guide_peek", "POST", "(run_name, answers, version=0)", "run.peek(")):
            self.assertIn(f'@frappe.whitelist(methods=["{method}"])\ndef {name}{args}:', self.API, name)
            self.assertIn(call, self.body(name), name)

    def test_a_result_that_needs_a_choice_brings_the_card_back_once_per_version(self):
        # 车 2（12-18）：直写确定后结果里有要选的（reask）：页面随即请服务端转回出题，同一版只请一次
        card = read("components/tool-uis/guide-run-card.tsx")
        self.assertIn("act((now) => reaskGuide(now.run, now.version), { quiet: true })", card)
        self.assertIn('view.status !== "done" || !isDocResult(view.result) || !view.result.reask', card)
        self.assertIn("if (reasked.current === key) return;", card)
        self.assertIn('reask: (run, version) => post<GuideView>("guide_reask", { run_name: run, version })', read("lib/guide-run.ts"))

    def test_a_result_with_rows_not_entered_rereads_when_the_conversation_moves_on(self):
        # 12-18 真机：代录点「继续」写成 RR…，结果卡仍是「失败」（结论定了就不再取）：对话来了新消息就重取一次，只认最新结果
        card = read("components/tool-uis/guide-run-card.tsx")
        # 12-23 真机仍出：收尾那句换掉旧的、并在同一条消息里，条数不变——代录单据步骤的状态一变也算（行为见 test_cc_operator_docs）
        self.assertIn("key: `${messages.length}\\n${operatorDocsKey(messages, progress)}`", card)
        self.assertIn('if (view.result.rows.some((row) => row.status !== "entered")) load();', card)

    def test_follow_takes_the_answers_as_json_and_confirm_hands_seen_on(self):
        self.assertIn("json.loads(answers) if isinstance(answers, str) else answers", self.body("guide_follow"))
        self.assertIn('None if seen in (None, "") else str(seen)', self.body("guide_confirm"))


if __name__ == "__main__":
    unittest.main()
