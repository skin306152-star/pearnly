// 按表单的引导（引导式分支 3 接线，服务端 pearnly_core/assistant/guide/run.py · view()，接口在 pearnly_core.assistant.api 的 guide_*）：
// 开一次、按 run 取卡、作答、确定、取消、搜索选项。卡的内容（题目、选项、复核、结果）都由服务端出好（标题已按本页语言翻好），
// 页面只画、只把点选 / 填写的值按键交回。形状照共享笔记「引导式-声明接口说明」「引擎通用能力 N1–N10 约定」「documents 源约定」。
// 传输可换（setGuideTransport）：页面走真接口，展示页（kit/guide-run.tsx）走替身，同一套组件。
import { get, post } from "@/lib/frappe";
import { listSessionFiles, uploadFile } from "@/lib/managed-agents/api";
import { type AmountRow, amountsProblem, rowsToSend, signedSumMinor, splitProblem, fromMinor, valueOk } from "@/lib/guide-inputs";

export type GuideOption = { code: string; name?: string; note?: string; amount?: string; max?: string; kind?: string; free?: boolean; /** 历史推荐：只标「推荐」、不选中 */ hint?: boolean };
/** 子题（N1a 输入 questions、N1b 结果里的追问）：输入只在 SUB_INPUTS 里；title 服务端已翻好。 */
export type GuideSubInput = "choice" | "multi" | "number" | "text" | "date" | "month" | "time" | "photo";
export type GuideSub = {
  key: string; input: GuideSubInput; title: string; required: boolean;
  options?: { code: string; name: string }[]; preselected?: unknown; facts?: string[]; note?: string;
  /** 前面那一题答成 value 才问（新建物料的单位，12-22） */ when?: { key: string; value: string };
};
/** 这道子题此刻要不要问。 */
export const subApplies = (sub: GuideSub, given: Record<string, unknown>) => !sub.when || given[sub.when.key] === sub.when.value;
export type GuideInput = "choice" | "multi" | "amounts" | "split" | "file" | "month" | "date" | "time" | "number" | "text" | "questions";
export type GuideQuestion = {
  key: string; input: GuideInput; rule: string; tier: "how" | "whether" | string; title: string; required: boolean;
  options?: GuideOption[]; more?: boolean; search?: boolean; facts?: string[]; wait?: boolean; preselected?: unknown; value?: unknown;
  /** N4：金额多选行上可以是 0（盘点数到 0）。待定：view 还没带这个键（声明有），带上前当 false */
  zero?: boolean;
  /** 每行填的是数量（库存单的物料、盘点数）：格子标「数量」、不出合计、不按金额格式（用户 12-03 确认）。 */
  qty?: boolean;
  /** 多行输入一次最多几行（split / amounts，选项函数此刻给；带 free 的选项不占名额），wire 50ba9dfb9 */
  max_rows?: number;
  /** 金额多选只有一项可答时服务端给：先勾上、带出金额，可改，仍须点确定（收款客户只有一张未收，12-22） */
  prefill?: AmountRow[];
  /** 带搜索的单选题：搜索框初值，选项已按它搜过（对话里说的客户名 / 单号预填，用户 11-16）；只是初值，不当答案、不勾选 */
  query?: string;
  /** 分摊的总额。待定：view 还没带；没带时取本卡前面金额多选那一步的合计 */
  total?: string;
  /** N1a：一组子题 */
  questions?: GuideSub[];
};
export type GuideDecided = { key: string; input?: string; title: string; value: unknown; value_label?: string; source?: string };
export type GuideReturned = Record<string, { reason: string; text?: string }>;
export type GuideCard = {
  version?: number; questions: GuideQuestion[]; decided: GuideDecided[]; ready: boolean; answers?: Record<string, unknown>;
  /** 空着的可选步骤（跳过了的，不再自动问）：确定卡上列一行，点了回去补 */ skipped?: { key: string; title: string; value?: string }[];
  returned?: GuideReturned;
};
export type GuideReviewLine = { key: string; label: string; value: string; step?: string };
/** 表格里能就地改的一格（P3 预扣税逐行复核，11-16）：选项类给 options，其余按输入方式一格。 */
export type GuideCellEdit = { input: "choice" | "number" | "date" | "text"; options?: { code: string; name: string }[] };
export type GuideTableRow = {
  code: string; name?: string; note?: string; amount?: string;
  /** 各列的值（按 columns 的 key） */ cells?: Record<string, string>;
  /** 能改的格；不在里面的只读。改了走 guide_edit(run, row.code, 格, 值, version) */ editable?: Record<string, GuideCellEdit>;
  /** 这一行要人看的问题（已翻译的句子） */ issues?: string[];
};
export type GuideReviewTable = { key: string; label: string; step?: string; columns?: { key: string; label: string }[]; rows: GuideTableRow[] };
export type GuideReview = {
  version: number; ready: boolean; problem?: string; problem_text?: string; total?: string;
  lines?: GuideReviewLine[]; tables?: GuideReviewTable[];
};
export type GuideResultFile = { file: string; name: string };
export type GuideResult = {
  status: string; docnum?: string; reason_text?: string; total?: string; customer?: string; wait?: boolean;
  /** 结果现算的标记（申报草稿：tax_issue 带条数、tax_draft_stale）：码，页面按月结台账的已有词条显示 */
  marks?: { code: string; count?: number }[];
  /** N2：结果带的文件（对话文件 id + 文件名） */
  files?: GuideResultFile[];
  /** N1b：确定之后冒出来的追问 */
  questions?: GuideSub[];
};
// ── 按单据（documents 源，共享笔记「引导式-documents源-约定」；服务端 assistant/guide/documents.py · view）──────────────
/** 票面（write_precheck/review.py · face）：金额是字符串，原样保留人填的值。 */
export type DocFace = {
  doc_no: string; party_name: string; party_tax: string; party_branch: string; date: string; due_date?: string; subtotal: string; vat: string; total: string;
  /** 票面合计：只在识别读到的合计与明细对不上时服务端才给（ERP） */ printed_total?: string;
  /** unit：票面写的单位，空 = 没写；旧记录没有这一格 */
  lines: { description: string; qty: string; unit?: string; unit_price: string; amount: string }[];
  /** 从清单里选的格（review.choices 里有它的键）：例 ERP 的部门，值是选项码，空串 = 不记。没有这一格的产品 / 公司不带 */
  [choice: string]: unknown;
};
/** 从清单里选的一格：标签与选项都由服务端按本页语言给好（documents.view 的 review.choices） */
export type DocChoice = { label: string; options: { code: string; name: string }[] };
/** 标记码（review.MARKS）：number 单号、duplicate 重复、tax_id 税号、amount 金额、date 日期。 */
export type DocMark = "number" | "duplicate" | "tax_id" | "amount" | "date" | "doc_type";
export type DocRow = {
  doc_id: string; version?: string | number; face: DocFace; marks: DocMark[]; cells: Record<string, DocMark>; blocking: string[];
  /** 这一行能改的格；没带时按 review.EDITABLE（表头八格 + 明细四列）都能改。``lines.add`` / ``lines.<行>.remove``：加一行 / 删一行 */
  editable?: string[];
  /** 「单据类型」一格（判成借项 / 贷项通知单、或人改过类型的票才有，12-22）：名称与选项服务端按本页语言翻好 */
  doc_type?: { label: string; value: string; /** 判成借项 / 贷项时为什么这一张不写（已翻好） */ reason?: string; options: { code: string; name: string }[] };
  /** 会怎么写进账本（只看，服务端按真正要写的写账件给好标签与值，说不准的不给）；lines 与 face.lines 同序，空串 = 没有要说的 */
  effect?: { head: { key: string; label: string; value: string }[]; lines?: string[] };
};
/** 一组留下 / 等待的单（服务端 documents.view：同一原因一组）：reason 原因码，text 已按本页语言翻好的那句，docs 单号。 */
/** 等待的组另带 `wait`（只有会自己好的为真：转圈、过一会儿再取）与 `state`（产品给的等待状态码），12-03 B 下半截 */
/** `act`：这组要人去做的那件有现成入口（connect = 设置里的「连接」：没有账套、账套属于别家 / 断开，12-05） */
export type DocReason = { reason: string; text: string; docs: string[]; wait?: boolean; state?: string; act?: "connect" };
export type GuideDocReview = {
  rows: DocRow[]; held: string[]; seen: string; ready: boolean; facts?: Record<string, string[]>;
  /** 留下的单按原因分组（12-03 起；旧服务端没有时只显示「已跳过 N」） */
  held_reasons?: DocReason[];
  /** 等电脑读账套的单（不算留下）：带 wait 时页面过一会儿再取，读到后服务端重判、该问的出题 */
  waiting?: DocReason[]; wait?: boolean;
  /** 从清单里选的格 {格: 标签与选项}；行的 face 带着这一格才显示（旧服务端没有，不出） */ choices?: Record<string, DocChoice>;
  /** 先填票面（手工新建、修改单据）：确定后出判定卡，再回复核写入 */ fill?: boolean;
};
export type GuideUploads = {
  files: { batch: string; state: "reading" | "done" | "failed" | string; reason?: string; reason_text?: string;
    /** 在读的多页文件：读到第几页 / 共几页（服务端真数，同代录上传卡片；没有逐页进度的不带） */ pages_done?: number; page_count?: number;
    /** 各页都读完后逐页重读的：重读完几页 / 共几页 */ checked?: number; to_check?: number;
    /** 识别完的：识别出几张票 */ documents?: number }[];
  wait: boolean;
};
export type GuideDocResult = {
  /** 整次没办成的原因句（写入计划没建成时服务端给，`guide.reasons`） */
  status: string; wait?: boolean; reason_text?: string;
  /** 直写写入后有停在要人选的（行上 choose）：页面随即调 guide_reask，这张卡原地转回出题（车 2，12-18） */
  reask?: boolean;
  rows: { doc_id: string; status: "entered" | "queued" | "held" | "failed" | string; docnum?: string; reason?: string; reason_text?: string;
    /** 写入时停在要人选（Cowork 推送回要选、ERP 后台准备停下）：这张卡转回出题问它 */ choose?: boolean;
    /** 没有原因句时的码（如 POS 日汇总票还没推过：not_pushed），按月结台账的已有词条显示 */ reason_code?: string;
    /** 待定：结果行要带单据自己的号（票面 doc_no），没带时显示 doc_id */ doc_no?: string;
    /** 排队中而要人处理才会写（电脑离线…）：服务端带 false，这一行不转圈（12-04） */ wait?: boolean }[];
};
export const isDocReview = (review: unknown): review is GuideDocReview => !!review && Array.isArray((review as GuideDocReview).rows);
export const isDocResult = (result: unknown): result is GuideDocResult => !!result && Array.isArray((result as GuideDocResult).rows);

