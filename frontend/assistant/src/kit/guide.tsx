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
const PARTY_TEXT: Record<string, { title: string; old: string }> = {
  zh: { title: "客户编号", old: "记住的" }, th: { title: "รหัสลูกค้า", old: "ที่จำไว้" },
  en: { title: "Customer Code", old: "Remembered" }, ja: { title: "顧客コード", old: "記憶済み" },
};
const PARTY_OPTIONS = [{ code: "X-001", label: "X-001 · Customer X (สาขา-Branch A)" }, { code: "X-002", label: "X-002 · Customer X (สาขา-Branch B)" },
  { code: "X-003", label: "X-003 · Customer X (สาขา-Branch C)" }];
const partySample = (lang: string): GuideCardData => {
  const text = PARTY_TEXT[lang] ?? PARTY_TEXT.zh;
  return {
    questions: [
      { key: "party-ref", kind: "party", tier: "how", title: text.title, title_params: { label: "Customer X (สำนักงานใหญ่) · 0017", count: 18 }, count: 18,
        preselected: "", options: PARTY_OPTIONS },
      { key: "party-doc", kind: "party", tier: "how", title: text.title, title_params: { label: "IV69/00815", count: 1 }, count: 1,
        preselected: "", options: PARTY_OPTIONS },
    ],
    decided: [{ key: "party-bt", kind: "party", title: text.title, value: "X-003", value_label: "X-003 · Customer X (สาขา-Branch C)",
      source_label: text.old, options: PARTY_OPTIONS }],
  };
};

export function GuidePreview({ decidedOpen, last, sample }: { decidedOpen: boolean; last?: boolean; sample?: string }) {
  const card = sample === "party" ? partySample(new URLSearchParams(location.search).get("lang") ?? "zh") : SAMPLE;
  return (
    <main className="mx-auto flex max-w-(--cc-dialog-w-lg) flex-col gap-(--cc-space-16) p-(--cc-space-16)">
      <GuideCardBody card={card} phase="ask" onSubmit={() => {}} decidedOpen={decidedOpen} startAt={last ? card.questions.length - 1 : 0} />
    </main>
  );
}
