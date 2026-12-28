// 代录与「开始前确认」卡片共用的字（纯函数，不碰桌面桥与站点请求，对话末尾的待处理框也引它）：
//   - 原因代码 → 给人看的一句（实操原因、交单时没收的状态、结果不明；原码不外露，认不出的写「需要处理」）；
//   - 一张单的标题（单号 · 对方）；一个选项的说法（新建、现购 / 赊购、抵进项 / 记费用、编码与名称）。
// operator-shared.ts 照旧转出这些名字，原来的调用方不用改。

import { co, op } from "@/i18n";

/** 上次推送结果不明（站点给的原因代码）。 */
export const RESULT_UNKNOWN = "push.result_unknown";
/** 同样结果不明，但原来那台电脑能自己去核：给「重试」，不问人（服务端 `cc_desktop.wire.unknown_rules`）。 */
const RESULT_LOST = "cc_desktop.result_unknown";

/** 看着像内部代码的（[OPERATOR_X]、choice_needed:…、reading、HTTP 原文）：不给人看。 */
export function isRawCode(text: string): boolean {
  const value = text.trim();
  if (!value) return true;
  return (
    /\[[A-Z0-9_]+\]/.test(value) || /^[A-Z0-9]+_[A-Z0-9_]+/.test(value) || /^[a-z0-9_.-]+(:|$)/i.test(value) || /Traceback|Exception\b/.test(value)
  );
}

/** 原因代码 → 给人看的一句：实操原因、交单时没收的状态、结果不明，站点给的已翻译原文；都不是写「需要处理」。 */
export function reasonText(code: string | undefined, message?: string): string {
  const key = String(code ?? "").trim();
  const known = key === RESULT_UNKNOWN || key === RESULT_LOST ? co.ledger.code.result_unknown
    : key === "stopped" ? op.stopped : op.reason[key] ?? op.refused[key] ?? (key.startsWith("already_") ? op.refused.already : undefined);
  if (known) return known;
  if (message && !isRawCode(message)) return message.trim();
  return op.unknownReason;
}

/** 停下以后要人去做的那一件（12-26：半截单只说「未存完」，会计不知道要去 Express 里核对或作废）；没有的回空。`code`：服务端给的 next，没有（旧投影）按原因码。 */
export const reasonNext = (code: string | undefined): string => op.reasonNext[String(code ?? "").trim()] ?? "";

/** 停下的原因，后面带账本里留下的那张未存完的单的单号（12-23：不写是哪张，人不知道去处理哪一张）。 */
export function reasonLine(doc: { reason?: string | undefined; reason_text?: string | undefined; docnum?: string | undefined; next?: string | undefined }): string {
  // 服务端给的 reason_text 已带要人去做的那一句：再拼一次，换过界面语言的人会看到两种语言各说一遍
  const next = doc.reason_text ? "" : reasonNext(doc.next ?? doc.reason);
  return [doc.reason_text || reasonText(doc.reason), doc.docnum, next].filter(Boolean).join(" · ");
}

/** 一张单的标题：单号 · 对方（没有的不写）；都没有写 fallback，fallback 像内部编号（CWH-…、P:…、64 位哈希）就写「单据」，
 *  内部编号不给用户看（11-08 生产：任务卡列了 24 行 CWH-哈希）。 */
export function docTitle(doc: { ref?: string | undefined; party?: string | undefined }, fallback = ""): string {
  return [doc.ref, doc.party].filter(Boolean).join(" · ") || (fallback && isInternalId(fallback) ? op.untitled : fallback);
}

/** 站点内部的单据编号（不给用户看）：Cowork 识别单 CWH-…、ERP 的 P: / S: / I:…、哈希。 */
/** 列出过、已不在待录清单里的单此刻的样子（服务端 `listed.gone` 的 state → 已有状态词，同代录报告 `feed.STATE_KEY`）：
 *  已入账带 Express 单号；读不到的（unknown）给中性的「等待」。 */
const GONE_STATE: Record<string, string> = { saved: "saved", not_done: "notDone", cancelled: "skipped", queued: "waiting", unknown: "waiting" };
export function goneLabel(doc: { state?: string | undefined; docnum?: string | undefined; result_unknown?: boolean | undefined }): string {
  // 结果不明（账本里可能有、还没核对）单独一类，不显示「失败」（主会话 11-25）
  if (doc.result_unknown) return co.ledger.code.result_unknown ?? "";
  const word = op.doc[GONE_STATE[doc.state ?? ""] ?? "waiting"] ?? op.doc.waiting;
  return [word, doc.state === "saved" ? doc.docnum : ""].filter(Boolean).join(" · ");
}

export const isInternalId = (text: string) => /^(CWH-|[PSI]:)|^[0-9a-f]{24,}$/i.test(text.trim());

export const NEW_CODE = "__new__";
/** 存货对照的「记费用」：这一行不建存货、写成费用 / 服务行（11-06 按行选物料与库存）。 */
export const EXPENSE_CODE = "__expense__";
/** hint：这家以前记成的那一项（只标「推荐」、不选中，用户 12-17 存货题「保留推荐但不预选」） */
/** ``branch``：对方档的分店号（服务端 `choices._party_options` 给，五位；总店 00000 不写）。 */
/** ``entry``：选它还要填一个数（填换算、填单位成本），``note``：那个数是每什么单位的（12-22）。 */
export type ChoiceOption = { code: string; name: string; hint?: boolean; branch?: string; note?: string;
  /** 写给人看的编号（服务端交的是记录号时带：ERP 客户档的 Express 编码，物料、仓库空着 = 只写名称；D-110） */ ref?: string;
  entry?: { input: "number"; min_exclusive?: string } };

