// 全屏时浮在画面上的工具栏什么时候出来（D-254）：平时收着，鼠标停在顶边才出，离开就收。
// 对方窗口的标题栏常常就贴着顶边，所以认得很窄：只认最顶上几像素、工具栏自己那一段（两个角留给对方窗口的按钮），
// 停住一下才算；按着键（把对方的窗口拖到顶边）不算；在顶上按过、松过键也不算（刚拖到顶边松手、点了对方的标题栏），要先离开那一条再来。

/** 顶边多高算「碰到顶边」；停多久才出；离开多久收；刚进全屏先露多久，让人知道它在哪。 */
export const EDGE_PX = 2, DWELL_MS = 300, LEAVE_MS = 500, INTRO_MS = 3000;

/** 从露着开始；出来、收起时叫 set。返回：不再管。 */
export function bindEdgeBar(bar: HTMLElement, set: (open: boolean) => void): () => void {
  let open = true, next: boolean | null = null, clicked = false, covered = false;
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
      if (!to && bar.matches(":hover")) return; // 鼠标一直停在上面没动过（刚点了「全屏」）：不从底下收走，动了再说
      set((open = to));
      if (to && covered) later(false, INTRO_MS); // 页面看不到鼠标在哪：露一会儿，没人来就收
    }, ms);
  };
  const shown = () => bar.dataset.closed === undefined;
  // offsetLeft 这几个不算收起时的位移：收着也知道它会出在哪一段
  const within = (e: PointerEvent, height: number) => e.clientY < height && e.clientX >= bar.offsetLeft && e.clientX < bar.offsetLeft + bar.offsetWidth;
  const move = (e: PointerEvent) => {
    covered = false;
    if (shown()) {
      if (!within(e, bar.offsetHeight)) return later(false, LEAVE_MS);
      forget();
      if (!open) set((open = true)); // 因为别的原因露着（没连着、菜单开着）时鼠标进来了：那个原因没了也先别从鼠标底下收走
      return;
    }
    if (!within(e, bar.offsetHeight)) clicked = false;
    if (within(e, EDGE_PX) && !clicked && !e.buttons) later(true, DWELL_MS);
    else forget();
  };
  const press = (e: PointerEvent) => {
    if (shown()) return;
    clicked = within(e, bar.offsetHeight);
    forget();
  };
  /** 页面收到「离开」有两种（D-256）。真出了这一屏（顶上还有一台显示器）：没停在顶边，不出、该收就收。人还在这一屏里，是浏览器自己的东西
   *  （Edge 全屏时从顶边滑下来的圆叉）盖住了鼠标：停没停住照算，已经露着的也多留一会儿。 */
  const leave = (e: PointerEvent) => {
    const outside = e.clientX < 0 || e.clientY < 0 || e.clientX >= innerWidth || e.clientY >= innerHeight;
    covered = !outside;
    if (shown()) later(false, outside ? LEAVE_MS : INTRO_MS);
    else if (outside) forget();
    else if (within(e, EDGE_PX) && !clicked && !e.buttons) later(true, DWELL_MS);
  };
  const root = document.documentElement;
  document.addEventListener("pointermove", move, true);
  document.addEventListener("pointerdown", press, true);
  document.addEventListener("pointerup", press, true);
  root.addEventListener("pointerleave", leave);
  later(false, INTRO_MS);
  return () => {
    forget();
    document.removeEventListener("pointermove", move, true);
    document.removeEventListener("pointerdown", press, true);
    document.removeEventListener("pointerup", press, true);
    root.removeEventListener("pointerleave", leave);
  };
}
