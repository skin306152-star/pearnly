// 手机键盘上没有的那些键（画面与终端共用）。按住不放会连着发，同实体键盘；不抢走打字的焦点由外面那一行管。
import { useEffect, useRef } from "react";
import { Button } from "@/components/ui/button";

const HOLD_MS = 400, EVERY_MS = 70;

export function KeyButton({ label, repeat, disabled, onPress }: { label: string; repeat?: boolean; disabled?: boolean; onPress: () => void }) {
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const repeated = useRef(false);
  const press = useRef(onPress);
  press.current = onPress;
  const stop = () => clearTimeout(timer.current);
  // 断线变成不可点、面板关掉：手指还没抬也停
  useEffect(() => stop, [disabled]);
  const start = () => {
    repeated.current = false;
    if (!repeat) return;
    const again = () => {
      repeated.current = true;
      press.current();
      timer.current = setTimeout(again, EVERY_MS);
    };
    timer.current = setTimeout(again, HOLD_MS);
  };
  return (
    <Button size="xs" variant="secondary" disabled={disabled} onPointerDown={start} onPointerUp={stop} onPointerCancel={stop} onPointerLeave={stop}
      onClick={() => { if (!repeated.current) onPress(); repeated.current = false; }}>
      {label}
    </Button>
  );
}