export type GuideStatus = "asking" | "reviewing" | "confirmed" | "done" | "failed" | "cancelled" | "expired";
export type GuideView = {
  run: string; business: string; status: GuideStatus | string; version: number; company?: string; ledger?: string; period?: string;
  /** 用户最后一次动它的时刻（服务端 run.view，12-03 起；同事件的 acted_at） */
  acted_at?: string;
  /** 按单据的卡点「拒绝」结束：标了「已拒绝」、还没撤回的票（12-03；结束的卡上给「撤回」） */
  rejected?: string[];
  /** N5：confirm = 「确定」；allow = 允许卡样式（拒绝 / 允许） */
  consent?: "confirm" | "allow";
  /** 允许式确定的问句（同线上允许卡「要……吗」，服务端按本页语言翻好；引擎窗口 11-16 约定）；没有时标题栏写业务名 */
  consent_title?: string; consent_title_key?: string;
  /** 允许式确定问句下面那行浅色事实（会动到哪家公司、哪本账套；同允许卡的 note），没有不出（已向引擎窗口约） */
  consent_note?: string;
  stale?: boolean; reason?: string; outcome?: "changed" | "refused" | "stopped" | "busy" | "";
  /** outcome 为 busy 时服务端给的现成一句（「请稍后重试」，已按本页语言翻好） */
  reason_text?: string;
  /** 没点业务交的票识别完了：页面随即调一次 reroute，服务端按票面方向改投（全是销售改成销售卡；混批销售那几张排在这张后面） */
  reroute?: boolean;
  /** 不收的原因：引擎回 {键: {code, text}}（text 已翻译，11-16 定）；documents 的 guide_edit 回 {格: 码} + refused_text {格: 已翻译} */
  refused?: Record<string, string | { code: string; text?: string }>; refused_text?: Record<string, string>;
  card?: GuideCard & { source?: "documents"; wait?: boolean;
    /** documents：停下 / 等待的单（带原因的那句，已翻译），事实行不是题（A4 约定） */ facts?: Record<string, string[]>;
    /** 事实行里有要人去连接账套的（没有账套这类，12-05）：事实行下给「连接」入口 */ act?: "connect" };
  /** 代录开始前（A4，共享笔记「A4-代录开始前题卡-约定」）：卡头写进哪 · 没电脑能写时那句。Express 登录不在这里（服务端拿不到，
   *  页面照旧问本机 CC 桌面版，operator-shared.loginHere；ERP 直写窗口 11-16 更正） */
  operator?: { targets: { account_set?: string; account_set_title?: string; account_set_path?: string; connection_title?: string; computer?: string; count?: number }[];
    computer?: string };
  review?: GuideReview | GuideDocReview; result?: GuideResult | GuideDocResult;
  /** 按单据办的业务（采购、销售）回 "documents"：卡按 stage 分段 */
  source?: "documents";
  /** documents：此刻在哪一段（files 交文件 / reading 识别中 / asking 题卡 / review 复核） */
  stage?: "files" | "reading" | "asking" | "review";
  /** documents：一张卡办 200 张，这张办完（或拒绝）后接着开的还有几张（「还有 N 张」，已翻译，12-22） */ later?: { count: number; text: string };
  uploads?: GuideUploads;
};
/** 只读重判的回包：此刻该有的整张题卡；判定变了（不在出题）/ 版本变了回 changed，页面按正常取卡重画。 */
export type GuidePeek = { card?: GuideView["card"]; changed?: string };
export type GuidePage = { options: GuideOption[]; more: boolean };

