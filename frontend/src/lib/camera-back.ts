/** 相机被设成「不允许」以后：在地址栏的图标里改回允许、或去设置里开了再切回来，就叫一次 `retry`。回一个取消用的函数。
 *  与后台扫码同一条规矩（`pearnly_core/public/desk/scan.js` 的 `wait_allowed`）；这一页是独立打包的，不为几行带上整份读码器。
 *  页面还看不见时不叫，等切回来；浏览器不报权限变化时（旧 Safari）只靠切回来那一条。 */
export function onCameraBack(retry: () => void): () => void {
  let status: PermissionStatus | null = null;
  let over = false;
  const stop = () => {
    over = true;
    document.removeEventListener("visibilitychange", back);
    status?.removeEventListener?.("change", changed);
  };
  const back = () => {
    if (over || document.visibilityState !== "visible") return;
    stop();
    retry();
  };
  const changed = () => {
    if (status?.state !== "denied") back();
  };
  document.addEventListener("visibilitychange", back);
  navigator.permissions?.query({ name: "camera" as PermissionName }).then(
    (found) => {
      status = found;
      if (!over) found.addEventListener?.("change", changed);
    },
    () => undefined, // 旧浏览器没有这一项：预期内
  );
  return stop;
}
