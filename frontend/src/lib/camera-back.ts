/** 相机被设成「不允许」以后：在地址栏的图标里改回允许、或去设置里开了再切回来，就叫一次 `retry`。回一个取消用的函数。
 *  与后台扫码同一条规矩（`pearnly_core/public/desk/scan.js` 的 `wait_allowed`、`public/scan/reader.js` 的 `on_back`）；这一页是独立打包的，不为几行带上整份读码器。
 *  「切回来」要先真的离开过：手机系统的授权框一弹页面就算看不见，点了「不允许」框一收又算看得见，那不是从设置回来（D-155）。
 *  页面还看不见时不叫，等切回来；浏览器不报权限变化时（旧 Safari）只靠切回来那一条。
 *  权限变化只认「原来是不允许、现在是允许」：一次性授权自己变状态不算，不然手机系统不给相机时会没完没了地再弹（D-155）；
 *  LINE 里没有地址栏图标，不听这一条。 */
export function onCameraBack(retry: () => void): () => void {
  let status: PermissionStatus | null = null;
  let over = false;
  let refused = false;
  let left = false;
  const stop = () => {
    over = true;
    document.removeEventListener("visibilitychange", seen);
    status?.removeEventListener?.("change", changed);
  };
  const go = () => {
    if (over) return;
    stop();
    retry();
  };
  const seen = () => {
    if (document.visibilityState !== "visible") left = true;
    else if (left) go();
  };
  const changed = () => {
    const allowed = refused && status?.state === "granted";
    refused = status?.state === "denied";
    if (!allowed) return;
    if (document.visibilityState === "visible") go();
    else left = true;
  };
  document.addEventListener("visibilitychange", seen);
  if (/\bLine\//.test(navigator.userAgent)) return stop;
  navigator.permissions?.query({ name: "camera" as PermissionName }).then(
    (found) => {
      status = found;
      refused = found.state === "denied";
      if (!over) found.addEventListener?.("change", changed);
    },
    () => undefined, // 旧浏览器没有这一项：预期内
  );
  return stop;
}
