/* 采购 / 销售附件、库存单附件、盘点照片原件的上传（ADR-024 统一原件层；服务端 `pearnly_erp_portal.recognition.originals`）。
 * 上传框仍是官方 `frappe.ui.FileUploader`（拍照、多选、进度都照旧），只把「传到哪」换掉：按租户路线存原件层——
 * 能直传就由浏览器直接 PUT 到存放处（甲骨文 / 谷歌存储），不经过我们服务器；iPhone 照片、没配原件层的站点经服务器传。
 * 回复与原生上传的 File 一样有 `name / file_url / file_name`，之后挂附件、识别照旧。 */
(() => {
	const p = frappe.pearnly;
	// 库存单附件（入库 / 出库）、盘点照片同一套（主会话 10-26）：同一个接口，另带 `direction`（in / out / count）
	const STOCK = "pearnly_erp_portal.inventory.api.api_stock_upload";
	const API = {purchase: ["pearnly_erp_portal.purchasing.api.api_purchase_upload"],
		sales: ["pearnly_erp_portal.sales.api.api_sale_upload"],
		stock_in: [STOCK, "in"], stock_out: [STOCK, "out"], stock_transfer: [STOCK, "transfer"],
		stock_adjust: [STOCK, "adjust"], stock_count: [STOCK, "count"],
		product: ["pearnly_erp_portal.products.service.api_product_photo_upload"]};
	const new_key = () => (crypto?.randomUUID ? crypto.randomUUID()
		: `${Date.now().toString(16)}-${Math.random().toString(16).slice(2, 14)}`);

	const post = async (method, body) => {
		const response = await fetch(`/api/method/${method}`, {method: "POST", body, credentials: "same-origin",
			headers: {"X-Frappe-CSRF-Token": frappe.csrf_token, Accept: "application/json",
				...(frappe.pearnly.page_company?.headers() || {})}});  // LINE 卡片编辑页：附件跟这一页的公司（线上 6）
		const payload = await response.json().catch(() => null);
		if (!response.ok || !payload || !("message" in payload)) throw {...(payload || {}), status: response.status};
		return payload.message;
	};

	// `photo`：库存卡、物料图片（服务端压成同一规格，存放处快满时先停收这一类）
	p.erp_upload_original = async (file, direction, photo = false) => {
		const [method, extra] = API[direction], request_key = new_key();
		const meta = () => new URLSearchParams({filename: file.name, byte_size: String(file.size), request_key,
			...(extra ? {direction: extra} : {})});
		const first = meta();
		if (photo && extra) first.set("photo", "1");
		const begun = await post(`${method}_begin`, first);
		if (begun.done) return begun.done;
		if (!begun.direct) {
			const body = new FormData();
			body.append("file", file, file.name);
			body.append("request_key", request_key);
			if (extra) body.append("direction", extra);
			if (photo && extra) body.append("photo", "1");
			return post(method, body);
		}
		const put = await fetch(begun.url, {method: "PUT", body: file, headers: begun.headers});
		if (put.status === 507 && photo) throw {status: 507, message: __("original.storageFull")};
		if (!put.ok && put.status !== 412) throw {status: put.status};  // 412：这个键之前已经传上去了，直接去确认
		for (let attempt = 0; attempt < 6; attempt++) {
			const finished = await post(`${method}_finish`, meta());
			if (!finished.retry) return finished;
			await new Promise(resolve => setTimeout(resolve, finished.retry * 1000));
		}
		throw {status: 503};
	};

	// 上传失败的原因：服务端给的那句（官方报错体 `_server_messages`），没有就说「这份没存上」。
	p.erp_upload_failure = error => {
		if (error?.status === 507 && error.message) return error.message;
		try {
			for (const item of JSON.parse(error?._server_messages || "[]")) {
				const message = JSON.parse(item)?.message;
				if (message) return strip_html(String(message));  // 框架的全局函数（不在 `frappe.utils` 下，D-164）
			}
		} catch (parse_error) {
			// 不是标准错误体：用下面的通用说法
		}
		return __("Could not store this document");
	};

	/** 把官方上传框的「上传」换成按原件层传：每份传完照原生上传成功一样交给 `on_success`，全部成功后关框。 */
	p.erp_upload_with = (uploader, direction, on_success, before, photo = false) => {
		uploader.upload_files = async () => {
			if (before) await before();
			const files = uploader.uploader.files;
			await Promise.all(files.map(async item => {
				if (item.request_succeeded || item.uploading || !item.file_obj) return;
				Object.assign(item, {uploading: true, failed: false, error_message: ""});
				try {
					on_success(await p.erp_upload_original(item.file_obj, direction, photo));
					item.request_succeeded = true;
				} catch (error) { globalThis.pearnlyCaught?.(error, "erp-originals");
					Object.assign(item, {failed: true, error_message: p.erp_upload_failure(error)});
				} finally {
					item.uploading = false;
				}
			}));
			if (files.length && files.every(item => item.request_succeeded)) uploader.dialog.hide();
		};
	};

	// ── 拍照时整页被系统回收：先把填着的单存在这台手机的浏览器里，重载后填回（D-159，12-27 三星实测）──────────
	// 手机拍照会切到相机应用，内存紧时浏览器退到后台就被回收，回来是一张空白页。所以上传框一打开就存一份，框关掉（传完、取消）就删；
	// 正常情况下它只活在拍照那一会儿。一种单据只有一份、后存的盖掉先存的，超过一小时作废；换了人、换了公司不填。
	const DRAFTS = "pearnly.photo-draft:", DRAFT_KEEP = 3600e3;
	p.photo_draft = kind => {
		const key = `${DRAFTS}${frappe.session.user}:${kind}`;
		const company = () => p.current_company?.()?.name || "";
		let held = false, let_go = null, latest = null, aside = null, passing = false;
		const read = name => { try { return JSON.parse(localStorage.getItem(name) || "null"); } catch (error) { globalThis.pearnlyCaught?.(error, "photo-draft"); return null; } };
		const remove = name => { try { localStorage.removeItem(name); } catch (error) { globalThis.pearnlyCaught?.(error, "photo-draft"); } };
		const expired = saved => !saved || !(Date.now() - saved.at < DRAFT_KEEP);
		const draft = {
			held: () => held,
			/** 存一份并占着：占着时别的标签页不会把它当成丢了的单填出来；这个标签页没了，浏览器自己放开。 */
			hold(values) {
				try {
					for (const name of Object.keys(localStorage)) if (name.startsWith(DRAFTS) && expired(read(name))) remove(name);
					localStorage.setItem(key, JSON.stringify({ at: Date.now(), company: company(), values }));
				} catch (error) { globalThis.pearnlyCaught?.(error, "photo-draft"); return; }  // 无痕窗口、存满了：和没有这个功能时一样
				if (held) return;
				held = true;
				void navigator.locks?.request(key, { ifAvailable: true }, lock => (lock && held
					? new Promise(resolve => { let_go = resolve; }) : null));
			},
			clear() {
				if (!held) return;
				held = false; latest = null;
				remove(key);
				let_go?.(); let_go = null;
			},
			/** 存着的那份跟着表单走：页面退到后台（被回收之前必经）、删了附件时按此刻的值再存一次，填回来的不会是旧的。 */
			follow(values) { latest = values; },
			refresh() {
				const now = held && latest?.();
				if (now) draft.hold(now);
			},
			/** 弹窗（物料、新建收款）：不接上传框，表单开着时先登记取值办法；上传框开着、点了「摄像头」或选文件、页面退到后台时才存，
			 *  好好回来了就删。回一个「这张表单关了」的函数：只清自己登记的——弹窗的关闭事件等淡出完才来，那时整页可能已登记了自己的。 */
			away(values) {
				aside = values;
				return () => { if (aside === values) { aside = null; draft.clear(); } };
			},
			/** 上传框开着的这段时间存着 `values()`。 */
			during(uploader, values) {
				draft.hold(values());
				draft.follow(values);
				uploader.dialog.$wrapper.one("hidden.bs.modal", () => draft.clear());
			},
			/** 上一次没来得及删的那份（页面被回收了）；没有、过期、换了公司、不是这一页的（`fits`）、别的标签页正占着都回 null。 */
			async take(fits = () => true) {
				const saved = read(key);
				if (!saved || held) return null;
				const locks = await navigator.locks?.query();
				if (locks?.held?.some(lock => lock.name === key)) return null;  // 先看有没有人占着：占着的不论哪家公司都不动
				if (expired(saved) || saved.company !== company()) { remove(key); return null; }
				return fits(saved.values) ? saved.values : null;
			},
		};
		const leaving = () => {
			if (held) { draft.refresh(); return; }
			const now = aside && document.querySelector(".modal.show .file-uploader") ? aside() : null;
			if (now) { draft.hold(now); passing = held; }
		};
		let taps = 0, asking = 0;  // 文件框点开了、还没说选好或取消的那一次（0 = 没有）；次数只增，旧的计时认不到新的一次
		const back = () => { if (passing) { passing = false; draft.clear(); } };
		// 页面回到眼前。文件框还没给结果的先留着：第一次授权相机时，授权框一收页面会闪回来一下，接着相机才打开；
		// 有的浏览器取消了不说，回来过几秒还没结果就删
		const seen = () => {
			const one = asking;
			if (!one) back();
			else setTimeout(() => { if (asking === one && !document.hidden) { asking = 0; back(); } }, 4000);
		};
		if (typeof document !== "undefined") {
			document.addEventListener("visibilitychange", () => (document.hidden ? leaving() : seen()));
			// 点「摄像头」、选文件那一下就存：整个浏览器被系统杀掉时，切走那一刻才写的来不及落盘（D-183，2026-12-28 三星实测）。
			// 没切走就取消了（电脑上、相机没开起来）照样删；上传框打开时存的（`during`）留到框关掉
			document.addEventListener("click", ({ target }) => {
				if (target?.type !== "file") return;
				leaving();
				const one = asking = ++taps;
				for (const done of ["cancel", "change"]) target.addEventListener(done, () => {
					if (asking === one) asking = 0;
					if (!asking && !document.hidden) back();  // 前一个框迟到的结果不动后一次
				}, { once: true });
			}, true);
			window.addEventListener("pagehide", leaving);
		}
		return draft;
	};

	// ── 采购、销售录入页接上面那份（12-28）：这一页的值怎么打包、怎么放回 ─────────────────────────────────
	const LAYOUT = ["Section Break", "Column Break", "Tab Break", "HTML", "Button", "Table", "Attachment Gallery"];
	const KEPT = ["request_id", "entry_mode", "ocr_complete", "ocr_failed", "ocr_hash", "ocr_review", "ocr_buyer", "party_several",
		"source", "printed", "printed_tax", "slip_vat", "payment_ask", "split_lines", "due_shown"];
	const NUMBERS = ["Currency", "Float", "Int", "Percent"];
	p.form_draft = {
		/** 一张小表单此刻的值，空着的也带（`get_values` 会丢掉空的，放回来就变成默认值了）。空着的数字格是 null：存空串的话放回时框架当 0 画出来，
		 *  清空的税率就成了 0%。例外是 `NUMBER_FIELDS` 里不必填的（折扣、尾差……）：那几格的 null 是「读不懂、必须补填」（`p.trade.require_blank`），
		 *  空着等于 0，照旧存空串。 */
		values: form => Object.fromEntries(Object.values(form.fields_dict)
			.filter(control => control.df.fieldname && control.get_value && !control.df.read_only && !LAYOUT.includes(control.df.fieldtype) && control.df.fieldname !== "entry_choice")
			.map(({ df, $input }) => {
				const value = form.get_value(df.fieldname) ?? "";
				const empty = NUMBERS.includes(df.fieldtype) && (value === "" || $input?.val() === "");
				return [df.fieldname, empty && (df.reqd || !p.trade.NUMBER_FIELDS.includes(df.fieldname)) ? null : value];
			})),
		/** 把存着的值放回一张刚建好的弹窗；空着的数字格用 null 才是空的。各格各放各的：Link 的默认值要服务端校验，没校验完时放回会被框架跳过、
		 *  随后又被默认值盖掉（改过的分类就变回原来的），所以等它落定再放，别的格不陪着等。校验失败或一直没回来的，框架会停在半路、不报也不放：
		 *  到时直接放回人选过的那个，存的时候服务端照样校验。 */
		put: (form, values, limit = 10000) => Promise.all(Object.entries(values).map(async ([key, value]) => {
			const control = form.fields_dict[key];
			if (!control) return;
			const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
			for (let waited = 0; control.inside_change_event && waited < limit; waited += 50) await pause(50);
			const kept = value === "" && NUMBERS.includes(control.df.fieldtype) ? null : value;
			const placed = !control.inside_change_event && await Promise.race([
				form.set_value(key, kept).then(() => true, () => false), pause(limit).then(() => false)]);
			if (placed) return;
			control.inside_change_event = false;
			control.value = kept;
			control.set_input(kept);
		})),
		/** `stock`：明细行上「入库 / 出库」那一格；`page`：哪一页（`new`、`line/<记录>`），放回时要对得上。 */
		pack: (state, page, stock) => ({ page,
			doc: { ...p.form_draft.values(state.form), attachments: state.attachments,
				lines: state.lines.map(line => p.form_draft.values(line.form)).map(row => ({ ...row, item_type: Number(row[stock]) ? "goods" : "service" })) },
			kept: Object.fromEntries(KEPT.filter(key => state[key] !== undefined).map(key => [key, state[key]])),
			followed: state.follow_department?.state() }),
		/** 新建的才存；已存的草稿、「修改」的原单服务器上有。 */
		during: (state, uploader) => state.pack && state.draft.during(uploader, state.pack),
	};

	/** 删掉还没挂到单上的那份附件；已经不在了（填回来的旧单里带着、别处删过）就当删成。 */
	p.drop_upload = async name => {
		const found = await frappe.db.get_value("File", name, "name");
		if (found?.message?.name) await frappe.call({ method: "frappe.client.delete", args: { doctype: "File", name }, type: "POST" });
	};

	/** 原生图片格（Attach Image）选好后显示缩略图：登记文件的地址是一串编号（`….bin`），不拿它当文字给人看。`first`：打开时就有的那张的
	 *  `{url, thumb}`（小图地址）。 */
	p.photo_thumb = (control, first = {}) => {
		const draw = control.set_input;
		control.set_input = function (...args) {
			const out = draw.apply(this, args);
			const url = this.value;
			if (url && this.$value) {
				this.$value.find(".attached-file-link").addClass("pearnly-count-photo").empty()
					.append(p.photo(url, this.photo_name, url === first.url ? first.thumb : ""))
					// 点开在本页看大图：原生是另开页面，在 LINE 里是空白（D-303）
					.off("click.photo").on("click.photo", event => { event.preventDefault(); void p.photo_view(url); });
			}
			return out;
		};
		if (control.value) control.set_input(control.value);
	};

	// 库存卡、物料图片：库存页一页会同时加载几十张，比单据附件（2400，识别要用）小，一律转 JPEG（`pearnly_core/desk/upload.py`）
	const shrink_item_photos = async uploader => {
		for (const item of uploader.uploader.files) {
			if (!item.file_obj || item.shrunk) continue;
			const smaller = await p.shrink_photo(item.file_obj, { ...frappe.boot.pearnly_item_photo, always: true });
			if (smaller !== item.file_obj) Object.assign(item, { file_obj: smaller, name: smaller.name });
			item.shrunk = true;
		}
	};
	/** 物料图片（物料弹窗、整页新建的表格，字段带 `item_photo`）：原生图片格不变，选的文件先缩小、再按原件层传。 */
	const Native = frappe.ui?.form?.ControlAttachImage?.prototype;
	if (Native) {
		const click = Native.on_attach_click;
		Native.on_attach_click = function () {
			if (!this.df.item_photo) return click.call(this);
			this.set_upload_options();
			const options = this.upload_options, done = options.on_success;
			options.restrictions.max_file_size = frappe.boot.pearnly_upload_max_bytes;
			// 一律私有、一律压缩（服务端定），这两个开关不起作用，不摆出来（同库存单明细行的上传框）
			Object.assign(options, { allow_toggle_private: false, allow_toggle_optimize: false, make_attachments_public: false });
			// 不记进 `this.file_uploader`：记了图片格会出「重新加载文件」，那颗直接调上传组件自己的上传，绕过原件层
			const uploader = new frappe.ui.FileUploader(options);
			p.erp_upload_with(uploader, "product", file => {
				if (!file?.name) return;
				this.photo_name = file.file_name;
				done(file);
				// 没记 `file_uploader` 时框架按「来回翻」显示这颗（`toggle(undefined)`），会冒出一颗点了没反应的
				this.$value.find('[data-action="reload_attachment"]').hide();
			}, () => shrink_item_photos(uploader), true);
		};
	}

	/** 库存单明细行的「库存卡」（岳父 12-27 提、01-01 定去向）：原生图片格换成按原件层传（同整单附件），只收一张图，先缩小；`on_pick(File)`。
	 *  `on_open(上传框)`：框打开时叫一次（`p.photo_draft` 在这时存单）。 */
	p.item_photo = (control, direction, on_pick, on_open) => {
		p.photo_thumb(control);
		control.$input?.text(__("stock.card.add"));
		control.on_attach_click = () => {
			const on_success = file => {
				if (!file?.name) return;
				control.photo_name = file.file_name;
				on_pick(file);
			};
			const uploader = new frappe.ui.FileUploader({ allow_multiple: false, allow_web_link: false, allow_google_drive: false,
				disable_file_browser: true, allow_take_photo: true, allow_toggle_private: false, make_attachments_public: false,
				allow_toggle_optimize: false, on_success,
				restrictions: { allowed_file_types: ["image/*"], max_file_size: frappe.boot.pearnly_upload_max_bytes } });
			on_open?.(uploader);
			p.erp_upload_with(uploader, direction, on_success, () => shrink_item_photos(uploader), true);
		};
	};

	/** 物料弹窗里的「库存卡」（库存单明细行上附的同步来，只读，用户 01-01）：点开看大图；没有就写无库存卡。 */
	p.stock_card_view = (host, url, thumb) => {
		host.addClass("form-group").empty();
		$("<label class='control-label'>").text(__("stock.card.title")).appendTo(host);
		const body = $("<div>").appendTo(host);
		if (!url) { body.addClass("text-muted").text(__("stock.card.none")); return; }
		$("<a class='pearnly-count-photo' target='_blank' rel='noopener'>").attr("href", url).append(p.photo(url, "", thumb)).appendTo(body)
			.on("click", event => { event.preventDefault(); void p.photo_view(url); });
	};
})();
