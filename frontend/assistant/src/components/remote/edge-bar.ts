// 全屏时浮在画面上的工具栏什么时候出来（D-254）：平时收着，鼠标停在顶边才出，离开就收。
// 对方窗口的标题栏常常就贴着顶边，所以认得很窄：只认最顶上几像素、工具栏自己那一段（两个角留给对方窗口的按钮），
// 停住一下才算；按着键（把对方的窗口拖到顶边）不算，刚在顶边点过也不算，要离开顶边再来。

/** 顶边多高算「碰到顶边」；停多久才出；离开多久收；刚进全屏先露多久，让人知道它在哪。 */
export const EDGE_PX = 2, DWELL_MS = 300, LEAVE_MS = 500, INTRO_MS = 3000;

/** 从露着开始；出来、收起时叫 set。返回：不再管。 */
export function bindEdgeBar(bar: HTMLElement, set: (open: boolean) => void): () => void {
  let open = true, next: boolean | null = null, clicked = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const forget = () => {
    clearTimeout(timer);
    next = null;
  };
  const later = (to: boolean, ms: number) => {
    if (next === to || open === to) return;
    forget();
    next = to;
    timer = setTimeout(() => {
      next = null;
      set((open = to));
    }, ms);
  };
  const shown = () => bar.dataset.closed === undefined;
  // offsetLeft 这几个不算收起时的位移：收着也知道它会出在哪一段
  const within = (e: PointerEvent, height: number) => e.clientY < height && e.clientX >= bar.offsetLeft && e.clientX < bar.offsetLeft + bar.offsetWidth;
  const move = (e: PointerEvent) => {
    if (shown()) {
      if (!within(e, bar.offsetHeight)) return later(false, LEAVE_MS);
      forget();
      if (!open) set((open = true)); // 因为别的原因露着（没连着、菜单开着）时鼠标进来了：那个原因没了也先别从鼠标底下收走
      return;
    }
    const edge = within(e, EDGE_PX);
    if (!edge) clicked = false;
    if (edge && !clicked && !e.buttons) later(true, DWELL_MS);
    else forget();
  };
  const down = () => {
    if (shown()) return;
    clicked = true;
    forget();
  };
  /** 鼠标出了这一屏（顶上还有一台显示器）：没停在顶边。 */
  const leave = () => (shown() ? later(false, LEAVE_MS) : forget());
  const root = document.documentElement;
  document.addEventListener("pointermove", move, true);
  document.addEventListener("pointerdown", down, true);
  root.addEventListener("pointerleave", leave);
  later(false, INTRO_MS);
  return () => {
    forget();
    document.removeEventListener("pointermove", move, true);
    document.removeEventListener("pointerdown", down, true);
    root.removeEventListener("pointerleave", leave);
  };
}
