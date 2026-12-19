// 展示页：引导卡（tool-uis/guide-card.tsx）真组件预览，?page=guide&lang=zh[&decided=open]。卡的内容是示例（题目、选项、来源的字取服务端
// 共用术语表 guide.* 的中文原文，正式页面里由服务端按本轮语言出）；只在开发服务器 / CC_KIT=1 构建里，不进生产。
import { GuideCardBody, type GuideCardData } from "@/components/tool-uis/guide-card";

const SAMPLE: GuideCardData = {
  questions: [
    { key: "pay", kind: "payment", tier: "how", title: "付款方式", title_params: { label: "Flow Supplier Co., Ltd.", count: 5 }, count: 5,
      preselected: "credit",
      options: [{ code: "credit", label: "赊账", recommended: true, note: "按票种判断" }, { code: "cash", label: "现金", note: "记为现购 / 现销" }] },
    { key: "detail", kind: "detail", tier: "whether", title: "明细", title_params: { label: "INV-2026-0117", count: 1 }, count: 1,
      preselected: "", options: [{ code: "amount_only", label: "只记金额", note: "只记表头与分录，不入库" }, { code: "skip", label: "不入账" }] },
  ],
  decided: [
    { key: "loc", kind: "location", title: "仓位", value: "01", value_label: "01 主仓", source_label: "记住的",
      options: [{ code: "01", label: "01 主仓" }, { code: "02", label: "02 分仓" }] },
    { key: "acc", kind: "account", title: "科目", value: "5300", value_label: "5300 运费", source_label: "Express 历史" },
  ],
};

// 同税号多个客户档（12-14 评估示意）：题目用 Express 栏位名，按票面记号成组问一次，选项 = Express 里的「代码 · 名称」
const PARTY_TEXT: Record<string, { title: string }> = {
  zh: { title: "客户编号" }, th: { title: "รหัสลูกค้า" }, en: { title: "Customer Code" }, ja: { title: "顧客コード" },
};
const PARTY_OPTIONS = [{ code: "X-001", label: "X-001 · Customer X (สาขา-Branch A)" }, { code: "X-002", label: "X-002 · Customer X (สาขา-Branch B)" },
  { code: "X-003", label: "X-003 · Customer X (สาขา-Branch C)" }];
const partySample = (lang: string): GuideCardData => {
  const text = PARTY_TEXT[lang] ?? PARTY_TEXT.zh;
  // 12-14 用户新口径：同税号几个档每批必选、不记、不预选；按票面客户编号 / 分店原文分题，没读出来的另成一题
  return {
    questions: [
      { key: "party-ref", kind: "party", tier: "how", title: text.title, title_params: { label: "Customer X (สำนักงานใหญ่) · 0017", count: 18 }, count: 18,
        preselected: "", options: PARTY_OPTIONS },
      { key: "party-branch", kind: "party", tier: "how", title: text.title, title_params: { label: "Customer X (สำนักงานใหญ่) · สาขา-ซอยประชุม", count: 4 },
        count: 4, preselected: "", options: PARTY_OPTIONS },
      { key: "party-none", kind: "party", tier: "how", title: text.title, title_params: { label: "Customer X (สำนักงานใหญ่)", count: 3 }, count: 3,
        preselected: "", options: PARTY_OPTIONS },
    ],
    decided: [],
  };
};

// 提问重做（12-16）：题名「选择物料 / 选择客户」、题下那一行（对方 · 数量 × 单价 · 管多久）与原件、不预选、「新建」在已有档之后、没有「跳过」。
// 字是服务端 `question_context.detail` / `guide.documents._translate` 的中文输出（验收用例 69SINCER IV69/11-039、拉玛 9 同税号 4 档）
const ASK_REDO: GuideCardData = {
  questions: [
    { key: "item", kind: "item", tier: "how", title: "选择物料", title_params: { label: "IV69/11-039 · น้ำแข็งก้อน", count: 1 }, count: 1,
      preselected: "", detail: "Major Bowl Esplanade · 16 × 11.00 · 此客户", prompt: "账套里没有与票面品名对应的物料，请选择对应物料或新建。", original: { url: "#original", label: "原件" },
      options: [{ code: "น้ำแข็ง ก้อน", label: "004-น้ำแข็งก้อน" }, { code: "น้ำแข็งหลอดใหญ่", label: "น้ำแข็งหลอดใหญ่" }, { code: "__new__", label: "新建" }] },
    { key: "party", kind: "party", tier: "how", title: "选择客户", title_params: { label: "IV69/11-041 · มิสเตอร์ โดนัท พระราม 9", count: 1 }, count: 1,
      preselected: "", detail: "本次提交", prompt: "此税号在账套里有多个客户档案，请选择这张票对应的档案。", original: { url: "#original", label: "原件" },
      options: [{ code: "00780", label: "00780 · โดนัท01 · 00780" }, { code: "00781", label: "00781 · เซ็น002 · 00781" },
        { code: "ม009", label: "ม009 · มิสเตอร์ โดนัท พระราม 9 · 00009" }, { code: "เซ็น003", label: "เซ็น003 · เซ็น003 · 00782" },
        { code: "__new__", label: "新建" }] },
    // ERP 收单物料题，这家以前记成 P-9：只标「推荐」、不选中（用户 12-17「保留推荐但不预选」）
    { key: "erp-item", kind: "item", tier: "how", title: "选择物料", title_params: { label: "PI-2026-0042 · Paper A4", count: 1 }, count: 1,
      preselected: "", detail: "Flow Supplier Co., Ltd. · 10 × 125.00 · 此供应商", prompt: "ERP 里没有与票面品名对应的物料，请选择对应物料、新建或只记账。",
      options: [{ code: "P-9", label: "Paper A4 80g", hint: true }, { code: "__new__", label: "新建并入库" }, { code: "@record", label: "只记账" }] },
  ],
  decided: [],
};

// 长的固定列表（12-19 真机 NLTTEST：出库仓库题 100 多个仓位、没有搜索，滚到底点「提交」没反应）：一道题、120 个仓位
const LONG_LIST: GuideCardData = {
  questions: [
    { key: "loc", kind: "location", tier: "how", title: "仓库", title_params: { label: "NS-6912-1903", count: 1 }, count: 1, preselected: "",
      prompt: "此单有要出库的物料，请选择出库的仓库。",
      options: Array.from({ length: 120 }, (_v, i) => ({ code: `L${String(i + 1).padStart(3, "0")}`, label: `L${String(i + 1).padStart(3, "0")} 仓位 ${i + 1}` })) },
  ],
  decided: [],
};

export function GuidePreview({ decidedOpen, last, sample }: { decidedOpen: boolean; last?: boolean; sample?: string }) {
  const card = sample === "party" ? partySample(new URLSearchParams(location.search).get("lang") ?? "zh") : sample === "askredo" ? ASK_REDO : sample === "long" ? LONG_LIST : SAMPLE;
  return (
    <main className="mx-auto flex max-w-(--cc-dialog-w-lg) flex-col gap-(--cc-space-16) p-(--cc-space-16)">
      <GuideCardBody card={card} phase="ask" onSubmit={(answers: unknown) => { (window as unknown as { ccKitSubmits?: unknown[] }).ccKitSubmits = [...((window as unknown as { ccKitSubmits?: unknown[] }).ccKitSubmits ?? []), answers]; }} decidedOpen={decidedOpen} startAt={last ? card.questions.length - 1 : 0} />
    </main>
  );
}
