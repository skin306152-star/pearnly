/* 后台扫码的 Frappe 那一层：扫码画面、读到时的反馈与结果音、按原因的提示。
 * 开相机与读码本身在共用读码器 `pearnly_core/public/scan/reader.js`（`window.PearnlyScan`，不依赖 Frappe），
 * LINE 盘点页用的也是那一份（2026-10-15 合并成一份）；这里只把它接到 Desk。
 *
 * 共用层的扫码器（浏览器能力，多产品共用）：2026-09-26 从 ERP 搬到这里，ERP、Cowork 都用这一份。
 * 只属于 ERP 的部分（扫码弹窗 `p.scan` 与物料选择框扫码）留在 ERP 的 `public/desk/scan.js`。
 */
frappe.provide("frappe.pearnly");
(() => {
	const p = frappe.pearnly;
	const scan = () => window.PearnlyScan;
	p.scan_kind = format => scan().kind(format);
	p.scan_ready = () => Promise.resolve();
	p.scan_supported = () => Boolean(navigator.mediaDevices?.getUserMedia);
	p.scan_stage = () => `<div class="pearnly-scan-stage">
		<video class="pearnly-scan-video" playsinline muted autoplay></video>
		<span class="pearnly-scan-flash" aria-hidden="true"></span>
		<span class="pearnly-scan-check" aria-hidden="true">${frappe.utils.icon("es-line-success", "md")}</span>
		</div>`;
	// "读到了"这一刻的反馈：**只做不像结果的那一部分** —— 闪一下、对勾、震一下。
	// 音效**不在这里**：官方 POS 是"真的进单"才响一声（`pos_item_selector.js` 里只有命中
	// 那一条路径 `play_sound("submit")`），读到就响会变成"一件事两声"（用户 2026-09-23 的
	// 口径）。结果那一声由调用方在**成了 / 没成**的时刻放，见下面的 `p.scan_result_sound`。
	p.scan_feedback = host => {
		// 震动也算提示：账户静音就一起停。判断跟音效同一个开关（`p.sounds_muted`）。
		if (!p.sounds_muted?.()) navigator.vibrate?.(60);
		$(host).find(".pearnly-scan-stage").addClass("pearnly-scan-done");
	};
	// 结果那一声：和官方 POS 完全一致的两个音（命中 `submit`、没命中 `error`），走官方的
	// `play_sound` —— 所以账户静音时它自己就不响了，不用在这儿再判一次。
	p.scan_result_sound = ok => {
		try { frappe.utils.play_sound(ok ? "submit" : "error"); } catch (_error) { /* Muted browser. */ }
	};
	// 相机打不开的原因（共用读码器分类），提示文案在 core 术语表 `common.scan.*`（LINE 盘点页同一份）。
	p.scan_failure = error => scan().reason(error);
	// 第 ③ 步的文案按所在环境给设置路径（读码器 `text_key`：LINE 安卓 / LINE iPhone / 手机浏览器 / iPhone Safari / 电脑）。
	const TEXT = {
		unsupported: () => __("common.scan.unsupported"), in_app: () => __("common.scan.in_app"),
		denied: () => __("common.scan.denied"), denied_android: () => __("common.scan.denied_android"),
		denied_ios: () => __("common.scan.denied_ios"), in_line_android: () => __("common.scan.in_line_android"),
		in_line_ios: () => __("common.scan.in_line_ios"), busy: () => __("common.scan.busy"),
		missing: () => __("common.scan.missing"), decoder: () => __("common.scan.decoder"),
		failed: () => __("common.scan.failed"),
		photo_denied: () => __("common.scan.photo_denied"), photo_line: () => __("common.scan.photo_line"),
	};
	const text_of = reason => (TEXT[scan().text_key(reason)] || TEXT.failed)();
	p.scan_failure_text = error => text_of(p.scan_failure(error));
	// 要去设置里开权限的（③）：人从设置切回来（页面重新可见）、或在地址栏的图标里改成允许，就调 `retry` 自动重开，只等这一次。
	// 那一句提示已经不在眼前（`shown`：人改用手动输入、关掉了）就不再开。
	const wait_allowed = (key, shown, retry) => {
		if (!scan().needs_settings(key)) return;
		scan().on_back(() => { if (shown()) retry(); });
	};
	// 原因那一句放进 `$target`；`reason` 可以是错误对象，也可以是读码器 `on_waiting` 给的原因字符串。
	p.scan_hint = ($target, reason, retry) => {
		const key = typeof reason === "string" ? reason : p.scan_failure(reason);
		const $hint = $("<p class='text-muted'>").text(text_of(key));
		$target.empty().append($hint);
		if (retry) wait_allowed(key, () => $hint[0]?.isConnected && $hint[0].getClientRects().length, retry); // 还在页面里、也没被藏起来
	};
	// 在 LINE 普通内置浏览器里打不开相机：转到 LIFF 打开同一页（LINE 会弹原生相机授权）。转了返回 true。
	// 只给没有未保存内容的页面用（盘点）；表单里的扫码转走会丢掉没保存的内容，那里只给原因。
	p.scan_to_liff = keep_scanning => scan().to_liff(frappe.boot.pearnly_liff_id, keep_scanning);
	// LINE 普通内置浏览器（安卓、iPhone）：那里网页拿不到相机，要相机前就转（返回 true 表示已经转走）。LINE 链接的总入口已先转过，这里兜住别的来路。
	p.scan_liff_first = keep_scanning => scan().plain_line() && p.scan_to_liff(keep_scanning);
	// 上传器里的「拍照」（框架 `frappe.ui.Capture`）：手机上它调手机自己的相机应用，授权由系统 / LINE 原生处理；
	// 电脑上它在网页里开相机，失败只弹一句笼统的话 —— 换成同一套第 ③ 步提示，改回允许就收起提示、接着拍。其余行为与官方一致。
	if (frappe.ui?.Capture?.prototype?.show_for_desktop) {
		let latest = null; // 只接最近点的那一次「拍照」：提示弹窗全站共用一个，早先关掉的上传框不该抢着开
		frappe.ui.Capture.prototype.show_for_desktop = function () {
			latest = this;
			return this.render_stream().then(() => this.dialog.show())
				.catch((caughtError) => {
					window.PearnlyScan.report(caughtError, "scan");
					const text = p.scan_failure_text(caughtError), box = frappe.msgprint({ message: text, indicator: "orange" });
					wait_allowed(p.scan_failure(caughtError), () => latest === this && box.is_visible && box.msg_area.text().includes(text), () => { box.hide(); this.show_for_desktop(); });
				});
		};
	}
	// 手机那条（调手机自己的相机应用）照官方的走，只补两处官方没管的：
	// · 它加进页面的文件框没真的藏起来（那个样式只在自动补全框里有效），取消拍照又不删，留着把整页挤坏，只能刷新、填的全丢（D-158）；
	// · 系统相机权限被拒后点了没反应：给同一套第 ③ 步提示（D-157）。人回来以后要自己再点：没有点按，浏览器不让网页开相机应用。
	if (frappe.ui?.Capture?.prototype?.show_for_mobile) {
		const shoot = frappe.ui.Capture.prototype.show_for_mobile;
		let asked = 0; // 连点两次只开一次：有的浏览器会先把第一次当取消，再把照片交给已经删掉的文件框
		frappe.ui.Capture.prototype.show_for_mobile = function () {
			const refused = key => frappe.msgprint({ message: TEXT[key](), indicator: "orange" });
			if (Date.now() - asked < 1000) return;
			asked = Date.now();
			this.pearnly_unwatch?.();
			shoot.call(this);
			const input = this.input;
			if (!input) return;
			input.style.display = "none";
			this.pearnly_unwatch = scan().on_no_camera(input, refused);
			input.addEventListener("change", () => { asked = 0; });
			input.addEventListener("cancel", () => { asked = 0; input.remove(); if (this.input === input) this.input = null; });
		};
	}
	p.scan_reader = ({ host, kind = "all", on_result, on_error, on_waiting, on_started }) => {
		const stage = () => $(host).find(".pearnly-scan-stage");
		const reader = scan().reader({ video: $(host).find("video").get(0), kind, on_result, on_error, on_waiting, on_started,
			on_detected: () => p.scan_feedback(host),
			on_play_blocked: play => stage().one("click", play) });
		return { ...reader, resume(skip_code) { reader.resume(skip_code); stage().removeClass("pearnly-scan-done"); } };
	};
})();