export type GuideTransport = {
  /** docIds：已有单据交进按单据的引导、从判定卡接着走（对话末尾「需要处理」框里停在未选账套的单，12-05） */
  start: (sessionId: string, business: string, docIds?: readonly string[]) => Promise<GuideView>;
  view: (run: string) => Promise<GuideView>;
  answer: (run: string, answers: Record<string, unknown>, version?: number, ledger?: string) => Promise<GuideView>;
  confirm: (run: string, version: number, seen?: string) => Promise<GuideView>;
  /** documents 复核就地改一格（guided-erp 加 guide_edit；回整份 view，改不了带 outcome refused） */
  edit: (run: string, docId: string, field: string, value: string, version: number) => Promise<GuideView>;
  /** 复核卡点一行回那一步（待定：已问引擎窗口，接口名暂定 guide_reopen） */
  reopen: (run: string, step: string, version: number) => Promise<GuideView>;
  /** N1b：确定之后结果里的追问（P3 加 guide_follow） */
  follow: (run: string, answers: Record<string, unknown>, version: number) => Promise<GuideView>;
  cancel: (run: string, reject?: boolean) => Promise<GuideView>;
  /** 被拒绝结束的卡上撤回（按单据，12-03） */
  restore?: (run: string, version: number) => Promise<GuideView>;
  /** 没点业务交的票按票面方向改投（view.reroute 时调） */
  reroute?: (run: string) => Promise<GuideView>;
  /** 直写写入后有要选的：这张卡转回出题（view.result.reask 时调，车 2） */
  reask?: (run: string, version: number) => Promise<GuideView>;
  /** 题卡上点了源题、还没交：按卡上的暂答取此刻该有的整张题（只读，不提交、不换卡，车 2）；判定 / 版本变了回 changed */
  peek?: (run: string, answers: readonly { key: string; value: string }[], version: number) => Promise<GuidePeek>;
  search: (run: string, key: string, txt: string, start: number) => Promise<GuidePage>;
  /** 交文件那一题：本对话已交的文件、当场添加（传进本对话） */
  files: (sessionId: string) => GuideFiles;
};
export type GuideFiles = {
  list: () => Promise<{ id: string; filename: string }[]>;
  upload: (file: File) => Promise<{ fileId: string; filename: string }>;
};

