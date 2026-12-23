
// Wires Managed Agents into assistant-ui. Two layers:
//
//   useRemoteThreadListRuntime — the sidebar. Its adapter is the Managed
//     Agents session list (session-list-adapter.ts), so the thread list IS
//     the session list: no database, no id mapping (thread id = session id).
//
//   useSessionThreadRuntime — one per open thread, mounted by the runtime
//     hook. It reads the active session id off assistant-ui's own state,
//     grabs that session's controller (replay + live tail + actions), and
//     hands its folded event log to useExternalStoreRuntime. A brand-new
//     chat has no session yet: the composer still works, and the first send
//     creates the session through initialize().
//
// 代录会话（方案 cc-unified-plan 14：代录任务就是一段会话）用的也是这一份：同一个 thread、runtime、停止键与 Esc（发 interrupt，服务端
// 记成任务控制 stop）、同一套附件组件和上传路径（2026-11-06「选中就上传」：选中、拖进、粘贴就传进会话，服务端同时交给会话挂的任务
// 识别，输入框那一项显示上传中、识别中；发出后附件在这条消息里，CC 读得到，只放附件不打字也发得出）。只差一处：代录模式下的
// 新对话没选公司、月份时发不出（同直写选公司的下巴，任务必填），发出去建的是代录会话（sessions.create 的 mode=operator）。

