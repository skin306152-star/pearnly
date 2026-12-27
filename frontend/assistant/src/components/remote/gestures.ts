// 手指在画面上的动作 → 电脑上的鼠标（ADR-030）。画面可以放大：两指捏合缩放、放大后单指拖是挪画面。
//   点一下 = 单击；快速点两下 = 双击；长按 = 右键；长按后拖 = 按住左键拖；没放大时单指拖、任何时候两指拖 = 滚动。
import type { RemoteLink } from "@/lib/remote-link";

export type View = { scale: number; x: number; y: number };
export const FIT: View = { scale: 1, x: 0, y: 0 };
const MAX_SCALE = 5;
const MOVE_PX = 9;
const LONG_MS = 380;
const DOUBLE_MS = 320;
const DOUBLE_PX = 38;

type Box = { width: number; height: number };
type Point = { x: number; y: number };

/** 画面（电脑的宽高比）放进这块地方时占多大、左上角在哪。 */
export function fitted(area: Box, screen: Box): Box & Point {
  const ratio = Math.min(area.width / Math.max(1, screen.width), area.height / Math.max(1, screen.height));
  const width = screen.width * ratio, height = screen.height * ratio;
  return { width, height, x: (area.width - width) / 2, y: (area.height - height) / 2 };
}

/** 放大后不让画面拖出空边；比那块地方窄的方向居中不动。 */
export function clampView(view: View, area: Box, screen: Box): View {
  const scale = Math.min(MAX_SCALE, Math.max(1, view.scale));
  const base = fitted(area, screen);
  const keep = (offset: number, start: number, length: number, room: number) => {
    const size = length * scale;
    if (size <= room) return (room - size) / 2 - start * scale;
    return Math.min(-start * scale, Math.max(room - size - start * scale, offset));
  };
  return { scale, x: keep(view.x, base.x, base.width, area.width), y: keep(view.y, base.y, base.height, area.height) };
}

/** 手指在那块地方里的位置 → 电脑屏幕上的位置；落在画面外的贴到边上。 */
export function toScreen(point: Point, view: View, area: Box, screen: Box): Point {
  const base = fitted(area, screen);
  const at = (value: number, offset: number, start: number, length: number, full: number) =>
    Math.min(full, Math.max(0, (((value - offset) / view.scale - start) / Math.max(1, length)) * full));
  return { x: at(point.x, view.x, base.x, base.width, screen.width), y: at(point.y, view.y, base.y, base.height, screen.height) };
}

/** 电脑屏幕上的位置此刻在那块地方的哪里（toScreen 反过来）。 */
function fromScreen(point: Point, view: View, area: Box, screen: Box): Point {
  const base = fitted(area, screen);
  return {
    x: (base.x + (point.x / Math.max(1, screen.width)) * base.width) * view.scale + view.x,
    y: (base.y + (point.y / Math.max(1, screen.height)) * base.height) * view.scale + view.y,
  };
}

const EDGE_PX = 48;
/** 把电脑上的这一点挪进看得见的地方：放大着点了输入框，手机键盘弹出来把画面变矮时，输入框不被挤出去。 */
export function reveal(view: View, area: Box, screen: Box, point: Point): View {
  const at = fromScreen(point, view, area, screen);
  const into = (value: number, room: number) => Math.min(Math.max(value, Math.min(EDGE_PX, room / 2)), Math.max(room - EDGE_PX, room / 2)) - value;
  return clampView({ ...view, x: view.x + into(at.x, area.width), y: view.y + into(at.y, area.height) }, area, screen);
}

export type Touch = { x: number; y: number; kind: "tap" | "hold"; /** 电脑屏幕上的位置 */ remote: Point };

