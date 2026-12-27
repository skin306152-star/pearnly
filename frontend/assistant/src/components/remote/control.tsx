// 远程控制 · 手机操作电脑的那一屏（ADR-030，控制端）：盖满整屏，画面在中间，底下一条工具栏（键盘、文件、终端、更多、退出）。
// 手势见 gestures.ts；连接见 lib/remote.ts（请电脑开、解开连接信息）与 lib/remote-link.ts（画面与输入）。
// 断了自己重连（手机切网络、锁屏回来）；电脑那边不许了就停下说原因。
import { FolderIcon, KeyboardIcon, MoreHorizontalIcon, SquareTerminalIcon, XIcon } from "lucide-react";
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { RemoteFiles } from "@/components/remote/files";
import { bindGestures, clampView, FIT, fitted, type View } from "@/components/remote/gestures";
import { Button } from "@/components/ui/button";
import { Dialog, DialogHeading, DialogPortal, DialogSurface } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Empty, EmptyContent, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { Textarea } from "@/components/ui/textarea";
import { Spinner } from "@/components/ui/spinner";
import { rc, REMOTE_KEYS, t } from "@/i18n";
import { useBackLayer } from "@/lib/back-stack";
import { reportCaught, withReport } from "@/lib/caught";
import { onSiteEvent } from "@/lib/managed-agents/realtime";
import { type Computer, ConnectError, connectTo, endSession, keepAlive, noteFile, REMOTE_EVENT } from "@/lib/remote";
import { MOD, openLink, type RemoteLink } from "@/lib/remote-link";
import { CODE_TO_MAC_KEYCODE as KEY, createImeInputController } from "@/vendor/openuu/keymap.js";

const RemoteTerminal = lazy(() => import("@/components/remote/terminal"));

const RETRIES = 3;
const ALIVE_MS = 30_000;

type Phase = { kind: "connecting" | "reconnecting" | "on" } | { kind: "failed"; reason: string };

export default function RemoteControl({ computer, onExit }: { computer: Computer; onExit: () => void }) {
  const [phase, setPhase] = useState<Phase>({ kind: "connecting" });
  const [link, setLink] = useState<RemoteLink | null>(null);
  const [version, setVersion] = useState(0);
  const session = useRef("");
  const tries = useRef(0);
  const [turn, setTurn] = useState(0);

  useEffect(() => {
    const abort = new AbortController();
    let mine: RemoteLink | null = null;
    let route = "";
    let timer: ReturnType<typeof setInterval> | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    const gone = (reason: string) => !abort.signal.aborted && setPhase({ kind: "failed", reason });
    /** 站点还让不让连（电脑上点了断开、解绑、账号停用都是不让）；问不到（断网）当还让。 */
    const allowed = async () => {
      if (!session.current) return true;
      const now = await keepAlive(session.current, route).catch(withReport(() => ({ ok: true }), "remote"));
      if (now.ok || abort.signal.aborted) return true;
      mine?.close();
      setLink(null);
      gone("ended");
      return false;
    };
    const again = async () => {
      // 电脑那边主动断开的不重连，不然刚断开又连上
      if (!(await allowed()) || abort.signal.aborted) return;
      setLink(null);
      if (++tries.current > RETRIES) return gone("lost");
      setPhase({ kind: "reconnecting" });
      retry = setTimeout(() => setTurn((n) => n + 1), 800 * tries.current);
    };
    void (async () => {
      try {
        const made = await connectTo(computer.id, abort.signal);
        session.current = made.session;
        mine = await openLink(made.offer, made.relay, {
          onPicture: () => {
            tries.current = 0;
            setPhase({ kind: "on" });
          },
          onSize: () => setVersion((n) => n + 1),
          onRoute: (now) => (route = now),
          onLost: () => void again(),
        });
        if (abort.signal.aborted) return mine.close();
        setLink(mine);
        timer = setInterval(() => void allowed(), ALIVE_MS);
      } catch (e) {
        if (abort.signal.aborted) return;
        if (e instanceof ConnectError) return gone(e.reason);
        reportCaught(e, "remote");
        void again();
      }
    })();
    // 站点推来「这台电脑的绑定或连接变了」：马上问一次，不等下一拍
    const off = onSiteEvent(REMOTE_EVENT, () => void (mine && allowed()));
    return () => {
      off();
      abort.abort();
      clearInterval(timer);
      clearTimeout(retry);
      mine?.close();
      if (session.current) void endSession(session.current).catch(withReport(() => undefined, "remote"));
      session.current = "";
    };
  }, [computer.id, turn]);

  return (
    <RemoteScreen
      name={computer.name}
      phase={phase}
      link={link}
      version={version}
      onExit={onExit}
      onRetry={() => {
        tries.current = 0;
        setPhase({ kind: "connecting" });
        setTurn((n) => n + 1);
      }}
      onFileChange={(action, path) => void noteFile(session.current, action, path).catch(withReport(() => undefined, "remote"))}
    />
  );
}