export const SEARCH_PAGE = 20;

const real: GuideTransport = {
  start: (sessionId, business, docIds) =>
    post<GuideView>("guide_start", { session_id: sessionId, business, ...(docIds?.length ? { doc_ids: JSON.stringify(docIds) } : {}) }),
  view: (run) => get<GuideView>("guide_view", { run_name: run }),
  answer: (run, answers, version, ledger) =>
    post<GuideView>("guide_answer", { run_name: run, answers: JSON.stringify(answers), ...(version === undefined ? {} : { version }), ...(ledger ? { ledger } : {}) }),
  confirm: (run, version, seen) => post<GuideView>("guide_confirm", { run_name: run, version, ...(seen === undefined ? {} : { seen }) }),
  edit: (run, docId, field, value, version) => post<GuideView>("guide_edit", { run_name: run, doc_id: docId, field, value, version }),
  reopen: (run, step, version) => post<GuideView>("guide_reopen", { run_name: run, step, version }),
  follow: (run, answers, version) => post<GuideView>("guide_follow", { run_name: run, answers: JSON.stringify(answers), version }),
  cancel: (run, reject) => post<GuideView>("guide_cancel", { run_name: run, ...(reject ? { reject: 1 } : {}) }),
  restore: (run, version) => post<GuideView>("guide_restore", { run_name: run, version }),
  reroute: (run) => post<GuideView>("guide_reroute", { run_name: run }),
  reask: (run, version) => post<GuideView>("guide_reask", { run_name: run, version }),
  peek: (run, answers, version) => post<GuidePeek>("guide_peek", { run_name: run, answers: JSON.stringify(answers), version }),
  search: (run, key, txt, start) =>
    get<GuidePage>("guide_search", { run_name: run, key, txt, start, page_length: SEARCH_PAGE }),
  files: (sessionId) => ({
    list: () => listSessionFiles(sessionId).then((rows) => rows.filter((row) => row.kind === "upload")),
    upload: (file) => uploadFile(sessionId, file),
  }),
};

let transport: GuideTransport = real;
/** 展示页换成替身（只在 kit 里调）。 */
export const setGuideTransport = (next: GuideTransport) => { transport = next; };

export const startGuide = (sessionId: string, business: string, docIds?: readonly string[]) => transport.start(sessionId, business, docIds);
export const viewGuide = (run: string) => transport.view(run);
/** ``ledger``：这张卡是按哪本账套画的；之后换了的服务端不收、回此刻的卡（D-201）。 */
export const answerGuide = (run: string, answers: Record<string, unknown>, version?: number, ledger?: string) => transport.answer(run, answers, version, ledger);
export const confirmGuide = (run: string, version: number, seen?: string) => transport.confirm(run, version, seen);
export const editGuide = (run: string, docId: string, field: string, value: string, version: number) => transport.edit(run, docId, field, value, version);
export const reopenGuide = (run: string, step: string, version: number) => transport.reopen(run, step, version);
export const followGuide = (run: string, answers: Record<string, unknown>, version: number) => transport.follow(run, answers, version);
/** ``reject``：卡上点「拒绝」（按单据的卡上的票这次不入账）；业务胶囊上取消选择不带。 */
export const cancelGuide = (run: string, reject?: boolean) => transport.cancel(run, reject);
/** 被拒绝结束的卡上点「撤回」：那几张票回到待录。替身没有时照旧取卡。 */
export const restoreGuide = (run: string, version: number) => (transport.restore ? transport.restore(run, version) : transport.view(run));
export const rerouteGuide = (run: string) => (transport.reroute ? transport.reroute(run) : transport.view(run));
export const reaskGuide = (run: string, version: number) => (transport.reask ? transport.reask(run, version) : transport.view(run));
/** 替身没有时不重判（卡照旧） */
export const peekGuide = (run: string, answers: readonly { key: string; value: string }[], version: number): Promise<GuidePeek> =>
  (transport.peek ? transport.peek(run, answers, version) : Promise.resolve({}));
