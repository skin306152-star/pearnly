// 远程控制 · 手机操作电脑的那一屏（ADR-030，控制端）：盖满整屏，画面在中间，底下一条工具栏（键盘、文件、终端、更多、退出）。
// 手势见 gestures.ts；连接见 lib/remote.ts（请电脑开、解开连接信息）与 lib/remote-link.ts（画面与输入）。
// 断了自己重连两分钟（手机切网络、锁屏回来、电脑睡醒），打开的文件、终端都留着；电脑那边不许了就停下说原因。
import { FolderIcon, Grid2x2Icon, KeyboardIcon, MaximizeIcon, MinimizeIcon, MoreHorizontalIcon, SignalHighIcon, SignalLowIcon, SignalMediumIcon, SquareTerminalIcon, XIcon } from "lucide-react";
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useConfirm } from "@/components/remote/confirm";
import { RemoteFiles } from "@/components/remote/files";
import { bindEdgeBar } from "@/components/remote/edge-bar";
import { bindMouse } from "@/components/remote/mouse";
import { ToolButton, TurnPhoneIcon } from "@/components/remote/tool-button";
import { KeyButton } from "@/components/remote/key-button";
import { GestureGuide, gesturesSeen } from "@/components/remote/gesture-guide";
import { OnDemand } from "@/components/remote/on-demand";
import { bindGestures, clampView, FIT, fitted, reveal, type Touch, type View } from "@/components/remote/gestures";
import { useToast } from "@/components/toast";
import { Button } from "@/components/ui/button";
import { Dialog, DialogHeading, DialogPortal, DialogSurface } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Empty, EmptyContent, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { useWindowBar, WindowBar } from "@/components/window-bar";
import { Marquee } from "@/components/ui/marquee";
import { Textarea } from "@/components/ui/textarea";
import { Spinner } from "@/components/ui/spinner";
import { rc, REMOTE_KEYS, t } from "@/i18n";
import { useBackLayer } from "@/lib/back-stack";
import { reportCaught, withReport } from "@/lib/caught";
import { isDesktopApp } from "@/lib/desktop";
import { onSiteEvent } from "@/lib/managed-agents/realtime";
import { SiteError, transientError } from "@/lib/frappe";
import { type Computer, ConnectError, type Offer, type Relay, connectTo, endSession, keepAlive, note, REMOTE_EVENT, remoteError, turnedAway } from "@/lib/remote";
import { Clip } from "@/lib/remote-clip";
import { MOD, openLink, type Power, type RemoteLink, unexpected } from "@/lib/remote-link";
import { Pacer } from "@/lib/remote-pace";
import { Transfers } from "@/lib/remote-transfers";
import { bindTyping } from "@/lib/remote-typing";
import { touchOnly } from "@/lib/touch";
import { CODE_TO_MAC_KEYCODE as KEY, LOCAL_IS_MAC } from "@/vendor/openuu/keymap.js";

const loadTerminal = () => import("@/components/remote/terminal");

const ALIVE_MS = 30_000;
/** 断线后自己接着连多久；进来第一次连不上只试这么久，人在等着。 */
const RESUME_MS = 120_000, FIRST_MS = 20_000;
const WAIT_MAX_MS = 5000;
/** 连上了却一直没有画面。 */
const PICTURE_MS = 20_000;
const DIRECT_ONLY_MS = 15_000;
/** 电脑一次最多收这么长的剪贴板文字（companion/remote-host 的 ClipboardSyncManager）。 */
const CLIP_MAX = 2 * 1024 * 1024;
/** 画面下面空出这么高才放「横屏」。 */
const ROOM_PX = 140;
/** 手机点了重启：开机、到登录界面要几分钟；电脑只留 15 分钟的接力（companion/remote-host/power.cs）。 */
const RESTART_MS = 10 * 60_000, RESTART_TRY_MS = 5000;
/** 点了重启这么久以后，直接连不上就也经站点试：电脑前的人先登录了、或接力用过了，直接连再也连不上。
 *  要比站点把电脑当在线的时间长（能写账的电脑 180 秒，cc_desktop/contracts.py；只远程控制的 90 秒）：早了站点以为它还在，会换掉这一次连接，
 *  直接连回登录界面的那条随后也被判成「已被接管」踢掉。 */
const RESTART_SITE_MS = 210_000;
/** 断线重连时碰到这些接着试：电脑刚睡醒、网络没恢复都会这样。别的原因（别人在控制、解绑、电脑上断开）马上停。 */
const PASSING = new Set(["offline", "no_answer", "remote_off"]);

/** 画面：还没来、来过了、等太久没来。直接进文件、终端的先连上，画面后到。 */
type Picture = "waiting" | "seen" | "missing" | "no_media";
type Phase = { kind: "connecting" | "reconnecting" | "restarting" | "on" } | { kind: "failed"; reason: string };