export function bindGestures(stage: HTMLElement, link: RemoteLink, get: () => View, set: (view: View) => void, onTouch: (touch: Touch) => void): () => void {
  const fingers = new Map<number, Point>();
  let mode: "idle" | "pending" | "scroll" | "pan" | "armed" | "drag" | "two" = "idle";
  let start: Point = { x: 0, y: 0 };
  let anchor: Point = { x: 0, y: 0 };
  let pinch = { gap: 0, middle: { x: 0, y: 0 }, view: FIT, kind: "" as "" | "zoom" | "scroll" };
  let timer: ReturnType<typeof setTimeout> | undefined;
  let tapped = { at: 0, x: 0, y: 0, anchor };

  const area = (): Box => ({ width: stage.clientWidth, height: stage.clientHeight });
  const local = (e: PointerEvent): Point => {
    const box = stage.getBoundingClientRect();
    return { x: e.clientX - box.left, y: e.clientY - box.top };
  };
  const remote = (point: Point) => toScreen(point, get(), area(), link.size());
  const place = (view: View) => set(clampView(view, area(), link.size()));
  /** 手指走的距离 → 电脑上的距离。 */
  const unit = () => link.size().width / Math.max(1, fitted(area(), link.size()).width * get().scale);
  const pair = () => {
    const [a, b] = [...fingers.values()];
    return { gap: Math.hypot(a.x - b.x, a.y - b.y), middle: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 } };
  };
  const letGo = () => {
    if (mode === "drag") {
      const at = remote([...fingers.values()][0] ?? start);
      link.release(at.x, at.y);
    } else if (mode === "scroll" || (mode === "two" && pinch.kind === "scroll")) link.scroll(anchor.x, anchor.y, 0, 0, "end");
  };

  const down = (e: PointerEvent) => {
    if (e.pointerType === "mouse" || (e.target as Element).closest?.("button")) return; // 真鼠标另有一套（mouse.ts）；画面上的「重试」留给它自己
    e.preventDefault();
    stage.setPointerCapture(e.pointerId);
    const at = local(e);
    if (fingers.size === 1) {
      clearTimeout(timer);
      letGo();
      fingers.set(e.pointerId, at);
      mode = "two";
      pinch = { ...pair(), view: get(), kind: "" };
      anchor = remote(pinch.middle);
      return;
    }
    if (fingers.size) return;
    fingers.set(e.pointerId, at);
    start = at;
    anchor = remote(at);
    mode = "pending";
    timer = setTimeout(() => {
      if (mode !== "pending") return;
      mode = "armed";
      onTouch({ ...start, kind: "hold", remote: anchor });
      navigator.vibrate?.(12);
    }, LONG_MS);
  };
  const move = (e: PointerEvent) => {
    const before = fingers.get(e.pointerId);
    if (!before) return;
    const at = local(e);
    fingers.set(e.pointerId, at);
    if (mode === "two") {
      if (fingers.size < 2) return;
      const now = pair();
      const dx = now.middle.x - pinch.middle.x, dy = now.middle.y - pinch.middle.y;
      if (!pinch.kind) {
        if (Math.abs(now.gap - pinch.gap) > MOVE_PX * 1.5) pinch.kind = "zoom";
        else if (Math.hypot(dx, dy) > MOVE_PX) {
          pinch.kind = "scroll";
          link.scroll(anchor.x, anchor.y, dx * unit(), dy * unit(), "begin");
          pinch.middle = now.middle;
          return;
        } else return;
      }
      if (pinch.kind === "scroll") {
        link.scroll(anchor.x, anchor.y, dx * unit(), dy * unit(), "move");
        pinch.middle = now.middle;
        return;
      }
      const from = pinch.view;
      const scale = Math.min(MAX_SCALE, Math.max(1, (from.scale * now.gap) / Math.max(1, pinch.gap)));
      place({ scale, x: now.middle.x - ((pinch.middle.x - from.x) / from.scale) * scale, y: now.middle.y - ((pinch.middle.y - from.y) / from.scale) * scale });
      return;
    }
    const far = Math.hypot(at.x - start.x, at.y - start.y);
    const step = { x: at.x - before.x, y: at.y - before.y };
    if (mode === "pending" && far > MOVE_PX) {
      clearTimeout(timer);
      mode = get().scale > 1.01 ? "pan" : "scroll";
      if (mode === "scroll") return link.scroll(anchor.x, anchor.y, (at.x - start.x) * unit(), (at.y - start.y) * unit(), "begin");
    }
    if (mode === "armed" && far > MOVE_PX) {
      mode = "drag";
      link.press(anchor.x, anchor.y);
    }
    if (mode === "scroll") link.scroll(anchor.x, anchor.y, step.x * unit(), step.y * unit(), "move");
    else if (mode === "pan") place({ ...get(), x: get().x + step.x, y: get().y + step.y });
    else if (mode === "drag") {
      const to = remote(at);
      link.drag(to.x, to.y);
    }
  };
  const up = (e: PointerEvent) => {
    if (!fingers.has(e.pointerId)) return;
    clearTimeout(timer);
    const at = local(e);
    if (mode === "pending" && e.type === "pointerup") {
      const twice = e.timeStamp - tapped.at < DOUBLE_MS && Math.hypot(at.x - tapped.x, at.y - tapped.y) < DOUBLE_PX;
      // Windows 只认两下落在几个像素以内的双击：手指第二下总会偏一点，按第一下的位置点
      const to = twice ? tapped.anchor : anchor;
      tapped = twice ? { at: 0, x: 0, y: 0, anchor } : { at: e.timeStamp, x: at.x, y: at.y, anchor };
      link.click(to.x, to.y, "left", twice ? 2 : 1);
      onTouch({ ...start, kind: "tap", remote: to });
    } else if (mode === "armed" && e.type === "pointerup") link.click(anchor.x, anchor.y, "right");
    else letGo();
    fingers.delete(e.pointerId);
    // 两指里先抬起一只：剩下那只不再当成点按，等全抬起
    mode = fingers.size ? "two" : "idle";
    if (fingers.size) pinch.kind = "zoom";
  };
  const menu = (e: Event) => e.preventDefault();
  stage.addEventListener("pointerdown", down);
  stage.addEventListener("pointermove", move);
  stage.addEventListener("pointerup", up);
  stage.addEventListener("pointercancel", up);
  stage.addEventListener("contextmenu", menu);
  return () => {
    clearTimeout(timer);
    stage.removeEventListener("pointerdown", down);
    stage.removeEventListener("pointermove", move);
    stage.removeEventListener("pointerup", up);
    stage.removeEventListener("pointercancel", up);
    stage.removeEventListener("contextmenu", menu);
  };
}
