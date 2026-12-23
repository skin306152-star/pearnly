// 代录对话里每张单此刻的状态：只认单据步骤（operator_document，服务端按任务记录投影，结果与进度都随任务变）这一处。
// 引导结果卡、写入计划卡说到同一张单时跟着它变，不各记各的（12-23 真机：停止后点继续录成了，步骤是「已录入」，下面的结果卡仍是「失败」）。
import { reportCaught } from "./caught";
import type { ToolResultPayload } from "./managed-agents/reducer";

const DOCUMENT = "operator_document";
type Part = { type?: string; toolName?: string; toolCallId?: string; args?: unknown; result?: unknown };
type Messages = readonly { readonly content: unknown }[];

function documentParts(messages: Messages): Part[] {
  return messages.flatMap((message) => (Array.isArray(message.content) ? (message.content as Part[]) : []))
    .filter((part) => part?.type === "tool-call" && part.toolName === DOCUMENT);
}

const textOf = (result: unknown): string =>
  (result && typeof result === "object" && "text" in result ? String((result as ToolResultPayload).text ?? "") : "");

/** 单据状态的指纹：哪张有了新结论、或又排上了，它就变。对话消息条数不行：收尾那句是换掉旧的、并在同一条消息里，条数不变。 */
export function operatorDocsKey(messages: Messages, progress?: ReadonlyMap<string, { id?: string }>): string {
  return documentParts(messages)
    .map((part) => [part.toolCallId ?? "", textOf(part.result), progress?.get(part.toolCallId ?? "")?.id ?? ""].join("|")).join("\n");
}

/** 已写进账本的单 → 单号（没有单号的空串）。 */
export function enteredDocs(messages: Messages): Map<string, string> {
  const out = new Map<string, string>();
  for (const part of documentParts(messages)) {
    const id = String((part.args as { doc_id?: unknown } | undefined)?.doc_id ?? "");
    const text = textOf(part.result);
    if (!id || !text.startsWith("{")) continue;
    try {
      const read = JSON.parse(text) as { state?: string; docnum?: string };
      if (read.state === "saved") out.set(id, String(read.docnum ?? ""));
    } catch (error) {
      reportCaught(error, "operator-docs");  // 读不出的这张跳过，写入计划卡照原来的说
    }
  }
  return out;
}