type ScreenProps = {
  name: string; phase: Phase; link: RemoteLink | null; version: number;
  onExit: () => void; onRetry: () => void; onFileChange: (action: "delete" | "overwrite", path: string) => void;
  /** 展示页（kit）直接打开某一块。 */
  start?: Panel;
};
type Panel = "" | "keyboard" | "files" | "terminal";

export function RemoteScreen({ name, phase, link, version, onExit, onRetry, onFileChange, start = "" }: ScreenProps) {
  const [panel, setPanel] = useState<Panel>(start);
  const stage = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const typing = useRef<HTMLTextAreaElement>(null);
  const view = useRef<View>(FIT);
  const on = phase.kind === "on" && !!link;

  // 手机返回键：先关开着的那一块，再退出控制（整屏本身是组件库的弹窗，返回键由 lib/back-stack.ts 统一管）
  useBackLayer(panel !== "", () => setPanel(""));

  const place = useCallback((next: View) => {
    view.current = next;
    if (canvas.current) canvas.current.style.transform = `translate(${next.x}px, ${next.y}px) scale(${next.scale})`;
  }, []);
  const layout = useCallback(() => {
    if (!stage.current || !canvas.current || !link) return;
    const area = { width: stage.current.clientWidth, height: stage.current.clientHeight };
    const box = fitted(area, link.size());
    Object.assign(canvas.current.style, { left: `${box.x}px`, top: `${box.y}px`, width: `${box.width}px`, height: `${box.height}px`, transformOrigin: `${-box.x}px ${-box.y}px` });
    place(clampView(view.current, area, link.size()));
  }, [link, place]);

  useEffect(() => {
    if (!link || !canvas.current || !stage.current) return;
    link.attach(canvas.current);
    const observer = new ResizeObserver(layout);
    observer.observe(stage.current);
    const off = bindGestures(stage.current, link, () => view.current, place, () => undefined);
    return () => {
      observer.disconnect();
      off();
    };
  }, [link, layout, place]);
  useEffect(layout, [layout, version]);

  // 打字：手机自己的键盘与输入法（泰文、中文组字）都照常，组好的字整段发过去
  useEffect(() => {
    if (!link || !typing.current) return;
    const made = createImeInputController(typing.current, { isActive: () => true, onTextCommit: link.text, onKeyTap: (code) => link.key(code) });
    return () => made.destroy?.();
  }, [link]);
  useEffect(() => {
    if (panel === "keyboard") typing.current?.focus({ preventScroll: true });
    else typing.current?.blur();
  }, [panel]);

  // 看着画面时不熄屏
  useEffect(() => {
    if (!on) return;
    let lock: WakeLockSentinel | undefined;
    const hold = () => document.visibilityState === "visible" && void navigator.wakeLock?.request("screen").then((got) => (lock = got)).catch(withReport(() => undefined, "remote"));
    hold();
    document.addEventListener("visibilitychange", hold);
    return () => {
      document.removeEventListener("visibilitychange", hold);
      void lock?.release();
    };
  }, [on]);

  return (
    <Dialog open onOpenChange={(open) => !open && onExit()}>
    <DialogPortal>
    <DialogSurface
      aria-describedby={undefined}
      className="cc-remote-screen"
      data-phase={phase.kind}
      // Esc 是要发给电脑的键，不当成退出；打开时不把焦点放到第一个按钮上
      onEscapeKeyDown={(e) => e.preventDefault()}
      onOpenAutoFocus={(e) => e.preventDefault()}
    >
      <DialogHeading className="sr-only">{`${rc.title} ${name}`}</DialogHeading>
      <div ref={stage} className="cc-remote-stage">
        <canvas ref={canvas} aria-label={`${rc.screen} ${name}`} hidden={!on} />
        {!on && (
          <Empty className="cc-remote-wait" role="status">
            {phase.kind !== "failed" && <Spinner />}
            <EmptyHeader>
              <EmptyTitle>{phase.kind === "failed" ? rc.reason[phase.reason] ?? rc.reason.no_answer : phase.kind === "reconnecting" ? rc.reconnecting : rc.connecting}</EmptyTitle>
              <p className="text-ink-3 text-body">{name}</p>
            </EmptyHeader>
            {phase.kind === "failed" && (
              <EmptyContent className="flex-row justify-center">
                <Button variant="outline" onClick={onExit}>{t("close")}</Button>
                <Button onClick={onRetry}>{t("retry")}</Button>
              </EmptyContent>
            )}
          </Empty>
        )}
      </div>
      {/* 键盘的落点：看不见但在页面里，点「键盘」聚焦它，手机键盘就弹出来 */}
      <Textarea ref={typing} className="cc-remote-typing" aria-label={rc.keyboard} autoCapitalize="off" autoCorrect="off" autoComplete="off" spellCheck={false} rows={1} onBlur={() => setPanel((now) => (now === "keyboard" ? "" : now))} />
      {on && panel === "keyboard" && <Keys link={link} />}
      {phase.kind !== "failed" && (
        <div role="toolbar" aria-label={rc.title} className="cc-remote-bar">
          <Button variant="ghost" size="icon" aria-label={rc.exit} title={rc.exit} onClick={onExit}><XIcon /></Button>
          <span className="flex-1" />
          <Button variant="ghost" size="icon" disabled={!on} aria-pressed={panel === "keyboard"} aria-label={rc.keyboard} title={rc.keyboard} onPointerDown={(e) => e.preventDefault()} onClick={() => setPanel(panel === "keyboard" ? "" : "keyboard")}><KeyboardIcon /></Button>
          <Button variant="ghost" size="icon" disabled={!on} aria-label={rc.files} title={rc.files} onClick={() => setPanel("files")}><FolderIcon /></Button>
          <Button variant="ghost" size="icon" disabled={!on} aria-label={rc.terminal} title={rc.terminal} onClick={() => setPanel("terminal")}><SquareTerminalIcon /></Button>
          <DropdownMenu>
            <DropdownMenuTrigger asChild><Button variant="ghost" size="icon" disabled={!on} aria-label={t("more")}><MoreHorizontalIcon /></Button></DropdownMenuTrigger>
            <DropdownMenuContent align="end" side="top" className="cc-remote-menu">
              <DropdownMenuItem onSelect={() => link?.key(KEY.MetaLeft)}>{REMOTE_KEYS.win}</DropdownMenuItem>
              <DropdownMenuItem onSelect={() => link?.key(KEY.Tab, MOD.alt)}>{REMOTE_KEYS.altTab}</DropdownMenuItem>
              <DropdownMenuItem onSelect={() => link?.key(KEY.Delete, MOD.ctrl | MOD.alt)}>{REMOTE_KEYS.ctrlAltDel}</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      )}
      {on && panel === "files" && <RemoteFiles link={link} onClose={() => setPanel("")} onChange={onFileChange} />}
      {on && panel === "terminal" && <Suspense fallback={null}><RemoteTerminal link={link} onClose={() => setPanel("")} /></Suspense>}
    </DialogSurface>
    </DialogPortal>
    </Dialog>
  );
}

/** 手机键盘上没有的键。Ctrl / Alt / Shift 点一下按住，配下一个键用完松开。 */
function Keys({ link }: { link: RemoteLink }) {
  const [held, setHeld] = useState(0);
  const tap = (code: number) => {
    link.key(code, held);
    setHeld(0);
  };
  const keep = (e: React.PointerEvent) => e.preventDefault(); // 不抢走打字的焦点，手机键盘不收起
  return (
    <div className="cc-remote-keys" onPointerDown={keep}>
      {(["ctrl", "alt", "shift"] as const).map((name) => (
        <Button key={name} size="xs" variant="secondary" aria-pressed={!!(held & MOD[name])} onClick={() => setHeld((now) => now ^ MOD[name])}>{REMOTE_KEYS[name]}</Button>
      ))}
      {!!held && ["A", "C", "V", "X", "Z", "S"].map((letter) => <Button key={letter} size="xs" onClick={() => tap(KEY[`Key${letter}`])}>{letter}</Button>)}
      {REMOTE_KEYS.screen.map(([label, code]) => KEY[code] !== undefined && <Button key={code} size="xs" variant="secondary" onClick={() => tap(KEY[code])}>{label}</Button>)}
    </div>
  );
}
