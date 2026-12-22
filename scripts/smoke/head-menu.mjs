// 页头「…」任何时候都在最右（用户 12-22：出现新按钮也不能把它挤到中间；`pearnly_core/public/desk/product.css` 的
// `.standard-actions > .menu-btn-group`）。流程驱动（ui_steps.mjs，每一步之后）与冒烟驱动（drive.mjs，探针跑完后）用同一条表达式：
// 量此刻显示着的那一页，回违规说明的数组；空数组 = 没有「…」或它就在最右；量的时候出错也算违规，不当成通过。
export const HEAD_MENU_NOT_LAST = `(() => { try {
  const page = [...document.querySelectorAll(".page-container[data-page-route]")].find((e) => e.offsetParent !== null);
  const head = page && page.querySelector(".page-head");
  const menu = head && head.querySelector(".standard-actions > .menu-btn-group");
  const box = menu && menu.getBoundingClientRect();
  if (!box || !box.width) return [];
  const out = [];
  const edge = document.documentElement.clientWidth;
  if (box.right > edge + 1) out.push("menu is cut off: right " + Math.round(box.right) + " > " + edge);
  for (const el of head.querySelectorAll("button, a, input, .indicator-pill")) {
    if (menu.contains(el) || el.closest(".dropdown-menu")) continue;
    const rect = el.getBoundingClientRect();
    if (rect.width && rect.right > box.left + 1) {
      out.push("「" + (el.innerText || el.title || el.className || "").trim().slice(0, 24) + "」 right " + Math.round(rect.right) + " > menu left " + Math.round(box.left));
    }
  }
  return out;
} catch (error) { return ["not measured: " + error.message]; } })()`;
