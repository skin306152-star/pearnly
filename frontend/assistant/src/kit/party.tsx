// 展示页：同税号几个客户档时「客户编号」这道题在 CC 引导卡与代录开始前预选卡上的位置（12-14），真组件预览：
// ?page=party&card=guide|operator&state=one|mixed&lang=zh。数据是占位值（客户 X、编号 C-0017 …），只在开发服务器 / CC_KIT=1 构建里，不进生产。
// state=one：一批只有一种客户编号（一题管整批）；state=mixed：两种编号 + 没读出编号的（三题）。账套已定、排在最前；之后是存货、付款。
import { useMemo } from "react";

import { AskCard } from "@/components/tool-uis/ask-card";
import { type AskItem, itemQuestions } from "@/components/tool-uis/ask-shared";
import { GuideCardBody, type GuideCardData, type GuideQuestion } from "@/components/tool-uis/guide-card";

// 示例数据（不是产品文案：题目、选项的字在正式页面里由服务端按本轮语言出）
const TITLE: Record<string, { code: string; stock: string; pay: string; book: string; sheets: string }> = {
  zh: { code: "客户编号", stock: "存货对照", pay: "付款方式", book: "账套", sheets: "张" },
  th: { code: "รหัสลูกค้า", stock: "จับคู่สินค้า", pay: "วิธีชำระเงิน", book: "ชุดบัญชี", sheets: "ใบ" },
  en: { code: "Customer Code", stock: "Stock item", pay: "Payment", book: "Account set", sheets: "docs" },
  ja: { code: "顧客コード", stock: "在庫品目", pay: "支払方法", book: "帳簿セット", sheets: "枚" },
};
const OPTIONS = [
  { code: "C-0017", name: "Customer X (สาขา-Branch A)" },
  { code: "C-0023", name: "Customer X (สาขา-Branch B)" },
  { code: "C-0031", name: "Customer X (สาขา-Branch C)" },
];
const GROUPS = { one: [{ mark: "C-0017", count: 12 }], mixed: [{ mark: "C-0017", count: 8 }, { mark: "C-0023", count: 6 }, { mark: "", count: 2 }] };

function guideCard(lang: string, state: "one" | "mixed"): GuideCardData {
  const t = TITLE[lang] ?? TITLE.zh!;
  const party: GuideQuestion[] = GROUPS[state].map((group, i) => ({
    key: `party-${i}`, kind: "party", tier: "how", title: t.code, count: group.count,
    title_params: { label: ["Customer X", group.mark].filter(Boolean).join(" · "), count: group.count }, preselected: "",
    options: OPTIONS.map((o) => ({ code: o.code, label: `${o.code} · ${o.name}` })),
  }));
  return {
    questions: [
      ...party,
      { key: "stock", kind: "item", tier: "how", title: t.stock, title_params: { label: "Rice 5 kg", count: 1 }, count: 1, preselected: "",
        options: [{ code: "R-005", label: "R-005 Rice 5 kg" }, { code: "__new__", label: "+" }] },
      { key: "pay", kind: "payment", tier: "how", title: t.pay, title_params: { label: "Customer X", count: 12 }, count: 12, preselected: "",
        options: [{ code: "credit", label: "Credit" }, { code: "cash", label: "Cash" }] },
    ],
    decided: [{ key: "book", kind: "current_book", title: t.book, value: "TEST", value_label: "DEMO · TEST" }],
  };
}

function operatorItems(state: "one" | "mixed"): AskItem[] {
  const party: AskItem[] = GROUPS[state].map((group, i) => ({
    key: `party\nsales|0105500000000|grp:${group.mark ? "ref:" + group.mark : "-"}`, kind: "party",
    subject: `sales|0105500000000|grp:${group.mark ? "ref:" + group.mark : "-"}`, label: ["Customer X", group.mark].filter(Boolean).join(" · "),
    options: OPTIONS, docs: Array.from({ length: group.count }, (_v, n) => `d${i}-${n}`),
    refs: Array.from({ length: group.count }, (_v, n) => `IV-${String(i * 20 + n + 1).padStart(4, "0")}`),
  }));
  return [...party,
    { key: "stock\nR", kind: "item", subject: "sales|R", label: "Rice 5 kg", options: [{ code: "R-005", name: "Rice 5 kg" }], docs: ["d0-0"] },
    { key: "pay\nX", kind: "payment", subject: "sales|X", label: "Customer X", options: [{ code: "credit", name: "" }, { code: "cash", name: "" }], docs: ["d0-0"] },
  ];
}

export function PartyPreview({ card, state }: { card: string; state: string }) {
  const lang = document.documentElement.lang;
  const which = state === "mixed" ? "mixed" : "one";
  const questions = useMemo(() => itemQuestions(operatorItems(which), "CO-DEMO"), [which]);
  return (
    <main className="mx-auto flex max-w-(--cc-dialog-w-lg) flex-col gap-(--cc-space-16) p-(--cc-space-16)">
      {card === "operator"
        ? <AskCard questions={questions} preselect={false} phase="ask" busy={false} failure="" onSubmit={() => {}} />
        : <GuideCardBody card={guideCard(lang, which)} phase="ask" onSubmit={() => {}} decidedOpen />}
    </main>
  );
}
