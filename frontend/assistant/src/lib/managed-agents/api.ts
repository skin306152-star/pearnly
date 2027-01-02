// 对话页用到的全部接口（`pearnly_core.assistant.api`）。会话归属、工具执行都在服务端判定。

import { get, post, upload, type UploadProgress } from "@/lib/frappe";
import type { FeedEvent, RunStatus, SessionSummary, ToolRunStatus } from "./events";
import { listMode, type ListMode } from "./list-mode";

/** 引擎事件，整段回放与增量补拉都按时间并入本站的提醒（pearnly.notice）。要了状态（status）才带 run（读不到也没有）。 */
/** partial：服务端这次没读到引擎（增量补拉时「列出事件」出错，sessions.events），这页只有本站提醒——不是「没有新事件」。 */
export type EventsPage = { events: FeedEvent[]; full: boolean; partial?: boolean; run?: RunStatus };

/** 侧栏一行。产品有公司分组（Cowork，ADR-020）时多三项：project 所属公司（"" = 最近）、period 处理月份（YYYY-MM，"" = 不指定）、
 *  scope 分店号（5 位，"" = 不指定）；旧服务端、没有公司分组的产品没有这三项。 */
export type ListedSession = SessionSummary & { project?: string; period?: string; scope?: string; mode?: ListMode; task?: string;
  /** 本对话业务（输入框上方的业务菜单，lib/business.ts）："" = 没选 */
  business?: string;
  /** 选业务的时刻（RFC3339；"" = 从会话开头算） */
  business_at?: string };

/** groups：按公司分组的第一页才有，还有更多的公司 → 它的游标（"" = 这家从头翻）。ordered：同在第一页，组里手排过、按手排一并
 *  给的对话编号（不是各组最新的那几条，list-sync.ts 核对时不按它们算各组翻到哪儿）。 */
export type SessionPage = {
  sessions: ListedSession[];
  nextCursor: string | null;
  runs?: Record<string, RunStatus>;
  groups?: Record<string, string>;
  ordered?: string[];
};

/** 侧栏一页（服务端 sessions.listing）：after 是上一页给的 nextCursor，空表示第一页（含全部置顶的）。
 *  check：侧栏以为还在回复的对话，服务端各读一次此刻的运行状态放进 runs（不给就不读）。
 *  两种模式列同一批对话（用户 11-07「两模式侧栏一致」；11-08 生产：代录的那段在对话模式下看不到，用户以为记录丢了）：模式只定新建哪种。 */
export function listSessions(after?: string, check: readonly string[] = []): Promise<SessionPage> {
  return get("listing", { after, check: check.length ? check.join(",") : undefined });
}

/** 按公司分组的侧栏（grouped=1）。不给 group：第一页（全部置顶 + 最近一页 + 每家公司最新几条，groups 给还有更多的公司）；
 *  给 group（"" = 最近，或公司编号）：只翻那一组，after 是那一组的游标。 */
export function listGrouped(page: { group?: string; after?: string; check?: readonly string[] } = {}): Promise<SessionPage> {
  const check = page.check ?? [];
  return get("listing", {
    grouped: 1,
    group: page.group,
    after: page.group === undefined ? undefined : (page.after ?? ""),
    check: check.length ? check.join(",") : undefined,
  });
}

/** 一段对话挂在哪：公司、处理月份、分店（都可以是 ""）。 */
export type Filing = { project: string; period: string; scope: string };

/** 新对话；filing：开在哪家公司、处理哪个月、哪个分店（公司已被删时服务端照常建在最近，月份分店随之丢弃）。
 *  mode = operator：代录会话（服务端在同一事务里建代录任务并互相指上；产品不允许代录就拒，不悄悄建成直写）。
 *  ledger：新建页选的本对话账套（getLedgerOptions 列的那几本；不给服务端照函数算）；picked：它是人点的，不是照默认摆上的（D-315）。 */
export function createSession(filing?: Partial<Filing>, mode: ListMode = "chat", ledger = "", picked = false): Promise<ListedSession> {
  const operator = mode === "operator" ? { mode } : {};
  if (!filing?.project) return post("create", operator);
  return post("create", {
    project: filing.project,
    ...(filing.period ? { period: filing.period } : {}),
    ...(filing.scope ? { scope: filing.scope } : {}),
    ...(ledger ? { ledger, ...(picked ? { ledger_picked: 1 } : {}) } : {}),
    ...operator,
  });
}

/** 改对话的处理月份、分店（project 是它现在的公司，服务端核对：不同即拒绝——对话不能换公司）。不改置顶、不改最后活动时间。
 *  ledger：本对话账套（右栏「ชุดบัญชี」选的，要在这家这个月可选的里）；不给时服务端保留选过的那本或按新月份重算，回包带 ledger。 */
