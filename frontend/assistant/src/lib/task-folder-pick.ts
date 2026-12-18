// 定时任务表单「文件夹」格的「在电脑上选择」（用户 12-18：任何路径由用户自定义选择添加）：在放票那台电脑的 CC 桌面版里
// 弹原生选择框，复用公司页同一个桥方法 pick_folder（lib/desktop.ts，CC 桌面版 1.6.0 起，特性 company_folders）——
// 选的在已授权的文件夹里就复用它并记相对路径（任意深度），不在就登记成新的授权文件夹并当场快速同步给服务端。
// 页面不传路径、桥也不收；拒绝的情形（整块盘、系统位置、CC 程序文件夹、包含已授权的文件夹、到上限）与提示都由桌面版给。
//
// 这里只放与界面无关的判断和时序（tests/test_cc_task_folder_pick.py 用 node 跑）：
//   canPickHere   — 这台电脑能不能给这条任务点选：新授权的文件夹记在本机主成员下（companion desktop_settings.main_member），
//                   主成员必须正是这条任务能用的读者，否则选完保存必被 root_invalid 拒——判不准就不出按钮；
//   matchPicked   — 桥回的绑定对上表单选项里的哪台电脑、哪个根目录（服务端已认）；
//   pickTaskFolder / confirmPicked — 选完立即重取选项并选中；服务端还没认（快速同步没送达）时隔几秒再取，
//                   仍没有就告诉这一格；保存前再取一次确认。

import type { DesktopMember, FolderBinding, PickResult } from "@/lib/desktop";
import { folderValue } from "@/lib/folder-value";
import { withReport } from "@/lib/caught";

export type PickRoot = { id: string; label: string; folders?: string[] };
export type PickReader = { connection: string; reader?: string; label: string; adapter?: string; roots?: PickRoot[] };
export type PickMember = Pick<DesktopMember, "kind" | "channel">;

const readerRef = (r: Pick<PickReader, "reader" | "connection">) => r.reader || r.connection;

/** 这台电脑能不能在这条任务的表单里点选文件夹。members：桌面版 state().members；readers：表单选项里这条任务能用的读者；
 *  deviceName：本机电脑名（读者的 label 就是电脑同步文件夹时报的电脑名）。
 *  主成员 = 本机 Cowork 通道里第一个 Express 成员，没有就是第一个成员（同 companion main_member）：
 *  - 恰好一个 Express 成员：它就是主成员；本机要以 Express 读者出现在这条任务里（MR.ERP 任务可借同一工作空间的 Express 池）；
 *  - 没有 Express 成员、只有一个成员：它就是主成员；本机出现在读者里即可；
 *  - 其余（两个以上 Express 成员，或多个只读文件夹的成员）：认不出新文件夹会记到哪条连接下，不出按钮。 */
export function canPickHere(members: readonly PickMember[] | null | undefined, readers: readonly PickReader[], deviceName = ""): boolean {
  if (!members || !deviceName) return false;
  const cowork = members.filter((m) => (m.channel || "cowork") === "cowork");
  const express = cowork.filter((m) => (m.kind || "express") === "express");
  const mine = readers.filter((r) => r.label === deviceName);
  if (express.length === 1) return mine.some((r) => (r.adapter || "") === "express");
  if (express.length === 0 && cowork.length === 1) return mine.length > 0;
  return false;
}

export type Matched = { value: string; label: string };

/** 绑定对上的选项（服务端已收到这台电脑的这个根目录）；对不上回 null。同一路径在几台电脑上根目录编号相同，按电脑名再分。
 *  many：表单里不止一台电脑有文件夹，显示名前面带电脑名（同下拉其余各项）。 */
export function matchPicked(binding: FolderBinding, readers: readonly PickReader[], many = false): Matched | null {
  const found = readers.filter((r) => r.connection === binding.reader && (r.roots || []).some((x) => x.id === binding.root_id));
  const reader = found.find((r) => r.label === binding.device) ?? (found.length === 1 ? found[0] : undefined);
  const root = reader?.roots?.find((x) => x.id === binding.root_id);
  if (!reader || !root) return null;
  const path = [root.label.replace(/\\+$/, ""), binding.folder].filter(Boolean).join("\\");
  return { value: folderValue(readerRef(reader), root.id, binding.folder), label: (many ? `${reader.label} · ` : "") + path };
}

/** 服务端还没认时摆在下拉里的那一项：值只带成员连接（服务端按根目录认电脑），显示名用桥给的。 */
export function provisional(binding: FolderBinding): Matched {
  return { value: folderValue(binding.reader, binding.root_id, binding.folder), label: binding.label };
}

/** 服务端还没认时再取选项的间隔（毫秒）：桥加了新文件夹后已唤醒下一轮完整同步，几秒内就到；都没到就提示这一格。 */
export const RECHECK_MS = [3000, 5000] as const;

export type PickOutcome =
  | { kind: "cancelled" }
  | { kind: "failed"; message: string }
  | { kind: "picked"; binding: FolderBinding; option: Matched; confirmed: boolean };

type Deps = {
  pick: () => Promise<PickResult | null>;
  /** 重取表单选项（同 folder_intake.api.options），回这条任务能用的读者；取不到回 null。 */
  reload: () => Promise<readonly PickReader[] | null>;
  many?: (readers: readonly PickReader[]) => boolean;
  wait?: (ms: number) => Promise<void>;
  /** 每次取到结果都告诉界面（先摆出临时项，确认了再换成正式项）。 */
  progress?: (outcome: Extract<PickOutcome, { kind: "picked" }>) => void;
};

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

/** 重取一次选项并对上绑定。 */
export async function confirmPicked(binding: FolderBinding, deps: Pick<Deps, "reload" | "many">): Promise<Matched | null> {
  // 取不到选项（断网等）当作还没认：报给错误上报，这一格照旧提示、保存前再确认
  const readers = await deps.reload().catch(withReport(() => null, "task-folder-pick"));
  if (!readers) return null;
  return matchPicked(binding, readers, deps.many?.(readers) ?? false);
}

/** 弹选择框 → 立即重取选项并选中；服务端还没认就按 RECHECK_MS 再取，最后一次的结果（confirmed）交界面决定是否提示。 */
export async function pickTaskFolder(deps: Deps): Promise<PickOutcome> {
  const result = await deps.pick();
  if (!result || (!result.ok && result.cancelled)) return { kind: "cancelled" };
  if (!result.ok) return { kind: "failed", message: result.message };
  const binding = result.binding;
  const wait = deps.wait ?? sleep;
  let option = await confirmPicked(binding, deps);
  if (option) return { kind: "picked", binding, option, confirmed: true };
  deps.progress?.({ kind: "picked", binding, option: provisional(binding), confirmed: false });
  for (const ms of RECHECK_MS) {
    await wait(ms);
    option = await confirmPicked(binding, deps);
    if (option) return { kind: "picked", binding, option, confirmed: true };
  }
  return { kind: "picked", binding, option: provisional(binding), confirmed: false };
}
