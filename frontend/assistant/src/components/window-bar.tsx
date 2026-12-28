// CC 桌面版窗口没有系统标题栏，由页面自己画（lib/desktop.ts 的 windowAction）：可拖动的空白、最小化 / 最大化 / 关闭。
// 对话页的标题栏（assistant.tsx）与远程控制的那一屏（components/remote/）共用。
import { CopyIcon, MinusIcon, SquareIcon, XIcon } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Marquee } from "@/components/ui/marquee";
import { t } from "@/i18n";
import { useFramelessWindow, windowAction } from "@/lib/desktop";

/** 标题栏空白处：按住拖动窗口、双击最大化（同系统标题栏）。 */
export function dragHandlers(onToggle: () => void) {
  return {
    onMouseDown: (e: React.MouseEvent) => {
      if (e.button !== 0 || e.detail > 1 || (e.target as HTMLElement).closest("button, a, input, [role=menu]")) return;
      void windowAction("move");
    },
    onDoubleClick: (e: React.MouseEvent) => {
      if ((e.target as HTMLElement).closest("button, a, input")) return;
      onToggle();
    },
  };
}

export function useMaximized(enabled: boolean) {
  const [maximized, setMaximized] = useState(false);
  useEffect(() => {
    if (!enabled) return;
    const sync = () => void windowAction("state").then((r) => setMaximized(Boolean(r.maximized)));
    sync();
    window.addEventListener("resize", sync);
    return () => window.removeEventListener("resize", sync);
  }, [enabled]);
  const toggle = useCallback(() => void windowAction("maximize").then((r) => setMaximized(Boolean(r.maximized))), []);
  return { maximized, toggle };
}

export function WindowButtons({ maximized, toggle }: { maximized: boolean; toggle: () => void }) {
  return (
    <div className="flex items-stretch self-stretch">
      <Button variant="ghost" size="icon" className="cc-winbtn" onClick={() => void windowAction("minimize")} aria-label={t("minimize")} title={t("minimize")}>
        <MinusIcon />
      </Button>
      <Button variant="ghost" size="icon" className="cc-winbtn" onClick={toggle} aria-label={t(maximized ? "restore" : "maximize")} title={t(maximized ? "restore" : "maximize")}>
        {maximized ? <CopyIcon className="size-(--cc-icon-xs) scale-x-(--cc-mirror)" /> : <SquareIcon className="size-(--cc-icon-xs)" />}
      </Button>
      <Button variant="ghost" size="icon" className="cc-winbtn" data-close="" onClick={() => void windowAction("close")} aria-label={t("closeWindow")} title={t("closeWindow")}>
        <XIcon />
      </Button>
    </div>
  );
}

/** 盖满整个窗口的一屏（远程控制）自己带的那一条：名称、可拖动的空白、窗口按钮。点它不抢走键盘的落点。 */
export function WindowBar({ title }: { title: string }) {
  const { maximized, toggle } = useMaximized(true);
  const drag = dragHandlers(toggle);
  return (
    <div className="cc-titlebar cc-remote-winbar pe-0" data-slot="cc-remote-window-bar" onMouseDown={(e) => (e.preventDefault(), drag.onMouseDown(e))} onDoubleClick={drag.onDoubleClick}>
      <span className="cc-remote-winbar-name"><Marquee className="block">{title}</Marquee></span>
      <WindowButtons maximized={maximized} toggle={toggle} />
    </div>
  );
}

/** 要不要画窗口那一条：CC 桌面版里、不在全屏时。 */
export function useWindowBar(): boolean {
  const frameless = useFramelessWindow();
  const [full, setFull] = useState(!!document.fullscreenElement);
  useEffect(() => {
    const change = () => setFull(!!document.fullscreenElement);
    document.addEventListener("fullscreenchange", change);
    return () => document.removeEventListener("fullscreenchange", change);
  }, []);
  return frameless && !full;
}
