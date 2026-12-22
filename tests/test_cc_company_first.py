"""CC 先选公司（用户 12-02 / 12-22 定，两产品、直写 / 代录、电脑 / 手机同一条）：没选公司时加票、说收款都先弹「选择公司」，选好接着走；
只有一家公司不弹、直接用；点「最近」这段对话不再弹；关掉 = 这一下不做。服务端：还没挂公司的对话只能挂一次。

页面由流程 `cc.company-first`、`cowork.cc.company-first` 断言；菜单规则在 test_cc_guide_registry / test_cc_guide_tool。

    python3 tests/test_cc_company_first.py
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from test_assistant_ui import ESBUILD, NODE, SOCKET_STUB, run_ts  # noqa: E402

SRC = ROOT / "frontend/assistant/src"


def read(path):
    return (SRC / path).read_text(encoding="utf-8")


class CompanyFirst(unittest.TestCase):
    @unittest.skipUnless(NODE and ESBUILD.is_file(), "要 node 与前端依赖（npm ci --prefix frontend/assistant）")
    def test_the_picker_opens_once_and_the_work_goes_on_with_the_chosen_company(self):
        run_ts(r"""
import "cc-test-setup";
import assert from "node:assert/strict";
import { companyDeclined, companyFirst, companyMissing, offerCompanyPicker, offerOnce } from "@/lib/company-first";
import { NO_FILING, resetProjects, useProjects } from "@/lib/managed-agents/projects";
import { useListMode } from "@/lib/managed-agents/list-mode";
const g = globalThis as any;
const shown: any[] = [];
offerCompanyPicker((chosen, closed, current) => shown.push({ chosen, closed, current }));
const start = (more: any = {}) => { resetProjects(); shown.length = 0; useProjects.setState({ loaded: true, kind: "company", period: true, ...more }); };
const later = () => new Promise((r) => setTimeout(r, 350));
const tick = () => new Promise((r) => setTimeout(r, 0));
(async () => {
  // 一批三份票只弹一次，选好三份都接着走；公司与这个月记进新对话
  start();
  assert.equal(companyMissing(null), true);
  const three = [1, 2, 3].map(() => companyFirst("t1", null));
  await tick();
  assert.equal(shown.length, 1);
  assert.equal(shown[0].current, "");                       // 有「最近」一行
  shown[0].chosen("CO-1", "ABC");
  assert.deepEqual(await Promise.all(three), [true, true, true]);
  assert.equal(useProjects.getState().draft.project, "CO-1");
  assert.match(useProjects.getState().draft.period, /^\d{4}-\d{2}$/);
  assert.equal(await companyFirst("t1", null), true);       // 选过了：不再弹
  assert.equal(shown.length, 1);
  // 关掉：这一份不加，同一下拖进来的后几份也不加、不再弹；过后再加再问
  start();
  const closed = companyFirst("t2", null); await tick(); shown[0].closed();
  assert.equal(await closed, false);
  assert.equal(await companyFirst("t2", null), false);
  assert.equal(shown.length, 1);
  await later();
  const again = companyFirst("t2", null); await tick(); assert.equal(shown.length, 2);
  // 点「最近」：照加，这段对话之后不再弹；明说要录单（打字说收款）时再问一次
  shown[1].chosen("", "");
  assert.equal(await again, true);
  assert.ok(companyDeclined("t2"));
  assert.equal(await companyFirst("t2", null), true);
  assert.equal(shown.length, 2);
  void companyFirst("t2", null, true); await tick();
  assert.equal(shown.length, 3);
  // 只有一家：不弹，直接用；代录模式里那家不能代录（MR.ERP、云端 Express）就照弹、且没有「最近」
  start({ only: { id: "CO-9", title: "Solo" } });
  assert.equal(await companyFirst("t3", null), true);
  assert.equal(useProjects.getState().draft.project, "CO-9");
  assert.equal(shown.length, 0);
  start({ only: { id: "CO-9", title: "Solo" }, onlyOperator: null });
  useListMode.setState({ mode: "operator" } as any);
  void companyFirst("t4", null); await tick();
  assert.deepEqual([shown.length, shown[0].current], [1, null]);
  // 直写有几家、能代录的只有一家：代录里不弹，直接用那一家（按筛过的名单算）
  start({ only: null, onlyOperator: { id: "CO-7", title: "Local" } });
  assert.equal(await companyFirst("t6", null), true);
  assert.equal(useProjects.getState().draft.project, "CO-7");
  assert.equal(shown.length, 0);
  useListMode.setState({ mode: "chat" } as any);
  // 已有对话：挂了公司的不问；没挂的问；列表里还没有这段的不问；没有公司分组的产品不问
  start({ filings: { s1: { project: "CO-1", period: "", scope: "" }, s2: NO_FILING } });
  assert.deepEqual([companyMissing("s1"), companyMissing("s2"), companyMissing("s3")], [false, true, false]);
  start({ kind: null });
  assert.equal(await companyFirst("t5", null), true);
  assert.equal(shown.length, 0);
  // 卡开出来只弹一次：卡重新挂上不再弹
  assert.deepEqual([offerOnce("r1"), offerOnce("r1"), offerOnce("r2")], [true, false, true]);
  g.done();
})().catch((e) => { console.error(e); process.exit(1); });
""", stubs={"socket.io-client": SOCKET_STUB})

    def test_every_way_in_goes_through_the_one_place(self):
        self.assertIn("() => companyFirst(threadNow.current, sessionNow.current)", read("lib/managed-agents/runtime-provider.tsx"))   # 加附件（选、拖、贴）
        adapter = read("lib/managed-agents/attachments.ts")
        self.assertLess(adapter.index("if (ready && !(await ready())) return;"), adapter.index("const upload = store(id, file"))         # 先选公司，后建会话、上传
        self.assertIn("if (unfiled && offerOnce(run.run)) void companyFirst(thread, sessionId, true)", read("components/tool-uis/guide-run-card.tsx"))                           # 打字说收款开出来的卡
        chin = read("components/assistant-ui/projects.tsx")
        self.assertIn("chooseCompany(remoteId, id, label)", chin)                                                                        # 老对话点「公司 ▾」
        self.assertIn('if (!only || draft.project || companyDeclined(threadId)) return;', chin)
        self.assertIn("useProjects((s) => (operator ? s.onlyOperator : s.only))", chin)
        self.assertNotIn("@/components", read("lib/company-first.ts"))


class FilingOnce(unittest.TestCase):
    def test_the_page_and_the_model_share_one_way_to_file_a_recent_conversation(self):
        source = (ROOT / "apps/pearnly_core/pearnly_core/assistant/sessions.py").read_text(encoding="utf-8")
        body = source[source.index("def _file_first("):source.index("\ndef archive(")]
        self.assertEqual(body.count('.get("project") or '), 3)   # 锁前锁后都核还没挂过（代录对话不行）
        self.assertIn('if locked.get("project") or locked.get("operator_task"):\n            return False', body)
        self.assertEqual(source.count("return _file_first("), 2)


if __name__ == "__main__":
    unittest.main()