export function moveSession(sessionId: string, filing: Filing, ledger?: string): Promise<ListedSession & { project?: string; ledger?: string }> {
  return post("move", { session_id: sessionId, project: filing.project, period: filing.period, scope: filing.scope,
    ...(ledger ? { ledger } : {}) });
}

/** 还没挂公司的对话挂上用户刚选的那家（只能挂一次）；refused 时 reason 是原因码。 */
export function fileFirst(sessionId: string, project: string, period: string): Promise<{ status: string; reason?: string; project?: string; period?: string }> {
  return post("file_first", { session_id: sessionId, project, period });
}

/** 本对话账套的一项（服务端 pearnly_core.assistant.ledger，编号由产品给、页面不拆）：covers = 覆盖这个月。 */
export type LedgerOption = { id: string; label: string; covers: boolean };
/** 右栏账套下拉（GET，只读）：current 是本对话账套的编号（"" = 未定）；这家没有本对话账套时 options 为空。 */
/** status：set 已定 / needed 没定 / none 这家这个月一本可选的都没有（12-05，text 是服务端翻好的「没有账套」）；旧服务端没有。 */
export type LedgerView = { current: string; options: LedgerOption[]; status?: "set" | "needed" | "none" | ""; text?: string;
  /** current 是系统按月份自动摆上的，没人选过（D-315）；旧服务端没有。 */
  placed?: boolean };

export function getLedgers(sessionId: string): Promise<LedgerView> {
  return get("ledgers", { session_id: sessionId });
}

/** 新建页（还没有会话）的账套行（GET，只读）：这家这个月（该分店）的默认与可选；这家没有本对话账套时 options 为空。
 *  mode：代录模式的不出不能代录的账套（云端 Express，12-22）。 */
export type LedgerOffer = { default: string; options: LedgerOption[] };

export function getLedgerOptions(filing: Filing, mode?: "operator"): Promise<LedgerOffer> {
  return get("ledger_options", { project: filing.project, period: filing.period || undefined, scope: filing.scope || undefined, mode });
}

export function getSession(id: string): Promise<SessionSummary> {
  return get("get", { session_id: id });
}

export async function renameSession(id: string, title: string): Promise<void> {
  await post("rename", { session_id: id, title });
}

export async function starSession(id: string, starred: boolean): Promise<void> {
  await post("star", { session_id: id, starred: starred ? 1 : 0 });
}

export async function archiveSession(id: string): Promise<void> {
  await post("archive", { session_id: id });
}

export async function deleteSession(id: string): Promise<void> {
  await post("delete", { session_id: id });
}

/** 这段对话的提醒看过了（侧栏圆点消失；服务端记 seen）。 */
export async function markNoticesSeen(id: string): Promise<void> {
  await post("notices_seen", { session_id: id });
}

/** 不带 after：整段历史；带 after：只要它之后的新事件（锚点丢了服务端会退回整段，full=true）。
 *  status：顺带要一份此刻的运行状态（多读一次引擎状态，只在重放、回到前台、重连这些时刻要）。 */
export function listEvents(id: string, after?: string, status = false): Promise<EventsPage> {
  return get("events", { session_id: id, after, status: status ? 1 : undefined });
}

/** 发出的回应：``handed_to_guide`` 是这条消息带的票已交给那张引导卡、没交给模型（12-04 B2：不会有回复）。 */
export type SendReply = { user_turn?: number; handed_to_guide?: string } | null;

export async function sendMessage(id: string, text: string): Promise<SendReply> {
  return (await post<SendReply>("send", { session_id: id, text })) ?? null;
}

/** 点「允许 / 拒绝」的回应（通用提问卡片 ask_user 的作答也走这里：「允许」项带 answers，按题目顺序 [{labels, other?, skipped?}]）：runs 是其中本站拦下的调用此刻在本站的状态（服务端 sessions.confirm；已作废、已执行的不再转给引擎，
 *  照这里的状态定下卡片）。旧服务端没有 runs。 */
export type ConfirmReply = { confirmed?: number; runs?: Record<string, ToolRunStatus> } | null;

export function confirmTools(
  id: string,
  confirmations: Array<{ tool_use_id: string; result: "allow" | "deny"; deny_message?: string; answers?: unknown }>,
): Promise<ConfirmReply> {
  return post<ConfirmReply>("confirm", { session_id: id, confirmations: JSON.stringify(confirmations) });
}

export async function interruptSession(id: string): Promise<void> {
  await post("interrupt", { session_id: id });
}