export const guideFiles = (sessionId: string | null): GuideFiles | null => (sessionId ? transport.files(sessionId) : null);
export const searchGuide = (run: string, key: string, txt: string, start = 0) => transport.search(run, key, txt, start);

/** 运行已经结束、卡只剩一行（F5）：取消、失效，或上下文变了（stale，服务端下次取时置 expired）。 */
export const isClosed = (view: Pick<GuideView, "status" | "stale">) => view.status === "cancelled" || view.status === "expired" || !!view.stale;

/** 等外部读取时再取的间隔（毫秒）：3、5、8、13 秒……封顶 30 秒，最多 WAIT_TRIES 次（不常驻轮询）。 */
export const WAIT_TRIES = 12;
/** 复核里等电脑读账套（12-03）：读一份账套的科目表、主档要几分钟，按 30 秒一次接着取到这么多次（约 20 分钟），读完卡片自己转出题。 */
export const READING_TRIES = 40;
export function waitDelay(attempt: number): number {
  let a = 3000, b = 5000;
  // 第 6 次起已到封顶：不封顶的识别等待取上几百次也只算这几步
  for (let i = 0; i < Math.min(attempt, 8); i++) [a, b] = [b, a + b];
  return Math.min(a, 30000);
}

/** 结果卡上已有结论（不再是「录入中」）的张数：一批写入里每多写成一张，取的次数重新算（12-14 第二车：一次写 22 张，按顺序逐张写，
 *  取满 WAIT_TRIES 次时最后两张还在写，停在「录入中」、刷新才变成功）。没有逐张结果的回 -1。 */
export function resultProgress(view: Pick<GuideView, "result"> | null): number {
  const rows = (view?.result as GuideDocResult | undefined)?.rows;
  return Array.isArray(rows) ? rows.filter((row) => row.status !== "queued").length : -1;
}

/** 这张卡要不要过一会儿再取：有题在等读取，或结果还在等。 */
export const isWaiting = (view: GuideView | null) =>
  !!view && !isClosed(view) && (!!view.card?.wait || !!view.card?.questions.some((q) => q.wait) || !!view.result?.wait || !!view.uploads?.wait ||
    (isDocReview(view.review) && !!view.review.wait));

/** 复核卡上有要人处理才会好的等待（电脑没开、够不到账套……，服务端 ``review.waiting`` 里不带 wait 的那组）：不转圈，
 *  但卡片隔一会儿悄悄再取一次（30 秒一次，最多 READING_TRIES 次），人把电脑打开、读到账套后卡片自己换成能写的那一版，不用重传
 *  （12-14 实验栈：「CC 桌面版不在线，无法读取此账套的科目表」，写入灰着，原来要切走再切回才会变）。 */
export const waitsOnPerson = (view: GuideView | null) =>
  !!view && !isClosed(view) && ((isDocReview(view.review) && !view.review.wait && (view.review.waiting ?? []).length > 0) ||
    // 结果卡上排着、要人处理才会写的行（电脑没开…，服务端带 wait: false）：电脑上线后写完，卡片同样自己换成「已入账」
    (isDocResult(view.result) && !view.result.wait && view.result.rows.some((row) => row.status === "queued" && row.wait === false)));

/** 复核卡上有单在等（读账套、电脑没开……）而此刻一张都写不了：主按钮不灰着，改成「重试」——点了马上再取一次（服务端取卡时
 *  按此刻的电脑与账套状态重判，电脑上线了会接着读科目表），不重传、不重新识别（12-14 用户：「都不是重试按钮，且无法点击」）。 */
export const retryInsteadOfWrite = (view: GuideView) =>
  isDocReview(view.review) && !view.review.ready && (view.review.waiting ?? []).length > 0;

/** 交的文件还在识别（排队 / 在读）。识别要多久就等多久：期限归服务端的识别队列管（过了期限它回失败，卡回到交文件、列出原因），
 *  页面不按取的次数停（12-20 线上：70 页的油票 22 分钟读完，卡取满 40 次约 18 分钟就停在「63/70 页」、出「重试」，
 *  后台读完了卡也不变）。 */
export const readingWait = (view: GuideView | null) => !!view && !isClosed(view) && !!view.uploads?.wait;