export default function RemoteControl({ computer, start, onExit }: { computer: Computer; start: Panel; onExit: () => void }) {
  const [rtt, setRtt] = useState(0);
  const [phase, setPhase] = useState<Phase>({ kind: "connecting" });
  const [link, setLink] = useState<RemoteLink | null>(null);
  const [picture, setPicture] = useState<Picture>("waiting");
  const [version, setVersion] = useState(0);
  const [since, setSince] = useState(0);
  const [turn, setTurn] = useState(0);
  const [transfers] = useState(() => new Transfers());
  /** 电脑上把键盘还给画面（RemoteScreen 里的 grab）：确认框收起以后接着打的字还是给对面。 */
  const keys = useRef<() => boolean>(() => false);
  const [ask, question] = useConfirm(() => keys.current());
  const toast = useToast();
  const session = useRef("");
  /** 上一次的编号：接着连时告诉电脑，电脑上刚点了「断开」的那一次它不接。 */
  const after = useRef("");
  const tries = useRef(0);
  const failingFrom = useRef(0);
  const had = useRef(false); // 这一次进来连上过没有
  const resuming = useRef(false);
  /** 很久没人碰、画面已经放慢：不再拦着手机熄屏。 */
  const [resting, setResting] = useState(false);
  /** 这一次连接的信息；点了重启以后，电脑还没人登录、CC 没起来，就拿它直接连回登录界面。 */
  const offer = useRef<{ offer: Offer; relay: Relay } | null>(null);
  const restartBy = useRef(0);
  const viaSite = useRef(false); // 重启后这一次轮到经站点连
  const pacer = useRef<Pacer | null>(null);
  const covered = useRef(false);
  /** 这一条连接来过画面没有：没来之前不停它，不然等不到第一帧。 */
  const arrived = useRef(false);
  const clip = useRef(new Clip());

  const begin = useCallback((keep: boolean) => {
    resuming.current = keep;
    setTurn((n) => n + 1);
  }, []);
  const restart = useCallback(() => {
    tries.current = 0;
    failingFrom.current = 0;
    after.current = "";
    had.current = false;
    setPicture("waiting");
    setPhase({ kind: "connecting" });
    begin(false);
  }, [begin]);

  /** 接着连，屏上留着最后一帧：没人用自己断开以后点了「继续」。 */
  const resume = useCallback(() => {
    tries.current = failingFrom.current = 0;
    setPhase({ kind: "reconnecting" });
    begin(true);
  }, [begin]);

  // 手指碰到哪里、键盘打什么都算有人在用
  useEffect(() => {
    const used = () => pacer.current?.touch();
    const heard = ["pointerdown", "pointermove", "keydown", "input"] as const;
    heard.forEach((name) => document.addEventListener(name, used, { capture: true, passive: true }));
    return () => heard.forEach((name) => document.removeEventListener(name, used, { capture: true }));
  }, []);

  useEffect(() => {
    const abort = new AbortController();
    let mine: RemoteLink | null = null;
    let timer: ReturnType<typeof setInterval> | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let blank: ReturnType<typeof setTimeout> | undefined;
    let narrow: ReturnType<typeof setTimeout> | undefined;
    let waiting = false, stopped = "", away = false;
    resuming.current = false;
    arrived.current = false;
    if (!had.current) failingFrom.current ||= Date.now(); // 第一次进来：从点下去算起
    /** 真的连稳了（有画面，或撑过一拍）才重新计时：一连上就断的线路不会没完没了地重连。 */
    const steady = () => (tries.current = failingFrom.current = 0);
    const drop = () => {
      pacer.current?.stop();
      pacer.current = null;
      setResting(false);
      mine?.close();
      setLink(null);
      setRtt(0);
      transfers.use(null);
    };
    const gone = (reason: string) => {
      if (abort.signal.aborted) return;
      drop();
      stopped = reason;
      away = document.visibilityState !== "visible";
      setPhase({ kind: "failed", reason });
    };
    /** 站点还让不让连（电脑上断开、另一部手机接管、解绑、账号停用都是不让）；问不到（断网）当还让。 */
    const allowed = async () => {
      if (!session.current) return true;
      const unknown = new Promise<{ ok: true }>((resolve) => setTimeout(() => resolve({ ok: true }), 5000));
      const now = await Promise.race([keepAlive(session.current, mine?.usage()), unknown]).catch((e: unknown) => {
        reportCaught(e, "remote");
        return turnedAway(e) ? { ok: false, reason: "removed" } : { ok: true };
      });
      if (now.ok || abort.signal.aborted) {
        if ("relay" in now && now.relay === false) onlyDirect();
        return true;
      }
      gone(("reason" in now && now.reason) || "ended");
      return false;
    };
    /** 中转的月度额度用完了：等一会儿直连，还不行就停下，让人换个网络。直连着的不受影响。 */
    const onlyDirect = () => {
      clearTimeout(narrow);
      narrow = setTimeout(() => mine && mine.usage().link !== "direct" && gone("no_direct"), DIRECT_ONLY_MS);
    };
    const again = async (reason: string) => {
      if (stopped || abort.signal.aborted) return;
      if (!(await allowed()) || abort.signal.aborted || stopped) return;
      drop();
      failingFrom.current ||= Date.now();
      if (restartBy.current > Date.now()) failingFrom.current = Date.now(); // 正在重启：等到 restartBy 为止
      if (Date.now() - failingFrom.current > (had.current ? RESUME_MS : FIRST_MS)) return gone(reason);
      const restarting = restartBy.current > Date.now();
      if (had.current) setPhase({ kind: restarting ? "restarting" : "reconnecting" });
      waiting = true;
      // 在后台、锁着屏时不重连：没人看着，连上只会白开电脑那边；切回来马上连
      if (document.visibilityState !== "visible") return void (failingFrom.current = tries.current = 0);
      retry = setTimeout(() => begin(true), restarting ? RESTART_TRY_MS : Math.min(WAIT_MAX_MS, 500 * 2 ** tries.current++));
    };
    void (async () => {
      const restarting = restartBy.current > Date.now();
      try {
        // 正在重启：站点找不到这台电脑（CC 要登录以后才起来），用原来那份直接连；连不上，下一次换成经站点连，两条轮着试
        const direct = restarting && !viaSite.current && offer.current;
        viaSite.current = !!direct && Date.now() > restartBy.current - RESTART_MS + RESTART_SITE_MS;
        const made = direct ? { ...direct, session: after.current } : await connectTo(computer.id, abort.signal, after.current);
        session.current = after.current = made.session;
        offer.current = { offer: made.offer, relay: made.relay };
        mine = await openLink(made.offer, made.relay, {
          onPicture: () => {
            clearTimeout(blank);
            setPicture("seen");
            // 重启后接回来了：那份密码只够这一次，以后再断照平时的办法经站点连
            if (direct) void note(session.current, "resumed", computer.name).catch(withReport(() => undefined, "remote"));
            if (restarting) restartBy.current = 0;
            steady();
            setPhase({ kind: "on" });
            arrived.current = true;
            pacer.current?.cover(covered.current);
          },
          onSize: () => setVersion((n) => n + 1),
          onRtt: setRtt,
          onLost: () => void again("lost"),
          onBlind: (reason) => {
            clearTimeout(blank);
            if (start) setPicture(reason === "no_media" ? reason : "missing");
            else gone(reason);
          },
          onClip: (text) => !touchOnly() && clip.current.remote(text),
        });
        if (abort.signal.aborted) return mine.close();
        if (!had.current) setSince(Date.now());
        had.current = true;
        setLink(mine);
        transfers.use(mine);
        const using = mine;
        pacer.current = new Pacer({
          set: (pace) => {
            using.pace(pace);
            setResting(pace === "still");
          },
          busy: transfers.busy,
          end: () => {
            const used = using.usage();
            gone("idle");
            // 电脑那边马上停，不等它自己发现
            void endSession(session.current, used).catch(withReport(() => undefined, "remote"));
            session.current = "";
          },
        });
        if (made.relay.open === false) onlyDirect();
        // 直接进文件、终端的不用等画面
        if (start) setPhase({ kind: "on" });
        // 直接进文件、终端的，没有画面也不打断那边，回到桌面时才说
        const missing = () => {
          // 正在后台：画面本来就停着，回来再等
          if (document.visibilityState !== "visible") blank = setTimeout(missing, PICTURE_MS);
          else if (start) setPicture((now) => (now === "seen" ? now : "missing"));
          else gone("no_picture");
        };
        blank = setTimeout(missing, PICTURE_MS);
        timer = setInterval(() => (steady(), void allowed()), ALIVE_MS);
      } catch (e) {
        if (abort.signal.aborted) return;
        if (e instanceof ConnectError && !(had.current && PASSING.has(e.reason))) return gone(e.reason);
        if (!(e instanceof ConnectError)) reportCaught(e, "remote");
        void again(e instanceof ConnectError ? e.reason : had.current ? "lost" : "network");
      }
    })();
    // 站点推来「这台电脑的绑定或连接变了」：马上问一次，不等下一拍
    const off = onSiteEvent(REMOTE_EVENT, () => void (mine && !stopped && allowed()));
    // 网络回来了、手机从后台回来了：等着重试的马上试；在后台时放弃了的，回来自己再连一次
    const now = () => {
      if (document.visibilityState !== "visible") return;
      if (waiting) return begin(true);
      if (away && (stopped === "idle" || stopped === "lost" || stopped === "network" || PASSING.has(stopped))) {
        failingFrom.current = tries.current = 0;
        if (had.current) setPhase({ kind: "reconnecting" });
        begin(true);
      }
    };
    window.addEventListener("online", now);
    document.addEventListener("visibilitychange", now);
    return () => {
      off();
      window.removeEventListener("online", now);
      document.removeEventListener("visibilitychange", now);
      abort.abort();
      pacer.current?.stop();
      pacer.current = null;
      clearInterval(timer);
      clearTimeout(retry);
      clearTimeout(blank);
      clearTimeout(narrow);
      const used = mine?.usage();
      mine?.close();
      // 接着连的不先结束：站点收到新的一次会自己换掉旧的，电脑也不用先关再开
      if (session.current && !resuming.current) void endSession(session.current, used).catch(withReport(() => undefined, "remote"));
      session.current = "";
    };
  }, [computer.id, start, turn, begin, transfers]);

  return (
    <>
      <RemoteScreen
        name={computer.name}
        phase={phase}
        picture={picture}
        link={link}
        version={version}
        rtt={rtt}
        since={since}
        start={start}
        transfers={transfers}
        onExit={() => (transfers.busy() ? ask({ title: rc.leaveAsk, action: rc.exit, danger: true, run: onExit }) : onExit())}
        onRetry={phase.kind === "failed" && phase.reason === "idle" ? resume : restart}
        resting={resting}
        clip={clip.current}
        keys={keys}
        toast={toast}
        onCover={(now) => {
          covered.current = now;
          if (arrived.current) pacer.current?.cover(now);
        }}
        onOutput={() => pacer.current?.touch()}
        onPower={async (what) => {
          const using = link;
          if (!using) return;
          try {
            // 先留下记录再做；记不下（断网、已解绑）就不做
            await note(session.current, what, computer.name);
            if (what === "restart") {
              restartBy.current = Date.now() + RESTART_MS;
              viaSite.current = false;
            }
            await using.power(what);
          } catch (e) {
            restartBy.current = 0;
            if (unexpected(e)) reportCaught(e, "remote");
            return toast.show(transientError(e) || e instanceof SiteError ? remoteError(e) : rc.powerFailed);
          }
          // 关机、睡眠以后没有东西可连：直接退出，不留在「正在重新连接」上
          if (what === "sleep" || what === "shutdown") onExit();
        }}
        onFileChange={(action, path) => void note(session.current, action, path).catch(withReport(() => undefined, "remote"))}
      />
      {question}
    </>
  );
}

