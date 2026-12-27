// 远程控制 · 电脑的终端（控制端，ADR-030）：显示与输入用 xterm.js（标准终端组件），只在打开时加载。
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import "@xterm/xterm/css/xterm.css";
import { XIcon } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { KeyButton } from "@/components/remote/key-button";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import { rc, REMOTE_KEYS, t } from "@/i18n";
import { reportCaught } from "@/lib/caught";
import { LinkLost, type RemoteLink, type TerminalPipe, unexpected } from "@/lib/remote-link";
import { failureText } from "@/lib/remote-transfers";

// 连接断了以后屏幕上原来的字留着；连上了开一个新的终端（原来那个随连接结束了），并在屏幕上写明
export default function RemoteTerminal({ link, hidden, onOutput, onClose }: { link: RemoteLink | null; hidden?: boolean; onOutput: () => void; onClose: () => void }) {
  const box = useRef<HTMLDivElement>(null);
  const pipe = useRef<TerminalPipe | null>(null);
  const screen = useRef<Terminal | null>(null);
  const opened = useRef(false);
  const closing = useRef(onClose);
  closing.current = onClose;
  const output = useRef(onOutput);
  output.current = onOutput;
  const [problem, setProblem] = useState("");
  const [turn, setTurn] = useState(0);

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
    term.onData((text) => pipe.current?.write(text));
    term.onResize(({ cols, rows }) => pipe.current?.resize(cols, rows));
    screen.current = term;
    const observer = new ResizeObserver(() => fit.fit());
    observer.observe(box.current);
    return () => {
      observer.disconnect();
      term.dispose();
      screen.current = null;
    };
  }, []);

  useEffect(() => {
    const term = screen.current;
    if (!link || !term) return;
    let alive = true;
    setProblem("");
    void link.terminal(term.cols, term.rows, (data) => {
      if (!alive) return;
      output.current();
      term.write(data);
    }, (lost) => alive && !lost && closing.current()).then((made) => {
      if (!alive) return made.close();
      if (opened.current) term.write(`\r\n\r\n[${rc.newTerminal}]\r\n`);
      opened.current = true;
      pipe.current = made;
      term.focus();
    }).catch((e: unknown) => {
      if (unexpected(e)) reportCaught(e, "remote");
      if (alive && !(e instanceof LinkLost)) setProblem(failureText(e));
    });
    return () => {
      alive = false;
      pipe.current?.close();
      pipe.current = null;
    };
  }, [link, turn]);

  return (
    <section className="cc-remote-panel" aria-label={rc.terminal} data-slot="cc-remote-terminal" hidden={hidden}>
      <header className="cc-remote-panel-head">
        <h2 className="min-w-0 flex-1 ps-(--cc-space-12)">{rc.terminal}</h2>
        <Button variant="ghost" size="icon" aria-label={rc.closeTerminal} title={rc.closeTerminal} onClick={onClose}><XIcon /></Button>
      </header>
      {!link && <p className="cc-remote-again" role="status"><Spinner />{rc.reconnecting}</p>}
      {problem && (
        <Alert variant="destructive" className="m-(--cc-space-12) w-auto">
          <AlertDescription className="flex items-center gap-(--cc-space-8)">
            <span className="min-w-0 flex-1">{problem}</span>
            <Button variant="outline" size="sm" disabled={!link} onClick={() => setTurn((n) => n + 1)}>{t("retry")}</Button>
          </AlertDescription>
        </Alert>
      )}
      <div ref={box} className="cc-remote-term" />
      <div className="cc-remote-keys" onPointerDown={(e) => e.preventDefault()}>
        {REMOTE_KEYS.terminal.map(([label, code]) => <KeyButton key={label} label={label} repeat={/\[[A-D]$/.test(code)} disabled={!link} onPress={() => pipe.current?.write(code)} />)}
      </div>
    </section>
  );
}
