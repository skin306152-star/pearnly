// 扫电脑上的二维码：全屏相机。读码、相机、权限三步都用共用读码器（pearnly_core/public/scan/reader.js，浏览器自带读码优先），
// 这里只有界面。相机打不开时按原因说一句；权限一开（地址栏左边的图标里、或系统设置里），自己接着扫，不用再点。
import { useEffect, useRef, useState } from "react";
import { SMALL_DIALOG } from "@/components/remote/confirm";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/spinner";
import { rc, t } from "@/i18n";
import { withReport } from "@/lib/caught";

type Reader = { start: () => Promise<void>; stop: () => void; resume: (skip?: string) => void };
type Scan = {
  reader: (options: {
    video: HTMLVideoElement; kind: string; on_result: (code: string) => unknown; on_error: (error: unknown) => void;
    on_started?: () => void; on_play_blocked?: (play: () => void) => void;
  }) => Reader;
  reason: (error: unknown) => string;
  text_key: (reason: string, state?: string) => string;
  permission: () => Promise<PermissionStatus | null>;
  needs_settings: (reason: string) => boolean;
};

declare global {
  interface Window {
    PearnlyScan?: Scan;
    /** 共用读码器的地址，带内容版本号（`www/assistant.html`）。 */
    pearnly_scan_reader?: string;
  }
}

const SCRIPT = "/assets/pearnly_core/scan/reader.js";
let loading: Promise<Scan> | null = null;

function loadScan(): Promise<Scan> {
  if (window.PearnlyScan) return Promise.resolve(window.PearnlyScan);
  loading ??= new Promise<Scan>((resolve, reject) => {
    const script = document.createElement("script");
    script.src = window.pearnly_scan_reader || SCRIPT;
    script.onload = () => (window.PearnlyScan ? resolve(window.PearnlyScan) : reject(new Error("scan reader missing")));
    script.onerror = () => {
      script.remove();
      loading = null;
      reject(new Error("scan reader not loaded"));
    };
    document.head.appendChild(script);
  });
  return loading;
}

/** `onCode` 的 problem 是空串 = 认了，关掉；是一句话 = 不行，留在相机里显示这句、接着读别的码。`again`：码没问题、只是没送到（断网），
 *  给「重试」，不用再对着扫一次。 */
export function Scanner({ open, onClose, onCode }: { open: boolean; onClose: () => void; onCode: (text: string) => Promise<{ problem: string; again?: boolean }> }) {
  const video = useRef<HTMLVideoElement>(null);
  const [state, setState] = useState<"starting" | "reading" | "checking">("starting");
  const [problem, setProblem] = useState("");
  const [play, setPlay] = useState<(() => void) | null>(null);
  const [turn, setTurn] = useState(0);
  const [unsent, setUnsent] = useState("");
  const settings = useRef(false);
  /** 这个网址的相机被设成了不允许：重试不会再弹，不给「重试」。 */
  const [blocked, setBlocked] = useState(false);
  const handler = useRef(onCode);
  handler.current = onCode;

  useEffect(() => {
    if (!open) return;
    let alive = true;
    let reader: Reader | null = null;
    setState("starting");
    setProblem("");
    setUnsent("");
    setPlay(null);
    setBlocked(false);
    let status: PermissionStatus | null = null;
    const allowed = () => alive && status?.state !== "denied" && setTurn((n) => n + 1);
    const failed = (key: string) => alive && setProblem(rc.camera[key] ?? rc.camera.failed);
    void loadScan().then((scan) => {
      if (!alive || !video.current) return;
      reader = scan.reader({
        video: video.current,
        kind: "qr",
        on_started: () => alive && setState("reading"),
        on_play_blocked: (go) => alive && setPlay(() => () => { setPlay(null); go(); }),
        on_error: async (error) => {
          const why = scan.reason(error);
          settings.current = scan.needs_settings(why);
          if (why === "denied") status = await scan.permission();
          if (!alive) return;
          const key = scan.text_key(why, status?.state);
          setBlocked(key === "denied_site");
          failed(key);
          status?.addEventListener("change", allowed);
        },
        on_result: async (text) => {
          if (!alive) return;
          setState("checking");
          setUnsent("");
          const said = await handler.current(text);
          if (!alive) return;
          setProblem(said.problem);
          setUnsent(said.again ? text : "");
          setState("reading");
          if (said.problem) reader?.resume(text);
        },
      });
      void reader.start();
    }).catch(withReport(() => failed("decoder"), "remote"));
    // 从系统设置里打开权限切回来：自己再开一次
    const back = () => {
      if (document.visibilityState !== "visible" || !settings.current) return;
      settings.current = false;
      setTurn((n) => n + 1);
    };
    document.addEventListener("visibilitychange", back);
    return () => {
      alive = false;
      reader?.stop();
      status?.removeEventListener("change", allowed);
      document.removeEventListener("visibilitychange", back);
    };
  }, [open, turn]);

  const resend = async () => {
    const text = unsent;
    setState("checking");
    setProblem("");
    setUnsent("");
    const said = await handler.current(text);
    setProblem(said.problem);
    setUnsent(said.again ? text : "");
    setState("reading");
  };

  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent data-slot="cc-remote-scanner" className={SMALL_DIALOG}>
        <DialogTitle className="cc-remote-dialog-title">{rc.scanComputer}</DialogTitle>
        <DialogDescription>{rc.scanFirst}</DialogDescription>
        <div className="cc-remote-camera">
          <video ref={video} playsInline muted />
          {state !== "reading" && !problem && <Spinner />}
          {play && <Button variant="secondary" onClick={play}>{rc.tapToPlay}</Button>}
        </div>
        <div aria-live="polite" className="empty:hidden">{problem && <Alert variant="destructive"><AlertDescription>{problem}</AlertDescription></Alert>}</div>
        {problem && !blocked && (state === "starting" || unsent) && <Button variant="outline" onClick={() => (unsent ? void resend() : setTurn((n) => n + 1))}>{t("retry")}</Button>}
      </DialogContent>
    </Dialog>
  );
}