type ScreenProps = {
  name: string; phase: Phase; picture: Picture; link: RemoteLink | null; version: number; rtt: number; transfers: Transfers;
  /** 什么时候连上的（断线重连不重新计）。 */
  since: number;
  resting: boolean;
  clip: Clip;
  keys: React.RefObject<() => boolean>;
  /** 只是告知的一句（电源没做成、粘贴太长）。 */
  toast: ReturnType<typeof useToast>;
  /** 文件、终端把画面整块盖住了没有。 */
  onCover: (covered: boolean) => void;
  /** 终端里还在出字。 */
  onOutput: () => void;
  onPower: (what: Power) => void;
  onExit: () => void; onRetry: () => void; onFileChange: (action: "delete" | "overwrite", path: string) => void;
  /** 连上以后直接打开哪一块（设备页里点「文件」「终端」进来的）。 */
  start?: Panel;
};
type Panel = "" | "keyboard" | "files" | "terminal";

export function RemoteScreen({ name, phase, picture, link, version, rtt, since, transfers, resting, clip, keys, toast, onCover, onOutput, onPower, onExit, onRetry, onFileChange, start = "" }: ScreenProps) {
  const [panel, setPanel] = useState<Panel>(start);
  const { show: tell } = toast;
  const panelNow = useRef(panel);
  panelNow.current = panel;
  const stage = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const typing = useRef<HTMLTextAreaElement>(null);
  const view = useRef<View>(FIT);
  /** 手指刚点在哪：画一圈，让人看见点到了（电脑的鼠标指针不在画面里）。 */
  const [touch, setTouch] = useState<(Touch & { id: number }) | null>(null);
  const touched = useRef<Touch["remote"] | null>(null);
  /** 屏上按住的 Ctrl / Alt / Shift：配下一个键用完松开，那个键从屏上点、从手机键盘打都算。 */
  const [held, setHeld] = useState(0);
  const holding = useRef(0);
  holding.current = held;
  const on = phase.kind === "on" && !!link;
  const failed = phase.kind === "failed";
  const moving = useSyncExternalStore(transfers.subscribe, transfers.busy);
  // 连上过一次以后，打开的文件、终端就一直留着：重连、失败重试都还在原来的地方
  const shown = useRef(false);
  if (on) shown.current = true;
  const [guide, setGuide] = useState(false);
  const [ask, question] = useConfirm(() => keys.current());
  const power = (what: "sleep" | "restart" | "shutdown") =>
    ask({ title: rc.powerAsk[what](name), fact: rc.powerFact[what], action: rc.power[what], danger: true, run: () => onPower(what) });
  /** 有真鼠标的电脑：鼠标键盘直接给对面，工具栏放顶上，不出手势说明与「键盘」。 */
  const [desk] = useState(() => !touchOnly());
  const landscape = useLandscape(desk);
  /** CC 桌面版的窗口没有系统标题栏：这一屏盖满窗口，自己带上窗口那一条，不然拖不动、关不掉（D-212）。 */
  const bar = useWindowBar();
  /** 电脑上全屏：画面占满，工具栏浮在顶边、平时收着（D-254）。「更多」开着、没连着时不收：退出要找得到。 */
  const floating = desk && landscape.on;
  const tools = useRef<HTMLDivElement>(null);
  const [near, setNear] = useState(true);
  const [more, setMore] = useState(false);
  const open = !floating || near || more || !on;
  /** 竖着拿时画面只占一条：空出来的地方从哪开始（没有大片空着、或已经放大了是 0）。 */
  const [room, setRoom] = useState(0);
  // 第一次看到画面（不是直接进文件、终端）：说一次手势
  useEffect(() => {
    if (on && !start && !desk && !gesturesSeen()) setGuide(true);
  }, [on, start, desk]);

  // 宽屏上文件、终端在右边一栏，不盖画面
  const covers = !desk && (panel === "files" || panel === "terminal");
  const cover = useRef(onCover);
  cover.current = onCover;
  useEffect(() => cover.current(covers), [covers, link]);

  // 手机返回键要多退一层：开着的那一块也算一层（怎么关见下面 onEscapeKeyDown）
  useBackLayer(panel !== "", () => setPanel(""));

  const place = useCallback((next: View) => {
    view.current = next;
    const area = stage.current, picture = canvas.current;
    const below = area && picture ? picture.offsetTop + picture.offsetHeight : 0;
    setRoom(area && next.scale === 1 && !desk && area.clientHeight > area.clientWidth && area.clientHeight - below > ROOM_PX ? below : 0);
    if (canvas.current) canvas.current.style.transform = `translate(${next.x}px, ${next.y}px) scale(${next.scale})`;
  }, []);
  const layout = useCallback(() => {
    if (!stage.current || !canvas.current || !link) return;
    const area = { width: stage.current.clientWidth, height: stage.current.clientHeight };
    const box = fitted(area, link.size());
    Object.assign(canvas.current.style, { left: `${box.x}px`, top: `${box.y}px`, width: `${box.width}px`, height: `${box.height}px`, transformOrigin: `${-box.x}px ${-box.y}px` });
    const next = clampView(view.current, area, link.size());
    place(touched.current && typing.current === document.activeElement ? reveal(next, area, link.size(), touched.current) : next);
  }, [link, place]);

  useEffect(() => {
    if (!link || !canvas.current || !stage.current) return;
    link.attach(canvas.current);
    const observer = new ResizeObserver(layout);
    observer.observe(stage.current);
    const off = bindGestures(stage.current, link, () => view.current, place, (at) => {
      touched.current = at.remote;
      setTouch((last) => ({ ...at, id: (last?.id ?? 0) + 1 }));
    });
    const offMouse = bindMouse(stage.current, link, () => view.current);
    return () => {
      observer.disconnect();
      off();
      offMouse();
    };
  }, [link, layout, place]);
  useEffect(layout, [layout, version]);

  // 打字：手机自己的键盘与输入法（泰文、中文组字）都照常，边打边发（lib/remote-typing.ts）
  useEffect(() => {
    if (!link || !typing.current) return;
    return bindTyping(typing.current, {
      text: link.text,
      key: (code) => {
        if (KEY[code] === undefined) return;
        link.key(KEY[code], holding.current);
        setHeld(0);
      },
      combo: (letter) => {
        const code = holding.current && /^[a-z0-9]$/i.test(letter) ? KEY[/\d/.test(letter) ? `Digit${letter}` : `Key${letter.toUpperCase()}`] : undefined;
        if (code === undefined) return false;
        link.key(code, holding.current);
        setHeld(0);
        return true;
      },
      // 只有全屏、浏览器答应把系统键也交给页面时才发：不然本机的开始菜单也会开
      win: () => keysOurs && link.key(KEY.MetaLeft),
      paste: (text) => {
        if (new Blob([text]).size > CLIP_MAX) return tell(rc.clipTooLong);
        if (clip.paste(text)) link.clip(text);
        link.key(KEY.KeyV, MOD.ctrl);
      },
      chord: (e) => {
        if (KEY[e.code] === undefined) return false;
        // 苹果键盘的 ⌘ 当 Ctrl：⌘ C 就是对面的 Ctrl + C；Windows 键就是 Windows 键
        const ctrl = e.ctrlKey || (e.metaKey && LOCAL_IS_MAC);
        if (ctrl && (e.code === "KeyC" || e.code === "KeyX")) clip.copying();
        link.key(KEY[e.code], (ctrl ? MOD.ctrl : 0) | (e.metaKey && !LOCAL_IS_MAC ? MOD.win : 0) | (e.altKey ? MOD.alt : 0) | (e.shiftKey ? MOD.shift : 0) | holding.current);
        setHeld(0);
        return true;
      },
    });
  }, [link, tell, clip]);
  /** 电脑上键盘一直给对面：菜单、文件关了，点了别处，都把落点要回来。 */
  const grab = useCallback((clicked = false) => {
    const mine = desk && !!typing.current && (clicked || !panelNow.current);
    if (mine) typing.current?.focus({ preventScroll: true });
    return mine;
  }, [desk]);
  keys.current = grab;
  useEffect(() => {
    if (!floating || failed || !tools.current) return;
    const off = bindEdgeBar(tools.current, setNear);
    return () => {
      off();
      setNear(true);
    };
  }, [floating, failed]);
  // 收起来的按钮不能还占着键盘；落点丢在这一屏自己身上的也要回来
  useEffect(() => {
    const at = document.activeElement;
    if (!open && (!at || at === document.body || at.matches(".cc-remote-screen") || tools.current?.contains(at))) grab();
  }, [open, grab]);
  // 连不上时工具栏整条不在了：菜单也算关了，不然重试时自己弹出来
  useEffect(() => {
    if (failed) setMore(false);
  }, [failed]);
  useEffect(() => {
    if (on && picture === "seen") grab();
  }, [on, picture, grab]);
  useEffect(() => {
    if (panel === "keyboard" || (desk && !panel)) typing.current?.focus({ preventScroll: true });
    else {
      typing.current?.blur();
      setHeld(0);
    }
  }, [panel, desk]);

  // 电脑上：离开过页面，或在文件、终端那一栏里自己复制过，本机剪贴板就可能是新的
  useEffect(() => {
    if (!desk) return;
    // 捕获着听，页面里的框自己失焦也会到这里：那不算离开（打字框会自己离开一下，D-246），算了就会拿本机旧字盖掉对面刚复制的
    const away = (e: Event) => e.target === window && clip.left();
    const heard = [[window, "blur", away], [document, "copy", clip.left], [document, "cut", clip.left], [document, "pointerup", clip.touched], [document, "keydown", clip.touched]] as const;
    heard.forEach(([on, name, work]) => on.addEventListener(name, work, true));
    return () => heard.forEach(([on, name, work]) => on.removeEventListener(name, work, true));
  }, [desk, clip]);

  // 看着画面时不熄屏
  useEffect(() => {
    if (!on || resting) return;
    let lock: WakeLockSentinel | undefined;
    const hold = () => document.visibilityState === "visible" && void navigator.wakeLock?.request("screen").then((got) => (lock = got)).catch(withReport(() => undefined, "remote"));
    hold();
    document.addEventListener("visibilitychange", hold);
    return () => {
      document.removeEventListener("visibilitychange", hold);
      void lock?.release();
    };
  }, [on, resting]);

  return (
    <Dialog open onOpenChange={(open) => !open && onExit()}>
    <DialogPortal>
    <DialogSurface
      aria-describedby={undefined}
      className="cc-remote-screen"
      data-desk={desk || undefined}
      data-winbar={bar || undefined}
      data-floating={floating || undefined}
      data-phase={phase.kind}
      // 真按的 Esc 是要发给电脑的键，不当成退出。手机返回键（lib/back-stack.ts）发来的不是真按键：先关开着的那一块，再退出控制
      onEscapeKeyDown={(e) => {
        e.preventDefault();
        if (e.isTrusted) return;
        if (panel) setPanel("");
        else onExit();
      }}
      onOpenAutoFocus={(e) => e.preventDefault()}
    >
      <DialogHeading className="sr-only">{`${rc.title} ${name}`}</DialogHeading>
      {bar && <WindowBar title={name} />}
      <div className="cc-remote-main">
      <div ref={stage} className="cc-remote-stage" onPointerUp={() => grab(true)}>
        <canvas ref={canvas} aria-label={`${rc.screen} ${name}`} hidden={!on && !((phase.kind === "reconnecting" || phase.kind === "restarting") && shown.current)} />
        {!on && (
          <Empty className="cc-remote-wait" role="status" data-over={(phase.kind === "reconnecting" || phase.kind === "restarting") && shown.current ? "" : undefined}>
            {!failed && <Spinner />}
            <EmptyHeader>
              <EmptyTitle>{phase.kind === "failed" ? rc.reason[phase.reason] ?? rc.reason.no_answer : phase.kind === "restarting" ? rc.restarting : phase.kind === "reconnecting" ? rc.reconnecting : rc.connecting}</EmptyTitle>
              {/* 缺媒体组件的是眼前这台：下面再写对方电脑的名字，会读成对方缺 */}
              {!(phase.kind === "failed" && phase.reason === "no_media") && <p className="text-ink-3 text-body">{name}</p>}
            </EmptyHeader>
            {phase.kind === "failed" && (
              <EmptyContent className="flex-row justify-center">
                <Button variant="outline" onClick={onExit}>{t("close")}</Button>
                {phase.reason !== "removed" && <Button onClick={onRetry}>{phase.reason === "idle" ? rc.goOn : t("retry")}</Button>}
              </EmptyContent>
            )}
          </Empty>
        )}
        {on && picture !== "seen" && (
          <Empty className="cc-remote-wait" role="status">
            {picture === "waiting" && <Spinner />}
            <EmptyHeader><EmptyTitle>{picture === "waiting" ? rc.connecting : rc.reason[picture === "no_media" ? picture : "no_picture"]}</EmptyTitle></EmptyHeader>
            {picture !== "waiting" && <EmptyContent><Button onClick={onRetry}>{t("retry")}</Button></EmptyContent>}
          </Empty>
        )}
        {on && touch && <span key={touch.id} aria-hidden="true" className="cc-remote-touch" data-kind={touch.kind} style={{ left: touch.x, top: touch.y }} onAnimationEnd={() => setTouch(null)} />}
      </div>
      {on && picture === "seen" && room > 0 && panel === "" && (
        <div className="cc-remote-turn" style={{ top: room }}>
          {landscape.can ? <Button variant="outline" onClick={landscape.toggle}><TurnPhoneIcon />{rc.landscape}</Button> : <p><TurnPhoneIcon />{rc.turnPhone}</p>}
        </div>
      )}
      {/* 键盘的落点：看不见但在页面里，点「键盘」聚焦它，手机键盘就弹出来 */}
      <Textarea ref={typing} className="cc-remote-typing" aria-label={rc.keyboard} autoCapitalize="off" autoCorrect="off" autoComplete="off" spellCheck={false} rows={1} onBlur={() => setPanel((now) => (now === "keyboard" ? "" : now))} />
      {on && panel === "keyboard" && <Keys link={link} held={held} setHeld={setHeld} />}
      </div>
      {!failed && (
        <div ref={tools} role="toolbar" aria-label={rc.title} className="cc-remote-bar" data-closed={!open || undefined}
          onMouseDown={(e) => desk && !(e.target as Element).closest("button") && e.preventDefault()}>
          {bar && desk && <span className="cc-remote-bar-name" aria-hidden="true"><Marquee className="block">{name}</Marquee></span>}
          <ToolButton label={rc.exitShort} aria-label={rc.exit} onClick={onExit}><XIcon /></ToolButton>
          {on ? <LinkQuality rtt={rtt} since={since} /> : <span className="flex-1" />}
          {landscape.can && desk && <ToolButton label={landscape.on ? rc.exitFullscreen : rc.fullscreen} disabled={!on && !landscape.on} onClick={() => (landscape.toggle(), grab())}>{landscape.on ? <MinimizeIcon /> : <MaximizeIcon />}</ToolButton>}
          {desk && <ToolButton label={rc.start} aria-label={rc.startMenu} disabled={!on} onClick={() => (link?.key(KEY.MetaLeft), grab())}><Grid2x2Icon /></ToolButton>}
          {landscape.can && !desk && <ToolButton label={rc.landscape} disabled={!on} aria-pressed={landscape.on} aria-label={landscape.on ? rc.exitLandscape : rc.landscape} onClick={landscape.toggle}><TurnPhoneIcon /></ToolButton>}
          {!desk && <ToolButton label={rc.keyboard} disabled={!on} aria-pressed={panel === "keyboard"} onPointerDown={(e) => e.preventDefault()} onClick={() => setPanel(panel === "keyboard" ? "" : "keyboard")}><KeyboardIcon /></ToolButton>}
          <ToolButton label={rc.files} disabled={!on} aria-busy={moving} aria-pressed={panel === "files"} onClick={() => setPanel(panel === "files" ? "" : "files")}>{moving ? <Spinner /> : <FolderIcon />}</ToolButton>
          <ToolButton label={rc.terminal} disabled={!on} aria-pressed={panel === "terminal"} onClick={() => setPanel(panel === "terminal" ? "" : "terminal")}><SquareTerminalIcon /></ToolButton>
          <DropdownMenu open={more} onOpenChange={setMore}>
            <DropdownMenuTrigger asChild><ToolButton label={t("more")} disabled={!on}><MoreHorizontalIcon /></ToolButton></DropdownMenuTrigger>
            <DropdownMenuContent align="end" side={desk ? "bottom" : "top"} className="cc-remote-menu" onCloseAutoFocus={(e) => desk && (e.preventDefault(), grab())}>
              <DropdownMenuItem onSelect={() => link?.key(KEY.KeyD, MOD.win)}>{rc.showDesktop}</DropdownMenuItem>
              <DropdownMenuItem onSelect={() => link?.key(KEY.Tab, MOD.win)}>{rc.allWindows}</DropdownMenuItem>
              <DropdownMenuItem onSelect={() => link?.key(KEY.ArrowRight, MOD.win | MOD.shift)}>{rc.nextScreen}</DropdownMenuItem>
              {!desk && <DropdownMenuItem onSelect={() => link?.key(KEY.MetaLeft)}>{REMOTE_KEYS.win}</DropdownMenuItem>}
              <DropdownMenuItem onSelect={() => link?.key(KEY.Tab, MOD.alt)}>{REMOTE_KEYS.altTab}</DropdownMenuItem>
              <DropdownMenuItem onSelect={() => link?.key(KEY.Delete, MOD.ctrl | MOD.alt)}>{REMOTE_KEYS.ctrlAltDel}</DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={() => onPower("lock")}>{rc.power.lock}</DropdownMenuItem>
              <DropdownMenuItem onSelect={() => power("sleep")}>{rc.power.sleep}</DropdownMenuItem>
              <DropdownMenuItem onSelect={() => power("restart")}>{rc.power.restart}</DropdownMenuItem>
              <DropdownMenuItem onSelect={() => power("shutdown")}>{rc.power.shutdown}</DropdownMenuItem>
              {!desk && <DropdownMenuSeparator />}
              {!desk && <DropdownMenuItem onSelect={() => requestAnimationFrame(() => setGuide(true))}>{rc.gestures}</DropdownMenuItem>}
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      )}
      {shown.current && panel === "files" && <RemoteFiles link={on ? link : null} transfers={transfers} hidden={failed} onClose={() => setPanel("")} onChange={onFileChange} />}
      {shown.current && panel === "terminal" && (
        <OnDemand load={loadTerminal} frame={(waiting) => <section className="cc-remote-panel" aria-label={rc.terminal}>{waiting}</section>} onClose={() => setPanel("")}>
          {(RemoteTerminal) => <RemoteTerminal link={on ? link : null} hidden={failed} onOutput={onOutput} onClose={() => setPanel("")} />}
        </OnDemand>
      )}
      <GestureGuide open={guide} onClose={() => setGuide(false)} />
      {question}
      {toast.node}
    </DialogSurface>
    </DialogPortal>
    </Dialog>
  );
}

