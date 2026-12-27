// 远程控制 · 电脑的终端（控制端，ADR-030）：显示与输入用 xterm.js（标准终端组件），只在打开时加载。
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import "@xterm/xterm/css/xterm.css";
import { XIcon } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { rc, REMOTE_KEYS, t } from "@/i18n";
import { reportCaught } from "@/lib/caught";
import { RemoteFailure, type RemoteLink, type TerminalPipe } from "@/lib/remote-link";

export default function RemoteTerminal({ link, onClose }: { link: RemoteLink; onClose: () => void }) {
  const box = useRef<HTMLDivElement>(null);
  const pipe = useRef<TerminalPipe | null>(null);
  const [problem, setProblem] = useState("");

  useEffect(() => {
    if (!box.current) return;
    const style = getComputedStyle(box.current);
    const term = new Terminal({
      cursorBlink: true, convertEol: false, scrollback: 2000,
      fontFamily: style.fontFamily, fontSize: Number.parseFloat(style.fontSize),
      theme: { background: style.backgroundColor, foreground: style.color, cursor: style.color },
    });
    const fit = new FitAddon();
    term.loadAddon(fit);
    term.open(box.current);
    fit.fit();
    let alive = true;
    void link.terminal(term.cols, term.rows, (data) => term.write(data), () => alive && onClose()).then((made) => {
      if (!alive) return made.close();
      pipe.current = made;
      term.onData(made.write);
      term.onResize(({ cols, rows }) => made.resize(cols, rows));
      term.focus();
    }).catch((e: unknown) => {
      if (!(e instanceof RemoteFailure)) reportCaught(e, "remote");
      if (alive) setProblem((e instanceof RemoteFailure && e.message) || t("somethingWrong"));
    });
    const observer = new ResizeObserver(() => fit.fit());
    observer.observe(box.current);
    return () => {
      alive = false;
      observer.disconnect();
      pipe.current?.close();
      pipe.current = null;
      term.dispose();
    };
  }, [link, onClose]);

  return (
    <section className="cc-remote-panel" aria-label={rc.terminal} data-slot="cc-remote-terminal">
      <header className="cc-remote-panel-head">
        <h2 className="min-w-0 flex-1 ps-(--cc-space-12)">{rc.terminal}</h2>
        <Button variant="ghost" size="icon" aria-label={rc.closeTerminal} title={rc.closeTerminal} onClick={onClose}><XIcon /></Button>
      </header>
      {problem && <Alert variant="destructive" className="m-(--cc-space-12)"><AlertDescription>{problem}</AlertDescription></Alert>}
      <div ref={box} className="cc-remote-term" />
      <div className="cc-remote-keys" onPointerDown={(e) => e.preventDefault()}>
        {REMOTE_KEYS.terminal.map(([label, code]) => <Button key={label} size="xs" variant="secondary" onClick={() => pipe.current?.write(code)}>{label}</Button>)}
      </div>
    </section>
  );
}