/** 再取的次数上限：识别中不封顶（见 readingWait）；复核里等读账套、等人处理、结果卡在等（读回、逐张写入）按长的那档；
 *  其余按 WAIT_TRIES。次数在卡上有了真进展时从头算（waitSignal）。 */
export const waitTries = (view: GuideView | null) =>
  readingWait(view) ? Number.POSITIVE_INFINITY
    : (isDocReview(view?.review) && (!!view.review.wait || waitsOnPerson(view))) ||
      // 逐张写入的结果也按长档（12-19 真机：电脑排队、开着 Express 时一张要几分钟才回结论，原来取 12 次约 4 分钟就停，停下的那张
      // 卡上一直是「录入中」，服务端早已转人工）。每多一张有了结论次数照旧重算
      !!view?.result?.wait ? READING_TRIES : WAIT_TRIES;

/** 卡上此刻的真进展（变了取的次数就从头算）：在哪一段、每份文件识别到哪（状态、已读页数、重读页数、识别出几张）、结果里有结论的张数、
 *  复核里在等的单。版本与状态不在里面（另算）：识别中→出题这类只在取卡时现算的换段，版本不动，靠这里的段名分开。 */
export function waitSignal(view: GuideView | null): string {
  if (!view) return "";
  const files = (view.uploads?.files ?? []).map((f) => [f.batch, f.state, f.pages_done ?? "", f.checked ?? "", f.documents ?? ""].join(":")).join(",");
  const waiting = isDocReview(view.review) ? (view.review.waiting ?? []).map((group) => `${group.reason}:${group.docs.length}`).join(",") : "";
  return [view.stage ?? "", files, resultProgress(view), waiting].join("|");
}

/** 共用识别队列推给提交人的一条 ``pearnly_ocr_work``（开始读、读到第几页、有结论）是不是这张卡在等的：卡在识别中，且推来的
 *  ``reference`` 是卡上的一份（Cowork 的识别记录、ERP 的批次，都是卡上 files 的 batch）；没带 reference 的也算。 */
export function wakesOn(view: GuideView | null, data: unknown): boolean {
  if (!readingWait(view)) return false;
  const reference = data && typeof data === "object" ? String((data as { reference?: unknown }).reference ?? "") : "";
  return !reference || (view?.uploads?.files ?? []).some((file) => file.batch === reference);
}

/** 可写的账套变了（电脑刚连上、新账套刚报上来；服务端 `guide/run.LEDGERS_EVENT`）时这张卡要不要跟着再取一次：还开着的，
 *  和结果卡上等人开电脑的。办完、取消、失效的不动。 */
export const LEDGERS_EVENT = "pearnly_ledgers_changed";
export const followsLedgers = (view: GuideView | null) => !!view && !isClosed(view) && (OPEN_RUN.has(view.status) || waitsOnPerson(view));

/** 取卡连着失败（网络断了、服务端一时出错）这么多次才停下给「重试」：不封顶的识别等待也一样，不对着出错的接口一直取。 */
export const MISS_TRIES = WAIT_TRIES;

/** 这张卡下一步怎么取（纯函数，卡片按它排定时器）：
 *  - none：不在等；
 *  - poll：过 delay 毫秒再取（等人处理的 30 秒一次，其余 3、5、8、13 秒……封顶 30 秒）；
 *  - paused：识别中而页面在后台——不排定时器，推送（wakesOn）照收，回到前台马上再取；
 *  - gave_up：取满次数（识别中不会）或取卡连着失败 MISS_TRIES 次，卡上给「重试」。单据结果卡取满次数的带 delay：不转圈了，但隔这么久悄悄再取一次；
 *    其余的卡、连着失败的、页面在后台的不带（回到前台马上再取）。 */
export type GuidePoll = { kind: "none" } | { kind: "poll"; delay: number } | { kind: "paused" } | { kind: "gave_up"; delay?: number };
/** 单据写入的结果卡取满次数还在等：每隔这么久再取一次（毫秒），结果晚到时卡片自己换（限制整改 M14：原来就此不取，开着不动的页面一直
 *  停在「录入中」）。只给这种卡：取它只查写账状态；出题、复核的卡每取一次要把整张卡的单重判一遍、还可能请电脑读账套，照旧停下。 */
export const LATE_DELAY = 120_000;
export function nextPoll(view: GuideView | null, tries: number, misses = 0, hidden = false): GuidePoll {
  // 打开对话时第一次取卡就没取到（还没有卡）：同样隔一会儿再取，连着失败 MISS_TRIES 次为止
  if (!view) return misses >= MISS_TRIES ? { kind: "gave_up" } : misses > 0 ? { kind: "poll", delay: waitDelay(misses - 1) } : { kind: "none" };
  const person = waitsOnPerson(view);
  // 不在等的卡没有定时器；跟着对话重取那一次没取到（网络断了一下）也接着再取，不停在旧结论上（12-23）
  if (!isWaiting(view) && !person) return misses > 0 && misses < MISS_TRIES ? { kind: "poll", delay: waitDelay(misses - 1) } : { kind: "none" };
  if (misses >= MISS_TRIES) return { kind: "gave_up" };
  if (tries >= waitTries(view)) return isDocResult(view.result) && !hidden ? { kind: "gave_up", delay: LATE_DELAY } : { kind: "gave_up" };
  if (hidden && readingWait(view)) return { kind: "paused" };
  return { kind: "poll", delay: person ? 30000 : waitDelay(tries) };
}