/** 提醒服务端执行一次自定义工具调用；工具名和参数服务端自己从会话里读，不由浏览器给。
 *  回 awaiting_approval：改共用设置的工具要用户先点「允许」（服务端拦下，答复走 confirm）。 */
export type ToolRunReply = {
  status: string;
  ask?: string;
  preview?: Array<{ field: string; before: string; after: string }>;
  /** 问句下面那一行事实（这一步会动到哪家公司、哪本账套；服务端有才给） */
  note?: string;
};

export async function runTool(id: string, toolUseId: string): Promise<ToolRunReply> {
  const out = await post<Partial<ToolRunReply>>("run_tool", { session_id: id, tool_use_id: toolUseId });
  return { status: out?.status ?? "", ask: out?.ask, preview: out?.preview, ...(out?.note ? { note: out.note } : {}) };
}

/** 上传结果；PDF 读得出页数时带 pages（对话里附件卡片的「PDF · N 页」）。 */
export type UploadedFile = {
  fileId: string; filename: string; mountPath: string; size_bytes: number; pages?: number;
  /** 代录会话：这一份在会话挂的任务上记了一行「待发送」（任务号）；发出后才交识别 */
  task?: string;
};

export type SessionFile = {
  id: string;
  filename: string;
  size_bytes: number;
  mime_type: string;
  downloadable: boolean;
  created_at: string;
  kind: "upload" | "output";
  /** 附件是 PDF 且读得出页数时有（服务端按本站留存的那份读） */
  pages?: number;
};

/** 附件：传到本站，服务端校验后存进会话（HEIC 照片会转成 JPEG）。 */
export function uploadFile(id: string, file: File, onProgress?: UploadProgress): Promise<UploadedFile> {
  return upload("upload", { session_id: id }, file, onProgress);
}

/** 叫人判据（C-4）：这台设备此刻在看哪段对话、看不看得见（pearnly_core.assistant.attention.seen）。 */
export function attentionSeen(sessionId: string, visible: boolean, device: string): Promise<unknown> {
  return post("attention_seen", { session_id: sessionId, visible: visible ? 1 : 0, device });
}

/** 输入框里移除了还没发出的附件：服务端删掉留存的这份，代录会话另删那一行「待发送」（不识别、不扣费）。 */
export function dropUpload(id: string, fileId: string): Promise<{ dropped: boolean }> {
  return post("drop_upload", { session_id: id, file_id: fileId });
}

export function listSessionFiles(id: string): Promise<SessionFile[]> {
  return get("session_files", { session_id: id });
}

/** Word 文档预览里的一段文字或一张图（服务端 `docx_preview` 读出的纯数据：没有链接地址，图片只有 data: 地址）。 */
export type DocRun =
  | { text: string; bold?: boolean; italic?: boolean; underline?: boolean; strike?: boolean; sup?: boolean; sub?: boolean; link?: boolean }
  | { image: string; width?: number; height?: number };

export type DocCell = { blocks: DocBlock[]; colspan?: number; rowspan?: number };

export type DocBlock =
  | {
      type: "paragraph";
      runs: DocRun[];
      style?: "h1" | "h2" | "h3" | "h4" | "h5" | "h6" | "title" | "subtitle";
      align?: "center" | "right" | "justify";
      list?: { level: number; marker: string };
    }
  | { type: "table"; rows: Array<{ cells: DocCell[]; header?: boolean }> };

export type FilePreview =
  | { type: "sheets"; sheets: Array<{ name: string; rows: string[][] }> }
  | { type: "document"; blocks: DocBlock[] }
  | { type: "pdf"; pages: number }
  | { type: "none" };

/** 结果文件的结构化预览：Excel 表格、Word 文档；其余类型或读不出是 none（页面给下载）。 */
export function previewFile(id: string, fileId: string): Promise<FilePreview> {
  return get("preview", { session_id: id, file_id: fileId });
}

/** PDF 的一页画成的图（服务端 files.page_image）：thumb = 附件卡片缩略图（第一页），page = 手机上的整页预览。
 *  同一个文件编号的内容不变，服务端给私有缓存头，浏览器同一张只取一次。 */
export function pageUrl(id: string, fileId: string, page: number, size: "thumb" | "page"): string {
  const query = new URLSearchParams({ session_id: id, file_id: fileId, page: String(page), size });
  return `/api/method/pearnly_core.assistant.api.page_image?${query}`;
}

/** 结果文件（与用户发的附件）的地址。inline 只对图片、PDF 生效，其余类型服务端一律按下载给出。 */
export function fileUrl(id: string, fileId: string, inline = false): string {
  const query = new URLSearchParams({ session_id: id, file_id: fileId, inline: inline ? "1" : "0" });
  return `/api/method/pearnly_core.assistant.api.download?${query}`;
}