/** 连得好不好（来回一趟的毫秒数，实测值） 与连了多久。走直连还是中转不标（用户 12-27：看了做不了什么），只记进连接记录。 */
function LinkQuality({ rtt, since }: { rtt: number; since: number }) {
  const [seconds, setSeconds] = useState(() => Math.floor((Date.now() - since) / 1000));
  useEffect(() => {
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - since) / 1000)), 1000);
    return () => clearInterval(timer);
  }, [since]);
  const [Icon, word] = rtt > 250 ? [SignalLowIcon, rc.link.poor] : rtt > 100 ? [SignalMediumIcon, rc.link.fair] : [SignalHighIcon, rc.link.good];
  const two = (n: number) => String(n).padStart(2, "0");
  const time = `${seconds >= 3600 ? `${Math.floor(seconds / 3600)}:` : ""}${two(Math.floor(seconds / 60) % 60)}:${two(seconds % 60)}`;
  return (
    <span className="cc-remote-quality">
      {/* 还没量到（刚连上）：先空着位置，不显示成良好 */}
      <Icon aria-label={`${rc.link.title} ${word}`} role="img" className={rtt ? undefined : "invisible"} />
      <span>{time}</span>
    </span>
  );
}

/** 全屏时连 Esc、Alt + Tab、Windows 键这些也交给页面（Chrome、Edge 才有）；没有的浏览器照常全屏。
 *  CC 桌面版里也会答应，但 Windows 键拦不拦得住没有把握，按拦不住算：那边用工具栏的「开始」。 */