import {
  AssistantRuntimeProvider,
  useAui,
  useAuiState,
  useExternalStoreRuntime,
  useRemoteThreadListRuntime,
  type AppendMessage,
  type ThreadMessageLike,
} from "@assistant-ui/react";
import { createContext, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { noticesShown } from "./activity";
import { createAttachmentAdapter, filesToSend } from "./attachments";
import { companyFirst } from "../company-first";
import { ensureSessionOf } from "./ensure-session";
import { beginPendingText, clearPending, pendingShownAs } from "./pending-send";
import { watchList } from "./list-sync";
import { NewChatSend } from "./new-chat-send";
import { createSendQueue } from "./send-queue";
import { attemptSend, attemptStop, clearStopFailure, type ComposerLike, noteRefusedFile, noteUnavailable, sendLanded } from "./send-failure";
import { isStopping } from "./progress";
import { registerStop } from "./stop-run";
import { sessionListAdapter } from "./session-list-adapter";
import {
  getSessionController,
  type ControllerSnapshot,
  type SessionController,
} from "./session-controller";
import { holdsSends, initialProjection, isBusy, withNotices } from "./reducer";
import { loadProfile } from "@/lib/profile";
import { useListMode, useSessionTask } from "./list-mode";
import { useProjects } from "./projects";
import { opening, useOpening } from "@/lib/opening";
import { loadToolLabels } from "@/lib/tool-labels";
import { runningTurn, type OpenState } from "@/lib/follow-scroll";
import { floatingAsk } from "@/lib/approval-card";
import { answerAskByText } from "@/lib/ask-reply";
import { offersRecord } from "@/lib/record-reply";

// ------------------------------------------------------------- state hookup
const EMPTY: ControllerSnapshot = {
  ...initialProjection(),
  isLoaded: true,
  isTailing: false,
  tailLost: false,
  transportError: null,
  stalled: false,
  isSynced: true,
};
const subscribeNothing = () => () => {};
const getEmpty = () => EMPTY;

function useControllerSnapshot(controller: SessionController | null): ControllerSnapshot {
  return useSyncExternalStore(
    controller ? controller.subscribe : subscribeNothing,
    controller ? controller.getSnapshot : getEmpty,
    getEmpty,
  );
}

function textOf(message: AppendMessage): string {
  return message.content
    .filter((p) => p.type === "text")
    .map((p) => (p as { text: string }).text)
    .join("\n")
    .trim();
}

// ------------------------------------------------------- per-thread runtime
function useSessionThreadRuntime() {
  const aui = useAui();
  // externalId is the session id for an initialized thread; a new chat has
  // neither until its first send creates the session.
  const sessionId = useAuiState((s) => s.threadListItem.externalId ?? s.threadListItem.remoteId);

  const controller = sessionId ? getSessionController(sessionId) : null;
  const snapshot = useControllerSnapshot(controller);

  // Attach while this thread is the one on screen: replay history and open
  // the live tail. The cleanup detaches when the thread goes to the
  // background (this hook instance stays MOUNTED for background threads, so
  // the gate is isMain, not unmount) — browsers cap concurrent connections
  // per origin, and a tail per visited session would exhaust the cap after
  // a few threads. The controller (and its folded state) stays warm in the
  // registry; attach() re-replays on return, so nothing emitted while
  // detached is lost.
  const isActive = useAuiState((s) => s.threads.mainThreadId === s.threadListItem.id);
  useEffect(() => {
    if (!controller || !isActive) return;
    controller.attach();
    return () => controller.detach();
  }, [controller, isActive]);

  // 当前对话里显示出了新的提醒（推送、补拉、整段回放带回来的都算）：交给 activity 告诉服务端看过了
  const lastNotice = snapshot.notices.at(-1)?.id;
  useEffect(() => {
    if (isActive && sessionId && lastNotice) noticesShown(sessionId, lastNotice);
  }, [isActive, sessionId, lastNotice]);

  /** Resolve the session id, creating the session for a brand-new chat（本页刚建的标成历史为空，加附件时建的也算，ensure-session.ts）. */
  const ensureSession = useMemo(
    () => (): Promise<string> => ensureSessionOf(aui.threadListItem(), getSessionController),
    [aui],
  );

  // 选中的文件当场被拒收（超限、空的、类型不收）：原因写在这段对话输入框上方那一行（send-failure.ts）
  const threadId = useAuiState((s) => s.threadListItem.id);
  const threadNow = useRef(threadId);
  threadNow.current = threadId;
  const sessionNow = useRef<string | null>(null);
  sessionNow.current = sessionId ?? null;
  const attachments = useMemo(
    () => createAttachmentAdapter(ensureSession, (message) => noteRefusedFile(threadNow.current, message), opening,
      () => companyFirst(threadNow.current, sessionNow.current)),
    [ensureSession],
  );
  // 链接 / 通知正在打开某段对话（lib/opening.ts）：切到那里之前输入框不可用，加附件、发送都不落进眼前这段
  const held = useOpening((s) => s.token !== 0);
  // 代录会话（已建的挂着任务；新对话看此刻的模式）：附件同直写（服务端交任务识别），只是新对话要先选好公司、月份
  const task = useSessionTask(sessionId);
  const operatorMode = useListMode((s) => s.mode === "operator");
  const operator = sessionId ? !!task : operatorMode;
  // 代录的新对话：公司、月份（产品有月份时）都选了才发得出
  const draftReady = useProjects((s) => !!s.draft.project && (!s.period || !!s.draft.period));

  // 新对话第一条：建会话期间也算在跑（停止键、不能再发），这段对话自己的，不看别的对话（new-chat-send.ts）
  const [newChat] = useState(() => new NewChatSend());
  const creating = useSyncExternalStore(newChat.subscribe, newChat.isSending, newChat.isSending);

  // 本站提醒卡片在这里才并进对话（reducer.withNotices）：发送、批准、回复完成通知都只看引擎消息。
  const messages = useMemo(() => withNotices(snapshot.messages, snapshot.notices), [snapshot.messages, snapshot.notices]);

  // 发送没成功时原因记在这段对话上，字和附件放回这段对话的输入框（send-failure.ts）
  const composer = useRef<ComposerLike | null>(null);
  // 本站还开不了 CC 对话（没配 CC 等，外壳启动数据 assistant_unavailable）：还没有会话的新对话一打开就把原因写在输入框上方，
  // 同发了第一条被拒时那一行（send-failure.ts）
  useEffect(() => {
    if (controller) return;
    let live = true;
    void loadProfile().then(
      (profile) => {
        if (live && profile.assistant_unavailable) noteUnavailable(threadId, profile.assistant_unavailable);
      },
      () => {},
    );
    return () => {
      live = false;
    };
  }, [controller, threadId]);
  // 停止没成功之后这一轮自己结束了（联网后回复给完、别处停了）：那行原因不再留着
  const running = isBusy(snapshot) || creating;
  const asking = !!floatingAsk(snapshot.messages);
  useEffect(() => {
    if (!running) clearStopFailure(threadId);
  }, [running, threadId]);
  // 回复中先打下一句：输入框的发送先进排队，在忙时排着、本轮结束自动发、可撤回（批 A ⑤，send-queue.ts）
  const onNewRef = useRef<((message: AppendMessage) => Promise<void>) | null>(null);
  // 回复进行中只说一句「停」：当按了停止键（说停就停，stop-words.ts）
  const sendQueue = useMemo(
    () => createSendQueue((message) => onNewRef.current?.(message) ?? Promise.resolve(), () => void stop.current()),
    [],
  );
  useSyncExternalStore(sendQueue.subscribe, () => sendQueue.adapter.items);
  // 只有模型这边有活在走、或新对话还在建会话才排着；卡片挂着等用户时打的话当场发（reducer.holdsSends）
  const holding = holdsSends(snapshot) || creating;
  useEffect(() => {
    sendQueue.setBusy(holding);
  }, [sendQueue, holding]);

  // 发出一条（输入框发送、排队的那句轮到时都走这里，send-queue.ts）
  const onNew = async (message: AppendMessage) => {
    // 提问卡浮在输入框上方时直接打字（只有字）：交当前这题的「其他」，不当消息发出（lib/ask-reply.ts，照 Claude）
    if (!message.attachments?.length && answerAskByText(sessionId ?? null, textOf(message))) return;
    // 按「还没有用户消息」判断首条：先加附件时会话在上传那一刻就建好了，按「有没有会话」判断会漏掉取标题，
    // 侧栏一直是「新对话」（2026-10-10 测试）。
    const isFirst = !snapshot.messages.some((m) => m.role === "user");
    const text = textOf(message);
    // 按下发送立刻出现气泡（新对话要先建会话，约 1 秒）；真正的气泡放进对话、并且画出来了才撤（thread.tsx 的
    // PendingSendBubble），不会两个都在，也不会两个都不在。发送请求结束时（至少一次往返，早已画出）兜底撤掉。
    beginPendingText(text);
    // 建会话或发出没成功（没设置 CC、没有权限、断网、服务端出错）：组件库不接这个错、也不放回输入框。attemptSend 把原因写在
    // 输入框上方、没发出去的字和附件放回输入框，不抛出（send-failure.ts）；临时气泡与「思考中」由下面 finally 撤掉
    // （已有对话的乐观气泡会话控制器已撤回）。
    const restore = { composer: composer.current, text, attachments: message.attachments };
    let ok = false;
    try {
      ok = await attemptSend(threadId, restore, async (sent) => {
        // 有附件没传上（发送时已重传过一次）：整条不发，先于建会话、发出（attachments.ts 的 filesToSend）
        const files = filesToSend(message.attachments);
        const send = async (id: string) => {
          await getSessionController(id).sendMessage(text, files, pendingShownAs);
          sent();
        };
        // 还没有会话（新对话、没先加附件）：建会话期间就是在跑，期间点停止就在发出后打断（new-chat-send.ts）。打断没成功
        // 同停止键：只写原因（attemptStop），消息已发出，不当发送失败、不放回输入框（第 10 轮 E30）
        if (controller) await send(await ensureSession());
        // 新对话：会话是这一下刚建的，历史本来是空的——第一句不等整段补拉就发（批 A ②，ensureSession 里标 created）
        else await newChat.run(ensureSession, send, async (id) => {
          await attemptStop(threadId, () => getSessionController(id).interrupt());
        });
      });
    } finally {
      clearPending();
    }
    if (!ok) return;
    // 会话由我们自己建（initialize 在发送前），组件库「首轮结束后取标题」的钩子不会触发；
    // 这里自己取：先是首条消息（服务端的临时标题），第一轮结束后服务端起好主题标题推过来，侧栏就地换上（list-sync.ts）。
    if (isFirst) void aui.threadListItem().generateTitle();
  };
  onNewRef.current = onNew;

  const runtime = useExternalStoreRuntime<ThreadMessageLike>({
    // Cast is safe: the reducer's message model is a structural subset of
    // ThreadMessageLike (see reducer.ts).
    messages: messages as readonly ThreadMessageLike[],
    convertMessage: (m) => m,
    isLoading: !snapshot.isLoaded,
    // Busy = the agent is working, or a gate/custom tool is waiting on us,
    // or a brand-new chat is still creating its session to send the first message.
    // 浮着的提问卡等作答：输入框照 Claude 是发送键（打字即作答），不是停止键
    isRunning: running && !asking,
    isDisabled: snapshot.isDead || held,
    isSendDisabled: operator && !sessionId && !draftReady,
    adapters: { attachments },
    queue: sendQueue.adapter,

    onNew,

    // 不给组件库 onCancel：停止键与 Esc 走 stopRun（stop-run.ts），组件库自己的 cancelRun 会删掉最后那条用户消息、字放回输入框

    // The Allow/Deny click on a gated tool. approvalId is the tool_use
    // event id straight out of session.status_idle{requires_action}.
    onRespondToToolApproval: async ({ approvalId, approved, reason }) => {
      controller?.respondToApproval(approvalId, approved, reason);
    },
  });
  composer.current = runtime.thread.composer;

  // 停止键、输入框里的 Esc（stop-run.ts）：一个真正的打断，不撤消息、不放回输入框。会话还在建：发出后再打断（new-chat-send.ts）。
  // 打断没成功（断网等）：attemptStop 接住，原因写在输入框上方，停止键还在、再点再试（send-failure.ts）
  const stop = useRef<() => Promise<void>>(async () => {});
  stop.current = async () => {
    if (newChat.cancel()) return;
    if (controller) await attemptStop(threadId, () => controller.interrupt());
  };
  useEffect(() => registerStop(threadId, () => stop.current()), [threadId]);
  // 发送请求没回来（断网）、字已放回输入框的那一条，服务端其实收下了（回声晚到）：放回的字与附件撤掉、原因清掉，不再发第二遍
  useEffect(() => controller?.onDelivered((text) => sendLanded(threadId, text)), [controller, threadId]);
  return runtime;
}

// ---------------------------------------------------------------- provider
export function ManagedAgentsRuntimeProvider({ children }: { children: React.ReactNode }) {
  const runtime = useRemoteThreadListRuntime({
    adapter: sessionListAdapter,
    // Each mounted thread gets its own instance of this hook.
    runtimeHook: useSessionThreadRuntime,
  });
  // 侧栏多设备同步（list-sync.ts）：别处的新建、改名、星标、归档、删除随推随并；回到前台、恢复、联网、重连时核对一次
  // 第一页，顺带核对侧栏标着在跑的其他对话（开着的那个由它的会话控制器核对）
  useEffect(() => watchList(() => runtime.threads), [runtime]);
  // 工具名字一开页就取（lib/tool-labels.ts）：重开对话时认卡片要用，打开对话前多半已取回，回复不用等它
  useEffect(() => void loadToolLabels(), []);
  return <AssistantRuntimeProvider runtime={runtime}>{children}</AssistantRuntimeProvider>;
}

// Convenience for components that want the live session state (files
// panel, connection banner) without going through message rendering.
/** 不在对话页运行时里画对话（实操任务页的对话，operator/workspace.tsx）：直接给这段对话的编号（空串 = 还没建）。
 *  不给（undefined）时按组件库当前打开的那段。 */
export const SessionIdOverride = createContext<string | undefined>(undefined);

function useShownSessionId(): string | null {
  const override = useContext(SessionIdOverride);
  const fromThread = useAuiState((s) => s.threadListItem.externalId ?? s.threadListItem.remoteId) ?? null;
  return override !== undefined ? override || null : fromThread;
}

export function useActiveSessionSnapshot(): ControllerSnapshot & { sessionId: string | null } {
  const sessionId = useShownSessionId();
  const controller = sessionId ? getSessionController(sessionId) : null;
  const snapshot = useControllerSnapshot(controller);
  return { ...snapshot, sessionId };
}

const NO_SUBSCRIBE = () => () => {};
/** 代录点了停止、手上这张还没录完（12-23 D-27）：停止键不能再点，状态行写「正在停止」。只取这一个值，回复每来一段不重画输入框。 */
export function useStopping(): boolean {
  const id = useShownSessionId();
  const controller = id ? getSessionController(id) : null;
  return useSyncExternalStore(controller?.subscribe ?? NO_SUBSCRIBE, () => !!controller && isStopping(controller.getSnapshot()));
}

/** 打开对话停在哪儿要用的（thread.tsx 的 useSettleOnOpen、lib/follow-scroll.ts）：这一轮在跑时它的提问的消息编号，状态核对过没有。
 *  两项从会话控制器的同一份快照读（组件库的 thread.isRunning 要等下一次提交才跟上，会和「核对过」错开一拍）；只取这两个值，
 *  回复每来一段不会让整个对话区重画。 */
export function useOpenState(): OpenState {
  const sessionId = useShownSessionId();
  const controller = sessionId ? getSessionController(sessionId) : null;
  const subscribe = controller ? controller.subscribe : subscribeNothing;
  const read = () => (controller ? controller.getSnapshot() : EMPTY);
  const turn = useSyncExternalStore(subscribe, () => runningTurn(isBusy(read()), read().messages) ?? "", () => "");
  const synced = useSyncExternalStore(subscribe, () => read().isSynced, () => true);
  return { turn: turn || null, synced };
}

/** 输入框上方出不出「录吧」（lib/record-reply.ts）：这段对话有写入计划在等用户点头、CC 没在跑。只取这一个值，回复每来一段不重画。 */
export function useRecordOffered(): boolean {
  const sessionId = useShownSessionId();
  const controller = sessionId ? getSessionController(sessionId) : null;
  const subscribe = controller ? controller.subscribe : subscribeNothing;
  const read = () => (controller ? controller.getSnapshot() : EMPTY);
  return useSyncExternalStore(subscribe, () => offersRecord(read().writePlans, isBusy(read())), () => false);
}