/** 一开始停在哪一题：有退回的停在第一道退回的题，否则第一道。 */
export function firstPosition(questions: readonly GuideQuestion[], returned: GuideReturned | undefined): number {
  const at = questions.findIndex((q) => !!returned?.[q.key]);
  return at < 0 ? 0 : at;
}

// ── 一题的值：何时算答好、交回什么形状（同服务端 steps.value_problem）────────────────────────────────────────────

const SUB_OK = (sub: GuideSub, value: unknown): boolean => {
  if (sub.input === "choice") return typeof value === "string" && !!value && (!sub.options || sub.options.some((o) => o.code === value));
  if (sub.input === "multi") return Array.isArray(value) && value.length > 0;
  if (sub.input === "photo") return typeof value === "string" && !!value;
  return typeof value === "string" && valueOk(sub.input, value);
};

/** 一组子题答好了没有：要答的都答了、答了的都合形状。 */
export function subsAnswered(subs: readonly GuideSub[], value: unknown): boolean {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const given = value as Record<string, unknown>;
  return subs.filter((sub) => subApplies(sub, given)).every((sub) => (given[sub.key] === undefined || given[sub.key] === "" ? !sub.required : SUB_OK(sub, given[sub.key])));
}

/** 分摊的总额：题目带了用题目的；没带用本卡（或已答）里金额多选那一步的合计，带正负号（选项标了 negative 的行从合计里扣，
 *  收款：发票 − 抵减单；同服务端 run._split_total）。已答的那一题不在本卡上、拿不到选项时只能各行相加（服务端此时会带 total）。 */
export function splitTotal(question: GuideQuestion, all: readonly GuideQuestion[], values: Record<string, unknown>): string {
  if (question.total) return question.total;
  const source = all.find((q) => q.input === "amounts" && Array.isArray(values[q.key]));
  if (source) return fromMinor(signedSumMinor(source.options ?? [], values[source.key] as AmountRow[]));
  const answered = Object.entries(values).find(([, v]) => Array.isArray(v) && v.length && typeof v[0] === "object" && "amount" in (v[0] as object));
  if (!answered) return "";
  const options = all.find((q) => q.key === answered[0])?.options ?? [];
  return fromMinor(signedSumMinor(options, answered[1] as AmountRow[]));
}

/** 这一题此刻的值能不能交（required 的没答不能交；可选的没答可以跳过）。 */
export function answeredOk(question: GuideQuestion, value: unknown, total = ""): boolean {
  switch (question.input) {
    case "choice": return typeof value === "string" && !!value;
    case "multi":
    case "file": return Array.isArray(value) && value.length > 0;
    case "amounts": return Array.isArray(value) && amountsProblem(question.options ?? [], value as AmountRow[], !!question.zero).problem === "";
    // 没填过的分摊按空的算：应分是 0（收款抵减单正好抵平）时一项不填就能交
    case "split": return (value === undefined || Array.isArray(value)) && splitProblem((value ?? []) as AmountRow[], total) === "";
    case "questions": return subsAnswered(question.questions ?? [], value);
    default: return typeof value === "string" && valueOk(question.input as "month" | "date" | "time" | "number" | "text", value);
  }
}

export const isEmpty = (value: unknown) =>
  value === undefined || value === null || value === "" || (Array.isArray(value) && value.length === 0)
  || (typeof value === "object" && !Array.isArray(value) && Object.keys(value as object).length === 0);

/** 交回服务端的值：金额行规范成两位小数、只带填了的；数字去空白；子题只带答了的。 */
export function toSend(question: GuideQuestion, value: unknown): unknown {
  if (question.input === "amounts" || question.input === "split") return rowsToSend((value ?? []) as AmountRow[]);
  if (question.input === "number" && typeof value === "string") return value.trim();
  if (question.input === "questions" && value && typeof value === "object") {
    const given = value as Record<string, unknown>;
    const hidden = new Set((question.questions ?? []).filter((sub) => !subApplies(sub, given)).map((sub) => sub.key));
    return Object.fromEntries(Object.entries(given).filter(([key, v]) => !isEmpty(v) && !hidden.has(key)));
  }
  return value;
}

/** 一题开头的值：答过的（服务端带回的 value），或只有一项可答时服务端给的 prefill；后台推荐（preselected）只在选项上标「推荐」，不预选、点了才算（用户口径 11-16）。 */
export function initialValue(question: GuideQuestion): unknown {
  if (!isEmpty(question.value)) return question.value;
  return question.prefill;
}