const keysToPage = async () => {
  const lock = (navigator as Navigator & { keyboard?: { lock?: () => Promise<void> } }).keyboard;
  if (!lock?.lock) return;
  await lock.lock();
  keysOurs = !!document.fullscreenElement && !isDesktopApp();
};
let keysOurs = false;

/** 电脑上是全屏。手机上是一键横屏：浏览器许可网页全屏并锁定方向的才出（安卓 Chrome）；iPhone 不许网页这样做，把手机横过来就行。 */
function useLandscape(desk: boolean) {
  const lock = (screen.orientation as ScreenOrientation & { lock?: (to: string) => Promise<void> }).lock;
  const can = !!document.fullscreenEnabled && (desk || typeof lock === "function");
  const [on, setOn] = useState(!!document.fullscreenElement);
  useEffect(() => {
    const change = () => {
      setOn(!!document.fullscreenElement);
      if (!document.fullscreenElement) keysOurs = false;
    };
    document.addEventListener("fullscreenchange", change);
    return () => {
      document.removeEventListener("fullscreenchange", change);
      if (document.fullscreenElement) void document.exitFullscreen().catch(withReport(() => undefined, "remote"));
    };
  }, []);
  const toggle = () => {
    if (document.fullscreenElement) return void document.exitFullscreen().catch(withReport(() => undefined, "remote"));
    void document.documentElement.requestFullscreen().then(() => (desk ? keysToPage() : lock?.call(screen.orientation, "landscape"))).catch(withReport(() => undefined, "remote"));
  };
  return { can, on, toggle };
}

/** 手机键盘上没有的键。Ctrl / Alt / Shift 点一下按住，配下一个键用完松开。 */
function Keys({ link, held, setHeld }: { link: RemoteLink; held: number; setHeld: React.Dispatch<React.SetStateAction<number>> }) {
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
      {REMOTE_KEYS.screen.map(([label, code]) => KEY[code] !== undefined && <KeyButton key={code} label={label} repeat={/^Arrow|^Delete$|^Tab$/.test(code)} onPress={() => tap(KEY[code])} />)}
    </div>
  );
}