/** 代码就是选项的几项：现购 / 赊购、抵进项 / 记费用。 */
const CODED: Record<string, () => string> = {
  cash: () => co.payCash,
  credit: () => co.payCredit,
  claim: () => co.vatClaim,
  expense: () => co.vatExpense,
};
/** 只给代码、没有名字的选项按类给说法（11-08 生产：入账方式一项写成英文原值「stock / service」）。 */
const CODED_BY_KIND: Record<string, Record<string, () => string>> = {
  goods_posting: { stock: () => op.option.stock!, service: () => op.option.expense! },
  posting_kind: { stock: () => op.option.stock!, service: () => op.option.expense! },
  // 服务端只给编码的固定选项（12-04 真机：代录开始卡「明细」一问显示 amount_only / skip）：同引导卡的 guide.option.<类>.<码>
  detail: { amount_only: () => op.option.amountOnly!, skip: () => op.option.notEntered! },
  document_policy: { enter: () => op.option.enter!, skip: () => op.option.notEntered! },
  service_vat: { accrual: () => op.option.accrual!, cash_basis: () => op.option.cashBasis! },
  direction: { purchase: () => op.option.purchase!, expense: () => op.option.expenseDoc!, sales: () => op.option.sales! },
};

/** 一个选项的说法：新建（物料题写「新建物料」）、记费用、现购 / 赊购、抵进项 / 记费用；已有的写编码与名称。 */
/** 编码是内部编号、不给人看的几类（账套：book_key / 连接|键，测试机1 11-13 开始卡把它露了出来）：只写名称。 */
const OPAQUE_CODES = new Set(["account_set", "current_book"]);
/** 选项是写账规则里的固定值、不是主档的几类（付款方式、抵扣、口径、入账方式、怎么录……）：编码是内部值，只写名称；没名称按类翻
 *  （:data:`CODED_BY_KIND` / :data:`CODED`）。12-16 真机：ERP 代录开始卡付款方式显示「credit 未付 / cash 现金」（12-15 只修了服务税口径）。
 *  主档类（对方、物料、科目、仓、部门、收款类型……）照旧「编码 名称」，Express 里人认编码。 */
const FIXED_KINDS = new Set(["operator_void", "operator_again", "payment", "vat", "service_vat", "goods_posting", "posting_kind", "detail", "document_policy",
  "direction", "refund", "vat_registered", "exempt_mode"]);
/** 服务端给的固定选项用的标记码（ERP 收单记录的「只记账」`@record`、`__new__` 一类）：不是主档编码，只写名称（12-02 线上露出「@record 只记账」）。 */
export const isMarkerCode = (code: string) => /^(@[a-z_]+|__[a-z_]+__)$/.test(code);

/** ERP 收单记录这一行「只记账」（服务端 `express.operator.RECORD_ONLY`）。 */
export const RECORD_CODE = "@record";

/** 只有编码、没有名称时给人看的字（12-03 窗口 9 实测：引导卡「新建」显示成 `__new__`、「只记账」显示成 `@record`）：
 *  新建（物料题写「新建物料」）、记费用、只记账翻成人话；别的编码原样。所有卡片的选项、已定项都经它，不各写一份。 */
export function codeText(code: string, kind = ""): string {
  if (code === NEW_CODE) return kind === "item" ? op.option.newItem! : op.option.new!;
  if (code === EXPENSE_CODE) return op.option.expense!;
  if (code === RECORD_CODE) return op.option.recordOnly!;
  const coded = CODED_BY_KIND[kind]?.[code];  // 只按类：不分类的码（cash 等）可能是真主档编码
  return coded ? coded() : code;
}

export function optionLabel(kind: string, option: ChoiceOption): string {
  if (OPAQUE_CODES.has(kind)) return (option.name ?? "").trim() || op.unknownReason;
  if (option.code === NEW_CODE) return kind === "item" ? op.option.newItem! : op.option.new!;
  if (option.code === EXPENSE_CODE) return op.option.expense!;
  const name = (option.name ?? "").trim();
  // 名称里已带编码的（部门「01 · 名称」、存货科目组「1 · 1141 · 名称」）照原样，同 `accountFull`（12-17 真机：待处理卡「01 01 · …」）
  // 编码就是名称的（现金客户「เงินสด」、推 MR.ERP 按名称认的客户，12-23）只写一次
  if (name && name === option.code) return name;
  if (name && option.code && !isMarkerCode(option.code) && name.startsWith(`${option.code} `)) return name;
  if (isMarkerCode(option.code)) return name || codeText(option.code, kind);
  if (!name && CODED_BY_KIND[kind]?.[option.code]) return CODED_BY_KIND[kind]![option.code]!();
  if (!name && CODED[option.code]) return CODED[option.code]!();
  if (FIXED_KINDS.has(kind)) return name || option.code || op.unknownReason;
  // 对方档照 Express 里看到的样子「编号 · 名称 · 分店」（12-14：同税号几个档，名称常常一样，只看名称分不出；分店同引导卡与网页弹窗，
  // 提问重做 12-16，总店 00000 不写）
  // 带 ref 的写 ref（服务端交的 code 是记录号，D-110）；与名称相同的不重复写
  const shown = option.ref !== undefined ? option.ref.trim() : option.code;
  const code = shown && shown !== name && !isMarkerCode(shown) ? shown : "";
  if (kind === "party") {
    const branch = (option.branch ?? "").trim();
    return [code, name, branch && branch !== "00000" ? branch : ""].filter(Boolean).join(" · ") || op.unknownReason;
  }
  return [code, name].filter(Boolean).join(" ") || op.unknownReason;
}