// ── 单据复核的格 ─────────────────────────────────────────────────────────────────────────────────────
export const HEAD_FIELDS = ["doc_no", "party_name", "party_tax", "party_branch", "date", "due_date", "subtotal", "vat", "total"] as const;
export const LINE_FIELDS = ["description", "qty", "unit", "unit_price", "amount"] as const;
const ALL_EDITABLE = new Set<string>([...HEAD_FIELDS, ...LINE_FIELDS.map((f) => `lines.*.${f}`)]);

/** 这一格能不能改：行上带了 editable 就照它（明细格写 lines.<行>.<列> 或 lines.*.<列>）；没带按 review.EDITABLE。 */
export function canEdit(row: DocRow, field: string): boolean {
  const line = /^lines\.(\d+)\.(\w+)$/.exec(field);
  const wild = line ? `lines.*.${line[2]}` : field;
  if (row.editable) return row.editable.includes(field) || row.editable.includes(wild);
  return ALL_EDITABLE.has(wild);
}

/** 一格此刻的值（表头或明细）。 */
export function cellValue(face: DocFace, field: string): string {
  const line = /^lines\.(\d+)\.(\w+)$/.exec(field);
  if (line) return String((face.lines[Number(line[1])] as Record<string, string> | undefined)?.[line[2]] ?? "");
  return String((face as unknown as Record<string, string>)[field] ?? "");
}

/** 某个键（不给就取第一个）不收的说明：只用服务端翻好的字（text / refused_text），没有就回 ""（不把码给人看）。 */
export function refusedText(view: Pick<GuideView, "refused" | "refused_text">, key?: string): string {
  const keys = key ? [key] : Object.keys(view.refused ?? {});
  for (const k of keys) {
    const found = view.refused?.[k];
    const text = (typeof found === "object" && found ? found.text : "") || view.refused_text?.[k] || "";
    if (text) return text;
  }
  return "";
}
export const isRefused = (view: Pick<GuideView, "refused">, key: string) => !!view.refused?.[key];

/** 还开着、等人答 / 复核（含识别中、等读账套）的引导状态：卡画在对话最后。 */
export const OPEN_RUN: ReadonlySet<string> = new Set(["asking", "reviewing"]);
/** 放了这么久没人动服务端就判失效（同服务端 `guide/run.py` 的 IDLE_MINUTES）：事件里的状态不会因此变，页面按这个算「还开着」。 */
export const GUIDE_IDLE_MS = 120 * 60 * 1000;
/** 点了确定、正在办（``confirmed``）的最多算这么久：办的进程中途没了，状态会一直停在这里，不能一直挡着旧开始卡（同代录交单标记的时限）。 */
export const GUIDE_WORKING_MS = 10 * 60 * 1000;

/** 这次引导此刻开着、等人答（出题 / 复核）。``at``：用户最后一次动它的时刻（毫秒）。 */
export const waitsForAnswer = (status: string, at: number, now: number): boolean => OPEN_RUN.has(status) && now - at < GUIDE_IDLE_MS;

/** 旧的代录开始卡要不要让位：引导卡开着，或点了确定正在办。正在办的也算：代录交单要几秒到几十秒，这期间任务还在准备中，开始卡会趁空冒出来、
 *  列整家公司的待录单，还能点（12-29 D-240）。只管开始卡：别的卡（「需要处理」框、补问、继续、允许）里有要人答的，不能跟着等。 */
export const startCardStepsAside = (status: string, at: number, now: number): boolean =>
  waitsForAnswer(status, at, now) || (status === "confirmed" && now - at < GUIDE_WORKING_MS);

/** 每次引导该排在哪条消息前面（纯函数）："" = 排在末尾（所有消息之后）。
 *  引导式一步接一步往下走（12-03 录制：识别结果的复核卡排在上传消息上面，要往上翻）：
 *  - 开着的（asking / reviewing）一律排在末尾：要人操作的卡永远在最下面，后来的上传、CC 的说明都在它上面；
 *  - 已结束的按用户最后一次动它的时刻（actedAt：作答、确定、取消……，后台推进不算）排在那之后的第一条消息前面，没有 actedAt
 *    （旧事件）回落开始时刻。后台完成的旧卡（11-26：待处理确定时先开销售引导、再把待处理标完成）按它最后一次被人点的时刻排，
 *    仍在新开的那张上面。 */
export function guidePlacement(runs: readonly { run: string; startedAt: string; actedAt?: string; status?: string }[],
  messages: readonly { id: string; createdAt?: Date }[]): Map<string, string> {
  const out = new Map<string, string>();
  for (const run of runs) {
    if (run.status && OPEN_RUN.has(run.status)) {
      out.set(run.run, "");
      continue;
    }
    const moment = run.actedAt || run.startedAt;
    const at = moment ? new Date(moment).getTime() : Number.POSITIVE_INFINITY;
    const next = messages.find((m) => (m.createdAt?.getTime() ?? 0) > at);
    out.set(run.run, next?.id ?? "");
  }
  return out;
}
