// 扫电脑上的二维码：全屏相机。读码、相机、权限三步都用共用读码器（pearnly_core/public/scan/reader.js，浏览器自带读码优先），
// 这里只有界面。相机打不开时按原因说一句；从系统设置里开了权限切回来自动重试。
import { useEffect, useRef, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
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
  text_key: (reason: string) => string;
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

/** `onCode` 回空串 = 认了，关掉；回一句话 = 不行，留在相机里显示这句、接着读别的码。 */
export function Scanner({ open, onClose, onCode }: { open: boolean; onClose: () => void; onCode: (text: string) => Promise<string> }) {
  const video = useRef<HTMLVideoElement>(null);
  const [state, setState] = useState<"starting" | "reading" | "checking">("starting");
  const [problem, setProblem] = useState("");
  const [play, setPlay] = useState<(() => void) | null>(null);
  const [turn, setTurn] = useState(0);
  const settings = useRef(false);
  const handler = useRef(onCode);
  handler.current = onCode;

  useEffect(() => {
    if (!open) return;
    let alive = true;
    let reader: Reader | null = null;
    setState("starting");
    setProblem("");
    setPlay(null);
    const failed = (key: string) => alive && setProblem(rc.camera[key] ?? rc.camera.failed);
    void loadScan().then((scan) => {
      if (!alive || !video.current) return;
      reader = scan.reader({
        video: video.current,
        kind: "qr",
        on_started: () => alive && setState("reading"),
        on_play_blocked: (go) => alive && setPlay(() => () => { setPlay(null); go(); }),
        on_error: (error) => {
          const why = scan.reason(error);
          settings.current = scan.needs_settings(why);
          failed(scan.text_key(why));
        },
        on_result: async (text) => {
          if (!alive) return;
          setState("checking");
          const said = await handler.current(text);
          if (!alive) return;
          setProblem(said);
          setState("reading");
          if (said) reader?.resume(text);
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
      document.removeEventListener("visibilitychange", back);
    };
  }, [open, turn]);

  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent aria-describedby={undefined} data-slot="cc-remote-scanner" className="cc-remote-scanner">
        <DialogTitle>{rc.scanComputer}</DialogTitle>
        <div className="cc-remote-camera">
          <video ref={video} playsInline muted />
          {state !== "reading" && !problem && <Spinner />}
          {play && <Button variant="secondary" onClick={play}>{rc.tapToPlay}</Button>}
        </div>
        <div aria-live="polite" className="empty:hidden">{problem && <Alert variant="destructive"><AlertDescription>{problem}</AlertDescription></Alert>}</div>
        {problem && state === "starting" && <Button variant="outline" onClick={() => setTurn((n) => n + 1)}>{t("retry")}</Button>}
      </DialogContent>
    </Dialog>
  );
}
