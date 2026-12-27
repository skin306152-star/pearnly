// 真鼠标在画面上的动作 → 电脑上的鼠标（ADR-030）。和手指（gestures.ts）分开：鼠标有左中右键、有滚轮、不用按着也会移动。
import type { RemoteLink } from "@/lib/remote-link";
import { toScreen, type View } from "@/components/remote/gestures";

const DOUBLE_MS = 450, DOUBLE_PX = 5;
/** 滚轮按「行」「页」报时折成像素（Firefox、少数鼠标）。 */
const LINE_PX = 40, PAGE_PX = 600;
const SCROLL_END_MS = 120;
/** 电脑那边把手指走的 1 像素当 3.5 份、120 份一格；浏览器滚轮一格报 100 像素。折回来，一格还是一格。 */
const WHEEL = 120 / 100 / 3.5;
const BUTTONS = ["left", "middle", "right"] as const;
const HELD = { left: 1, right: 2, middle: 4 } as const; // PointerEvent.buttons 里各占哪一位
export type MouseButton = (typeof BUTTONS)[number];

export function bindMouse(stage: HTMLElement, link: RemoteLink, get: () => View): () => void {
  const area = () => ({ width: stage.clientWidth, height: stage.clientHeight });
  const at = (e: MouseEvent) => {
    const box = stage.getBoundingClientRect();
    return toScreen({ x: e.clientX - box.left, y: e.clientY - box.top }, get(), area(), link.size());
  };
  let held: MouseButton | null = null;
  let last = { time: 0, x: 0, y: 0, button: "" };
  let frame = 0, moved: PointerEvent | null = null;
  let scrolling: ReturnType<typeof setTimeout> | undefined;

  const send = () => {
    frame = 0;
    if (!moved) return;
    const to = at(moved);
    moved = null;
    if (held) link.drag(to.x, to.y, held);
    else link.hover(to.x, to.y);
  };
  const move = (e: PointerEvent) => {
    if (e.pointerType !== "mouse") return;
    if (held && !(e.buttons & HELD[held])) return up(e); // 左右键一起按时，先松的那个只报成移动
    moved = e;
    frame ||= requestAnimationFrame(send); // 鼠标一秒能报上千次，跟着屏幕刷新发就够
  };
  const down = (e: PointerEvent) => {
    if (e.pointerType !== "mouse" || held || !BUTTONS[e.button] || (e.target as Element).closest?.("button")) return;
    e.preventDefault();
    stage.setPointerCapture(e.pointerId);
    if (frame) (cancelAnimationFrame(frame), send());
    held = BUTTONS[e.button];
    const twice = last.button === held && e.timeStamp - last.time < DOUBLE_MS && Math.hypot(e.clientX - last.x, e.clientY - last.y) < DOUBLE_PX;
    last = twice ? { time: 0, x: 0, y: 0, button: "" } : { time: e.timeStamp, x: e.clientX, y: e.clientY, button: held };
    const to = at(e);
    link.hover(to.x, to.y);
    link.press(to.x, to.y, held, twice ? 2 : 1);
  };
  const up = (e: PointerEvent) => {
    if (e.pointerType !== "mouse" || !held) return;
    if (e.type !== "pointercancel" && e.buttons & HELD[held]) return;
    if (frame) (cancelAnimationFrame(frame), send());
    const to = at(e);
    link.release(to.x, to.y, held);
    held = null;
  };
  const wheel = (e: WheelEvent) => {
    e.preventDefault(); // 也拦住 Ctrl + 滚轮把整个网页放大
    const to = at(e), step = e.deltaMode === 1 ? LINE_PX : e.deltaMode === 2 ? PAGE_PX : 1;
    // 手指往上推是内容往上走，滚轮往下是内容往上走：方向相反
    link.scroll(to.x, to.y, -e.deltaX * step * WHEEL, -e.deltaY * step * WHEEL, scrolling ? "move" : "begin");
    clearTimeout(scrolling);
    scrolling = setTimeout(() => {
      scrolling = undefined;
      link.scroll(to.x, to.y, 0, 0, "end");
    }, SCROLL_END_MS);
  };
  const on = { pointermove: move, pointerdown: down, pointerup: up, pointercancel: up };
  for (const [name, work] of Object.entries(on)) stage.addEventListener(name, work as EventListener);
  stage.addEventListener("wheel", wheel, { passive: false });
  return () => {
    cancelAnimationFrame(frame);
    clearTimeout(scrolling);
    for (const [name, work] of Object.entries(on)) stage.removeEventListener(name, work as EventListener);
    stage.removeEventListener("wheel", wheel);
  };
}
